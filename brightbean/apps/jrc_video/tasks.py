"""Retry durable synchronization markers in the existing Brightbean worker."""

import logging
from datetime import timedelta
from io import BytesIO

from background_task import background
from background_task.exceptions import InvalidTaskError
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.utils import timezone
from PIL import Image

from apps.jrc_thumbnails.services import MAX_BYTES, PREVIEW_IMAGE_MAX_SIDE, generate_small_image

from .models import ContentUpload, ImageVersion
from .transcripts import delete_file

logger = logging.getLogger(__name__)
SYNC_INTERVAL_SECONDS = 60


@background(schedule=0)
def render_content_image_preview(version_id):
    """Generate the larger preview for an existing content image in the general worker."""
    stored = None
    try:
        with transaction.atomic():
            version = ImageVersion.all_objects.select_for_update().filter(pk=version_id, preview_image="").first()
            if version is None:
                return
            with version.image.open("rb") as original:
                source = BytesIO(original.read(MAX_BYTES + 1))
            if source.getbuffer().nbytes > MAX_BYTES:
                raise ValueError("The image is larger than 20 MB.")
            preview = generate_small_image(source, max_side=PREVIEW_IMAGE_MAX_SIDE)
            version.preview_image.save("preview-large.jpg", preview, save=False)
            stored = version.preview_image
            version.save(update_fields=["preview_image"])
    except Exception as exc:
        if stored:
            delete_file(stored.storage, stored.name)
        if isinstance(exc, (Image.UnidentifiedImageError, Image.DecompressionBombError, ValueError)):
            raise InvalidTaskError(f"Cannot create preview for content image {version_id}: {exc}") from exc
        raise


@background(schedule=0)
def retry_freeframe_sync():
    if not getattr(settings, "JRC_FF_SYNC_ENABLED", False):
        return
    try:
        call_command("jrc_sync_freeframe", pending=True)
    except CommandError:
        # Return normally so the recurring job keeps its minute cadence during
        # an outage instead of exhausting the queue library's retry limit.
        logger.warning("FreeFrame synchronization is pending; retrying on the next worker cycle.")


REFRESH_INTERVAL_SECONDS = 30


@background(schedule=0)
def refresh_video_statuses():
    """F5-B08: conversion states reach Brightbean without anybody keeping the Video tab open."""
    ContentUpload.objects.filter(updated_at__lt=timezone.now() - timedelta(days=7)).delete()
    if not getattr(settings, "JRC_FF_SYNC_ENABLED", False):
        return
    from .services import release_draft_videos
    from .uploads import refresh_all_unfinished

    try:
        release_draft_videos()
        refresh_all_unfinished()
    except Exception:  # noqa: BLE001 - keep the recurring job alive during an outage
        logger.warning("Video status refresh failed; retrying on the next worker cycle.", exc_info=True)
