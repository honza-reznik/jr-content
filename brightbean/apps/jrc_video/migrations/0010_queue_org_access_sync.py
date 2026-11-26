# JR Content: přidáno 2026-11-25 (blok P2-B30, JRC-55), AGPL-3.0.
"""Queue a FreeFrame synchronization of every client that has a video project.

Since P2-B30 the owner and the admins of an organization are FreeFrame members of all its workspaces.
The worker's ``jrc_sync_freeframe --pending`` (every minute) adds them; nothing is called from here.
"""

from django.db import migrations


def queue(apps, schema_editor):
    VideoProject = apps.get_model("jrc_video", "VideoProject")
    VideoSyncRequest = apps.get_model("jrc_video", "VideoSyncRequest")
    for workspace_id in VideoProject.objects.values_list("workspace_id", flat=True):
        VideoSyncRequest.objects.update_or_create(workspace_id=workspace_id, defaults={"last_error": ""})


class Migration(migrations.Migration):
    dependencies = [
        ("jrc_video", "0009_videoversion_copied_from"),
    ]

    operations = [migrations.RunPython(queue, migrations.RunPython.noop)]
