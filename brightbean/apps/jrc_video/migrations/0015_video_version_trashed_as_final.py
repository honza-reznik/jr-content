from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jrc_video", "0014_media_version_trash")]

    operations = [
        migrations.AddField(
            model_name="videoversion",
            name="trashed_as_final",
            field=models.BooleanField(default=False),
        ),
    ]
