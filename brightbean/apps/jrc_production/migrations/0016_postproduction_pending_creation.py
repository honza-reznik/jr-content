# P2-B51 (JRC-66): additive; existing content is created content (False).
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("jrc_production", "0015_merge_board_preferences_and_output_shotlists"),
    ]

    operations = [
        migrations.AddField(
            model_name="postproduction",
            name="pending_creation",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="postproduction",
            name="pending_stage",
            field=models.CharField(
                blank=True,
                choices=[
                    ("idea", "Idea"),
                    ("script", "Script"),
                    ("shooting", "Shooting"),
                    ("editing", "Editing"),
                    ("review", "Review"),
                    ("approved", "Approved"),
                    ("ready", "Ready to publish"),
                    ("published", "Published (manually)"),
                ],
                default="",
                max_length=20,
            ),
        ),
    ]
