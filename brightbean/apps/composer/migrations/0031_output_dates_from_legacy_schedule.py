"""Give legacy schedules an explicit output date before removing the parent fallback."""

from django.db import migrations, models
from django.db.models import Exists, F, OuterRef, Subquery


def materialize_legacy_schedule(apps, schema_editor):
    alias = schema_editor.connection.alias
    Post = apps.get_model("composer", "Post")
    PlatformPost = apps.get_model("composer", "PlatformPost")
    outputs = PlatformPost._base_manager.using(alias)
    parent = Post._base_manager.using(alias).filter(pk=OuterRef("post_id"))
    inherited = outputs.filter(scheduled_at__isnull=True, post__scheduled_at__isnull=False)
    parent_schedule = Subquery(parent.values("scheduled_at")[:1])
    committed = ("scheduled", "publishing", "published")

    # A standalone historical parent plan could also supply a proposed date. When
    # an active output already carries a schedule, the parent time is its cache.
    timed_sibling = outputs.filter(
        post_id=OuterRef("post_id"), trashed_at__isnull=True, scheduled_at=F("post__scheduled_at")
    )
    inherited.exclude(status__in=committed).filter(
        proposed_publish_at__isnull=True,
    ).filter(~Exists(timed_sibling)).update(proposed_publish_at=parent_schedule)

    # The publisher used the parent schedule for committed outputs, even if a sibling
    # supplied the cached time. Keep their existing due time, including outputs in Trash.
    inherited.filter(status__in=committed).update(scheduled_at=parent_schedule)


class Migration(migrations.Migration):
    dependencies = [("composer", "0030_output_dates_from_target_date")]

    operations = [
        migrations.RunPython(materialize_legacy_schedule, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="platformpost",
            name="scheduled_at",
            field=models.DateTimeField(
                blank=True, null=True, db_index=True, help_text="Scheduled publication time for this output."
            ),
        ),
    ]
