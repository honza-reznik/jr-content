"""Prepare missing thumbnail previews in the worker's general execution slot."""

from background_task import background
from background_task.models import Task
from django.db import transaction

from .models import ChannelThumbnail
from .services import prepare_missing_previews


@background(schedule=0)
def render_thumbnail_previews(thumbnail_id):
    prepare_missing_previews(thumbnail_id)


@transaction.atomic
def queue_missing_preview(thumbnail_id, field):
    """Queue at most one task per version, even if both preview sizes are requested."""
    thumbnail = ChannelThumbnail.objects.select_for_update(skip_locked=True).only(field).filter(pk=thumbnail_id).first()
    if thumbnail is not None and not getattr(thumbnail, field):
        key = str(thumbnail_id)
        # Keep the failed task as well: a broken original must not restart the retry
        # cycle with every visit. The backfill command can retry it after repair.
        if not Task.objects.get_task(render_thumbnail_previews.name, args=(key,)).exists():
            render_thumbnail_previews(key)
    return thumbnail
