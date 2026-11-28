from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("jrc_production", "0012_board_preset")]

    operations = [
        migrations.AddField(
            model_name="boardpreset",
            name="is_builtin",
            field=models.BooleanField(default=False),
        ),
        migrations.AddConstraint(
            model_name="boardpreset",
            constraint=models.CheckConstraint(
                condition=models.Q(is_builtin=False) | models.Q(owner__isnull=False, is_default=True),
                name="jrc_board_builtin_personal_default",
            ),
        ),
    ]
