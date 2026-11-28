from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def guard_reverse(apps, schema_editor):
    output = apps.get_model("composer", "PlatformPost")
    if output.all_objects.using(schema_editor.connection.alias).filter(proposed_publish_at__isnull=False).exists():
        raise IrreversibleError("Reverting would discard proposed dates saved for individual outputs.")


class Migration(migrations.Migration):
    dependencies = [("composer", "0026_platformpost_trashed_at")]

    operations = [
        migrations.AddField(
            model_name="platformpost",
            name="proposed_publish_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.RunPython(migrations.RunPython.noop, guard_reverse),
    ]
