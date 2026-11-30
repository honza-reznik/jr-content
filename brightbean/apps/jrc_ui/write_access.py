"""Server-side inventory of browser writes (P1-B25).

Runs after RBAC resolves the URL workspace. Unknown app endpoints fail closed
for unsafe methods. Domain services still enforce workflow, draft ownership,
and per-object constraints; this gate supplies the missing common role check.
"""

from dataclasses import dataclass
from uuid import UUID

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, HttpResponseNotAllowed
from django.shortcuts import get_object_or_404
from django.urls import Resolver404, resolve

from apps.members.permissions import require_authored_content


@dataclass(frozen=True)
class WriteRule:
    permissions: tuple[str, ...] = ()
    owned_object: str = ""
    domain: str = ""
    # Comment writers (add/reply/edit/delete/resolve) of every surface share ``can_comment``.
    comment: bool = False
    # Organization writes (domain "organization"): minimum org role or org permission,
    # checked against the organization the request itself names (P1-B23), never the session.
    org_role: str = ""
    org_permission: str = ""


WRITE_RULES = {}


def _rules(namespace, names, *permissions, owned_object="", domain="", comment=False, org_role="", org_permission=""):
    for name in names.split():
        WRITE_RULES[f"{namespace}:{name}"] = WriteRule(
            permissions, owned_object, domain, comment, org_role, org_permission
        )


_rules(
    "composer",
    "idea_create idea_group_create idea_group_delete idea_group_reorder "
    "save_post autosave preview category_create category_edit category_delete template_delete "
    "csv_upload csv_preview csv_confirm_import tag_create feed_add feed_delete attach_pending_media",
    "create_posts",
)
_rules("composer", "idea_edit idea_delete idea_move idea_create_post", "create_posts", owned_object="idea")
_rules(
    "composer",
    "save_post_edit autosave_edit attach_media remove_media",
    "create_posts",
    owned_object="post",
)
_rules("composer", "post_delete", domain="service")
_rules("composer", "save_as_template clone_post", "create_posts")
_rules("composer", "thumbnail_upload upload_media idea_upload_media", "create_posts", "upload_media")
_rules("composer", "upload_media_post unsplash_import_post", "create_posts", "upload_media", owned_object="post")
_rules("composer", "unsplash_import", "create_posts", "upload_media")
_rules("composer", "remove_pending_media", "create_posts", owned_object="pending_upload")
_rules("composer", "transition_platform_post", "create_posts", domain="transition")
_rules("calendar", "reschedule bulk_platform_action", domain="service")
_rules("calendar", "queue_create queue_delete queue_reorder queue_entry_remove queue_entry_reslot", "publish_directly")
_rules(
    "calendar",
    "save_posting_slot delete_posting_slot toggle_posting_slot_day update_posting_slot",
    "manage_social_accounts",
)
_rules("calendar", "event_create event_edit event_delete", "create_posts")
_rules("approvals", "approve request_changes reject bulk_action", "approve_posts")
_rules("approvals", "resume", "approve_posts", domain="team_review")
_rules("approvals", "add_comment edit_comment delete_comment", domain="member", comment=True)
_rules("media_library", "upload asset_star", "upload_media")
_rules("media_library", "asset_edit asset_tags asset_move version_restore", "edit_media")
_rules("media_library", "asset_delete", "delete_media")
_rules("media_library", "folder_create folder_rename folder_delete", "manage_media")
_rules(
    "inbox",
    "send_reply send_reply_draft add_note assign change_status change_sentiment bulk_action",
    "reply_from_inbox",
)
_rules("inbox", "save_reply_draft discard_reply_draft", "use_inbox")
_rules("inbox", "saved_reply_create saved_reply_edit saved_reply_delete sla_config", "manage_workspace_settings")
_rules(
    "social_accounts",
    "connect connect_bluesky connect_mastodon connect_devto reconnect retry_webhooks disconnect",
    "manage_social_accounts",
)
_rules("onboarding", "create_link revoke_link send_link_email", "manage_social_accounts")
_rules("onboarding", "dismiss_checklist", domain="member")
_rules(
    "onboarding",
    "connection_bluesky connection_mastodon connection_oauth_start connection_done",
    domain="connection_token",
)
# JR services intentionally allow clients to create ideas, propose dates, and
# comment. They check action, author, draft owner, workflow stage and role.
_rules(
    "jrc_production",
    "create move content_detail rename proposed_date shotlist_action mark_published approval_decision "
    "channels caption_autosave save_board_preset finish_new_content discard_new_content",
    domain="service",
)
_rules("jrc_production", "board_actions trash_action trash_undo", domain="content_batch")
_rules(
    "jrc_production",
    "add_content_comment reply_to_content_comment resolve_content_comment version_comments",
    domain="service",
    comment=True,
)
_rules("jrc_texts", "script concept concept_to_script version_name version_action", domain="service")
_rules(
    "jrc_video",
    "upload_start upload_part upload_complete upload_abort video_final transcript version_duplicate version_action items_action",
    domain="service",
)
_rules("jrc_video", "image_comment", domain="service", comment=True)
_rules("jrc_thumbnails", "upload copy trash latest", domain="service")

# Organization-scoped writes on global URLs (no workspace in the path). The target
# organization is the one the submitted page names (``organization_id`` field or
# ``X-JRC-Organization-Id`` header, bound by RBACMiddleware); the role is checked
# against that organization. The views keep their own decorators as a second check.
_rules("organizations", "settings", domain="organization", org_role="admin")
_rules(
    "members",
    "invite resend_invite revoke_invite update_role remove manage_workspaces",
    domain="organization",
    org_role="admin",
)
# JR Content P2-B17: only the organization owner resets a member's two-factor authentication.
_rules("members", "reset_two_factor", domain="organization", org_role="owner")
_rules("workspaces", "create", domain="organization", org_role="admin")
_rules(
    "media_library_org",
    "shared_upload shared_asset_edit shared_asset_delete shared_asset_tags",
    domain="organization",
    org_role="admin",
)
_rules("api_keys", "issue revoke edit delete", domain="organization", org_permission="manage_api_keys")

# Exact exceptions, never a namespace wildcard. These resolve their own user,
# organization, portal token or signed service identity; no URL workspace exists.
# P1-B23 owns the organization/workspace settings checks and their tests.
DELEGATED_WRITES = {
    "accounts:account_login": "allauth session authentication",
    "accounts:account_signup": "allauth invitation token",
    "accounts:socialaccount_signup": "allauth invitation token",
    "accounts:accept_terms": "authenticated current user",
    "accounts:settings": "authenticated current user (including password recheck)",
    "accounts:logout": "CSRF protected logout",
    "accounts:dismiss_review_banner": "authenticated current user",
    "accounts:security": "authenticated current user, password and 2FA code recheck; P2-B17",
    "accounts:two_factor_login": "pending allauth login stage (password already checked); P2-B17",
    "organizations:switch": "authenticated organization member; P1-B23",
    "members:accept_invite": "invitation token and matching email; P1-B24",
    "workspaces:settings": "workspace owner/manager; P1-B23",
    "workspaces:approvals_settings": "workspace owner/manager; P1-B23",
    "settings_manager:index": "staff only",
    "notifications:mark_as_read": "notification recipient",
    "notifications:mark_all_read": "authenticated current user",
    "notifications:preferences": "authenticated current user",
    "notifications:unsubscribe": "signed unsubscribe token",
    "social_accounts:select_account": "signed OAuth state and session workspace",
    "client_portal_admin:invite_client": "workspace manager (feature off in MVP)",
    "client_portal_admin:send_magic_link": "workspace manager (feature off in MVP)",
    "client_portal_admin:remove_client": "workspace manager (feature off in MVP)",
    "client_portal:approve": "portal token and allowed workspace posts",
    "client_portal:request_changes": "portal token and allowed workspace posts",
    "client_portal:reject": "portal token and allowed workspace posts",
    "client_portal:request_hold": "portal token and allowed workspace posts",
    "client_portal:magic_link_entry": "one-use portal token confirmed by POST",
    "jrc_video:comment_event": "internal HMAC signature, replay and time checks",
    "jrc_channels:profile": "workspace owner/manager; P1-B23",
    "jrc_channels:color": "workspace owner/manager; P1-B23",
    "jrc_channels:icon": "workspace owner/manager; P1-B23",
    "jrc_channels:channel_color": "workspace owner/manager and manage_social_accounts; P2-B12",
    "jrc_channels:favicon": "workspace owner/manager and manage_social_accounts; P2-B12",
    "jrc_channels:edit": "workspace owner/manager; P1-B23",
    "jrc_channels:toggle": "workspace owner/manager; P1-B23",
    "jrc_channels:formats": "workspace owner/manager and manage_social_accounts; P2-B26",
    "apps.jrc_video.views.video_logout": "CSRF protected logout",
    "video_sso": "authenticated active workspace member; CSRF protected SSO ticket",
    "resend_webhook": "verified webhook signature",
    "inbox_webhooks:webhook_facebook": "verified webhook signature",
    "inbox_webhooks:webhook_instagram_login": "verified webhook signature",
    "inbox_webhooks:webhook_youtube": "verified webhook signature",
    "oauth2_provider:register": "OAuth dynamic registration policy and rate limit",
}


# Reviewed reads with incidental writes (last workspace, read receipts, cached
# analytics), but no form/body mutation. An unsafe method gets 405 (the view only
# reads); an endpoint in none of the three registries gets 403.
READ_VIEWS = {
    "jrc_texts:caption_versions",
    "members:list",
    "social_accounts:oauth_callback",
    "composer:idea_board",
    "composer:media_picker",
    "composer:thumbnail_picker",
    "composer:media_stream",
    "composer:media_filmstrip",
    "composer:unsplash_search",
    "composer:pinterest_boards",
    "composer:tiktok_creator_info",
    "composer:media_picker_post",
    "composer:drafts_list",
    "composer:use_template",
    "composer:template_picker",
    "composer:tag_list",
    "composer:feed_list",
    "composer:feed_explore",
    "analytics:status",
    "oauth-authorization-server-metadata",
    "oauth-protected-resource-metadata",
    "oauth-protected-resource-metadata-mcp",
    "approvals:comment_attachment",
    "jrc_production:comment_version",
    "approvals:version_diff",
    "client_portal_admin:client_list",
    "media_library:search",
    "media_library:tag_autocomplete",
    "media_library:asset_download",
    "media_library:version_list",
    "media_library:processing_status",
    "client_portal:dashboard",
    "client_portal:approval_queue",
    "client_portal:published",
    "client_portal:activity",
    "client_portal:reports",
    "notifications:list",
    "notifications:drawer",
    "notifications:unread_count",
    "onboarding:checklist_partial",
    "onboarding:connection_page",
    "onboarding:oauth_callback",
    "media_library_org:shared_tag_autocomplete",
    "media_library_org:shared_asset_download",
    "media_library_org:shared_version_list",
    "jrc_production:board",
    "jrc_production:trash",
    "jrc_production:new_content",
    "jrc_production:overview_board",
    "jrc_production:overview_content",
    "jrc_video:final_download",
    "jrc_video:version_download",
    "jrc_video:version_poster",
    "jrc_video:image_file",
    "jrc_video:items_zip",
    "jrc_thumbnails:download",
    # Stores a missing bounded preview once (incidental write); access as the file gateway.
    "jrc_thumbnails:preview",
    "apps.media_library.file_views.private_media",
    "jrc_private_file",
    "health_check",
    "organizations:workspaces",
    "dashboard",
    "organizations:cross_workspace_calendar",
    "calendar:calendar",
    "inbox:message_detail",
    "analytics:post_detail",
    "analytics:account",
    "api_keys:list",
    "api_keys:workspace_options",
    "workspaces:list",
    "social_accounts:list",
    "composer:create_landing",
    "composer:compose",
    "composer:compose_edit",
    "composer:category_list",
    "composer:template_list",
    "calendar:posting_slots",
    "calendar:account_slots_partial",
    "calendar:queue_list",
    "calendar:queue_detail",
    "calendar:publish_tab_queue",
    "calendar:publish_tab_drafts",
    "calendar:publish_tab_approvals",
    "calendar:publish_tab_sent",
    "inbox:feed",
    "inbox:saved_replies",
    "analytics:index",
    "media_library:index",
    "media_library:asset_detail",
    "client_portal:magic_link_expired",
    "media_library_org:shared_index",
    "media_library_org:shared_asset_detail",
    "jrc_ui:about",
    "jrc_ui:license",
    "jrc_ui:source_code",
    "jrc_video:upload_status",
    "jrc_video:upload_resume",
}


def enforce_write_rule(request, rule, kwargs):
    """Require the effective permission, then scope optional author checks."""
    if rule.domain == "content_batch":
        # Each id is resolved, scoped and authorized under its own transaction by board_actions.
        if not request.user.is_authenticated or not request.user.is_active:
            raise PermissionDenied("Sign in to change content.")
        return
    if rule.domain == "connection_token":
        from apps.onboarding.models import ConnectionLink

        link = get_object_or_404(ConnectionLink.objects.select_related("workspace"), token=kwargs["token"])
        if not link.is_active or link.workspace.is_archived:
            raise PermissionDenied("This connection link is no longer active.")
        return
    if rule.domain == "organization":
        _enforce_org_rule(request, rule)
        return
    if rule.domain == "service" and "workspace_id" not in kwargs:
        # Board writers resolve the submitted workspace, never last_workspace. A workspace
        # the user does not belong to is reported as missing, like a foreign URL workspace.
        from apps.members.access import effective_workspace_membership

        try:
            workspace_id = UUID(request.POST.get("workspace", ""))
        except (ValueError, TypeError, AttributeError):
            raise Http404 from None
        membership = effective_workspace_membership(request.user, workspace_id)
        if membership is None:
            raise Http404
    else:
        membership = getattr(request, "workspace_membership", None)
    if not request.user.is_active or not membership:
        raise PermissionDenied("Workspace membership required.")
    if str(membership.workspace_id) != str(kwargs.get("workspace_id", membership.workspace_id)):
        raise Http404
    if membership.workspace.is_archived:
        # Same answer as RBAC gives members elsewhere; JR pages already hid it with a 404.
        raise PermissionDenied("This workspace is archived.")
    if rule.comment:
        from apps.members.permissions import can_comment

        if not can_comment(membership):
            raise PermissionDenied("You cannot comment in this workspace.")
    permissions = membership.effective_permissions
    if any(not permissions.get(key, False) for key in rule.permissions):
        raise PermissionDenied("You cannot perform this action in this workspace.")
    if "publish_directly" in rule.permissions:
        # P1-B32: planning (queues and their slots) follows the one planning rule, as every other path.
        from apps.members.permissions import can_schedule

        if not can_schedule(membership):
            raise PermissionDenied("You cannot perform this action in this workspace.")
    # Idea create/edit and form saves can upload files as well as write text.
    # A custom role's text permission must never imply upload_media.
    if request.resolver_match.namespace == "composer" and request.FILES and not permissions.get("upload_media", False):
        raise PermissionDenied("Media upload permission required.")
    if rule.domain in {"team_review", "transition"} and membership.workspace_role in {"client", "viewer"}:
        raise PermissionDenied("Only team members may use this action.")
    if rule.domain == "transition":
        target = request.POST.get("target_status", "").strip()
        if target in {"approved", "pending_client", "changes_requested", "rejected"}:
            if not permissions.get("approve_posts", False):
                raise PermissionDenied("Approval permission required.")
            # Clients decide through the approval service, which checks the
            # client-review stage. This low-level chip endpoint edits content.
            return
        if not permissions.get("create_posts", False):
            raise PermissionDenied("Content editing permission required.")
        if target in {"scheduled", "publishing", "published"}:
            from apps.members.permissions import can_schedule

            if not can_schedule(membership):
                raise PermissionDenied("Publishing permission required.")
        _require_author(request, membership, "post", kwargs)
    if rule.owned_object:
        _require_author(request, membership, rule.owned_object, kwargs)


_ORG_ROLE_LEVEL = {"owner": 3, "admin": 2, "member": 1}


def _enforce_org_rule(request, rule):
    """Authorize an organization write against the organization the request names."""
    from apps.members.models import has_org_permission

    if not request.user.is_active:
        raise PermissionDenied("Organization membership required.")
    if not getattr(request, "org_target_bound", False):
        # The session's active organization is shared by every tab: a write must name its target.
        raise PermissionDenied("This form does not say which organization it changes. Reload the page and try again.")
    membership = getattr(request, "org_membership", None)
    if membership is None or membership.organization.deleted_at is not None:
        raise PermissionDenied("Organization membership required.")
    if rule.org_role and _ORG_ROLE_LEVEL.get(membership.org_role, 0) < _ORG_ROLE_LEVEL[rule.org_role]:
        raise PermissionDenied("You cannot change this organization.")
    if rule.org_permission and not has_org_permission(membership, rule.org_permission):
        raise PermissionDenied("You cannot change this organization.")


def _require_author(request, membership, kind, kwargs):
    from apps.composer.models import Idea, Post
    from apps.media_library.models import MediaAsset

    if kind == "pending_upload":
        asset = get_object_or_404(MediaAsset, pk=kwargs["asset_id"], workspace_id=membership.workspace_id)
        pending = request.session.get(f"pending_media_{membership.workspace_id}", [])
        if asset.uploaded_by_id != request.user.pk or str(asset.pk) not in pending:
            raise PermissionDenied("Only your pending uploads may be removed here.")
        return
    model = Post if kind == "post" else Idea
    obj = get_object_or_404(model, pk=kwargs[f"{kind}_id"], workspace_id=membership.workspace_id)
    require_authored_content(membership.effective_permissions, request.user.pk, obj.author_id)


def _pending_posts(kwargs):
    from apps.composer.models import Post

    return Post.objects.filter(
        pk=kwargs["post_id"], workspace_id=kwargs["workspace_id"],
        jrc_production__pending_creation=True, trashed_at__isnull=True,
    )


def _check_pending_content(request, kwargs):
    """Pending content is private on browser routes naming the parent explicitly.

    Batch/indirect IDs and non-browser callers must enforce the same rule in
    their respective services; this is not a substitute for service checks.
    """
    if not {"workspace_id", "post_id"} <= kwargs.keys() or not request.user.is_authenticated:
        return
    from apps.composer.models import Post
    from apps.jrc_production.models import PostProduction
    from apps.jrc_production.services import can_create_content
    from apps.members.access import effective_workspace_membership

    post = _pending_posts(kwargs).select_related("workspace").first()
    if post is None:
        if getattr(request, "_jrc_pending_write", False):
            # A concurrent Cancel may have removed it from the active manager.
            get_object_or_404(
                Post.objects, pk=kwargs["post_id"], workspace_id=kwargs["workspace_id"], trashed_at__isnull=True
            )
        return
    membership = effective_workspace_membership(request.user, post.workspace)
    if membership is None or post.workspace.is_archived or post.author_id != request.user.pk:
        raise Http404
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        # The middleware holds this lock until the response is produced. Take
        # locks in the same order as finish/discard; re-read state after waiting.
        if getattr(request, "_jrc_pending_write", False):
            post = get_object_or_404(
                Post.objects.select_for_update(of=("self",)).select_related("workspace"),
                pk=post.pk, workspace_id=kwargs["workspace_id"], trashed_at__isnull=True,
            )
            production = get_object_or_404(PostProduction.objects.select_for_update(), post_id=post.pk)
            if not production.pending_creation:
                return
            membership = effective_workspace_membership(request.user, post.workspace)
            if membership is None or post.workspace.is_archived or post.author_id != request.user.pk:
                raise Http404
        if not can_create_content(membership):
            raise PermissionDenied("You cannot create content.")
        if request.resolver_match.view_name in {
            "jrc_production:move", "jrc_production:mark_published", "jrc_production:approval_decision",
            "composer:transition_platform_post", "composer:post_delete",
            "approvals:approve", "approvals:request_changes", "approvals:reject", "approvals:resume",
        }:
            raise PermissionDenied("Create the content first.")


class WriteAccessMiddleware:
    """Cover normal, HTMX and unsafe non-POST requests through one gate."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Only writes to a pending draft need this outer transaction. The usual
        # view middleware (including CSRF/RBAC) still runs inside get_response.
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            try:
                match = resolve(request.path_info, urlconf=getattr(request, "urlconf", None))
            except Resolver404:
                match = None
            if (
                match
                and {"workspace_id", "post_id"} <= match.kwargs.keys()
                and _pending_posts(match.kwargs).exists()
            ):
                request._jrc_pending_write = True
                with transaction.atomic():
                    response = self.get_response(request)
                    if response.status_code >= 400:
                        transaction.set_rollback(True)
                    return response
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        _check_pending_content(request, view_kwargs)
        if request.method in {"GET", "HEAD", "OPTIONS"}:
            return None
        match = request.resolver_match
        key = match.view_name
        if key in WRITE_RULES:
            # All browser writers currently accept POST. PUT/PATCH/DELETE must
            # not sneak through a handler that branches only on GET vs other.
            if request.method != "POST":
                return HttpResponseNotAllowed(["POST"])
            rule = WRITE_RULES[key]
            if not request.user.is_authenticated and rule.domain != "connection_token":
                # Same answer as the views' own ``login_required``; nothing below runs.
                return redirect_to_login(request.get_full_path())
            enforce_write_rule(request, rule, view_kwargs)
        elif key in DELEGATED_WRITES:
            return None
        elif key in READ_VIEWS:
            return HttpResponseNotAllowed(["GET", "HEAD"])
        elif getattr(view_func, "__module__", "").startswith("apps."):
            # Browser reads and new endpoints have no implicit write rights.
            raise PermissionDenied("This endpoint has no registered write permission.")
        return None


# These features are disabled in MVP; their own org-scoped decorators remain
# authoritative when the upstream regression suite enables them.
for _name in [
    "playground",
    "subscribe",
    "checkout",
    "discard-checkout",
    "recover",
    "portal",
    "billing-settings",
    "update-billing-contact",
    "score-packaging",
    "score-video-hook",
    "benchmark-channel",
    "benchmark-video",
    "research-content-gaps",
    "list-niches",
]:
    DELEGATED_WRITES[f"intelligence:{_name}"] = "require_org_permission (billing or use_intelligence)"
DELEGATED_WRITES["intelligence_global:activate"] = "authenticated owner of pending subscription"
