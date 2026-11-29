import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.composer.models import Post
from apps.jrc_production.trash import manage_trash, trash_content
from apps.members.access import effective_workspace_membership
from apps.members.models import (
    CustomRole,
    Invitation,
    OrgMembership,
    PermissionChange,
    RolePermissionPolicy,
    WorkspaceMembership,
)
from apps.members.permission_policy import MATRIX_KEYS, builtin_permissions, custom_permissions
from apps.members.services import accept_invitation, remove_member
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

pytestmark = pytest.mark.django_db


def user(name, org, workspace=None, role="viewer", org_role="member"):
    person = User.objects.create_user(email=f"{name}@example.invalid", tos_accepted_at=timezone.now())
    OrgMembership.objects.create(user=person, organization=org, org_role=org_role)
    if workspace:
        WorkspaceMembership.objects.create(user=person, workspace=workspace, workspace_role=role)
    return person


def browser(person):
    client = Client()
    client.force_login(person)
    return client


def matrix_url(org):
    return reverse("members:permissions", args=[org.pk])


def users_url(workspace):
    return reverse("members:workspace_users", args=[workspace.pk])


def matrix_data(org, changes=None):
    policy = RolePermissionPolicy.objects.filter(organization=org).first()
    overrides = policy.overrides if policy else {}
    columns = {
        role.value: builtin_permissions(role.value, overrides)
        for role in WorkspaceMembership.WorkspaceRole
        if role.value != "owner"
    }
    columns.update({str(role.pk): custom_permissions(role) for role in CustomRole.objects.filter(organization=org)})
    for role, key, value in changes or []:
        columns[role][key] = value
    return {
        "action": "save",
        "revision": str(policy.revision) if policy else "",
        "columns": list(columns),
        **{f"{role}.{key}": "on" for role, grants in columns.items() for key in MATRIX_KEYS if grants.get(key)},
    }


@pytest.fixture
def organization():
    return Organization.objects.create(name="Studio review")


@pytest.fixture
def workspace(organization):
    return Workspace.objects.create(organization=organization, name="First workspace")


@pytest.mark.parametrize(
    "org_role, workspace_role, matrix_status, users_status",
    [
        ("owner", None, 200, 200),
        ("admin", None, 200, 200),
        ("member", "owner", 403, 403),
        ("member", "manager", 403, 403),
        ("member", "editor", 403, 403),
        ("member", "contributor", 403, 403),
        ("member", "client", 403, 200),
        ("member", "viewer", 403, 403),
        ("member", None, 403, 404),
    ],
)
def test_management_routes_are_scoped(organization, workspace, org_role, workspace_role, matrix_status, users_status):
    actor = user("actor", organization, workspace if workspace_role else None, role=workspace_role, org_role=org_role)
    client = browser(actor)
    assert client.get(matrix_url(organization)).status_code == matrix_status
    assert client.get(users_url(workspace)).status_code == users_status
    assert client.post(matrix_url(organization), matrix_data(organization)).status_code == (
        302 if matrix_status == 200 else 403
    )


def test_matrix_restricts_trash_for_the_organization_and_reset_restores_it(organization, workspace):
    editor = user("editor", organization, workspace, "editor")
    foreign = Organization.objects.create(name="Other organization")
    other = Workspace.objects.create(organization=foreign, name="Other space")
    WorkspaceMembership.objects.create(user=editor, workspace=other, workspace_role="editor")
    admin = browser(user("admin", organization, org_role="admin"))
    post = Post.objects.create(workspace=workspace, author=editor)
    foreign_post = Post.objects.create(workspace=other, author=editor)
    membership = effective_workspace_membership(editor, workspace)
    assert membership.effective_permissions["move_to_trash"]

    payload = matrix_data(
        organization,
        [
            ("editor", "move_to_trash", False),
            ("editor", "purge_trash", False),
        ],
    )
    assert admin.post(matrix_url(organization), payload).status_code == 302
    assert admin.post(matrix_url(organization), payload).status_code == 422
    assert admin.post(matrix_url(foreign), matrix_data(foreign)).status_code == 403
    assert not membership.effective_permissions["move_to_trash"]
    with pytest.raises(PermissionDenied):
        trash_content(post, editor)
    trash_content(foreign_post, editor)
    assert admin.post(matrix_url(organization), {"action": "reset", "role": "editor"}).status_code == 302
    assert membership.effective_permissions["move_to_trash"]
    trash_content(post, editor)
    assert (
        admin.post(matrix_url(organization), matrix_data(organization, [("editor", "purge_trash", False)])).status_code
        == 302
    )
    with pytest.raises(PermissionDenied):
        manage_trash(post.pk, editor, permanently=True)
    manage_trash(post.pk, editor)
    assert PermissionChange.objects.filter(organization=organization, action="role_reset").exists()


def test_workspace_client_cannot_target_admin_owner_self_or_other_workspace(organization, workspace):
    client_user = user("client", organization, workspace, "client")
    workspace_owner = user("workspace-owner", organization, workspace, "owner")
    org_admin = user("org-admin", organization, workspace, "editor", org_role="admin")
    member = user("member", organization, workspace)
    other = Workspace.objects.create(organization=organization, name="Other workspace")
    outsider = user("outsider", organization, other, "editor")
    client = browser(client_user)
    response = client.get(users_url(workspace))
    assert response.status_code == 200 and outsider.email.encode() not in response.content
    assert matrix_url(organization).encode() not in response.content
    assert client.get(users_url(other)).status_code == 404
    for person in (client_user, workspace_owner, org_admin):
        row = person.workspace_memberships.get(workspace=workspace)
        for action in ("change", "remove"):
            assert (
                client.post(users_url(workspace), {"action": action, "member": row.pk, "role": "manager"}).status_code
                == 403
            )
    row = member.workspace_memberships.get(workspace=workspace)
    change = {"action": "change", "member": row.pk}
    assert client.post(users_url(workspace), {**change, "role": "owner"}).status_code == 403
    assert client.post(users_url(workspace), {**change, "role": "admin"}).status_code == 422
    assert (
        client.post(
            users_url(workspace), {**change, "member": outsider.workspace_memberships.get().pk, "role": "editor"}
        ).status_code
        == 404
    )
    admin = browser(org_admin)
    assert (
        admin.post(
            users_url(workspace),
            {
                "action": "remove",
                "member": workspace_owner.workspace_memberships.get().pk,
            },
        ).status_code
        == 422
    )
    assert client.post(users_url(workspace), {**change, "role": "editor"}).status_code == 302
    assert client.post(users_url(workspace), {"action": "remove", "member": row.pk}).status_code == 302
    assert not WorkspaceMembership.objects.filter(pk=row.pk).exists()
    assert (
        PermissionChange.objects.filter(organization=organization, workspace=workspace, actor=client_user).count() == 2
    )


def test_custom_role_crud_transfers_current_and_pending_assignments(organization, workspace):
    admin = browser(user("admin", organization, org_role="owner"))
    client_user = user("client", organization, workspace, "client")
    client = browser(client_user)
    assert (
        admin.post(matrix_url(organization), {"action": "create", "name": "Reviewer", "source": "editor"}).status_code
        == 302
    )
    custom = organization.custom_roles.get()
    assert custom.permissions["move_to_trash"]
    assert (
        admin.post(matrix_url(organization), {"action": "rename", "role": custom.pk, "name": "Junior"}).status_code
        == 302
    )
    person = user("assigned", organization, workspace)
    row = person.workspace_memberships.get()
    assert (
        client.post(users_url(workspace), {"action": "change", "member": row.pk, "role": custom.pk}).status_code == 302
    )
    assert (
        admin.post(
            matrix_url(organization),
            matrix_data(
                organization,
                [
                    (str(custom.pk), "move_to_trash", False),
                ],
            ),
        ).status_code
        == 302
    )
    assert not effective_workspace_membership(person, workspace).effective_permissions["move_to_trash"]

    invited = user("invited", organization)
    waiting = {"action": "invite", "email": invited.email, "role": custom.pk}
    assert client.post(users_url(workspace), waiting).status_code == 302
    assert client.post(users_url(workspace), {**waiting, "email": client_user.email}).status_code == 422
    assert client.post(users_url(workspace), {**waiting, "role": "owner"}).status_code == 403
    invitation = Invitation.objects.get(email=invited.email)
    assert len(invitation.workspace_assignments) == 1
    assert invitation.workspace_assignments[0]["custom_role_id"] == str(custom.pk)
    assert invitation.org_role == "member"
    delete = {"action": "delete", "role": custom.pk}
    assert admin.post(matrix_url(organization), delete).status_code == 422
    assert admin.post(matrix_url(organization), {**delete, "replacement": "viewer"}).status_code == 302
    accept_invitation(invitation, invited)
    row.refresh_from_db()
    assert row.workspace_role == "viewer" and row.custom_role_id is None
    assert invited.workspace_memberships.get().workspace_role == "viewer"
    assert PermissionChange.objects.filter(
        action="workspace_invite_accepted", workspace=workspace, actor=invited
    ).exists()


def test_client_invite_permission_is_checked_again_on_acceptance(organization, workspace):
    admin = browser(user("admin", organization, org_role="admin"))
    client = browser(user("client", organization, workspace, "client"))
    invited = user("invitee", organization)
    assert (
        client.post(users_url(workspace), {"action": "invite", "email": invited.email, "role": "editor"}).status_code
        == 302
    )
    invitation = Invitation.objects.get(email=invited.email)
    assert (
        admin.post(
            matrix_url(organization),
            matrix_data(
                organization,
                [
                    ("client", "invite_workspace_users", False),
                ],
            ),
        ).status_code
        == 302
    )
    assert (
        client.post(
            users_url(workspace),
            {
                "action": "invite",
                "email": "someone-else@example.invalid",
                "role": "editor",
            },
        ).status_code
        == 403
    )
    with pytest.raises(ValueError, match="no longer available"):
        accept_invitation(invitation, invited)
    assert not WorkspaceMembership.objects.filter(workspace=workspace, user=invited).exists()


def test_organization_member_removal_preserves_the_last_workspace_owner(organization, workspace):
    admin = user("admin", organization, org_role="admin")
    owner = user("workspace-owner", organization, workspace, "owner")
    membership = owner.org_memberships.get()
    with pytest.raises(ValueError, match="last workspace owner"):
        remove_member(organization, membership, admin)
    assert owner.workspace_memberships.filter(workspace=workspace).exists()
    WorkspaceMembership.objects.create(user=admin, workspace=workspace, workspace_role="owner")
    remove_member(organization, membership, admin)
    assert not owner.workspace_memberships.exists()


def test_last_activity_belongs_to_the_workspace_that_was_opened(organization, workspace):
    actor = user("client", organization, workspace, "client")
    other = Workspace.objects.create(organization=organization, name="Other workspace")
    other_membership = WorkspaceMembership.objects.create(user=actor, workspace=other, workspace_role="client")

    assert browser(actor).get(users_url(workspace)).status_code == 200
    assert actor.workspace_memberships.get(workspace=workspace).last_active_at is not None
    other_membership.refresh_from_db()
    assert other_membership.last_active_at is None
