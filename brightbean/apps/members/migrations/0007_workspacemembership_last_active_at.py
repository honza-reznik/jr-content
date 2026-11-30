from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("members", "0006_permission_manager"),
    ]

    operations = [
        migrations.AddField(
            model_name="workspacemembership",
            name="last_active_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
