"""Ordered output items, image history and the shared review/download boundary."""

import uuid

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files import File
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Max, Prefetch
from django.utils import timezone

from apps.approvals.edits import return_edited_to_review, review_return_notice, reviewed_content
from apps.composer.models import PlatformPost, Post
from apps.composer.output_formats import channel_allows_images
from apps.jrc_channels.models import ChannelProfile
from apps.jrc_production.models import CarouselOrderChange
from apps.jrc_production.services import content_membership
from apps.jrc_thumbnails.services import MAX_BYTES, PREVIEW_IMAGE_MAX_SIDE, generate_small_image, validate_image
from apps.members.permissions import can_manage_trash, can_move_to_trash

from .models import ContentItem, ImageVersion, VideoAsset, VideoVersion
from .uploads import can_upload
from .version_actions import latest_first, save_name


def active_items(*, with_image_versions=False):
    content = ContentItem.objects.filter(trashed_at__isnull=True).select_related(
        "video__final_version", "final_image", "platform_post__post__workspace", "platform_post__social_account"
    )
    if with_image_versions:
        content = content.prefetch_related(
            Prefetch(
                "image_versions",
                queryset=latest_first(ImageVersion.objects.select_related("uploaded_by"), "created_at"),
            )
        )
    return content


def items(output, *, with_image_versions=False):
    return active_items(with_image_versions=with_image_versions).filter(platform_post=output)


def allows_carousel(output, *, lock=False):
    account = output.social_account
    if lock:
        # Serialize image additions/restores with changes to the format's settings.
        profile = ChannelProfile.objects.select_for_update().filter(social_account=account).first()
        if profile is not None:
            account.jrc_channel = profile
    return channel_allows_images(account, output.output_format)


def ready(item):
    if item.kind == "image":
        return bool(item.final_image_id and item.final_image.item_id == item.pk)
    video = item.video
    return bool(
        video.final_version_id
        and video.final_version.video_id == video.pk
        and video.final_version.status == VideoVersion.Status.READY
    )


def require_editor(post, user):
    membership = content_membership(post.workspace, user)
    if not can_upload(post, membership):
        raise PermissionDenied("You cannot change content items.")
    return membership


@transaction.atomic
def upload_image(post, output, user, upload, *, item_id=None):
    post = Post.objects.select_for_update().select_related("workspace").get(pk=post.pk)
    require_editor(post, user)
    output = PlatformPost.objects.select_for_update().select_related("social_account").get(pk=output.pk, post=post)
    from .uploads import _channel_enabled

    if not _channel_enabled(post, output):
        raise ValidationError("This output is not enabled for this content.")
    if not allows_carousel(output, lock=True):
        raise ValidationError("This format does not allow images or multiple items.")
    found = validate_image(upload)
    before = reviewed_content(post)
    if item_id:
        item = ContentItem.objects.select_for_update().get(
            pk=item_id, platform_post=output, kind="image", trashed_at__isnull=True
        )
    else:
        last = ContentItem.objects.filter(platform_post=output).aggregate(n=Max("position"))["n"] or 0
        item = ContentItem.objects.create(platform_post=output, kind="image", position=last + 1)
    number = (ImageVersion.all_objects.filter(item=item).aggregate(n=Max("number"))["n"] or 0) + 1
    filename = str(upload.name or "").replace("\\", "/").rsplit("/", 1)[-1]
    filename = "".join(char for char in filename if char.isprintable()).strip(" .")[-255:]
    version = ImageVersion(
        item=item,
        number=number,
        uploaded_by=user,
        original_name=filename or f"image.{found['extension']}",
        content_type=found["content_type"],
        size=upload.size,
        width=found["width"],
        height=found["height"],
    )
    stored = []
    try:
        version.image.save(f"{uuid.uuid4()}.{found['extension']}", File(upload), save=False)
        stored.append((version.image.storage, version.image.name))
        version.small_image.save("small.jpg", generate_small_image(upload), save=False)
        stored.append((version.small_image.storage, version.small_image.name))
        preview = generate_small_image(upload, max_side=PREVIEW_IMAGE_MAX_SIDE)
        version.preview_image.save("preview-large.jpg", preview, save=False)
        stored.append((version.preview_image.storage, version.preview_image.name))
        version.save()
        item.final_image = version
        item.save(update_fields=["final_image"])
        return_edited_to_review(post, before)
    except Exception:
        from .transcripts import delete_file

        for storage, name in stored:
            delete_file(storage, name)
        raise
    return version


@transaction.atomic
def rename_item(post, output, user, item_id, name):
    post = Post.objects.select_for_update().select_related("workspace").get(pk=post.pk)
    require_editor(post, user)
    item = ContentItem.objects.get(pk=item_id, platform_post=output, trashed_at__isnull=True)
    save_name(item, name)


@transaction.atomic
def copy_image(post, output, user, version_id, target_id):
    from .uploads import _channel_enabled

    post = Post.objects.select_for_update().select_related("workspace").get(pk=post.pk)
    require_editor(post, user)
    source = ImageVersion.objects.get(pk=version_id, item__platform_post=output, item__trashed_at__isnull=True)
    target = post.platform_posts.exclude(pk=output.pk).get(pk=target_id)
    if not _channel_enabled(post, target) or not allows_carousel(target):
        raise ValidationError("Choose another output that allows images.")
    with source.image.open("rb") as stored:
        image = ContentFile(stored.read(MAX_BYTES + 1), name=source.original_name)
        image.content_type = source.content_type
    return upload_image(post, target, user, image)


@transaction.atomic
def change_items(post, output, user, *, order=None, trash_id=None, final_image_id=None):
    post = Post.objects.select_for_update().select_related("workspace").get(pk=post.pk)
    if order is None and trash_id:
        if not can_move_to_trash(post, content_membership(post.workspace, user)):
            raise PermissionDenied("You cannot move content items to Trash.")
    else:
        require_editor(post, user)
    output = PlatformPost.objects.select_for_update().get(pk=output.pk, post=post)
    current = list(items(output))
    before = reviewed_content(post)
    if order is not None:
        positions = {str(item.pk): position for position, item in enumerate(current, 1)}
        if len(order) != len(current) or set(order) != positions.keys():
            raise ValidationError("The items changed. Reload before changing their order.")
        if list(order) == list(positions):
            return []
        for position, item_id in enumerate(order, 1):
            ContentItem.objects.filter(pk=item_id, platform_post=output).update(position=position)
    elif trash_id:
        item = next((i for i in current if str(i.pk) == str(trash_id)), None)
        if item is None:
            raise ValidationError("Item not found.")
        item.trashed_at = timezone.now()
        item.trashed_by = user
        item.save(update_fields=["trashed_at", "trashed_by"])
    elif final_image_id:
        from .player import can_mark_final

        membership = content_membership(post.workspace, user)
        if not can_mark_final(post, membership):
            raise PermissionDenied("You cannot mark a final version.")
        version = ImageVersion.objects.get(pk=final_image_id, item__in=current)
        version.item.final_image = version
        version.item.save(update_fields=["final_image"])
    returned = return_edited_to_review(post, before)
    if order is not None:
        CarouselOrderChange.objects.create(
            post=post,
            output_label=output.output_title,
            previous_positions=[positions[item_id] for item_id in order],
            review_notice=review_return_notice(returned, "carousel order"),
            user=user,
        )
    return returned


@transaction.atomic
def manage_item_trash(item_id, user, *, permanently=False):
    item = ContentItem.objects.select_related("platform_post__post").get(pk=item_id, trashed_at__isnull=False)
    post = Post.objects.select_for_update().select_related("workspace").get(pk=item.platform_post.post_id)
    if not can_manage_trash(content_membership(post.workspace, user), post, permanently=permanently):
        raise PermissionDenied("You cannot change items in Trash.")
    output = PlatformPost.objects.select_for_update().get(pk=item.platform_post_id, post=post)
    item = ContentItem.objects.select_for_update().get(pk=item_id, trashed_at__isnull=False)
    before = reviewed_content(post)
    if permanently:
        if item.video_id:
            from apps.jrc_production.models import VideoDeletionRequest
            from apps.jrc_production.trash import delete_remote_video

            asset_id = item.video.ff_asset_id
            VideoDeletionRequest.objects.get_or_create(ff_asset_id=asset_id)
            transaction.on_commit(lambda: delete_remote_video(asset_id))
            VideoAsset.all_objects.get(pk=item.video_id).delete()
        else:
            item.delete()
    else:
        if not allows_carousel(output, lock=True) and (item.kind == "image" or items(output).exists()):
            raise ValidationError(
                "This format currently allows only one video. Enable images before restoring this item."
            )
        last = ContentItem.objects.filter(platform_post=output).aggregate(n=Max("position"))["n"] or 0
        item.position, item.trashed_at = last + 1, None
        item.trashed_by = None
        item.save(update_fields=["position", "trashed_at", "trashed_by"])
    return_edited_to_review(post, before)
    return post


def trash_items(membership, post_id=None):
    qs = ContentItem.objects.filter(
        platform_post__post__workspace=membership.workspace,
        platform_post__post__trashed_at__isnull=True,
        platform_post__trashed_at__isnull=True,
        trashed_at__isnull=False,
    ).select_related("platform_post__post__workspace", "platform_post__social_account", "trashed_by")
    if post_id:
        qs = qs.filter(platform_post__post_id=post_id)
    for item in qs:
        yield {
            "id": item.pk,
            "post": item.platform_post.post,
            "title": f"{item.platform_post.output_title} · {item.get_kind_display()}",
            "date": item.trashed_at,
            "actor": item.trashed_by,
        }
