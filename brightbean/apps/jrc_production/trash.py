"""Reversible content deletion. Row locks follow the publisher: content, then copies."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.utils import timezone

from apps.calendar.models import QueueEntry
from apps.composer.managers import is_pending_content
from apps.composer.models import PlatformPost, Post
from apps.members.access import effective_workspace_membership
from apps.members.permissions import (
    can_manage_trash,
    can_move_to_trash,
    can_schedule,
    can_view_trash,
    content_delete_blocker,
    is_planned,
)

from .models import VideoDeletionRequest
from .services import can_create_content, content_membership, require_created


class TrashReadOnly(PermissionDenied):
    """The member can read Trash and lacks the role required to act on it."""


def can_trash_content(membership, post, copies):
    return not content_delete_blocker(membership, post, copies, move_to_trash=True)


def delete_remote_video(asset_id, *, api=None):
    from apps.jrc_video.client import FreeFrameClient, FreeFrameError

    try:
        (api or FreeFrameClient()).request("DELETE", f"/assets/{asset_id}")
    except FreeFrameError as exc:
        if exc.status_code != 404:
            VideoDeletionRequest.objects.filter(pk=asset_id).update(
                last_error="FreeFrame cleanup unavailable; retry pending."
            )
            return False
    VideoDeletionRequest.objects.filter(pk=asset_id).delete()
    return True


@transaction.atomic
def trash_content(post, user):
    """Move the content to Trash and return it with whether a saved date was cleared."""
    post = Post.objects.select_for_update(of=("self",)).select_related("workspace").get(pk=post.pk)
    require_created(post)
    membership = content_membership(post.workspace, user)
    if not can_move_to_trash(None, membership):
        raise TrashReadOnly("You can view Trash but cannot move content to it.")
    copies = list(PlatformPost.objects.select_for_update().filter(post=post).order_by("pk"))
    blocker = content_delete_blocker(membership, post, copies, move_to_trash=True)
    if blocker:
        raise PermissionDenied(blocker)
    return _trash_locked_content(post, user, copies)


def discard_content_draft(post, user, membership):
    """Cancel the author's pending creation under its lifecycle lock, using recoverable Trash."""
    if not is_pending_content(post) or post.author_id != user.pk or not can_create_content(membership):
        raise PermissionDenied("You cannot cancel this content draft.")
    copies = list(post.platform_posts.select_for_update().order_by("pk"))
    production = post.jrc_production
    production.pending_creation = False
    production.pending_stage = ""
    production.save(update_fields=["pending_creation", "pending_stage"])
    return _trash_locked_content(post, user, copies)


def _trash_locked_content(post, user, copies):
    if any(copy.status == "publishing" for copy in copies):
        raise ValidationError("This content is publishing. Wait until publishing finishes before moving it to Trash.")
    clears_date = post.scheduled_at is not None or any(copy.scheduled_at is not None for copy in copies)
    for copy in copies:
        # A restore never requeues a cancelled publication or a failed retry.
        if copy.status in {"scheduled", "failed"}:
            copy.transition_to("draft")
        copy.scheduled_at = None
        copy.next_retry_at = None
        copy.save(update_fields=[*PlatformPost.TRANSITION_FIELDS, "scheduled_at", "updated_at"])
    QueueEntry.objects.filter(post=post).delete()
    post.trashed_at = timezone.now()
    post.trashed_by = user
    post.scheduled_at = None
    post.save(update_fields=["trashed_at", "trashed_by", "scheduled_at", "updated_at"])
    return post, clears_date


@transaction.atomic
def trash_output(output, user):
    """Keep the output and all its children, cancel delivery while retaining its saved date."""
    from apps.composer.services import sync_post_scheduled_at

    post = Post.objects.select_for_update(of=("self",)).select_related("workspace").get(pk=output.post_id)
    membership = content_membership(post.workspace, user)
    output = PlatformPost.objects.select_for_update().get(pk=output.pk, post=post)
    blocker = content_delete_blocker(membership, post, [output], move_to_trash=True)
    if blocker:
        raise PermissionDenied(blocker)
    if output.status in PlatformPost.PROTECTED_STATUSES:
        raise ValidationError("A published or publishing output cannot be moved to Trash.")
    from apps.calendar.services import queue_entries_of

    queue_entries_of(output).delete()
    if output.status in {"scheduled", "failed"}:
        output.transition_to("draft")
    output.next_retry_at = None
    output.trashed_at = timezone.now()
    output.trashed_by = user
    output.save(update_fields=[*PlatformPost.TRANSITION_FIELDS, "trashed_at", "trashed_by", "updated_at"])
    if not post.platform_posts.filter(social_account_id=output.social_account_id).exists():
        QueueEntry.objects.filter(
            post=post,
            queue__social_account_id=output.social_account_id,
            platform_post__isnull=True,
            needs_output_resolution=False,
        ).delete()
    sync_post_scheduled_at(post)
    post.save(update_fields=["updated_at"])
    return output


def _restore_output_identity(output, post):
    from apps.composer.services import next_format_number, output_siblings

    live = post.platform_posts.filter(social_account_id=output.social_account_id).select_related(
        "social_account__jrc_channel"
    )
    name = output.base_display_name
    number_taken = any(
        sibling.format_number == output.format_number and sibling.output_format == output.output_format
        for sibling in live
    )
    if number_taken:
        output.display_number = next_format_number(output_siblings(post, output.social_account, output.output_format))
        live = live.all()
    names = {sibling.base_display_name.casefold() for sibling in live}
    if name.casefold() in names:
        suffix = " (Restored)"
        number = 1
        while (name[: 100 - len(suffix)] + suffix).casefold() in names:
            number += 1
            suffix = f" (Restored {number})"
        output.output_name = name[: 100 - len(suffix)] + suffix
    elif name != output.base_display_name:
        output.output_name = name


@transaction.atomic
def manage_output_trash(output_id, user, *, permanently=False):
    from apps.composer.services import sync_post_scheduled_at

    parent_id = PlatformPost.all_objects.values_list("post_id", flat=True).get(pk=output_id, trashed_at__isnull=False)
    post = Post.objects.select_for_update(of=("self",)).select_related("workspace").get(pk=parent_id)
    output = PlatformPost.all_objects.select_for_update().get(pk=output_id, post=post, trashed_at__isnull=False)
    membership = effective_workspace_membership(user, post.workspace)
    if not can_view_trash(membership):
        raise PlatformPost.DoesNotExist
    if not can_manage_trash(membership, post, permanently=permanently):
        raise TrashReadOnly("You cannot change this item in Trash.")
    if permanently:
        from apps.approvals.models import PostComment
        from apps.jrc_video.models import VideoAsset

        # These version links protect comments until the output is explicitly purged.
        PostComment.objects.filter(
            models.Q(shotlist_version__platform_post=output) | models.Q(text_version__document__platform_post=output)
        ).delete()
        for asset_id in VideoAsset.all_objects.filter(platform_post=output).values_list("ff_asset_id", flat=True):
            VideoDeletionRequest.objects.get_or_create(ff_asset_id=asset_id)
            transaction.on_commit(lambda asset_id=asset_id: delete_remote_video(asset_id))
        # Texts and thumbnails restrict deleting a lone output (they only go with the whole content).
        # Permanent deletion in Trash is the explicit choice to drop them, so remove them first; the
        # restricting relations are read from the model, so a later kind (B28/B29) needs no change here.
        for relation in PlatformPost._meta.related_objects:
            if relation.on_delete is models.RESTRICT:
                relation.related_model._base_manager.filter(**{relation.field.name: output}).delete()
        output.delete()
    else:
        # Content without active outputs wrote its list unformatted; the restored first output adopts it.
        first_output = not PlatformPost.objects.filter(post=post).exists()
        _restore_output_identity(output, post)
        output.trashed_at = None
        output.trashed_by = None
        update_fields = ["trashed_at", "trashed_by", "display_number", "output_name", "updated_at"]
        if is_planned(output) and not can_schedule(membership):
            # The saved date is retained in Trash for owners who can plan, but must not
            # put the output back into the plan for someone who cannot schedule it.
            output.scheduled_at = None
            output.manual_schedule_for = None
            update_fields.extend(("scheduled_at", "manual_schedule_for"))
        output.save(update_fields=update_fields)
        if first_output:
            from .shotlist import adopt_unformatted_shotlist

            adopt_unformatted_shotlist(post, output)
    sync_post_scheduled_at(post)
    return post


@transaction.atomic
def manage_trash(post_id, user, *, permanently=False):
    post = (
        Post.all_objects.select_for_update(of=("self",))
        .select_related("workspace")
        .get(pk=post_id, trashed_at__isnull=False)
    )
    membership = effective_workspace_membership(user, post.workspace)
    if not can_view_trash(membership):
        raise Post.DoesNotExist
    if not can_manage_trash(membership, post, permanently=permanently):
        raise TrashReadOnly(
            "You cannot change this item in Trash."
            if can_manage_trash(membership, permanently=permanently)
            else "You can view Trash but cannot change it."
        )
    if permanently:
        from apps.jrc_video.models import VideoAsset

        asset_ids = list(VideoAsset.all_objects.filter(platform_post__post=post).values_list("ff_asset_id", flat=True))
        for asset_id in asset_ids:
            VideoDeletionRequest.objects.get_or_create(ff_asset_id=asset_id)
            transaction.on_commit(lambda asset_id=asset_id: delete_remote_video(asset_id))
        post.delete()
    else:
        post.trashed_at = None
        post.trashed_by = None
        post.save(update_fields=["trashed_at", "trashed_by", "updated_at"])
    return post
