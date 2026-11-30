# JR Content: přidáno 2026-11-04 (blok P1-B10), AGPL-3.0.
"""Channel thumbnail rules: who uploads, who downloads, what counts as an image."""

import logging
import uuid
import warnings
from contextlib import contextmanager

from botocore.exceptions import BotoCoreError, ClientError
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files import File
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Max
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from PIL import Image, ImageOps, UnidentifiedImageError

from apps.jrc_texts.services import can_edit_text
from apps.jrc_video.downloads import channel_caption, downloadable_final, missing_for_publication
from apps.members.access import effective_workspace_membership
from apps.members.permissions import can_manage_trash, can_move_to_trash

from .models import ChannelThumbnail

logger = logging.getLogger(__name__)

MAX_BYTES = 20 * 1024 * 1024
# Bound decoded dimensions as well as compressed bytes to limit memory usage.
MAX_PIXELS = 100_000_000
# Pillow format -> (stored content type, canonical extension). The sniffed format decides
# the stored name, so a file is never served under a misleading suffix.
FORMATS = {"JPEG": ("image/jpeg", "jpg"), "PNG": ("image/png", "png"), "WEBP": ("image/webp", "webp")}
EXTENSIONS = {"jpg", "jpeg", "png", "webp"}
DECLARED_TYPES = {"image/jpeg", "image/jpg", "image/pjpeg", "image/png", "image/webp"}
TYPE_ERROR = "Upload a JPG, PNG or WebP image."
SMALL_IMAGE_MAX_SIDE = 480
PREVIEW_IMAGE_MAX_SIDE = 1600
SMALL_IMAGE_QUALITY = 82
PREVIEW_SIZES = {"small_image": SMALL_IMAGE_MAX_SIDE, "preview_image": PREVIEW_IMAGE_MAX_SIDE}
PREVIEW_SUFFIXES = {"small_image": "-small", "preview_image": "-preview"}
PREVIEW_ERRORS = (OSError, BotoCoreError, ClientError, ValueError, Image.DecompressionBombError)


def member(workspace, user):
    """The active membership, or None: callers answer 404 so other workspaces stay invisible."""
    if not user.is_authenticated or not user.is_active or workspace.is_archived:
        return None
    return effective_workspace_membership(user, workspace)


def can_upload(post, membership):
    """Owner, manager and editor; a contributor only on their own content (same as captions)."""
    if not membership or membership.workspace_id != post.workspace_id:
        return False
    role = membership.workspace_role
    if role not in {"owner", "manager", "editor", "contributor"}:
        return False
    if role == "contributor" and post.author_id != membership.user_id:
        return False
    return can_edit_text(post, membership)


def can_download(membership, variant):
    """The same role, approval, caption and ready-final conditions as the final video."""
    return downloadable_final(membership, variant) is not None


def download_blocker(membership, variant):
    """Why the thumbnail cannot be downloaded now, from the same rule as the download (P1-B27)."""
    from apps.jrc_video.models import VideoAsset
    from apps.members.permissions import can_publish_directly

    video = VideoAsset.objects.filter(platform_post=variant).select_related("final_version").first()
    missing = missing_for_publication(
        variant, caption=channel_caption(variant), video=video, download=True, membership=membership
    )
    if missing:
        return "To download it: " + " ".join(missing)
    if not can_publish_directly(membership):
        return "Members with publishing rights can download it."
    return ""


def validate_image(upload):
    """Check the declared type, the size and the content itself; return what the file really is."""
    if upload is None:
        raise ValidationError("Choose an image to upload.")
    name = (upload.name or "").rsplit("/", 1)[-1]
    extension = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    declared = (getattr(upload, "content_type", "") or "").lower()
    if extension not in EXTENSIONS and declared not in DECLARED_TYPES:
        raise ValidationError(TYPE_ERROR)
    if upload.size > MAX_BYTES:
        raise ValidationError("The image is larger than 20 MB.")
    if not upload.size:
        raise ValidationError(TYPE_ERROR)
    try:
        upload.seek(0)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            with Image.open(upload) as image:
                image_format = image.format
                width, height = image.size
                if image_format not in FORMATS:
                    raise ValidationError(TYPE_ERROR)
                if width * height > MAX_PIXELS:
                    raise ValidationError("The image has too many pixels.")
                image.verify()
            # JPEG.verify() alone does not decode the pixels and can accept a
            # truncated upload. Check that the whole image can actually be read.
            upload.seek(0)
            with Image.open(upload) as image:
                image.load()
    except ValidationError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError, ValueError):
        raise ValidationError(TYPE_ERROR) from None
    finally:
        upload.seek(0)
    content_type, canonical = FORMATS[image_format]
    return {"content_type": content_type, "extension": canonical, "width": width, "height": height}


def generate_small_image(image_file, *, max_side=SMALL_IMAGE_MAX_SIDE):
    """Return a bounded JPEG preview while leaving the source file unchanged."""
    from io import BytesIO

    image_file.seek(0)
    with Image.open(image_file) as opened:
        if opened.width * opened.height > MAX_PIXELS:
            raise ValueError("The image has too many pixels.")
        # Phones store rotation in EXIF; browsers apply it to the original, so the preview must too.
        source = ImageOps.exif_transpose(opened)
        source.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        if source.mode in ("RGBA", "LA") or (source.mode == "P" and "transparency" in source.info):
            rgba = source.convert("RGBA")
            preview = Image.new("RGB", rgba.size, "white")
            preview.paste(rgba, mask=rgba.getchannel("A"))
        else:
            preview = source.convert("RGB")
        output = BytesIO()
        preview.save(output, format="JPEG", quality=SMALL_IMAGE_QUALITY, optimize=True)
    image_file.seek(0)
    return ContentFile(output.getvalue(), name="preview.jpg")


def derivative_field(*, large=False):
    """The stored preview: ``preview_image`` (up to 1600 px) for the open preview, else ``small_image``."""
    return "preview_image" if large else "small_image"


def preview_url(thumbnail, workspace_id=None, *, large=False):
    """Address of a bounded preview; never the original, which only the download view serves.

    A stored preview goes through the private file gateway. A row without one (an upload whose preview
    failed, or rows from before the preview existed and not yet backfilled) points at the preview view,
    which queues the missing preview.
    """
    derivative = getattr(thumbnail, derivative_field(large=large))
    if derivative:
        return derivative.url
    path = reverse(
        "jrc_thumbnails:preview",
        kwargs={
            "workspace_id": workspace_id or thumbnail.post.workspace_id,
            "post_id": thumbnail.post_id,
            "platform_post_id": thumbnail.platform_post_id,
            "thumbnail_id": thumbnail.pk,
        },
    )
    return f"{path}?size=large" if large else path


@contextmanager
def _thumbnail_write():
    """Remove files already saved if the matching database write rolls back."""
    from .signals import delete_file

    saved_files = []

    def store(field, name, content):
        field.save(name, content, save=False)
        saved_files.append((field.storage, field.name))

    def discard():
        for storage, name in saved_files:
            delete_file(storage, name)
        saved_files.clear()

    try:
        with transaction.atomic():
            try:
                yield store
            except Exception:
                # Keep the row locked until its partial writes have been removed.
                discard()
                raise
    except Exception:
        discard()
        raise


def _store_preview(store, thumbnail, field, source):
    content = generate_small_image(source, max_side=PREVIEW_SIZES[field])
    store(getattr(thumbnail, field), f"{thumbnail.pk}{PREVIEW_SUFFIXES[field]}.jpg", content)


def prepare_missing_previews(thumbnail_id):
    """Called by the worker and the backfill command. Only one writer processes a version."""
    from io import BytesIO

    with _thumbnail_write() as store:
        thumbnail = ChannelThumbnail.all_objects.select_for_update().filter(pk=thumbnail_id).first()
        if thumbnail is None:
            return False
        missing = [field for field in PREVIEW_SIZES if not getattr(thumbnail, field)]
        if not missing:
            return False
        with thumbnail.image.open("rb") as original:
            source = BytesIO(original.read(MAX_BYTES + 1))
        if source.getbuffer().nbytes > MAX_BYTES:
            raise ValueError("The image is larger than 20 MB.")
        for field in missing:
            _store_preview(store, thumbnail, field, source)
        thumbnail.save(update_fields=missing)
    return True


def upload_thumbnail(post, platform_post, user, upload, membership):
    """Store a new version; the newest version is the channel's current thumbnail.

    Thumbnails do not require approval (JRC-23/73). The shared edit guard therefore leaves
    approval and scheduling intact; ``thumbnail.returned`` stays empty for this edit.
    """
    if platform_post.post_id != post.pk:
        raise ValidationError("Choose a channel of this content.")
    if not can_upload(post, membership):
        raise PermissionDenied("You cannot upload thumbnails for this content.")
    found = validate_image(upload)
    from apps.composer.models import Post

    with _thumbnail_write() as store:
        # Same lock order as channel removal: the parent first, then the copy's history.
        post = Post.objects.select_for_update().select_related("workspace").get(pk=post.pk)
        if not can_upload(post, member(post.workspace, user)):
            raise PermissionDenied("You cannot upload thumbnails for this content.")
        if not post.platform_posts.filter(pk=platform_post.pk).exists():
            raise ValidationError("Choose a channel of this content.")
        return _store_version(post, platform_post, user, upload, found, store)


def _store_version(post, platform_post, user, upload, found, store):
    from apps.approvals.edits import return_edited_to_review, reviewed_content

    before = reviewed_content(post)
    last = ChannelThumbnail.all_objects.filter(platform_post=platform_post).aggregate(n=Max("number"))["n"] or 0
    thumbnail = ChannelThumbnail(
        id=uuid.uuid4(),
        post=post,
        platform_post=platform_post,
        number=last + 1,
        original_name=(upload.name or "")[-255:],
        content_type=found["content_type"],
        size=upload.size,
        width=found["width"],
        height=found["height"],
        uploaded_by=user,
    )
    store(thumbnail.image, f"{thumbnail.pk}.{found['extension']}", File(upload))
    for field in PREVIEW_SIZES:
        try:
            _store_preview(store, thumbnail, field, upload)
        except PREVIEW_ERRORS:
            logger.warning("Could not create %s for thumbnail %s", field, thumbnail.pk, exc_info=True)
    thumbnail.save()
    thumbnail.returned = return_edited_to_review(post, before)
    return thumbnail


def video_outputs(post):
    """Video outputs plus legacy thumbnails, including their recoverable versions.

    Legacy thumbnails without a video remain reachable instead of disappearing on migration.
    """
    from apps.jrc_production.detail_navigation import enabled_outputs
    from apps.jrc_video.models import VideoAsset

    ids = set(VideoAsset.objects.filter(platform_post__post=post).values_list("platform_post_id", flat=True))
    ids.update(ChannelThumbnail.all_objects.filter(post=post).values_list("platform_post_id", flat=True))
    return [output for output in enabled_outputs(post) if output.pk in ids]


def copy_thumbnail(thumbnail, target, user):
    """Copy bytes to a new independently owned version; comments stay with their source."""
    from apps.composer.models import Post

    with _thumbnail_write() as store:
        post = Post.objects.select_for_update().select_related("workspace").get(pk=thumbnail.post_id)
        if not can_upload(post, member(post.workspace, user)):
            raise PermissionDenied("You cannot upload thumbnails for this content.")
        source = ChannelThumbnail.objects.get(pk=thumbnail.pk, post=post, platform_post__trashed_at__isnull=True)
        targets = [output for output in video_outputs(post) if output.pk != source.platform_post_id]
        if target not in targets:
            raise ValidationError("Choose another video output of this content.")
        with source.image.open("rb") as stored:
            image = ContentFile(stored.read(MAX_BYTES + 1), name=source.image.name.rsplit("/", 1)[-1])
        return _store_version(post, target, user, image, validate_image(image), store)


def latest_versions(thumbnails):
    from apps.jrc_video.version_actions import latest_first

    return latest_first(thumbnails, "created_at")


@transaction.atomic
def make_latest(thumbnail, user):
    """Choose the version that goes out; the same edit guard as a new upload (``upload_thumbnail``).

    ``thumbnail.returned`` lists the copies sent back to review (see ``approvals.edits``).
    """
    from apps.approvals.edits import return_edited_to_review, reviewed_content
    from apps.composer.models import Post

    post = Post.objects.select_for_update().select_related("workspace").get(pk=thumbnail.post_id)
    if not can_upload(post, member(post.workspace, user)):
        raise PermissionDenied("You cannot change the latest thumbnail.")
    versions = ChannelThumbnail.objects.filter(
        post=post, platform_post_id=thumbnail.platform_post_id, platform_post__trashed_at__isnull=True
    )
    thumbnail = versions.get(pk=thumbnail.pk)
    thumbnail.returned = []
    if latest_versions(versions).first().pk != thumbnail.pk:
        before = reviewed_content(post)
        thumbnail.made_latest_at = timezone.now()
        thumbnail.save(update_fields=["made_latest_at"])
        thumbnail.returned = return_edited_to_review(post, before)
    return thumbnail


@transaction.atomic
def trash_thumbnail(thumbnail, user):
    from apps.composer.models import Post

    post = Post.objects.select_for_update().select_related("workspace").get(pk=thumbnail.post_id)
    if not can_move_to_trash(post, member(post.workspace, user)):
        raise PermissionDenied("You cannot change thumbnails for this content.")
    thumbnail = ChannelThumbnail.objects.get(pk=thumbnail.pk, post=post, platform_post__trashed_at__isnull=True)
    thumbnail.trashed_at = timezone.now()
    thumbnail.trashed_by = user
    thumbnail.save(update_fields=["trashed_at", "trashed_by"])
    return thumbnail


def trash_items(membership, post_id=None):
    thumbnails = ChannelThumbnail.all_objects.filter(
        post__workspace=membership.workspace,
        post__trashed_at__isnull=True,
        platform_post__trashed_at__isnull=True,
        trashed_at__isnull=False,
    ).select_related("post__workspace", "platform_post__social_account__jrc_channel", "trashed_by")
    if post_id:
        thumbnails = thumbnails.filter(post_id=post_id)
    for thumbnail in thumbnails:
        yield {
            "id": thumbnail.pk,
            "post": thumbnail.post,
            "title": f"{thumbnail.post.title} · {thumbnail.platform_post.output_label} · Thumbnail V{thumbnail.number}",
            "date": thumbnail.trashed_at,
            "actor": thumbnail.trashed_by,
        }


@transaction.atomic
def manage_trash(thumbnail_id, user, *, permanently=False):
    from apps.composer.models import Post

    parent_id = ChannelThumbnail.all_objects.values_list("post_id", flat=True).get(
        pk=thumbnail_id, trashed_at__isnull=False
    )
    post = Post.objects.select_for_update().select_related("workspace").get(pk=parent_id)
    thumbnail = ChannelThumbnail.all_objects.get(
        pk=thumbnail_id, post=post, trashed_at__isnull=False, platform_post__trashed_at__isnull=True
    )
    if not can_manage_trash(member(post.workspace, user), post, permanently=permanently):
        raise PermissionDenied("You cannot change thumbnails for this content.")
    if permanently:
        thumbnail.delete()
    else:
        thumbnail.trashed_at = None
        thumbnail.trashed_by = None
        thumbnail.save(update_fields=["trashed_at", "trashed_by"])
    return post


def download_filename(thumbnail):
    account = thumbnail.platform_post.social_account
    parts = (
        slugify(thumbnail.post.title or "", allow_unicode=False)[:80] or "content",
        # P2-B14: the output's format too, as one channel may carry several outputs (…-youtube-shorts-…).
        slugify(
            f"{account.get_platform_display()}-{thumbnail.platform_post.display_name}-{account.account_name}",
            allow_unicode=False,
        )[:80]
        or "channel",
        f"thumbnail-v{thumbnail.number}",
    )
    return "-".join(parts) + "." + thumbnail.image.name.rsplit(".", 1)[-1]
