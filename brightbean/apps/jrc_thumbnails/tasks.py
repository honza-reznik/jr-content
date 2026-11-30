"""Prepare missing thumbnail previews in the worker's general execution slot.

The general slot runs one task at a time, so decoding originals (up to 20 MB) never
competes with the web workers. Each version has at most one pending task.
"""

from background_task import background
from background_task.exceptions import InvalidTaskError
from background_task.models import CompletedTask, Task
from django.db import transaction
from PIL import Image

from .models import ChannelThumbnail
from .services import prepare_missing_previews

# An original that cannot be decoded will not decode on a retry either.
PERMANENT_ERRORS = (Image.UnidentifiedImageError, Image.DecompressionBombError, ValueError)


@background(schedule=0)
def render_thumbnail_previews(thumbnail_id):
    try:
        prepare_missing_previews(thumbnail_id)
    except PERMANENT_ERRORS as exc:
        # Marked failed at once instead of retried for days; storage errors are retried as usual.
        raise InvalidTaskError(f"Cannot create previews of thumbnail {thumbnail_id}: {exc}") from exc


def preview_task_hash(thumbnail_id):
    """The queue's identity of the preview task of one version (an unsaved task, nothing is queued)."""
    return Task.objects.new_task(render_thumbnail_previews.name, args=(str(thumbnail_id),)).task_hash


def preview_failed(thumbnail_id):
    """No retry remains after a permanent failure or exhausted storage retries."""
    return CompletedTask.objects.failed().filter(task_hash=preview_task_hash(thumbnail_id)).exists()


@transaction.atomic
def queue_missing_preview(thumbnail_id, field):
    """Queue at most one task per version, even if both preview sizes are requested.

    A row the worker is processing stays locked; the request then skips it instead of waiting.
    A version whose task failed for good is not queued again on every visit; after repairing
    the original, ``backfill_thumbnail_previews`` retries it.
    """
    thumbnail = ChannelThumbnail.objects.select_for_update(skip_locked=True).only(field).filter(pk=thumbnail_id).first()
    if thumbnail is not None and not getattr(thumbnail, field):
        task_hash = preview_task_hash(thumbnail_id)
        queued = Task.objects.filter(task_hash=task_hash).exists()
        if not queued and not preview_failed(thumbnail_id):
            render_thumbnail_previews(str(thumbnail_id))
    return thumbnail
