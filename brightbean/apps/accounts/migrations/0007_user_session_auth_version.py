# JR Content: přidáno 2026-11-27 (blok P2-B41), AGPL-3.0.
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("accounts", "0006_jrc_two_factor")]

    operations = [
        migrations.AddField(
            model_name="user",
            name="session_auth_version",
            field=models.UUIDField(editable=False, null=True),
        ),
    ]
