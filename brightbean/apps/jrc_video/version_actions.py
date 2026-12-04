"""Version selection and recoverable Trash shared by videos and images."""

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.approvals.edits import return_edited_to_review, review_return_notice, reviewed_content
from apps.composer.models import Post
from apps.jrc_production.services import content_membership
from apps.members.permissions import can_manage_trash, can_move_to_trash

from .client import FreeFrameClient, FreeFrameError
from .models import ContentItem, ImageVersion, VideoVersion, VideoVersionDeletionRequest
from .uploads import can_upload


def media_error(reason):
    """ "Cannot be done: <reason>" for every refused Content/Thumbnails action (JRC-72).

    The reason continues the sentence in lower case; an abbreviation such as "SRT" or "JPG" stays.
    """
    if reason.startswith("Cannot be done:"):
        return reason
    if len(reason) > 1 and reason[0].isupper() and reason[1].islower():
        reason = reason[0].lower() + reason[1:]
    return f"Cannot be done: {reason}"


def save_name(instance, name):
    if not isinstance(name, str) or len(name.strip()) > 120 or any(not char.isprintable() for char in name):
        raise ValidationError("Enter a name of at most 120 characters.")
    instance.name = name.strip()
    instance.save(update_fields=["name"])


def latest_first(versions, date_field):
    return versions.order_by(Coalesce("made_latest_at", date_field).desc(), "-number")


def active_items(post):
    return ContentItem.objects.filter(
        platform_post__post=post, platform_post__trashed_at__isnull=True, trashed_at__isnull=True
    )


def version_query(kind, items, *, trashed=False):
    if kind == "video_version":
        return VideoVersion.all_objects.filter(
            video__content_item__in=items, trashed_at__isnull=not trashed
        ).select_related("video__content_item__platform_post__post__workspace", "trashed_by")
    if kind == "image_version":
        return ImageVersion.all_objects.filter(item__in=items, trashed_at__isnull=not trashed).select_related(
            "item__platform_post__post__workspace", "trashed_by"
        )
    raise ValueError("Unknown media version type.")


def version_item(version):
    return version.video.content_item if isinstance(version, VideoVersion) else version.item


@transaction.atomic
def change_version(post, user, kind, version_id, action, *, output_id=None, name=None):
    post = Post.objects.select_for_update().select_related("workspace").get(pk=post.pk)
    membership = content_membership(post.workspace, user)
    if action == "trash":
        if not can_move_to_trash(post, membership):
            raise PermissionDenied("You cannot move versions to Trash.")
    elif isinstance(action, str) and action in {"latest", "rename"}:
        if not can_upload(post, membership):
            raise PermissionDenied("You cannot edit versions.")
    else:
        raise ValidationError("Choose a version action.")

    items = active_items(post)
    if output_id:
        items = items.filter(platform_post_id=output_id)
    version = version_query(kind, items).select_for_update(of=("self",)).get(pk=version_id)
    if action == "rename":
        save_name(version, name)
        return version
    item = version_item(version)
    if isinstance(version, VideoVersion):
        versions, date_field = version.video.versions, "uploaded_at"
    else:
        versions, date_field = item.image_versions, "created_at"
    if action == "latest":
        if isinstance(version, VideoVersion) and version.status != VideoVersion.Status.READY:
            raise ValidationError("Only a converted version can be made latest.")
        if latest_first(versions.all(), date_field).first().pk != version.pk:
            version.made_latest_at = timezone.now()
            version.save(update_fields=["made_latest_at"])
        return version

    if isinstance(version, VideoVersion) and version.status == VideoVersion.Status.UPLOADING:
        raise ValidationError("Discard the unfinished upload from its version tile.")
    before = reviewed_content(post)
    version.trashed_at = timezone.now()
    version.trashed_by = user
    fields = ["trashed_at", "trashed_by"]
    if isinstance(version, VideoVersion):
        version.trashed_as_final = version.video.final_version_id == version.pk
        fields.append("trashed_as_final")
    version.save(update_fields=fields)
    if isinstance(version, VideoVersion) and version.trashed_as_final:
        video = version.video
        video.final_version = video.final_by = video.final_at = None
        video.save(update_fields=["final_version", "final_by", "final_at"])
    elif isinstance(version, ImageVersion) and item.final_image_id == version.pk:
        # A version in Trash cannot remain the image delivered to this output.
        item.final_image = latest_first(versions.all(), date_field).first()
        item.save(update_fields=["final_image"])
    return_edited_to_review(post, before)
    return version


def delete_remote_version(version_id, *, api=None):
    pending = VideoVersionDeletionRequest.objects.filter(pk=version_id).first()
    if pending is None:
        return True
    try:
        (api or FreeFrameClient()).request("DELETE", f"/jrc-sync/assets/{pending.ff_asset_id}/versions/{version_id}")
    except FreeFrameError as exc:
        if exc.status_code != 404:
            return False
    pending.delete()
    return True


@transaction.atomic
def manage_media_version(kind, version_id, user, *, permanently=False):
    items = ContentItem.objects.filter(
        platform_post__post__trashed_at__isnull=True,
        platform_post__trashed_at__isnull=True,
        trashed_at__isnull=True,
    )
    versions = version_query(kind, items, trashed=True)
    post = version_item(versions.get(pk=version_id)).platform_post.post
    post = Post.objects.select_for_update().select_related("workspace").get(pk=post.pk)
    if not can_manage_trash(content_membership(post.workspace, user), post, permanently=permanently):
        raise PermissionDenied("You cannot change versions in Trash.")
    version = versions.select_for_update(of=("self",)).get(pk=version_id)
    if permanently:
        if isinstance(version, VideoVersion):
            remote_id = version.ff_version_id
            VideoVersionDeletionRequest.objects.get_or_create(
                ff_version_id=remote_id, defaults={"ff_asset_id": version.video.ff_asset_id}
            )
            transaction.on_commit(lambda: delete_remote_version(remote_id))
            if not version.video.keep_when_empty:
                version.video.keep_when_empty = True
                version.video.save(update_fields=["keep_when_empty"])
        version.delete()
        return ""
    restores_final_image = isinstance(version, ImageVersion) and not version.item.final_image_id
    before = reviewed_content(post) if restores_final_image else None
    version.trashed_at = version.trashed_by = None
    fields = ["trashed_at", "trashed_by"]
    choose_final = False
    if isinstance(version, VideoVersion):
        choose_final = version.trashed_as_final and not version.video.final_version_id
        version.trashed_as_final = False
        fields.append("trashed_as_final")
    version.save(update_fields=fields)
    if restores_final_image:
        version.item.final_image = version
        version.item.save(update_fields=["final_image"])
        return review_return_notice(return_edited_to_review(post, before), "image")
    return "Choose the final version again." if choose_final else ""


def media_version_trash(kind, membership, post_id=None):
    items = ContentItem.objects.filter(
        platform_post__post__workspace=membership.workspace,
        platform_post__post__trashed_at__isnull=True,
        platform_post__trashed_at__isnull=True,
        trashed_at__isnull=True,
    )
    if post_id:
        items = items.filter(platform_post__post_id=post_id)
    for version in version_query(kind, items, trashed=True):
        item = version_item(version)
        output = item.platform_post
        filename = version.original_filename if isinstance(version, VideoVersion) else version.original_name
        yield {
            "id": version.pk,
            "post": output.post,
            "title": f"{output.post.title} · {output.output_title} · {item.get_kind_display()} V{version.number}"
            + (f" · {filename}" if filename else ""),
            "date": version.trashed_at,
            "actor": version.trashed_by,
        }
