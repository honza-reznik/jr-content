# P2-B51 (JRC-66): additive; existing content is created content (False).
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("jrc_production", "0014_board_property_preference"),
    ]

    operations = [
        migrations.AddField(
            model_name="postproduction",
            name="pending_creation",
            field=models.BooleanField(default=False),
        ),
    ]
