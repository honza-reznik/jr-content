# JR Content: přidáno 2026-11-14 (blok P2-B13), AGPL-3.0.
"""Admin overview (P2-B13, point 4h): every client of the organization in one board and calendar.

Only the owner and the admins of the organization see it. It only reads: no moves, no creating, no
comments. A card opens a read-only summary of the content here, with a link to the regular detail.

Since P2-B30 (JRC-55) the owner and the admins of an organization have full team access to every
workspace of it (``apps.members.access``), so the summary shows them what the detail shows a
workspace owner, "Team only" comments included; the earlier rule "an admin who is not a member sees
only what a client sees" is gone.
"""

from django.contrib.auth.decorators import login_required
from django.db.models import Prefetch
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_GET

from apps.approvals.models import PostComment
from apps.composer.managers import pending_content
from apps.composer.models import PlatformPost, Post
from apps.jrc_texts.models import TextDocument, TextVersion
from apps.members.access import effective_workspace_membership
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.workspaces.models import Workspace

from .models import PipelineStage
from .output_dates import card_date, output_date
from .services import pipeline_stage
from .shotlist import with_shotlist_progress

OVERVIEW_ROLES = (OrgMembership.OrgRole.OWNER, OrgMembership.OrgRole.ADMIN)


def can_view_overview(org_membership):
    """The one rule for the overview and its menu item: owner or admin of the organization."""
    return bool(
        org_membership is not None
        and org_membership.org_role in OVERVIEW_ROLES
        and org_membership.organization.deleted_at is None
    )


def overview_organization(request):
    """The organization the overview shows, or 404 for anyone who may not see it."""
    membership = getattr(request, "org_membership", None)
    if not request.user.is_active or not can_view_overview(membership):
        raise Http404
    return membership.organization


def overview_workspaces(organization):
    """All active clients of the organization, membership or not."""
    return Workspace.objects.filter(organization=organization, is_archived=False).order_by("name", "id")


def can_see_internal_notes(workspace_membership):
    """May this person read "Team only" comments of a workspace in the overview? As in the detail: the team may.

    ``workspace_membership`` is the effective one (``access.effective_workspace_membership``); an
    organization owner/admin works with owner rights, a client or viewer member does not see them.
    """
    return workspace_membership is not None and workspace_membership.workspace_role not in (
        WorkspaceMembership.WorkspaceRole.CLIENT,
        WorkspaceMembership.WorkspaceRole.VIEWER,
    )


@login_required
@require_GET
def overview_board(request):
    """All content of the organization by stage, with a client filter (read only)."""
    from .views import _card_channels, _sort_cards

    organization = overview_organization(request)
    workspaces = list(overview_workspaces(organization))
    selected = request.GET.get("client", "")
    shown = workspaces
    if selected:
        shown = [workspace for workspace in workspaces if str(workspace.id) == selected]
        if not shown:
            return HttpResponseBadRequest("Choose a client of this organization.")
    posts = list(
        with_shotlist_progress(
            Post.objects.exclude(pending_content())
            .filter(workspace__in=shown)
            .select_related("workspace", "jrc_production")
        )
        .prefetch_related(
            Prefetch(
                "platform_posts",
                queryset=PlatformPost.objects.select_related(
                    "social_account__jrc_channel", "jrc_publication", "manual_schedule_recorded_by"
                ),
            )
        )
        .order_by("-updated_at", "id")
    )
    columns = {value: {"value": value, "label": label, "cards": []} for value, label in PipelineStage.choices}
    for post in posts:
        stage = pipeline_stage(post)
        dates = card_date(post)
        columns[stage]["cards"].append(
            {
                "post": post,
                "stage": stage,
                # P2-B48 (AK3): as on the board.
                "date": dates.at,
                "date_label": dates.label,
                "date_more": dates.more,
                "output_dates": dates.dated_outputs,
                "upcoming_date": dates.upcoming_at,
                "client_review": any(pp.status == "pending_client" for pp in post.platform_posts.all()),
                # P2-B14 outputs: each channel once with its outputs' formats, as on the board.
                "channels": _card_channels(dates.formats),
            }
        )
    for column in columns.values():
        column["cards"] = _sort_cards(column["cards"], newest_first=column["value"] == PipelineStage.PUBLISHED)
    return render(
        request,
        "jrc_production/overview_board.html",
        {
            "organization": organization,
            "workspaces": workspaces,
            "selected_client": selected,
            "columns": list(columns.values()),
            "total": len(posts),
            "overview_tab": "board",
        },
    )


def _latest_text(post, kind, platform_post=None):
    document = TextDocument.objects.filter(post=post, kind=kind, platform_post=platform_post).first()
    if document is None:
        return None
    return (
        document.versions.filter(state=TextVersion.State.FINAL)
        .select_related("created_by")
        .defer("content")
        .order_by("-number")
        .first()
    )


@login_required
@require_GET
def overview_content(request, post_id):
    """A read-only summary of one content for the overview (any client of the organization)."""
    from apps.jrc_video.models import VideoVersion

    from . import shotlist as shotlist_services

    organization = overview_organization(request)
    post = get_object_or_404(
        Post.objects.exclude(pending_content()).select_related("workspace", "author", "category", "jrc_production"),
        pk=post_id,
        workspace__organization=organization,
        workspace__is_archived=False,
    )
    workspace = post.workspace
    variants = sorted(
        post.platform_posts.select_related("social_account__jrc_channel"), key=lambda item: item.output_sort_key
    )
    captions = []
    for variant in variants:
        latest = _latest_text(post, TextDocument.Kind.CAPTION, variant)
        captions.append(
            {"variant": variant, "latest": latest, "text": latest.text if latest else variant.effective_caption}
        )
    membership = effective_workspace_membership(request.user, workspace)
    comment_qs = PostComment.objects.filter(post=post, deleted_at__isnull=True)
    if not can_see_internal_notes(membership):
        comment_qs = comment_qs.filter(visibility=PostComment.Visibility.EXTERNAL)
    # Comments on a text version (P2-B16) are listed too, labelled with their section and version.
    comments = list(
        comment_qs.select_related("author", "text_version__document", "shotlist_version").order_by("created_at")
    )
    replies = {}
    for comment in comments:
        if comment.parent_comment_id:
            replies.setdefault(comment.parent_comment_id, []).append(comment)
    threads = [{"comment": c, "replies": replies.get(c.pk, [])} for c in comments if not c.parent_comment_id]
    formats = shotlist_services.shotlist_choices(post)
    shotlists = [
        {
            "label": label,
            "items": shotlist_services.items_for(post, value, formats=formats),
        }
        for value, label in (formats or {"": ""}).items()
    ]
    return render(
        request,
        "jrc_production/overview_content.html",
        {
            "organization": organization,
            "post": post,
            "workspace": workspace,
            "stage_label": PipelineStage(pipeline_stage(post)).label,
            "format_dates": [output_date(variant) for variant in variants],
            "concept": _latest_text(post, TextDocument.Kind.CONCEPT),
            "script": _latest_text(post, TextDocument.Kind.SCRIPT),
            "captions": captions,
            "shotlists": shotlists,
            "videos": list(
                VideoVersion.objects.filter(
                    video__platform_post__post=post, video__platform_post__trashed_at__isnull=True
                )
                .exclude(status=VideoVersion.Status.UPLOADING)
                .select_related("video__platform_post__social_account__jrc_channel")
                .order_by(
                    "video__platform_post__social_account__account_name",
                    "video__platform_post__output_format",
                    "video__platform_post__created_at",
                    "video__platform_post_id",
                    "-number",
                )
            ),
            "threads": threads,
            "stage_changes": list(post.jrc_stage_changes.select_related("user").order_by("-created_at")[:20]),
            "overview_tab": "board",
        },
    )
