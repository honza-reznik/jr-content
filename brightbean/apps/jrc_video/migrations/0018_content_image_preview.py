import json
from hashlib import sha1

from django.db import migrations, models
from django.utils import timezone

import apps.jrc_video.models

TASK_NAME = "apps.jrc_video.tasks.render_content_image_preview"


def queue_previews(apps, schema_editor):
    alias = schema_editor.connection.alias
    versions = apps.get_model("jrc_video", "ImageVersion")._base_manager.using(alias)
    tasks = apps.get_model("background_task", "Task").objects.using(alias)
    now = timezone.now()
    for version_id in versions.filter(preview_image="").values_list("pk", flat=True).iterator():
        params = json.dumps(((str(version_id),), {}), sort_keys=True)
        tasks.create(
            task_name=TASK_NAME,
            task_params=params,
            task_hash=sha1(f"{TASK_NAME}{params}".encode()).hexdigest(),
            run_at=now,
        )


def unqueue_previews(apps, schema_editor):
    tasks = apps.get_model("background_task", "Task").objects.using(schema_editor.connection.alias)
    tasks.filter(task_name=TASK_NAME).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("jrc_video", "0017_videoasset_draft_release_pending"),
        ("background_task", "0002_auto_20170927_1109"),
    ]

    operations = [
        migrations.AddField(
            model_name="imageversion",
            name="preview_image",
            field=models.FileField(blank=True, default="", max_length=255, upload_to=apps.jrc_video.models.image_path),
        ),
        migrations.RunPython(queue_previews, unqueue_previews),
    ]
