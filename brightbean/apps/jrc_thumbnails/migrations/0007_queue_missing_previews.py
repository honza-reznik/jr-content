# JR Content: přidáno 2026-11-29 (blok P2-B46, JRC-73), AGPL-3.0.
"""Queue the previews of existing thumbnails for the worker right after deployment.

Versions from before 0006 have no 1600 px preview (and some no 480 px one). Without this the
first visits would find them missing. Nothing is decoded here: the worker's general slot renders
one version at a time (``apps.jrc_thumbnails.tasks.render_thumbnail_previews``), and requests
meanwhile find the queued task instead of adding another. ``backfill_thumbnail_previews`` does the
same work synchronously if needed.
"""

import json
from hashlib import sha1

from django.db import migrations
from django.db.models import Q
from django.utils import timezone

TASK_NAME = "apps.jrc_thumbnails.tasks.render_thumbnail_previews"


def task_fields(thumbnail_id):
    """The same name, parameters and hash as ``render_thumbnail_previews(str(id))`` stores."""
    params = json.dumps(((str(thumbnail_id),), {}), sort_keys=True)
    return {"task_params": params, "task_hash": sha1(f"{TASK_NAME}{params}".encode()).hexdigest()}


def queue(apps, schema_editor):
    ChannelThumbnail = apps.get_model("jrc_thumbnails", "ChannelThumbnail")
    Task = apps.get_model("background_task", "Task")
    missing = ChannelThumbnail._base_manager.filter(Q(small_image="") | Q(preview_image="")).order_by("created_at")
    now = timezone.now()
    for thumbnail_id in missing.values_list("pk", flat=True).iterator():
        fields = task_fields(thumbnail_id)
        if not Task.objects.filter(task_hash=fields["task_hash"]).exists():
            Task.objects.create(task_name=TASK_NAME, run_at=now, **fields)


class Migration(migrations.Migration):
    dependencies = [
        ("jrc_thumbnails", "0006_channelthumbnail_preview_image"),
        ("background_task", "0002_auto_20170927_1109"),
    ]

    operations = [migrations.RunPython(queue, migrations.RunPython.noop)]
