from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jrc_texts", "0009_legacy_output_headings")]

    operations = [
        migrations.AddField(
            model_name="workspacetextcolors",
            name="highlight_colors",
            field=models.JSONField(default=list),
        ),
        migrations.AddField(
            model_name="workspacetextcolors",
            name="highlight_cursor",
            field=models.PositiveSmallIntegerField(default=0),
        ),
    ]
