# JR Content: přidáno 2026-11-25 (blok P2-B30, JRC-55), AGPL-3.0.
# Proxy model only: no table, no column; the organization access lives in memory (apps.members.access).

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("members", "0004_invitation_accepted_by"),
    ]

    operations = [
        migrations.CreateModel(
            name="OrgAccessMembership",
            fields=[],
            options={
                "proxy": True,
                "indexes": [],
                "constraints": [],
            },
            bases=("members.workspacemembership",),
        ),
    ]
