from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jrc_video", "0018_content_image_preview")]

    operations = [
        migrations.AddField(
            model_name="videoasset",
            name="keep_when_empty",
            field=models.BooleanField(default=False),
        ),
    ]
