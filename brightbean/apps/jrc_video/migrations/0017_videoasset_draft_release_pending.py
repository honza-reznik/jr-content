from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("jrc_video", "0016_contentitem_name_imageversion_name_videoversion_name"),
    ]

    operations = [
        migrations.AddField(
            model_name="videoasset",
            name="draft_release_pending",
            field=models.BooleanField(default=False),
        ),
    ]
