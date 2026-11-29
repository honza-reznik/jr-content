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


# ---------------------------------------------------------------------------
# P2-B52 (A, Claude Opus): roles per action, escalation, fixed cells, audit
# ---------------------------------------------------------------------------

ROLE_TRASH = {
    "owner": True,
    "manager": True,
    "editor": True,
    "contributor": True,
    "client": True,
    "viewer": False,
}


@pytest.mark.parametrize("role", list(ROLE_TRASH))
def test_each_builtin_role_follows_the_organization_matrix(organization, workspace, role):
    """Every built-in role reads its Trash right from the organization (owner cannot be limited)."""
    actor = user(f"actor-{role}", organization, workspace, role)
    post = Post.objects.create(workspace=workspace, author=actor)
    admin = browser(user("admin", organization, org_role="admin"))
    membership = effective_workspace_membership(actor, workspace)
    assert membership.effective_permissions["move_to_trash"] is ROLE_TRASH[role]

    if role != "owner":
        payload = matrix_data(organization, [(role, "move_to_trash", False)])
        assert admin.post(matrix_url(organization), payload).status_code == 302
    else:
        # The owner column is not posted; a forged owner cell is ignored.
        payload = {**matrix_data(organization), "owner.move_to_trash": ""}
        assert admin.post(matrix_url(organization), payload).status_code == 302
        assert admin.post(matrix_url(organization), {"action": "reset", "role": "owner"}).status_code == 422
    membership = effective_workspace_membership(actor, workspace)
    if role == "owner":
        assert all(membership.effective_permissions[key] for key in MATRIX_KEYS)
        trash_content(post, actor)
    else:
        assert not membership.effective_permissions["move_to_trash"]
        with pytest.raises(PermissionDenied):
            trash_content(post, actor)


def test_custom_role_permissions_apply_and_follow_matrix_changes(organization, workspace):
    admin = browser(user("admin", organization, org_role="owner"))
    assert (
        admin.post(matrix_url(organization), {"action": "create", "name": "Cutter", "source": "editor"}).status_code
        == 302
    )
    custom = organization.custom_roles.get(name="Cutter")
    assert custom.base_role == "editor"
    person = user("cutter", organization)
    WorkspaceMembership.objects.create(user=person, workspace=workspace, workspace_role="editor", custom_role=custom)
    post = Post.objects.create(workspace=workspace, author=person)
    client = browser(person)
    assert client.get(matrix_url(organization)).status_code == 403
    assert client.get(users_url(workspace)).status_code == 403

    payload = matrix_data(organization, [(str(custom.pk), "move_to_trash", False)])
    assert admin.post(matrix_url(organization), payload).status_code == 302
    with pytest.raises(PermissionDenied):
        trash_content(post, person)
    # The built-in editor is untouched by the custom role's change.
    assert builtin_permissions("editor", {})["move_to_trash"]
    payload = matrix_data(organization, [(str(custom.pk), "move_to_trash", True)])
    assert admin.post(matrix_url(organization), payload).status_code == 302
    trash_content(post, person)
    saved = PermissionChange.objects.filter(organization=organization, action="permissions_saved")
    assert saved.count() == 2
    assert saved.last().details == {str(custom.pk): {"move_to_trash": [False, True]}}


def test_fixed_cells_cannot_be_granted_through_the_matrix(organization, workspace):
    admin = browser(user("admin", organization, org_role="admin"))
    payload = matrix_data(organization)
    payload.update({"viewer.create_content": "on", "viewer.move_to_trash": "on", "editor.invite_workspace_users": "on"})
    assert admin.post(matrix_url(organization), payload).status_code == 302
    policy = RolePermissionPolicy.objects.filter(organization=organization).first()
    overrides = policy.overrides if policy else {}
    assert not builtin_permissions("viewer", overrides)["create_content"]
    assert not builtin_permissions("editor", overrides)["invite_workspace_users"]
    editor = user("editor", organization, workspace, "editor")
    assert browser(editor).get(users_url(workspace)).status_code == 403
    page = admin.get(matrix_url(organization)).content.decode()
    assert 'name="viewer.create_content"' in page and "(fixed)" in page


def test_client_cannot_assign_or_touch_admin_roles(organization, workspace):
    client_user = user("client", organization, workspace, "client")
    manager = user("manager", organization, workspace, "manager")
    member = user("member", organization, workspace)
    client = browser(client_user)
    page = client.get(users_url(workspace)).content.decode()
    assert 'value="manager"' not in page and 'value="owner"' not in page
    assert 'value="editor"' in page
    row = member.workspace_memberships.get()
    for role in ("manager", "owner"):
        assert (
            client.post(users_url(workspace), {"action": "change", "member": row.pk, "role": role}).status_code == 403
        )
        assert (
            client.post(
                users_url(workspace), {"action": "invite", "email": f"new-{role}@example.invalid", "role": role}
            ).status_code
            == 403
        )
    manager_row = manager.workspace_memberships.get()
    for action in ("change", "remove"):
        assert (
            client.post(
                users_url(workspace), {"action": action, "member": manager_row.pk, "role": "viewer"}
            ).status_code
            == 403
        )
    manager_row.refresh_from_db()
    assert manager_row.workspace_role == "manager"
    assert not Invitation.objects.filter(email__startswith="new-").exists()
    row.refresh_from_db()
    assert row.workspace_role == "viewer"
    # An organization admin may hand out the manager role.
    admin = browser(user("admin", organization, workspace, "viewer", org_role="admin"))
    assert (
        admin.post(users_url(workspace), {"action": "change", "member": row.pk, "role": "manager"}).status_code == 302
    )
    row.refresh_from_db()
    assert row.workspace_role == "manager"


def test_client_cannot_escalate_through_a_custom_role(organization, workspace):
    client_user = user("client", organization, workspace, "client")
    member = user("member", organization, workspace)
    row = member.workspace_memberships.get()
    admin_like = CustomRole.objects.create(organization=organization, name="Deputy", base_role="manager")
    settings_role = CustomRole.objects.create(
        organization=organization,
        name="Settings editor",
        base_role="editor",
        permissions={"create_posts": True, "manage_workspace_settings": True},
    )
    plain = CustomRole.objects.create(
        organization=organization, name="Cutter", base_role="editor", permissions={"create_posts": True}
    )
    client = browser(client_user)
    page = client.get(users_url(workspace)).content.decode()
    assert str(admin_like.pk) not in page and str(settings_role.pk) not in page and str(plain.pk) in page
    for custom in (admin_like, settings_role):
        change = {"action": "change", "member": row.pk, "role": custom.pk}
        assert client.post(users_url(workspace), change).status_code == 403
        invite = {"action": "invite", "email": f"x-{custom.name[:3]}@example.invalid", "role": custom.pk}
        assert client.post(users_url(workspace), invite).status_code == 403
    assert (
        client.post(users_url(workspace), {"action": "change", "member": row.pk, "role": plain.pk}).status_code == 302
    )
    row.refresh_from_db()
    assert row.custom_role_id == plain.pk and row.workspace_role == "editor"
    # Once the organization makes the assigned role an admin-like one, the client loses control over it.
    plain.permissions = {**plain.permissions, "manage_workspace_settings": True}
    plain.save()
    assert client.post(users_url(workspace), {"action": "remove", "member": row.pk}).status_code == 403
    assert WorkspaceMembership.objects.filter(pk=row.pk).exists()


def test_client_invitation_for_a_role_that_became_admin_like_is_refused_on_acceptance(organization, workspace):
    client = browser(user("client", organization, workspace, "client"))
    plain = CustomRole.objects.create(organization=organization, name="Cutter", base_role="editor", permissions={})
    invited = user("invitee", organization)
    invite = {"action": "invite", "email": invited.email, "role": plain.pk}
    assert client.post(users_url(workspace), invite).status_code == 302
    plain.permissions = {"manage_social_accounts": True}
    plain.save()
    with pytest.raises(ValueError, match="no longer available"):
        accept_invitation(Invitation.objects.get(email=invited.email), invited)
    assert not WorkspaceMembership.objects.filter(workspace=workspace, user=invited).exists()


def test_custom_client_role_cannot_manage_users(organization, workspace):
    custom = CustomRole.objects.create(
        organization=organization,
        name="Client deputy",
        base_role="client",
        permissions={"invite_workspace_users": True, "change_workspace_roles": True},
    )
    person = user("deputy", organization)
    WorkspaceMembership.objects.create(user=person, workspace=workspace, workspace_role="client", custom_role=custom)
    membership = effective_workspace_membership(person, workspace)
    assert not membership.effective_permissions["invite_workspace_users"]
    assert browser(person).get(users_url(workspace)).status_code == 403


def test_workspace_users_are_isolated_between_organizations(organization, workspace):
    foreign = Organization.objects.create(name="Other agency")
    foreign_space = Workspace.objects.create(organization=foreign, name="Foreign client")
    foreign_member = user("foreign-member", foreign, foreign_space, "editor")
    admin = browser(user("admin", organization, org_role="owner"))
    client = browser(user("client", organization, workspace, "client"))
    assert admin.get(users_url(foreign_space)).status_code == 404
    assert client.get(users_url(foreign_space)).status_code == 404
    row = foreign_member.workspace_memberships.get()
    for actor in (admin, client):
        assert actor.post(users_url(workspace), {"action": "remove", "member": row.pk}).status_code == 404
    foreign_role = CustomRole.objects.create(organization=foreign, name="Foreign", base_role="editor")
    member = user("member", organization, workspace)
    change = {"action": "change", "member": member.workspace_memberships.get().pk, "role": foreign_role.pk}
    assert admin.post(users_url(workspace), change).status_code == 422
    assert admin.post(matrix_url(foreign), {"action": "delete", "role": foreign_role.pk}).status_code == 403
    assert CustomRole.objects.filter(pk=foreign_role.pk).exists()
    assert WorkspaceMembership.objects.filter(pk=row.pk).exists()


def test_last_owners_are_kept(organization, workspace):
    from apps.members.services import update_member_org_role

    owner = user("owner", organization, workspace, "owner", org_role="owner")
    with pytest.raises(ValueError, match="last organization owner"):
        update_member_org_role(organization, owner.org_memberships.get(), "admin")
    admin = browser(user("admin", organization, org_role="admin"))
    row = owner.workspace_memberships.get()
    # The last workspace owner keeps the role, even against an organization admin.
    assert admin.post(users_url(workspace), {"action": "remove", "member": row.pk}).status_code == 422
    assert admin.post(users_url(workspace), {"action": "change", "member": row.pk, "role": "editor"}).status_code == 422
    assert WorkspaceMembership.objects.get(pk=row.pk).workspace_role == "owner"


def test_organization_member_changes_are_audited(organization, workspace):
    from apps.members.services import update_member_org_role, update_workspace_assignments

    owner = user("owner", organization, org_role="owner")
    person = user("person", organization, workspace, "viewer")
    update_member_org_role(organization, person.org_memberships.get(), "admin", caller=owner)
    update_workspace_assignments(
        organization, person, [{"workspace_id": str(workspace.pk), "role": "editor"}], inviter=owner
    )
    remove_member(organization, person.org_memberships.get(), owner)
    actions = list(
        PermissionChange.objects.filter(organization=organization, actor=owner)
        .order_by("created_at", "pk")
        .values_list("action", flat=True)
    )
    assert actions == ["org_role_changed", "workspace_assignments_changed", "org_member_removed"]
    page = browser(owner).get(matrix_url(organization)).content.decode()
    assert "User removed from organization" in page and owner.email in page


def test_api_key_cannot_bypass_the_matrix(organization, workspace):
    from apps.api.routers.content import _KeyMembership

    editor = user("editor", organization, workspace, "editor")
    admin = browser(user("admin", organization, org_role="admin"))
    payload = matrix_data(organization, [("editor", "move_to_trash", False), ("editor", "change_dates", False)])
    assert admin.post(matrix_url(organization), payload).status_code == 302
    key = _KeyMembership(
        effective_workspace_membership(editor, workspace), {"create_posts": True, "publish_directly": True}
    )
    assert not key.effective_permissions["move_to_trash"]
    assert not key.effective_permissions["change_dates"]


def test_client_api_key_keeps_role_actions_but_follows_the_matrix(organization, workspace):
    from apps.api.routers.content import _KeyMembership

    client_user = user("client", organization, workspace, "client")
    key = _KeyMembership(effective_workspace_membership(client_user, workspace), {})
    assert key.effective_permissions["move_stage"] and key.effective_permissions["create_content"]
    admin = browser(user("admin", organization, org_role="admin"))
    payload = matrix_data(organization, [("client", "move_stage", False)])
    assert admin.post(matrix_url(organization), payload).status_code == 302
    key = _KeyMembership(effective_workspace_membership(client_user, workspace), {})
    assert not key.effective_permissions["move_stage"] and key.effective_permissions["create_content"]
