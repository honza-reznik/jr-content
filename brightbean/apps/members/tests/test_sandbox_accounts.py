from datetime import timedelta
from io import StringIO

import pytest
from django.contrib.auth import authenticate, get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.utils import timezone

from apps.client_portal.models import MagicLinkToken
from apps.composer.models import Post
from apps.intelligence.models import PendingActivation
from apps.jrc_production.models import BoardPreset, BoardPropertyPreference
from apps.jrc_texts.services import create_document
from apps.members.models import Sandbox
from apps.onboarding.models import OnboardingChecklist
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

pytestmark = pytest.mark.django_db


def run_command(**kwargs):
    output = StringIO()
    call_command("create_sandbox_accounts", org="demo-studio", stdout=output, **kwargs)
    return output.getvalue()


def test_create_and_remove_only_the_tracked_sandbox():
    organization = Organization.objects.create(name="Demo Studio")
    other_org = Organization.objects.create(name="Other Studio")
    other_workspace = other_org.workspaces.create(name="Sandbox")
    regular_workspace = organization.workspaces.create(name="Live")
    users = get_user_model().objects
    unrelated = users.create_user(email="unrelated@test.invalid")

    output = run_command()
    sandbox = Sandbox.objects.get(organization=organization)
    assert sandbox.workspace.name == "Sandbox"
    assert sandbox.users.count() == 5
    credentials = dict(line.split("\t") for line in output.splitlines())
    assert len(set(credentials.values())) == 5
    assert set(credentials) == set(sandbox.users.values_list("email", flat=True))
    for email, password in credentials.items():
        assert email.endswith("@test.invalid")
        member = authenticate(email=email, password=password)
        assert member is not None
        assert member.org_memberships.get().org_role == "member"
        assert member.workspace_memberships.get().workspace == sandbox.workspace
    assert set(sandbox.workspace.memberships.values_list("workspace_role", flat=True)) == {
        "manager",
        "editor",
        "contributor",
        "client",
        "viewer",
    }
    assert not sandbox.workspace.social_accounts.exists()
    BoardPreset.objects.create(workspace=sandbox.workspace, owner=sandbox.users.first(), name="Test view")

    assert run_command().startswith("Sandbox accounts already exist.")
    assert Sandbox.objects.get(organization=organization).workspace_id == sandbox.workspace_id
    for email, password in credentials.items():
        assert authenticate(email=email, password=password) is not None

    assert run_command(remove=True) == "Sandbox removed.\n"
    assert run_command(remove=True) == "No provisioned Sandbox found.\n"
    assert not users.filter(email__in=credentials).exists()
    assert users.filter(pk=unrelated.pk).exists()
    assert set(Workspace.objects.values_list("pk", flat=True)) == {regular_workspace.pk, other_workspace.pk}


@pytest.mark.parametrize(
    "model, user_field, fields",
    [
        (BoardPreset, "owner", {"name": "Personal view"}),
        (BoardPropertyPreference, "owner", {"properties": ["status"]}),
        (MagicLinkToken, "user", {}),
        (OnboardingChecklist, "user", {}),
    ],
)
def test_remove_preserves_data_outside_sandbox_after_membership_is_revoked(model, user_field, fields):
    organization = Organization.objects.create(name="Demo Studio")
    live = organization.workspaces.create(name="Live")
    run_command()
    sandbox = Sandbox.objects.get(organization=organization)
    user = sandbox.users.get(
        workspace_memberships__workspace=sandbox.workspace, workspace_memberships__workspace_role="viewer"
    )
    membership = live.memberships.create(user=user, workspace_role="viewer")
    record = model.objects.create(workspace=live, **{user_field: user}, **fields)
    membership.delete()

    with pytest.raises(CommandError, match="data outside the sandbox"):
        run_command(remove=True)
    assert model.objects.filter(pk=record.pk).exists()
    assert sandbox.users.filter(pk=user.pk).exists()
    assert Workspace.objects.filter(pk=sandbox.workspace_id).exists()

    record.delete()
    assert run_command(remove=True) == "Sandbox removed.\n"


def test_remove_preserves_org_activation_after_membership_is_revoked():
    organization = Organization.objects.create(name="Demo Studio")
    run_command()
    sandbox = Sandbox.objects.get(organization=organization)
    user = sandbox.users.first()
    activation = PendingActivation.objects.create(
        user=user, session_id="test-activation", resolved_organization=organization
    )
    user.org_memberships.all().delete()

    with pytest.raises(CommandError, match="data outside the sandbox"):
        run_command(remove=True)
    assert PendingActivation.objects.filter(pk=activation.pk).exists()
    assert sandbox.users.filter(pk=user.pk).exists()


@pytest.mark.parametrize("trashed", [False, True])
def test_remove_preserves_authored_post_outside_sandbox_after_membership_is_revoked(trashed):
    organization = Organization.objects.create(name="Demo Studio")
    live = organization.workspaces.create(name="Live")
    run_command()
    sandbox = Sandbox.objects.get(organization=organization)
    user = sandbox.users.first()
    membership = live.memberships.create(user=user, workspace_role="viewer")
    post = Post.objects.create(
        workspace=live, author=user, title="Unfinished draft", trashed_at=timezone.now() if trashed else None
    )
    membership.delete()

    with pytest.raises(CommandError, match="data outside the sandbox"):
        run_command(remove=True)
    assert Post.all_objects.filter(pk=post.pk, author=user).exists()
    assert sandbox.users.filter(pk=user.pk).exists()


def test_remove_preserves_owned_script_draft_on_another_users_post():
    organization = Organization.objects.create(name="Demo Studio")
    live = organization.workspaces.create(name="Live")
    run_command()
    sandbox = Sandbox.objects.get(organization=organization)
    user = sandbox.users.get(workspace_memberships__workspace_role="editor")
    author = get_user_model().objects.create_user(email="author@test.invalid")
    post = Post.objects.create(workspace=live, author=author, title="A regular user's post")
    membership = live.memberships.create(user=user, workspace_role="editor")
    document = create_document(post.pk, user, markdown="", initial_draft=True)
    membership.delete()

    with pytest.raises(CommandError, match="data outside the sandbox"):
        run_command(remove=True)
    assert document.versions.get().draft_owner_id == user.pk
    assert sandbox.users.filter(pk=user.pk).exists()

    document.delete()
    assert run_command(remove=True) == "Sandbox removed.\n"
    assert Post.objects.filter(pk=post.pk, author=author).exists()


def test_preexisting_sandbox_workspace_and_email_are_not_adopted():
    organization = Organization.objects.create(name="Demo Studio")
    existing = organization.workspaces.create(name="Sandbox")
    assert run_command(remove=True) == "No provisioned Sandbox found.\n"
    with pytest.raises(CommandError, match="workspace named Sandbox"):
        run_command()
    assert organization.workspaces.get() == existing
    existing.delete()

    collision = get_user_model().objects.create_user(email=f"sandbox-{organization.pk.hex}-viewer@test.invalid")
    with pytest.raises(CommandError, match="already belongs to an account"):
        run_command()
    assert not Sandbox.objects.filter(organization=organization).exists()
    assert not organization.workspaces.exists()
    assert (
        not get_user_model()
        .objects.filter(email__startswith=f"sandbox-{organization.pk.hex}")
        .exclude(pk=collision.pk)
        .exists()
    )


@pytest.mark.django_db(transaction=True)
def test_members_migrations_keep_legacy_roles_and_separate_admin_invitation_origins():
    old = ("members", "0007_workspacemembership_last_active_at")
    executor = MigrationExecutor(connection)
    new = executor.loader.graph.leaf_nodes("members")
    executor.migrate([old])
    targets = [target for target in executor.loader.graph.leaf_nodes() if target[0] != "members"]
    source = executor.loader.project_state([*targets, old]).apps
    try:
        # Seed copies with the previous schema before applying the additive migration.
        org = source.get_model("organizations", "Organization").objects.create(name="Legacy")
        ws = source.get_model("workspaces", "Workspace").objects.create(organization=org, name="Legacy workspace")
        user = source.get_model("accounts", "User").objects.create(email="legacy@test.invalid")
        role = source.get_model("members", "CustomRole").objects.create(
            organization=org,
            name="Personal",
            base_role="editor",
        )
        membership = source.get_model("members", "OrgMembership").objects.create(
            organization=org,
            user=user,
            org_role="admin",
        )
        assignment = source.get_model("members", "WorkspaceMembership").objects.create(
            workspace=ws,
            user=user,
            custom_role=role,
            workspace_role="editor",
        )
        invite = source.get_model("members", "Invitation").objects.create(
            organization=org,
            invited_by=user,
            email="older@test.invalid",
            org_role="admin",
            expires_at=timezone.now() + timedelta(days=1),
            workspace_assignments=[{"workspace_id": str(ws.pk), "role": "viewer"}],
        )
        scoped_invite = source.get_model("members", "Invitation").objects.create(
            organization=org,
            invited_by=user,
            email="scoped@test.invalid",
            org_role="admin",
            expires_at=invite.expires_at,
            workspace_assignments=[{"workspace_id": str(ws.pk), "role": "viewer", "workspace_invite": True}],
        )
        before = {
            (item._meta.model_name, item.pk): type(item).objects.values().get(pk=item.pk)
            for item in (membership, assignment, role, invite, scoped_invite)
        }
    finally:
        executor = MigrationExecutor(connection)
        executor.migrate(new)

    current = executor.loader.project_state([*targets, *new]).apps
    for (model, pk), values in before.items():
        if model == "invitation":
            values.update(origin_workspace_id=None, revoked_at=None)
        if pk == scoped_invite.pk:
            values.update(origin_workspace_id=ws.pk, workspace_assignments=[])
        assert current.get_model("members", model).objects.values().get(pk=pk) == values

    new_invite = current.get_model("members", "Invitation").objects.create(
        organization_id=org.pk,
        invited_by_id=user.pk,
        email="new-admin@test.invalid",
        org_role="admin",
        origin_workspace_id=ws.pk,
        expires_at=invite.expires_at,
    )
    saved = current.get_model("members", "Invitation").objects.values().get(pk=new_invite.pk)
    saved.pop("origin_workspace_id")
    saved.pop("revoked_at")
    previous = ("members", "0008_sandbox")
    executor = MigrationExecutor(connection)
    try:
        executor.migrate([previous])
        previous_invites = executor.loader.project_state([*targets, previous]).apps.get_model("members", "Invitation")
        assert previous_invites.objects.values().get(pk=new_invite.pk) == saved
        assert previous_invites.objects.get(pk=scoped_invite.pk).workspace_assignments == []
        assert previous_invites.objects.get(pk=invite.pk).workspace_assignments == invite.workspace_assignments
    finally:
        MigrationExecutor(connection).migrate(new)
