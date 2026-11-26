# JR Content: přidáno 2026-11-25 (blok P2-B30, JRC-52), AGPL-3.0.

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("approvals", "0006_postcomment_shotlist_version_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="approvalaction",
            name="on_behalf_of_client",
            field=models.BooleanField(default=False),
        ),
    ]
