"""Post comment business logic.

Handles creation, updating, deletion, and @mention parsing for post comments.
"""

import re
from collections import defaultdict

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from apps.composer.managers import is_pending_content
from apps.members.access import effective_workspace_membership
from apps.members.models import WorkspaceMembership
from apps.members.permissions import can_comment, can_moderate_comments
from apps.notifications.audience import content_path
from apps.notifications.engine import notify
from apps.notifications.models import EventType

from .models import PostComment

# Match @mentions but not email addresses (require whitespace or start-of-string before @)
MENTION_REGEX = re.compile(r"(?:^|(?<=\s))@(\w[\w.]*)")
MAX_ATTACHMENT_SIZE = 5 * 1024 * 1024  # 5MB


def _within_account_scope(comment, allowed_account_ids):
    if allowed_account_ids is None:
        return True
    if comment.text_version_id:
        output = comment.text_version.document.platform_post
    elif comment.shotlist_version_id:
        output = comment.shotlist_version.platform_post
    elif comment.image_version_id:
        output = comment.image_version.item.platform_post
    elif comment.thumbnail_version_id:
        output = comment.thumbnail_version.platform_post
    else:
        return True
    return output is None or output.social_account_id in allowed_account_ids


def can_view_comment(comment, user, *, allowed_account_ids=None):
    """Require access to both the comment and every enclosing thread."""
    if comment.post.trashed_at is not None or (is_pending_content(comment.post) and comment.post.author_id != user.pk):
        return False
    workspace = comment.post.workspace
    membership = effective_workspace_membership(user, workspace)
    if membership is None or not user.is_active or workspace.is_archived:
        return False
    external_only = membership.workspace_role in ("client", "viewer")
    seen = set()
    current = comment
    while current is not None:
        if (
            current.pk in seen
            or current.post_id != comment.post_id
            or current.is_deleted
            or not version_belongs_to_post(current)
            or not _within_account_scope(current, allowed_account_ids)
            or section_key(current) != section_key(comment)
        ):
            return False
        seen.add(current.pk)
        if external_only and current.visibility != PostComment.Visibility.EXTERNAL:
            return False
        current = current.parent_comment
    return True


@transaction.atomic
def create_comment(
    post,
    author,
    body,
    visibility=None,
    parent_id=None,
    attachment=None,
    *,
    text_version_id=None,
    shotlist_version_id=None,
    thumbnail_version_id=None,
    version_revision=None,
    shotlist_state=None,
    shotlist_format="",
    image_version_id=None,
    allowed_account_ids=None,
):
    """Create a comment on a post and notify @mentioned users.

    Args:
        post: The Post instance.
        author: The User who wrote the comment.
        body: Comment text.
        visibility: "internal" or "external". Team comments default to internal;
            clients are always external.
        parent_id: UUID of parent comment for threading (optional).
        attachment: UploadedFile for image attachment (optional).

    Returns:
        The created PostComment.
    """
    from apps.composer.models import Post
    from apps.jrc_production.models import ShotlistVersion
    from apps.jrc_texts.models import TextVersion
    from apps.jrc_thumbnails.models import ChannelThumbnail
    from apps.jrc_video.models import ImageVersion

    # Same lock as autosave: a commented version is closed before the next edit can amend it.
    post = Post.all_objects.select_for_update().select_related("workspace").get(pk=post.pk)
    if post.trashed_at is not None:
        raise PermissionError("This content is in the trash.")
    body = body.strip()
    if not body or len(body) > 10000:
        raise ValueError("Write a comment under 10000 characters.")
    if attachment and attachment.size > MAX_ATTACHMENT_SIZE:
        raise ValueError("Attachment exceeds 5MB limit.")

    membership = effective_workspace_membership(author, post.workspace)
    if not can_comment(membership) or (is_pending_content(post) and post.author_id != author.pk):
        raise PermissionError("You cannot comment in this workspace.")
    is_client = membership.workspace_role in (
        WorkspaceMembership.WorkspaceRole.CLIENT,
        WorkspaceMembership.WorkspaceRole.VIEWER,
    )

    parent_comment = None
    if parent_id:
        parent_comment = PostComment.objects.filter(
            id=parent_id,
            post=post,
            parent_comment__isnull=True,
            deleted_at__isnull=True,
        ).first()
        if parent_comment is None or not can_view_comment(
            parent_comment, author, allowed_account_ids=allowed_account_ids
        ):
            raise ValueError("Comment thread not found.")
        # Replies stay at the same privacy level as their parent.
        visibility = parent_comment.visibility
    elif is_client:
        visibility = PostComment.Visibility.EXTERNAL
    elif visibility is None:
        visibility = PostComment.Visibility.INTERNAL

    if visibility not in PostComment.Visibility.values:
        raise ValueError("Choose a valid comment visibility.")

    text_version = shotlist_version = image_version = thumbnail_version = None
    if version_revision is not None:
        try:
            version_revision = int(version_revision)
        except (TypeError, ValueError):
            raise ValueError("Choose a valid version revision.") from None
    if shotlist_state and not shotlist_version_id:
        from apps.jrc_production import shotlist

        output_format = shotlist.clean_format(post, shotlist_format)
        if shotlist.state_token(post, output_format) != shotlist_state:
            raise ValueError("This shotlist changed. Reload the list before commenting.")
        shotlist_version_id = shotlist.snapshot(post, output_format).pk
    try:
        if image_version_id:
            image_version = ImageVersion.objects.select_related("item__platform_post").get(
                pk=image_version_id,
                item__platform_post__post=post,
                item__trashed_at__isnull=True,
                item__platform_post__trashed_at__isnull=True,
            )
        if text_version_id:
            text_version = TextVersion.objects.select_related("document").get(
                pk=text_version_id, document__post=post, state="final"
            )
        if shotlist_version_id:
            shotlist_version = ShotlistVersion.objects.get(pk=shotlist_version_id, post=post)
        if thumbnail_version_id:
            thumbnail_version = ChannelThumbnail.objects.get(
                pk=thumbnail_version_id, post=post, platform_post__trashed_at__isnull=True
            )
    except (
        TextVersion.DoesNotExist,
        ShotlistVersion.DoesNotExist,
        ImageVersion.DoesNotExist,
        ChannelThumbnail.DoesNotExist,
        TypeError,
        ValidationError,
    ) as exc:
        raise ValueError("Text version not found.") from exc
    if sum(v is not None for v in (text_version, shotlist_version, image_version, thumbnail_version)) > 1:
        raise ValueError("Choose one version.")
    # Replies cannot escape the document/format of their root. Legacy callers inherit its version.
    if parent_comment and not any((text_version, shotlist_version, image_version, thumbnail_version)):
        text_version, shotlist_version, image_version, thumbnail_version = (
            parent_comment.text_version,
            parent_comment.shotlist_version,
            parent_comment.image_version,
            parent_comment.thumbnail_version,
        )
    comment = PostComment(
        post=post,
        author=author,
        parent_comment=parent_comment,
        body=body,
        visibility=visibility,
        attachment=attachment,
        text_version=text_version,
        shotlist_version=shotlist_version,
        image_version=image_version,
        thumbnail_version=thumbnail_version,
    )
    if not _within_account_scope(comment, allowed_account_ids):
        raise ValueError("Text version not found.")
    if parent_comment and section_key(parent_comment) != section_key(comment):
        raise ValueError("Choose a version from this thread's section.")
    if text_version_id and version_revision is not None and text_version.revision != version_revision:
        raise ValueError("This version changed. Reload the text before commenting.")
    comment.save()

    notify_saved_comment(comment)
    return comment


def notify_saved_comment(comment):
    post, author = comment.post, comment.author
    if not author or is_pending_content(post):
        return
    membership = effective_workspace_membership(author, post.workspace)
    if membership and membership.workspace_role == WorkspaceMembership.WorkspaceRole.CLIENT:
        from apps.jrc_production.notifications import notify_client_comment

        notify_client_comment(post, author, tab=section_key(comment)[0], action_url=comment_url(comment))
    mentions = MENTION_REGEX.findall(comment.body)
    if mentions:
        _notify_mentions(mentions, post, author, post.workspace, comment.body, comment.visibility, comment)


def update_comment(comment_id, user, body, *, workspace=None):
    """Update a comment's body. Only the author can edit.

    When `workspace` is provided, the comment's post is required to belong to
    that workspace — defends against cross-workspace IDOR via a forged
    post_id/comment_id pair.
    """
    qs = PostComment.objects.filter(
        id=comment_id,
        deleted_at__isnull=True,
    )
    if workspace is not None:
        qs = qs.filter(post__workspace=workspace)
    comment = qs.first()

    if not comment:
        raise ValueError("Comment not found.")
    membership = effective_workspace_membership(user, comment.post.workspace)
    if not can_comment(membership) or comment.author_id != user.id:
        raise PermissionError("Only an active comment author can edit.")
    if not can_view_comment(comment, user):
        raise PermissionError("You don't have permission to edit this comment.")

    comment.body = body
    comment.save(update_fields=["body", "updated_at"])
    return comment


def delete_comment(comment_id, user, workspace, *, post):
    """Soft-delete a comment. Authors and managers can delete."""
    comment = PostComment.objects.filter(
        id=comment_id,
        post=post,
        post__workspace=workspace,
        deleted_at__isnull=True,
    ).first()

    if not comment:
        raise ValueError("Comment not found.")
    if not can_view_comment(comment, user):
        raise PermissionError("You don't have permission to delete this comment.")

    # Check permission: author or user with approve_posts (manager+)
    membership = effective_workspace_membership(user, workspace)

    is_author = comment.author_id == user.id
    can_moderate = can_moderate_comments(membership)

    if not can_comment(membership) or (not is_author and not can_moderate):
        raise PermissionError("You don't have permission to delete this comment.")

    comment.deleted_at = timezone.now()
    comment.save(update_fields=["deleted_at", "updated_at"])
    return comment


def get_visible_comments(posts, user, workspace, *, allowed_account_ids=None):
    """Select visible roots and their full reply trees in one batch.

    Each node exposes only authorized children in ``visible_replies``. A hidden,
    deleted, missing or cross-post parent hides its entire subtree; disconnected
    cycles cannot be reached from a root. Never traverse the unfiltered manager
    in a display template.
    """
    membership = effective_workspace_membership(user, workspace)
    if membership is None or not user.is_active or workspace.is_archived:
        return []

    qs = (
        PostComment.objects.filter(
            post_id__in=[post.pk for post in posts],
            post__workspace=workspace,
            post__trashed_at__isnull=True,
            deleted_at__isnull=True,
        )
        .filter(text_version__trashed_at__isnull=True)
        .select_related(
            "author",
            "post",
            "text_version__document__platform_post",
            "shotlist_version__platform_post",
            "image_version__item__platform_post",
            "thumbnail_version__platform_post",
        )
        .order_by("created_at")
    )

    if membership.workspace_role in (
        WorkspaceMembership.WorkspaceRole.CLIENT,
        WorkspaceMembership.WorkspaceRole.VIEWER,
    ):
        qs = qs.filter(visibility=PostComment.Visibility.EXTERNAL)

    children = defaultdict(list)
    roots = []
    for comment in qs:
        if not version_belongs_to_post(comment) or not _within_account_scope(comment, allowed_account_ids):
            continue
        comment.visible_replies = []
        if comment.parent_comment_id is None:
            roots.append(comment)
        else:
            children[comment.parent_comment_id].append(comment)

    pending = list(roots)
    while pending:
        parent = pending.pop()
        parent.visible_replies = [
            child
            for child in children.pop(parent.pk, [])
            if child.post_id == parent.post_id and section_key(child) == section_key(parent)
        ]
        pending.extend(parent.visible_replies)
    return roots


def get_comments_for_post(post, user, *, allowed_account_ids=None):
    """Single-post adapter for the shared visible comment tree selector."""
    return get_visible_comments([post], user, post.workspace, allowed_account_ids=allowed_account_ids)


def resolve_comment(comment_id, user, workspace, *, resolved=True):
    """Resolve or reopen a top-level thread. Only workspace approvers may do this."""
    comment = PostComment.objects.filter(
        id=comment_id,
        post__workspace=workspace,
        parent_comment__isnull=True,
        deleted_at__isnull=True,
    ).first()
    if comment is None:
        raise ValueError("Comment thread not found.")

    membership = effective_workspace_membership(user, workspace)
    if not can_moderate_comments(membership) or not can_view_comment(comment, user):
        raise PermissionError("You do not have permission to resolve comments.")

    comment.is_resolved = bool(resolved)
    comment.save(update_fields=["is_resolved", "updated_at"])
    return comment


def _notify_mentions(mentions, post, author, workspace, body, visibility, comment):
    """Send notifications to @mentioned workspace members."""
    # Build lookup of display names / email prefixes → user
    memberships = WorkspaceMembership.objects.filter(
        workspace=workspace,
    ).select_related("user")
    if visibility == PostComment.Visibility.INTERNAL:
        # The notification contains the comment text, so its recipients must
        # have the same visibility as the comment itself.
        memberships = memberships.exclude(
            workspace_role__in=(
                WorkspaceMembership.WorkspaceRole.CLIENT,
                WorkspaceMembership.WorkspaceRole.VIEWER,
            )
        )

    name_to_user = {}
    for m in memberships:
        user = m.user
        # Match by display name (spaces replaced with dots/underscores)
        display = user.display_name.lower().replace(" ", "")
        name_to_user[display] = user
        # Also match by email prefix
        email_prefix = user.email.split("@")[0].lower()
        name_to_user[email_prefix] = user

    notified = set()
    for mention in mentions:
        mention_lower = mention.lower()
        target_user = name_to_user.get(mention_lower)
        if target_user and target_user.id != author.id and target_user.id not in notified:
            notify(
                user=target_user,
                event_type=EventType.COMMENT_MENTION,
                title=f"{author.display_name} mentioned you",
                body=f'In a comment on a post: "{body[:100]}"',
                data={
                    "note_visibility": visibility,
                    "post_id": str(post.id),
                    "workspace_id": str(workspace.id),
                    "action_url": comment_url(comment),
                },
            )
            notified.add(target_user.id)


def version_section(text_version, shotlist_version, image_version=None, thumbnail_version=None):
    if image_version:
        return ("content", str(image_version.item_id))
    if text_version:
        return (text_version.document.kind, str(text_version.document_id))
    if shotlist_version:
        from apps.jrc_production.shotlist import list_key

        return ("shotlist", list_key(shotlist_version))
    if thumbnail_version:
        return ("thumbnails", str(thumbnail_version.pk))
    return ("discussion", "")


def section_key(comment):
    return version_section(
        comment.text_version, comment.shotlist_version, comment.image_version, comment.thumbnail_version
    )


def comment_url(comment):
    from urllib.parse import urlencode

    section = section_key(comment)[0]
    query = {"tab": section}
    if comment.text_version_id:
        query["version"] = str(comment.text_version_id)
        if section == "caption":
            query["output"] = str(comment.text_version.document.platform_post_id)
    if comment.shotlist_version_id:
        query["format"] = section_key(comment)[1]
    if comment.image_version_id:
        query["version"] = str(comment.image_version_id)
        query["item"] = str(comment.image_version.item_id)
    if comment.thumbnail_version_id:
        query["output"] = str(comment.thumbnail_version.platform_post_id)
        query["thumbnail_version"] = str(comment.thumbnail_version_id)
    return content_path(comment.post).split("?", 1)[0] + "?" + urlencode(query) + "#comment-" + str(comment.pk)


def read_comment_version(comment, user, *, allowed_account_ids=None):
    """Read the immutable text through the same privacy boundary as its comment."""
    from apps.jrc_texts.content import content_to_plain_text

    if not can_view_comment(comment, user, allowed_account_ids=allowed_account_ids):
        raise PermissionError("Comment not found.")
    if comment.thumbnail_version_id:
        from apps.jrc_thumbnails.services import preview_url

        version = comment.thumbnail_version
        # The bounded preview: the original is served only by the download view, under its own rules.
        return {
            "number": version.number,
            "image": preview_url(version, comment.post.workspace_id, large=True),
            "text": f"Thumbnail V{version.number}",
        }
    if comment.text_version_id:
        version = comment.text_version
        text = (
            version.content.get("text", "")
            if version.document.format == "plain"
            else content_to_plain_text(version.content)
        )
    elif comment.shotlist_version_id:
        version = comment.shotlist_version
        text = "\n".join(
            ("☑ " if item["done"] else "☐ ") + item["text"] + ("\n" + item["note"] if item["note"] else "")
            for item in version.content
        )
    else:
        raise ValueError("Version not found.")
    return {"number": version.number, "text": text}


def version_belongs_to_post(comment):
    return (
        (
            not comment.image_version_id
            or (
                comment.image_version.item.platform_post.post_id == comment.post_id
                and comment.image_version.trashed_at is None
                and comment.image_version.item.trashed_at is None
                and comment.image_version.item.platform_post.trashed_at is None
            )
        )
        and (not comment.text_version_id or comment.text_version.document.post_id == comment.post_id)
        and (not comment.shotlist_version_id or comment.shotlist_version.post_id == comment.post_id)
        and (
            not comment.thumbnail_version_id
            or (
                comment.thumbnail_version.post_id == comment.post_id
                and comment.thumbnail_version.trashed_at is None
                and comment.thumbnail_version.platform_post.trashed_at is None
            )
        )
        and sum(
            bool(v)
            for v in (
                comment.text_version_id,
                comment.shotlist_version_id,
                comment.image_version_id,
                comment.thumbnail_version_id,
            )
        )
        <= 1
    )
