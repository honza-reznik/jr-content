from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jrc_texts", "0008_workspacetextcolors")]

    operations = [
        migrations.AddField(
            model_name="textversion",
            name="legacy_output_headings",
            field=models.BooleanField(default=True),
            preserve_default=False,
        ),
        migrations.AlterField(
            model_name="textversion", name="legacy_output_headings", field=models.BooleanField(default=False)
        ),
    ]
