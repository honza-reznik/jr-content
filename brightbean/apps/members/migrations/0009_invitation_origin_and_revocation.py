import django.db.models.deletion
from django.db import migrations, models


def move_admin_invitation_origins(apps, schema_editor):
    invites = apps.get_model("members", "Invitation").objects.using(schema_editor.connection.alias)
    workspaces = apps.get_model("workspaces", "Workspace").objects.using(schema_editor.connection.alias)
    for invite in invites.filter(org_role="admin").iterator():
        if len(invite.workspace_assignments) != 1:
            continue
        assignment = invite.workspace_assignments[0]
        if not assignment.get("workspace_invite") or assignment.get("role") != "viewer":
            continue
        if assignment.get("custom_role_id") or not assignment.get("workspace_id"):
            continue
        invite.origin_workspace_id = (
            workspaces.filter(pk=assignment["workspace_id"], organization_id=invite.organization_id)
            .values_list("pk", flat=True)
            .first()
        )
        invite.workspace_assignments = []
        invite.save(update_fields=["origin_workspace", "workspace_assignments"])


class Migration(migrations.Migration):
    dependencies = [("members", "0008_sandbox")]

    operations = [
        migrations.AddField(
            model_name="invitation",
            name="origin_workspace",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="workspaces.workspace",
            ),
        ),
        migrations.AddField(
            model_name="invitation",
            name="revoked_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        # Older code can accept organization-level Admin invitations with empty assignments.
        migrations.RunPython(move_admin_invitation_origins, migrations.RunPython.noop),
    ]
