import json
from datetime import timedelta
from html.parser import HTMLParser
from unittest.mock import patch

import pytest
from allauth.account.models import EmailAddress
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.approvals.models import PostComment
from apps.calendar.drag import date_revision
from apps.calendar.models import QueueEntry
from apps.calendar.services import create_default_queue_and_slots
from apps.common.models import OutgoingEmail
from apps.composer.models import PlatformPost, Post
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.trash import manage_trash, trash_content
from apps.jrc_video.models import VideoSyncRequest
from apps.members.access import effective_workspace_membership
from apps.members.models import (
    CustomRole,
    Invitation,
    OrgMembership,
    PermissionChange,
    RolePermissionPolicy,
    WorkspaceMembership,
)
from apps.members.permission_management import member_role_revision
from apps.members.permission_policy import MATRIX_KEYS, builtin_permissions, custom_permissions
from apps.members.services import accept_invitation, create_invitation, remove_member, resend_invitation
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


def workspace_role_post(row, role):
    org_member = row.user.org_memberships.get(organization=row.workspace.organization)
    return {
        "action": "change",
        "member": row.pk,
        "role": role,
        "revision": member_role_revision(org_member, row.workspace, row),
    }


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


def test_permissions_matrix_has_no_empty_role_section_and_save_below_matrix(organization):
    owner_client = browser(user("layout-owner", organization, org_role="owner"))
    response = owner_client.get(matrix_url(organization))
    assert response.status_code == 200
    page = response.content.decode()
    assert "Manage roles" not in page
    assert page.index('aria-label="Role permissions matrix"') < page.index("Save permissions")
    assert 'class="permission-save-row"' in page
    assert "New role" in page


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
    page = admin.get(matrix_url(organization)).content.decode()
    assert 'id="new-role-dialog"' in page and '@click="$refs.newRole.showModal()"' in page
    assert page.index("Reset to default") < page.index("</table>")
    assert 'aria-label="Permissions"' not in page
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
            data = {**workspace_role_post(row, "manager"), "action": action}
            assert client.post(users_url(workspace), data).status_code == 403
    row = member.workspace_memberships.get(workspace=workspace)
    change = workspace_role_post(row, "editor")
    assert client.post(users_url(workspace), {**change, "role": "owner"}).status_code == 403
    assert client.post(users_url(workspace), {**change, "role": "admin"}).status_code == 403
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
    assert admin.post(users_url(workspace), workspace_role_post(row, custom.pk)).status_code == 302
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
    assert client.post(users_url(workspace), waiting).status_code == 403
    assert admin.post(users_url(workspace), waiting).status_code == 302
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
        assert client.post(users_url(workspace), workspace_role_post(row, role)).status_code == 403
        assert (
            client.post(
                users_url(workspace), {"action": "invite", "email": f"new-{role}@example.invalid", "role": role}
            ).status_code
            == 403
        )
    manager_row = manager.workspace_memberships.get()
    for action in ("change", "remove"):
        data = {**workspace_role_post(manager_row, "viewer"), "action": action}
        assert client.post(users_url(workspace), data).status_code == 403
    manager_row.refresh_from_db()
    assert manager_row.workspace_role == "manager"
    assert not Invitation.objects.filter(email__startswith="new-").exists()
    row.refresh_from_db()
    assert row.workspace_role == "viewer"
    # An organization admin may hand out the manager role.
    admin = browser(user("admin", organization, workspace, "viewer", org_role="admin"))
    assert admin.post(users_url(workspace), workspace_role_post(row, "manager")).status_code == 302
    row.refresh_from_db()
    assert row.workspace_role == "manager"


@pytest.mark.parametrize("extra_grant", ["manage_workspace_settings", "publish_directly", "purge_trash"])
def test_client_cannot_escalate_through_a_custom_role(organization, workspace, extra_grant):
    client_user = user("client", organization, workspace, "client")
    admin = browser(user("admin", organization, org_role="admin"))
    assert (
        admin.post(matrix_url(organization), matrix_data(organization, [("client", extra_grant, False)])).status_code
        == 302
    )
    member = user("member", organization, workspace)
    row = member.workspace_memberships.get()
    admin_like = CustomRole.objects.create(organization=organization, name="Deputy", base_role="manager")
    escalated = CustomRole.objects.create(
        organization=organization,
        name="Escalated editor",
        base_role="editor",
        permissions={extra_grant: True},
    )
    plain = CustomRole.objects.create(
        organization=organization, name="Cutter", base_role="editor", permissions={"view_analytics": True}
    )
    client = browser(client_user)
    page = client.get(users_url(workspace)).content.decode()
    assert str(admin_like.pk) not in page and str(escalated.pk) not in page and str(plain.pk) in page
    for custom in (admin_like, escalated):
        change = workspace_role_post(row, custom.pk)
        assert client.post(users_url(workspace), change).status_code == 403
        invite = {"action": "invite", "email": f"x-{custom.name[:3]}@example.invalid", "role": custom.pk}
        assert client.post(users_url(workspace), invite).status_code == 403
    assert client.post(users_url(workspace), workspace_role_post(row, plain.pk)).status_code == 302
    row.refresh_from_db()
    assert row.custom_role_id == plain.pk and row.workspace_role == "editor"
    plain.permissions = {**plain.permissions, extra_grant: True}
    plain.save()
    assert client.post(users_url(workspace), {"action": "remove", "member": row.pk}).status_code == 403
    assert WorkspaceMembership.objects.filter(pk=row.pk).exists()


@pytest.mark.parametrize("client_may_publish", [False, True])
def test_client_invitation_rechecks_changed_role_grants(organization, workspace, client_may_publish):
    if not client_may_publish:
        admin = browser(user("admin", organization, org_role="owner"))
        assert (
            admin.post(
                matrix_url(organization), matrix_data(organization, [("client", "publish_directly", False)])
            ).status_code
            == 302
        )
    client = browser(user("client", organization, workspace, "client"))
    plain = CustomRole.objects.create(organization=organization, name="Cutter", base_role="editor", permissions={})
    invited = user("invitee", organization)
    invite = {"action": "invite", "email": invited.email, "role": plain.pk}
    assert client.post(users_url(workspace), invite).status_code == 302
    plain.permissions = {"publish_directly": True}
    plain.save()
    invitation = Invitation.objects.get(email=invited.email)
    if client_may_publish:
        accept_invitation(invitation, invited)
        assert WorkspaceMembership.objects.get(workspace=workspace, user=invited).custom_role == plain
    else:
        with pytest.raises(ValueError, match="no longer available"):
            accept_invitation(invitation, invited)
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
    change = workspace_role_post(member.workspace_memberships.get(), foreign_role.pk)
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
    change = workspace_role_post(row, "editor")
    assert admin.post(users_url(workspace), change).status_code == 422
    assert WorkspaceMembership.objects.get(pk=row.pk).workspace_role == "owner"
    assert owner.org_memberships.get().org_role == "owner"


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


def test_client_api_key_requires_write_scope_and_follows_the_matrix(organization, workspace):
    from apps.api.routers.content import _KeyMembership

    client_user = user("client", organization, workspace, "client")
    membership = effective_workspace_membership(client_user, workspace)
    key = _KeyMembership(membership, {})
    assert not key.effective_permissions["move_stage"] and not key.effective_permissions["create_content"]
    key = _KeyMembership(membership, {"approve_posts": True})
    assert key.effective_permissions["move_stage"] and key.effective_permissions["create_content"]
    admin = browser(user("admin", organization, org_role="admin"))
    payload = matrix_data(organization, [("client", "move_stage", False)])
    assert admin.post(matrix_url(organization), payload).status_code == 302
    key = _KeyMembership(effective_workspace_membership(client_user, workspace), {"approve_posts": True})
    assert not key.effective_permissions["move_stage"] and key.effective_permissions["create_content"]


def test_last_workspace_owner_cannot_delete_their_account(organization, workspace):
    owner = user("workspace-owner", organization, workspace, "owner")
    client = browser(owner)
    settings_url = reverse("accounts:settings")
    response = client.post(settings_url, {"action": "delete_account"}, follow=True)
    assert response.redirect_chain == [(settings_url, 302)]
    assert b"The last workspace owner must keep their role." in response.content
    assert User.objects.filter(pk=owner.pk).exists()
    assert owner.workspace_memberships.filter(workspace=workspace, workspace_role="owner").exists()

    user("second-owner", organization, workspace, "owner")
    response = client.post(settings_url, {"action": "delete_account"})
    assert response.url == reverse("account_login")
    assert not User.objects.filter(pk=owner.pk).exists()


def test_deleting_custom_role_queues_each_transferred_workspace(
    organization, workspace, settings, django_capture_on_commit_callbacks
):
    admin = browser(user("admin", organization, org_role="admin"))
    second = Workspace.objects.create(organization=organization, name="Second workspace")
    custom = CustomRole.objects.create(organization=organization, name="Observer", base_role="viewer")
    members = [
        user(f"observer-{index}", organization, space) for index, space in enumerate([workspace, workspace, second])
    ]
    WorkspaceMembership.objects.filter(user__in=members).update(custom_role=custom)

    settings.JRC_FF_SYNC_ENABLED = True
    with patch("apps.jrc_video.services.try_sync_workspace") as sync, django_capture_on_commit_callbacks(execute=True):
        response = admin.post(
            matrix_url(organization), {"action": "delete", "role": custom.pk, "replacement": "editor"}
        )
        assert response.status_code == 302
    assert {call.args[0] for call in sync.call_args_list} == {workspace.pk, second.pk}
    assert sync.call_count == 2
    assert set(VideoSyncRequest.objects.values_list("workspace_id", flat=True)) == {workspace.pk, second.pk}
    assert WorkspaceMembership.objects.filter(user__in=members, workspace_role="editor", custom_role=None).count() == 3


def test_workspace_client_sees_generic_invitation_limit_across_workspaces(organization, workspace, settings):
    settings.INVITE_MAX_SENDS = 1
    other = Workspace.objects.create(organization=organization, name="Other workspace")
    actor = browser(user("client", organization, workspace, "client"))
    other_actor = browser(user("other-client", organization, other, "client"))
    email = "invitee@example.invalid"
    invite = {"action": "invite", "email": email, "role": "viewer"}
    assert other_actor.post(users_url(other), invite).status_code == 302
    response = actor.post(users_url(workspace), invite)
    assert response.status_code == 422
    assert b"This invitation cannot be sent right now." in response.content
    assert b"times about joining" not in response.content
    assert list(Invitation.objects.get(email=email).workspace_assignments) == [
        {"workspace_id": str(other.pk), "role": "viewer", "workspace_invite": True}
    ]


def test_resending_an_older_workspace_invitation_uses_the_shared_address_limit(organization, workspace, settings):
    settings.INVITE_MAX_SENDS = 3
    settings.INVITE_RESEND_COOLDOWN_SECONDS = 0
    other = Workspace.objects.create(organization=organization, name="Other workspace")
    third = Workspace.objects.create(organization=organization, name="Third workspace")
    person = user("admin", organization, org_role="admin")
    admin = browser(person)
    third_client = browser(user("third-client", organization, third, "client"))
    invitee = user("invitee", organization)
    invite = {"action": "invite", "email": invitee.email, "role": "viewer"}
    assert admin.post(users_url(workspace), invite).status_code == 302
    older = Invitation.objects.get(email=invite["email"])
    assert admin.post(users_url(other), invite).status_code == 302
    org_header = {"X-JRC-Organization-Id": str(organization.pk)}
    assert admin.post(reverse("members:resend_invite", args=[older.pk]), headers=org_header).status_code == 302

    older.refresh_from_db()
    assert older.send_count == 3
    response = third_client.post(users_url(third), invite)
    assert response.status_code == 422
    assert b"This invitation cannot be sent right now." in response.content
    accept_invitation(older, invitee)
    assert third_client.post(users_url(third), invite).status_code == 422
    assert Invitation.objects.filter(email=invite["email"]).count() == 2


def test_accepting_workspace_invitation_audits_an_existing_membership(organization, workspace):
    admin = browser(user("admin", organization, org_role="admin"))
    invitee = user("invitee", organization)
    invite = {"action": "invite", "email": invitee.email, "role": "viewer"}
    assert admin.post(users_url(workspace), invite).status_code == 302
    invitation = Invitation.objects.get(email=invitee.email)
    membership = WorkspaceMembership.objects.create(user=invitee, workspace=workspace, workspace_role="editor")

    accept_invitation(invitation, invitee)

    membership.refresh_from_db()
    assert membership.workspace_role == "editor"
    accepted = PermissionChange.objects.get(action="workspace_invite_accepted", workspace=workspace, actor=invitee)
    assert accepted.details == {"invitation": str(invitation.pk), "role": "editor", "membership_added": False}


def test_resending_and_revoking_a_workspace_invitation_audits_the_state(organization, workspace, settings):
    settings.INVITE_RESEND_COOLDOWN_SECONDS = 0
    person = user("admin", organization, org_role="admin")
    admin = browser(person)
    email = "invitee@example.invalid"
    assert admin.post(users_url(workspace), {"action": "invite", "email": email, "role": "viewer"}).status_code == 302
    invitation = Invitation.objects.get(email=email)
    token, expiry = invitation.token, invitation.expires_at
    other = Workspace.objects.create(organization=organization, name="Other")
    data = {"action": "resend", "invitation": invitation.pk}
    assert admin.post(users_url(other), data).status_code == 404
    assert admin.post(users_url(workspace), data).status_code == 302
    invitation.refresh_from_db()
    assert invitation.token != token
    resent = PermissionChange.objects.get(action="workspace_invite_resent", workspace=workspace, actor=person)
    assert resent.details == {
        "invitation": str(invitation.pk),
        "email": email,
        "before": {"expires_at": expiry.isoformat(), "send_count": 1},
        "after": {"expires_at": invitation.expires_at.isoformat(), "send_count": 2},
    }
    expiry = invitation.expires_at
    assert admin.post(users_url(workspace), {**data, "action": "revoke"}).status_code == 302
    invitation.refresh_from_db()
    assert invitation.is_expired
    revoked = PermissionChange.objects.get(action="workspace_invite_revoked", workspace=workspace, actor=person)
    assert revoked.details["before"]["expires_at"] == expiry.isoformat()
    assert revoked.details["after"]["expires_at"] == invitation.expires_at.isoformat()


def test_board_policy_queries_do_not_grow_with_number_of_cards(organization, workspace):
    actor = user("editor", organization, workspace, "editor")
    editor = browser(actor)
    board = reverse("jrc_production:board")
    RolePermissionPolicy.objects.create(organization=organization, overrides={"editor": {"move_to_trash": False}})
    Post.objects.create(workspace=workspace, author=actor, title="Card 1")

    def load_board(expected_cards):
        with CaptureQueriesContext(connection) as queries:
            response = editor.get(board, {"client": workspace.pk})
        assert response.status_code == 200
        assert sum(len(column["cards"]) for column in response.context["columns"]) == expected_cards
        return sum(RolePermissionPolicy._meta.db_table in query["sql"] for query in queries.captured_queries)

    one_card_queries = load_board(1)
    for index in range(2, 12):
        Post.objects.create(workspace=workspace, author=actor, title=f"Card {index}")
    assert load_board(11) == one_card_queries
    assert 1 <= one_card_queries <= 2


def test_composer_moves_output_to_trash_only_with_trash_permission(organization, workspace):
    actor = user("editor", organization, workspace, "editor")
    editor = browser(actor)
    post = Post.objects.create(workspace=workspace, author=actor)
    channel = create_manual_channel(workspace, "instagram", "Instagram")
    output = PlatformPost.objects.create(post=post, social_account=channel)
    delete = reverse("composer:post_delete", args=[workspace.pk, post.pk]) + f"?account={channel.pk}"
    policy = RolePermissionPolicy.objects.create(
        organization=organization, overrides={"editor": {"move_to_trash": False}}
    )
    assert editor.post(delete).status_code == 403
    assert PlatformPost.objects.filter(pk=output.pk).exists()
    policy.delete()
    assert editor.post(delete).status_code == 204
    assert PlatformPost.all_objects.get(pk=output.pk).trashed_at is not None


@pytest.mark.parametrize(
    ("route", "success_status"), [("approvals:request_changes", 204), ("composer:transition_platform_post", 200)]
)
def test_legacy_request_changes_does_not_require_approve_permission(organization, workspace, route, success_status):
    actor = user("manager", organization, workspace, "manager")
    manager = browser(actor)
    workspace.approval_workflow_mode = "required_internal"
    workspace.save(update_fields=["approval_workflow_mode"])
    post = Post.objects.create(workspace=workspace, author=actor)
    output = PlatformPost.objects.create(
        post=post, social_account=create_manual_channel(workspace, "instagram", "Instagram"), status="pending_review"
    )
    policy = RolePermissionPolicy.objects.create(
        organization=organization, overrides={"manager": {"approve_posts": True, "request_changes": False}}
    )
    args = [workspace.pk, post.pk] + ([output.pk] if route.startswith("composer") else [])
    url = reverse(route, args=args)
    payload = {"comment": "Please revise the caption", "target_status": "changes_requested"}
    assert manager.post(url, payload).status_code == 403
    policy.overrides = {"manager": {"approve_posts": False, "request_changes": True}}
    policy.save(update_fields=["overrides"])
    assert manager.post(url, payload).status_code == success_status
    output.refresh_from_db()
    assert output.status == "changes_requested"


def test_date_grant_is_checked_by_detail_calendar_publish_and_rest(organization, workspace):
    from apps.jrc_production.tests.test_review_import_unschedule import _api

    manager_user = user("manager", organization, workspace, "manager")
    manager = browser(manager_user)
    admin = browser(user("admin", organization, org_role="admin"))
    old = (timezone.now() + timedelta(days=4)).replace(second=0, microsecond=0)
    new = old + timedelta(days=1)
    post = Post.objects.create(workspace=workspace, author=manager_user, title="Scheduled", scheduled_at=old)
    draft = Post.objects.create(workspace=workspace, author=manager_user, title="Proposal")
    channel = create_manual_channel(workspace, "instagram", "Instagram")
    output = PlatformPost.objects.create(post=post, social_account=channel, status="scheduled", scheduled_at=old)
    proposed = PlatformPost.objects.create(post=draft, social_account=channel, proposed_publish_at=old)
    api = _api(workspace, [channel], manager_user)
    header = reverse("jrc_production:content_detail", args=[workspace.pk, draft.pk])
    publish = reverse("jrc_production:content_detail", args=[workspace.pk, post.pk]) + "?tab=publish"
    calendar = reverse("calendar:reschedule", args=[workspace.pk])
    header_data = {
        "action": "change_proposed_output_date",
        "platform_post": proposed.pk,
        "scheduled_at": new.strftime("%Y-%m-%dT%H:%M"),
        "from_header": "1",
        "date_revision": date_revision(proposed),
    }
    publish_data = {"platform_post": output.pk, "scheduled_at": new.strftime("%Y-%m-%dT%H:%M")}
    calendar_data = {"platform_post_id": output.pk, "new_datetime": new.isoformat(), "date_only": "1"}

    assert (
        admin.post(
            matrix_url(organization), matrix_data(organization, [("manager", "change_dates", False)])
        ).status_code
        == 302
    )
    assert manager.post(header, header_data).status_code == 403
    for action in ("set_date", "change_output_date"):
        assert manager.post(publish, dict(publish_data, action=action)).status_code == 403
    assert manager.post(calendar, calendar_data).status_code == 403
    assert manager.post(calendar, {**calendar_data, "date_only": "0"}).status_code == 403
    response = api.patch(f"/api/v1/posts/{post.pk}", {"scheduled_at": new.isoformat()}, content_type="application/json")
    assert response.status_code == 403 and "change_dates" in response.json()["detail"]
    proposed.refresh_from_db()
    output.refresh_from_db()
    assert proposed.proposed_publish_at == output.scheduled_at == old

    assert admin.post(matrix_url(organization), {"action": "reset", "role": "manager"}).status_code == 302
    assert manager.post(header, header_data).status_code == 302
    proposed.refresh_from_db()
    assert proposed.proposed_publish_at == new
    assert manager.post(calendar, calendar_data).status_code == 204
    assert manager.post(publish, dict(publish_data, action="change_output_date")).status_code == 302
    rest_date = new + timedelta(days=1)
    response = api.patch(
        f"/api/v1/posts/{post.pk}", {"scheduled_at": rest_date.isoformat()}, content_type="application/json"
    )
    assert response.status_code == 200
    output.refresh_from_db()
    assert output.scheduled_at == rest_date


def test_editor_without_planning_cannot_change_an_output_proposal_in_detail_or_rest(organization, workspace):
    from apps.jrc_production.tests.test_review_import_unschedule import _api

    editor = user("proposal-editor", organization, workspace, "editor")
    membership = effective_workspace_membership(editor, workspace)
    assert membership.effective_permissions["change_dates"] and not membership.effective_permissions["publish_directly"]
    channel = create_manual_channel(workspace, "instagram", "Instagram")
    post = Post.objects.create(workspace=workspace, author=editor)
    old = timezone.now() + timedelta(days=3)
    new = old + timedelta(days=1)
    output = PlatformPost.objects.create(post=post, social_account=channel, proposed_publish_at=old)
    detail = reverse("jrc_production:content_detail", args=[workspace.pk, post.pk])

    response = browser(editor).post(
        detail,
        {"action": "change_proposed_output_date", "platform_post": output.pk, "scheduled_at": new.isoformat()},
    )
    assert response.status_code == 403
    response = _api(workspace, [channel], editor).patch(
        f"/api/v1/posts/{post.pk}",
        {"proposed_publish_at": new.isoformat(), "output_id": str(output.pk)},
        content_type="application/json",
    )
    assert response.status_code == 403 and "change_dates" in response.json()["detail"]
    output.refresh_from_db()
    assert output.proposed_publish_at == old


def test_queue_cannot_move_scheduled_dates_without_the_date_grant(organization, workspace):
    actor = user("manager", organization, workspace, "manager")
    manager = browser(actor)
    channel = create_manual_channel(workspace, "instagram", "Instagram")
    queue = create_default_queue_and_slots(channel)
    times = [timezone.now() + timedelta(days=days) for days in (4, 5)]
    outputs, entries = [], []
    for index, when in enumerate(times):
        post = Post.objects.create(workspace=workspace, author=actor, scheduled_at=when)
        outputs.append(
            PlatformPost.objects.create(post=post, social_account=channel, scheduled_at=when, status="scheduled")
        )
        entries.append(QueueEntry.objects.create(post=post, queue=queue, assigned_slot_datetime=when, position=index))
    reorder = reverse("calendar:queue_reorder", args=[workspace.pk, queue.pk])
    payload = {"entry_ids": ",".join(str(row.pk) for row in reversed(entries))}
    policy = RolePermissionPolicy.objects.create(
        organization=organization, overrides={"manager": {"change_dates": False}}
    )
    assert manager.post(reorder, payload).status_code == 403
    for output, when in zip(outputs, times, strict=True):
        output.refresh_from_db()
        assert output.scheduled_at == when

    policy.delete()
    assert manager.post(reorder, payload).status_code == 200
    for output, when in zip(outputs, reversed(times), strict=True):
        output.refresh_from_db()
        assert output.scheduled_at == when


class RoleSelects(HTMLParser):
    def __init__(self, response, name="role"):
        super().__init__()
        self.name = name
        self.selects = []
        self.inside = False
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "select":
            self.inside = attrs.get("name") == self.name
            if self.inside:
                self.selects.append([])
        elif tag == "option" and self.inside and "disabled" not in attrs:
            self.selects[-1].append(attrs["value"])

    def handle_endtag(self, tag):
        if tag == "select":
            self.inside = False


def test_users_and_invite_share_one_role_select_per_form(organization, workspace):
    owner = user("owner", organization, org_role="owner")
    member = user("member", organization, workspace)
    custom = CustomRole.objects.create(organization=organization, name="Reviewer", base_role="editor")
    other_ws = Workspace.objects.create(organization=organization, name="Other workspace")
    other = user("other", organization, other_ws, "editor")
    client = browser(owner)
    client.get(users_url(workspace))
    expected = ["admin", *WorkspaceMembership.WorkspaceRole.values, str(custom.pk)]
    for url in (reverse("members:list"), users_url(workspace)):
        response = client.get(url)
        assert response.status_code == 200
        assert RoleSelects(response).selects == [expected, expected, ["", *expected]]
        assert b'name="org_role"' not in response.content
        assert b"Other workspace" in response.content
        assert member.email.encode() in response.content
        assert {row["member"].user_id for row in response.context["rows"]} == {owner.pk, member.pk}
        assert [row["member"].user_id for row in response.context["unassigned"]] == [other.pk]
        assert b"Add existing users" in response.content


def test_organization_users_invite_chooses_workspace_role(organization, workspace):
    owner = user("owner", organization, org_role="owner")
    admin = user("admin", organization, org_role="admin")
    other = Workspace.objects.create(organization=organization, name="Other workspace")
    custom = CustomRole.objects.create(organization=organization, name="Reviewer", base_role="editor")
    owner_client = browser(owner)
    organization_url = reverse("members:organization_users")
    workspace_page = owner_client.get(reverse("members:list"))
    assert workspace_page.context["workspace"] == workspace
    assert f'href="{organization_url}">Organization</a>'.encode() in workspace_page.content
    owner_page = owner_client.get(organization_url)
    assert owner_page.status_code == 200
    assert owner_page.context["workspace"] is None
    assert f'href="{organization_url}" aria-current="page">Organization</a>'.encode() in owner_page.content
    assert f'href="{users_url(workspace)}">{workspace.name}</a>'.encode() in owner_page.content
    assert owner_page.context["permissions"]["invite_workspace_users"]
    assert list(owner_page.context["invite_workspaces"]) == [workspace, other]
    assert b'name="workspace_id"' in owner_page.content
    assert b'name="role"' in owner_page.content
    assert b"Other workspace" in owner_page.content
    expected_roles = [*WorkspaceMembership.WorkspaceRole.values, str(custom.pk)]
    assert RoleSelects(owner_page).selects == [["admin", *expected_roles]]

    invite_data = {
        "action": "invite",
        "email": "reviewer@example.invalid",
        "organization_id": str(organization.pk),
        "workspace_id": str(other.pk),
        "role": str(custom.pk),
    }
    with patch("apps.members.services._send_invite_email", return_value=True):
        response = owner_client.post(reverse("members:invite"), invite_data)
    assert response.status_code == 302
    assert response.url == organization_url
    invitation = Invitation.objects.get(email=invite_data["email"])
    assert invitation.org_role == OrgMembership.OrgRole.MEMBER
    assert invitation.workspace_assignments == [
        {"workspace_id": str(other.pk), "role": "editor", "workspace_invite": True, "custom_role_id": str(custom.pk)}
    ]

    with patch("apps.members.services._send_invite_email", return_value=True):
        response = owner_client.post(
            reverse("members:invite"), {**invite_data, "email": "new-admin@example.invalid", "role": "admin"}
        )
    assert response.status_code == 302
    admin_invite = Invitation.objects.get(email="new-admin@example.invalid")
    assert admin_invite.org_role == OrgMembership.OrgRole.ADMIN
    assert admin_invite.origin_workspace == other
    assert admin_invite.workspace_assignments == []

    response = owner_client.get(organization_url)
    assert {item["invite"].email: item["role"] for item in response.context["pending"]} == {
        invite_data["email"]: "Reviewer",
        admin_invite.email: "Admin",
    }

    admin_client = browser(admin)
    admin_page = admin_client.get(organization_url)
    assert admin_page.status_code == 200
    assert RoleSelects(admin_page).selects == [expected_roles]
    assert (
        admin_client.post(
            reverse("members:invite"),
            {**invite_data, "email": "forbidden@example.invalid", "role": "admin"},
        ).status_code
        == 403
    )
    assert (
        admin_client.post(
            reverse("members:invite"),
            {
                **invite_data,
                "email": "foreign@example.invalid",
                "workspace_id": str(
                    Workspace.objects.create(organization=Organization.objects.create(name="Foreign")).pk
                ),
            },
        ).status_code
        == 422
    )


def test_organization_users_tab_requires_organization_admin(organization, workspace):
    organization_url = reverse("members:organization_users")
    admin = browser(user("admin", organization, org_role="admin"))
    client = browser(user("client", organization, workspace, "client"))
    assert f'href="{organization_url}"'.encode() in admin.get(users_url(workspace)).content
    client_page = client.get(users_url(workspace))
    assert client_page.status_code == 200
    assert f'href="{organization_url}"'.encode() not in client_page.content
    assert client.get(organization_url).status_code == 403


def test_organization_invite_keeps_dialog_open_with_validated_selection(organization, workspace, settings):
    settings.SIGNUP_MODE = "closed"
    owner = user("owner", organization, org_role="owner")
    member = user("member", organization, workspace)
    other = Workspace.objects.create(organization=organization, name="Other workspace")
    archived = Workspace.objects.create(organization=organization, name="Archived", is_archived=True)
    client = Client(enforce_csrf_checks=True)
    client.force_login(owner)
    page = client.get(reverse("members:organization_users"))
    assert list(page.context["invite_workspaces"]) == [workspace, other]
    data = {
        "action": "invite",
        "organization_id": organization.pk,
        "email": "stranger@example.invalid",
        "workspace_id": other.pk,
        "role": "editor",
    }
    url = reverse("members:invite")
    assert client.post(url, data).status_code == 403

    data["csrfmiddlewaretoken"] = page.cookies["csrftoken"].value
    response = client.post(url, data)
    assert response.status_code == 422
    assert b"Sign-up is closed" in response.content
    assert b'x-init="$el.showModal()"' in response.content
    assert f'<option value="{other.pk}" selected>'.encode() in response.content
    assert b'<option value="editor" selected>' in response.content
    assert b'<option value="viewer" selected>' not in response.content
    assert RoleSelects(response, "org_role").selects == [["admin", "member"]]

    for workspace_id in (str(archived.pk), "invalid", ""):
        response = client.post(url, {**data, "workspace_id": workspace_id})
        assert response.status_code == 422
        assert b"Choose an active workspace in this organization." in response.content

    response = client.post(url, {**data, "role": "invalid"})
    assert response.status_code == 422
    assert b'<option value="viewer" selected>' in response.content
    assert b'<option value="admin" selected>' not in response.content
    assert not Invitation.objects.exists()

    membership = OrgMembership.objects.get(organization=organization, user=member)
    response = client.post(
        reverse("members:update_role", args=[membership.pk]),
        {
            "organization_id": organization.pk,
            "org_role": "admin",
            "revision": member_role_revision(membership),
            "csrfmiddlewaretoken": data["csrfmiddlewaretoken"],
        },
    )
    assert response.status_code == 302
    membership.refresh_from_db()
    assert membership.org_role == OrgMembership.OrgRole.ADMIN


def test_add_existing_member_to_another_workspace(organization, workspace):
    source = Workspace.objects.create(organization=organization, name="Source workspace")
    member = user("member", organization, source, "viewer")
    target = member.org_memberships.get()
    custom = CustomRole.objects.create(organization=organization, name="Reviewer", base_role="editor")
    foreign = user("foreign", Organization.objects.create(name="Foreign"))
    url = users_url(workspace)
    data = {
        "action": "change",
        "member": target.pk,
        "org_only": "1",
        "role": str(custom.pk),
        "revision": member_role_revision(target, workspace),
    }

    client = browser(user("client", organization, workspace, "client"))
    page = client.get(url)
    assert b"Add existing users" not in page.content
    assert member.email.encode() not in page.content
    assert client.post(url, data).status_code == 403
    assert not member.workspace_memberships.filter(workspace=workspace).exists()

    admin = browser(user("admin", organization, org_role="admin"))
    assert admin.post(url, {**data, "member": foreign.org_memberships.get().pk}).status_code == 404
    assert admin.post(url, data).status_code == 302
    assert member.workspace_memberships.get(workspace=workspace).custom_role == custom
    assert member.workspace_memberships.get(workspace=source).workspace_role == "viewer"
    assert member.org_memberships.get().org_role == "member"
    assert admin.post(url, {**data, "role": "contributor"}).status_code == 409
    assert member.workspace_memberships.get(workspace=workspace).custom_role == custom


def test_admin_selection_preserves_other_workspace_roles(organization, workspace):
    owner = user("owner", organization, org_role="owner")
    member = user("member", organization, workspace, "editor")
    other_ws = Workspace.objects.create(organization=organization, name="Second workspace")
    custom = CustomRole.objects.create(organization=organization, name="Reviewer", base_role="client")
    other = WorkspaceMembership.objects.create(
        user=member, workspace=other_ws, workspace_role="client", custom_role=custom
    )
    target = WorkspaceMembership.objects.get(user=member, workspace=workspace)
    client = browser(owner)
    assert client.post(users_url(workspace), workspace_role_post(target, "admin")).status_code == 302
    assert OrgMembership.objects.get(user=member, organization=organization).org_role == "admin"
    assert effective_workspace_membership(member, other_ws).is_org_access
    target.refresh_from_db()
    assert target.workspace_role == "editor"
    assert client.post(users_url(workspace), workspace_role_post(target, str(custom.pk))).status_code == 302
    assert OrgMembership.objects.get(user=member, organization=organization).org_role == "member"
    target.refresh_from_db()
    other.refresh_from_db()
    assert target.custom_role_id == other.custom_role_id == custom.pk
    assert other.workspace_role == "client"


def test_existing_admin_without_workspace_row_can_be_demoted(organization, workspace):
    owner = user("owner", organization, org_role="owner")
    admin = user("admin", organization, org_role="admin")
    membership = admin.org_memberships.get()
    data = {
        "action": "change",
        "member": membership.pk,
        "org_only": "1",
        "role": "viewer",
        "revision": member_role_revision(membership, workspace),
    }
    assert browser(owner).post(users_url(workspace), data).status_code == 302
    assert admin.org_memberships.get().org_role == "member"
    assert admin.workspace_memberships.get(workspace=workspace).workspace_role == "viewer"


@pytest.mark.parametrize("with_workspace_role", [False, True])
def test_owner_can_change_another_organization_owner_to_admin(organization, workspace, with_workspace_role):
    owner = user("owner", organization, org_role="owner")
    target = user("other-owner", organization, workspace if with_workspace_role else None, "editor", org_role="owner")
    membership = target.org_memberships.get()
    if with_workspace_role:
        data = workspace_role_post(target.workspace_memberships.get(), "admin")
    else:
        data = {
            "action": "change",
            "role": "admin",
            "member": membership.pk,
            "org_only": "1",
            "revision": member_role_revision(membership, workspace),
        }

    assert browser(owner).post(users_url(workspace), data).status_code == 302
    membership.refresh_from_db()
    assert membership.org_role == "admin"
    assert owner.org_memberships.get().org_role == "owner"
    assert effective_workspace_membership(target, workspace).is_org_access
    change = PermissionChange.objects.get(action="org_role_changed", actor=owner)
    assert (change.details["before"], change.details["after"]) == ("owner", "admin")


def test_invite_admin_selects_org_role_and_requires_current_owner(organization, workspace):
    owner = user("owner", organization, org_role="owner")
    incoming = user("invitee", Organization.objects.create(name="Another organization"))
    other = Workspace.objects.create(organization=organization, name="Other workspace")
    url = users_url(workspace)
    owner_browser = browser(owner)
    with patch("apps.members.services._send_invite_email", return_value=True):
        response = owner_browser.post(url, {"action": "invite", "role": "admin", "email": incoming.email})
    assert response.status_code == 302
    invitation = Invitation.objects.get(email=incoming.email)
    assert invitation.org_role == "admin"
    assert invitation.origin_workspace_id == workspace.pk
    assert invitation.workspace_assignments == []
    assert incoming.email.encode() in owner_browser.get(url).content
    assert incoming.email.encode() not in owner_browser.get(users_url(other)).content
    assert owner_browser.post(users_url(other), {"action": "revoke", "invitation": invitation.pk}).status_code == 404
    scoped_client = browser(user("client", organization, workspace, "client"))
    assert incoming.email.encode() not in scoped_client.get(url).content
    assert scoped_client.post(url, {"action": "revoke", "invitation": invitation.pk}).status_code == 403

    invite_url = reverse("members:accept_invite", args=[invitation.token])
    browser_admin = browser(incoming)
    preview = browser_admin.get(invite_url)
    assert preview.context["ws_display"] == [{"name": workspace.name, "role": ""}]
    response = browser_admin.post(invite_url)
    assert response.status_code == 302
    assert response.url == reverse("calendar:calendar", args=[workspace.pk])
    assert incoming.org_memberships.get(organization=organization).org_role == "admin"
    assert effective_workspace_membership(incoming, workspace).is_org_access
    assert not incoming.workspace_memberships.exists()
    assert (
        browser_admin.post(url, {"action": "invite", "role": "admin", "email": "new@test.invalid"}).status_code == 403
    )
    assert not Invitation.objects.filter(email="new@test.invalid").exists()

    membership = incoming.org_memberships.get(organization=organization)
    change = {
        "action": "change",
        "member": membership.pk,
        "org_only": "1",
        "role": "client",
        "revision": member_role_revision(membership, other),
    }
    assert owner_browser.post(users_url(other), change).status_code == 302
    assert incoming.workspace_memberships.get().workspace_id == other.pk
    assert incoming.workspace_memberships.get().workspace_role == "client"
    assert effective_workspace_membership(incoming, workspace) is None


def test_admin_invitation_is_unique_across_workspaces_and_resends(organization, workspace):
    owner = user("owner", organization, org_role="owner")
    other = Workspace.objects.create(organization=organization, name="Other workspace")
    email = "invitee@example.invalid"
    client = browser(owner)
    with patch("apps.members.services._send_invite_email", return_value=True):
        assert (
            client.post(users_url(workspace), {"action": "invite", "role": "admin", "email": email}).status_code == 302
        )
    response = client.post(users_url(other), {"action": "invite", "role": "admin", "email": email.upper()})
    assert response.status_code == 422
    assert b"An invitation is already pending for this email." in response.content
    assert Invitation.objects.filter(organization=organization, email=email).count() == 1

    # An expired invitation predating the organization-wide guard cannot become a duplicate on resend.
    expired = Invitation.objects.create(
        organization=organization,
        invited_by=owner,
        email=email,
        org_role="admin",
        origin_workspace=other,
        expires_at=timezone.now() - timedelta(days=1),
    )
    with pytest.raises(ValueError, match="already pending"):
        resend_invitation(expired, actor=owner)
    expired.refresh_from_db()
    assert expired.is_expired


@pytest.mark.parametrize("first_role, second_role", [("admin", "viewer"), ("viewer", "admin")])
def test_admin_and_workspace_invites_conflict_in_the_same_workspace(organization, workspace, first_role, second_role):
    client = browser(user("owner", organization, org_role="owner"))
    email = "invitee@example.invalid"
    data = {"action": "invite", "email": email}
    with patch("apps.members.services._send_invite_email", return_value=True) as send_email:
        assert client.post(users_url(workspace), {**data, "role": first_role}).status_code == 302
        response = client.post(users_url(workspace), {**data, "role": second_role})
    assert response.status_code == 422
    assert b"An invitation is already pending for this email." in response.content
    assert Invitation.objects.filter(organization=organization, email=email).count() == 1
    send_email.assert_called_once()


def test_removing_member_revokes_unaccepted_invitations_in_that_organization(organization, workspace):
    owner = user("owner", organization, org_role="owner")
    foreign_org = Organization.objects.create(name="Foreign")
    invitee = user("invitee", foreign_org)
    alias = EmailAddress.objects.create(user=invitee, email="alias@example.invalid", verified=True)
    invited_email = "signup@example.invalid"
    other = Workspace.objects.create(organization=organization, name="Other workspace")
    expiry = timezone.now() + timedelta(days=1)

    with patch("apps.members.services._send_invite_email", return_value=True):
        first = create_invitation(
            organization, invited_email, "member", [{"role": "admin"}], owner, workspace=workspace
        )
    # Duplicates created before the scope change and a waiting workspace grant.
    remaining = [
        Invitation.objects.create(
            organization=organization,
            invited_by=owner,
            email=email,
            org_role=role,
            expires_at=expires_at,
            workspace_assignments=[{"workspace_id": str(other.pk), "role": "viewer"}],
        )
        for email, role, expires_at in [
            (invited_email, "admin", expiry),
            (alias.email.upper(), "member", expiry),
            (invitee.email, "member", timezone.now() - timedelta(days=1)),
        ]
    ]
    unrelated = Invitation.objects.create(organization=foreign_org, email=invitee.email, expires_at=expiry)
    queued = create_invitation(organization, invitee.email, "member", [{"role": "viewer"}], owner, workspace=workspace)
    delivery = OutgoingEmail.objects.get(callback_args__invitation_id=str(queued.pk))
    assert delivery.status == OutgoingEmail.Status.PENDING

    accept_invitation(first, invitee, require_email_match=False)
    remove_member(organization, invitee.org_memberships.get(organization=organization), owner)

    for invite in [queued, *remaining]:
        invite.refresh_from_db()
        assert invite.is_expired and invite.revoked_at is not None
        with pytest.raises(ValueError, match="expired"):
            accept_invitation(invite, invitee, require_email_match=False)
        with pytest.raises(ValueError, match="revoked"):
            resend_invitation(invite, actor=owner)
    first.refresh_from_db()
    unrelated.refresh_from_db()
    delivery.refresh_from_db()
    assert first.is_accepted and first.revoked_at is None
    assert not unrelated.is_expired
    assert delivery.status == OutgoingEmail.Status.FAILED
    assert not invitee.org_memberships.filter(organization=organization).exists()
    assert not invitee.workspace_memberships.exists()


def test_legacy_admin_invitation_preserves_existing_org_and_workspace_roles(organization, workspace):
    owner = user("owner", organization, org_role="owner")
    invitee = user("invitee", Organization.objects.create(name="Foreign"))
    other = Workspace.objects.create(organization=organization, name="Other workspace")
    assignments = [
        {"workspace_id": str(workspace.pk), "role": "viewer"},
        {"workspace_id": str(other.pk), "role": "editor"},
    ]
    with patch("apps.members.services._send_invite_email", return_value=True):
        invitation = create_invitation(organization, invitee.email, "admin", assignments, owner)
    OrgMembership.objects.create(organization=organization, user=invitee, org_role="member")
    existing = WorkspaceMembership.objects.create(user=invitee, workspace=workspace, workspace_role="contributor")

    assert accept_invitation(invitation, invitee).org_role == "member"
    existing.refresh_from_db()
    assert existing.workspace_role == "contributor"
    assert invitee.workspace_memberships.get(workspace=other).workspace_role == "editor"


def test_pending_admin_invitation_cannot_restore_revoked_admin_role(organization, workspace):
    owner = user("owner", organization, org_role="owner")
    invitee = user("incoming", Organization.objects.create(name="Another organization"))
    client = browser(owner)
    url = users_url(workspace)
    with patch("apps.members.services._send_invite_email", return_value=True):
        assert client.post(url, {"action": "invite", "role": "admin", "email": invitee.email}).status_code == 302
    invite = Invitation.objects.get(email=invitee.email)

    other = Workspace.objects.create(organization=organization, name="Other workspace")
    membership = OrgMembership.objects.create(organization=organization, user=invitee, org_role="admin")
    change = {
        "action": "change",
        "member": membership.pk,
        "org_only": "1",
        "role": "viewer",
        "revision": member_role_revision(membership, other),
    }
    assert client.post(users_url(other), change).status_code == 302

    response = browser(invitee).post(reverse("members:accept_invite", args=[invite.token]))
    assert b"This person already belongs to this organization." in response.content
    membership.refresh_from_db()
    invite.refresh_from_db()
    assert membership.org_role == "member"
    assert not invite.is_accepted
    assert not invitee.workspace_memberships.filter(workspace=workspace).exists()
    assert invitee.workspace_memberships.get(workspace=other).workspace_role == "viewer"


@pytest.mark.parametrize("organization_page", [False, True])
def test_orphaned_invitation_can_be_revoked_from_users_after_workspace_deletion(
    organization, workspace, organization_page
):
    owner = user("owner", organization, workspace, "owner", "owner")
    deleted_workspace = Workspace.objects.create(organization=organization, name="Removed workspace")
    invitation = Invitation.objects.create(
        organization=organization,
        email="orphan@example.invalid",
        org_role="admin",
        workspace_assignments=[{"workspace_id": str(deleted_workspace.pk), "role": "viewer"}],
        invited_by=owner,
        expires_at=timezone.now() + timedelta(days=7),
    )
    deleted_workspace.delete()

    client = browser(owner)
    if organization_page:
        response = client.get(reverse("members:organization_users"))
        revoke_url = reverse("members:revoke_invite", args=[invitation.pk])
    else:
        response = client.get(users_url(workspace))
        revoke_url = users_url(workspace)
    assert response.status_code == 200
    assert b"Workspace removed" in response.content
    assert invitation.email.encode() in response.content
    assert response.context["pending"][0]["orphaned"] is True
    assert (
        client.post(
            revoke_url, {"organization_id": organization.pk, "action": "revoke", "invitation": invitation.pk}
        ).status_code
        == 302
    )

    invitation.refresh_from_db()
    assert invitation.revoked_at is not None
    with pytest.raises(ValueError, match="expired"):
        accept_invitation(invitation, user("late-invitee", organization))
    with patch("apps.members.services._send_invite_email", return_value=True):
        replacement = browser(owner).post(
            users_url(workspace), {"action": "invite", "email": invitation.email, "role": "viewer"}
        )
    assert replacement.status_code == 302
    assert Invitation.objects.filter(email=invitation.email, revoked_at__isnull=True).count() == 1


def test_client_cannot_grant_admin_cross_workspace_or_post_without_csrf(organization, workspace):
    client_user = user("client", organization, workspace, "client")
    member = user("viewer", organization, workspace)
    other_ws = Workspace.objects.create(organization=organization, name="Hidden workspace")
    other = user("other", organization, other_ws)
    url = users_url(workspace)
    client = Client(enforce_csrf_checks=True)
    client.force_login(client_user)
    response = client.get(url)
    assert response.status_code == 200
    assert all("admin" not in choices for choices in RoleSelects(response).selects)
    assert b"Hidden workspace" not in response.content
    assert other.email.encode() not in response.content
    data = workspace_role_post(member.workspace_memberships.get(), "editor")
    assert client.post(url, data).status_code == 403
    token = response.cookies["csrftoken"].value
    assert client.post(url, {**data, "role": "admin"}, HTTP_X_CSRFTOKEN=token).status_code == 403
    invite = {"action": "invite", "role": "admin", "email": "forbidden@test.invalid"}
    assert client.post(url, invite, HTTP_X_CSRFTOKEN=token).status_code == 403
    assert client.post(users_url(other_ws), invite, HTTP_X_CSRFTOKEN=token).status_code == 404
    assert (
        client.post(url, {**data, "member": other.workspace_memberships.get().pk}, HTTP_X_CSRFTOKEN=token).status_code
        == 404
    )
    assert client.post(url, data, HTTP_X_CSRFTOKEN=token).status_code == 302
    assert member.workspace_memberships.get().workspace_role == "editor"
    assert not Invitation.objects.filter(email="forbidden@test.invalid").exists()


def role_change(page, person, role):
    row = next(row for row in page.context["rows"] + page.context["unassigned"] if row["member"].user_id == person.pk)
    return {
        "member": str(row["member"].pk),
        "role": role,
        "revision": row["revision"],
        "org_only": bool(page.context["workspace"] and row["org_only"]),
    }


def batch_roles(client, page, *changes):
    return client.post(
        page.request["PATH_INFO"],
        {
            "action": "save_roles",
            "organization_id": page.context["organization"].pk,
            "changes": json.dumps(changes),
        },
        HTTP_ACCEPT="application/json",
    )


@pytest.mark.parametrize("with_revision", [False, True])
def test_legacy_workspace_role_cannot_overwrite_bulk_save(organization, workspace, with_revision):
    owner = user("owner", organization, org_role="owner")
    person = user("target", organization, workspace)
    legacy_window, fresh_window = browser(owner), browser(owner)
    page = fresh_window.get(users_url(workspace))
    data = {"action": "change", "member": person.workspace_memberships.get().pk, "role": "contributor"}
    if with_revision:
        data["revision"] = role_change(page, person, "contributor")["revision"]

    assert batch_roles(fresh_window, page, role_change(page, person, "editor")).status_code == 200
    response = legacy_window.post(reverse("members:legacy_workspace_users", args=[workspace.pk]), data)
    assert response.status_code == 409
    assert b"Refresh the page" in response.content
    assert person.workspace_memberships.get().workspace_role == "editor"


@pytest.mark.parametrize("with_revision", [False, True])
def test_legacy_organization_role_cannot_overwrite_bulk_save(organization, with_revision):
    owner = user("owner", organization, org_role="owner")
    person = user("target", organization)
    legacy_window, fresh_window = browser(owner), browser(owner)
    page = fresh_window.get(reverse("members:organization_users"))
    data = {"org_role": "member", "organization_id": organization.pk}
    if with_revision:
        data["revision"] = role_change(page, person, "member")["revision"]

    assert batch_roles(fresh_window, page, role_change(page, person, "admin")).status_code == 200
    response = legacy_window.post(reverse("members:update_role", args=[person.org_memberships.get().pk]), data)
    assert response.status_code == 409
    assert b"Refresh the page" in response.content
    assert person.org_memberships.get().org_role == "admin"


def test_workspace_users_bulk_update_rejects_stale_rows_without_partial_writes(organization, workspace):
    admin = user("admin", organization, org_role="admin")
    first = user("first", organization, workspace)
    second = user("second", organization, workspace)
    first_ws, second_ws = first.workspace_memberships.get(), second.workspace_memberships.get()
    first_window, second_window = browser(admin), browser(admin)
    url = users_url(workspace)
    stale_page, fresh_page = first_window.get(url), second_window.get(url)

    response = batch_roles(second_window, fresh_page, role_change(fresh_page, second, "client"))
    assert response.status_code == 200 and response.json()["saved"]
    response = batch_roles(
        first_window,
        stale_page,
        role_change(stale_page, first, "editor"),
        role_change(stale_page, second, "contributor"),
    )
    assert response.status_code == 409
    assert "another window" in response.json()["error"]
    first_ws.refresh_from_db()
    second_ws.refresh_from_db()
    assert (first_ws.workspace_role, second_ws.workspace_role) == ("viewer", "client")
    assert PermissionChange.objects.filter(action="workspace_role_changed", workspace=workspace).count() == 1

    fresh_page = first_window.get(url)
    assert (
        batch_roles(
            first_window,
            fresh_page,
            role_change(fresh_page, first, "editor"),
            role_change(fresh_page, second, "contributor"),
        ).status_code
        == 200
    )
    first_ws.refresh_from_db()
    second_ws.refresh_from_db()
    assert (first_ws.workspace_role, second_ws.workspace_role) == ("editor", "contributor")


def test_bulk_workspace_roles_allow_owner_handoff_but_keep_last_owner(organization, workspace):
    actor = browser(user("org-owner", organization, org_role="owner"))
    current = user("current", organization, workspace, "owner")
    successor = user("successor", organization, workspace)
    page = actor.get(users_url(workspace))
    assert batch_roles(actor, page, role_change(page, current, "viewer")).status_code == 422
    assert (
        batch_roles(
            actor, page, role_change(page, current, "viewer"), role_change(page, successor, "owner")
        ).status_code
        == 200
    )
    assert current.workspace_memberships.get().workspace_role == "viewer"
    assert successor.workspace_memberships.get().workspace_role == "owner"


def test_bulk_workspace_roles_do_not_replace_an_assignment_added_in_another_tab(organization, workspace):
    actor = browser(user("org-owner", organization, org_role="owner"))
    person = user("unassigned", organization)
    page = actor.get(users_url(workspace))
    change = role_change(page, person, "contributor")
    assert change["org_only"]
    WorkspaceMembership.objects.create(user=person, workspace=workspace, workspace_role="editor")
    assert batch_roles(actor, page, change).status_code == 409
    assert person.workspace_memberships.get().workspace_role == "editor"


def test_organization_bulk_roles_use_hierarchy_and_reject_stale_rows(organization):
    owner = user("owner", organization, org_role="owner")
    admin = user("admin", organization, org_role="admin")
    first = user("first", organization)
    second = user("second", organization)
    client = browser(owner)
    admin_client = browser(admin)
    url = reverse("members:organization_users")
    page = client.get(url)
    old_page = client.get(url)
    assert (
        batch_roles(client, page, role_change(page, first, "admin"), role_change(page, second, "admin")).status_code
        == 200
    )
    assert first.org_memberships.get().org_role == second.org_memberships.get().org_role == "admin"
    assert batch_roles(client, old_page, role_change(old_page, first, "admin")).status_code == 409
    admin_page = admin_client.get(url)
    response = batch_roles(
        admin_client, admin_page, role_change(admin_page, first, "member"), role_change(admin_page, owner, "member")
    )
    assert response.status_code == 422
    assert first.org_memberships.get().org_role == "admin"
    assert owner.org_memberships.get().org_role == "owner"


@pytest.mark.parametrize(
    ("org_role", "role", "workspace_status", "org_status"),
    [
        ("owner", "viewer", 200, 200),
        ("admin", "viewer", 200, 200),
        ("member", "manager", 403, 403),
        ("member", "client", 200, 403),
        ("member", "viewer", 403, 403),
    ],
)
def test_settings_users_navigation_and_scope(organization, workspace, org_role, role, workspace_status, org_status):
    person = user("actor", organization, workspace, role, org_role=org_role)
    other = Workspace.objects.create(organization=organization, name="Other private workspace")
    other_member = user("private-person", organization, other)
    client = browser(person)
    workspace_url = users_url(workspace)
    org_url = reverse("members:organization_users")
    page = client.get(workspace_url)
    assert page.status_code == workspace_status
    assert client.get(org_url).status_code == org_status
    if workspace_status == 200:
        assert b'aria-current="page"' in page.content
        assert b"Save role" not in page.content
        assert page.content.count(b'form="user-roles" disabled') == 1
        legacy = client.get(reverse("members:legacy_workspace_users", args=[workspace.pk]))
        assert (legacy.status_code, legacy.url) == (302, workspace_url)
    if org_role == "member" and role == "client":
        assert client.get(users_url(other)).status_code == 404
        assert other_member.email.encode() not in page.content
        assert other.name.encode() not in page.content
        assert b'name="action" value="delete"' not in page.content
        assert workspace_url.encode() in client.get(reverse("accounts:settings")).content
    if org_status == 200:
        assert client.get(reverse("members:legacy_organization_users")).url == org_url
        assert client.get(reverse("members:legacy_list")).url == workspace_url


def test_client_bulk_roles_do_not_partly_save_for_a_protected_target(organization, workspace):
    scoped_client = browser(user("client", organization, workspace, "client"))
    other_client = browser(user("owner", organization, org_role="owner"))
    member = user("member", organization, workspace)
    manager = user("manager", organization, workspace, "manager")
    page = scoped_client.get(users_url(workspace))
    assert (
        batch_roles(
            scoped_client, page, role_change(page, member, "contributor"), role_change(page, manager, "viewer")
        ).status_code
        == 403
    )
    assert member.workspace_memberships.get().workspace_role == "viewer"
    page = scoped_client.get(users_url(workspace))
    assert batch_roles(scoped_client, page, role_change(page, member, "contributor")).status_code == 200
    assert member.workspace_memberships.get().workspace_role == "contributor"
    assert other_client.get(users_url(workspace)).status_code == 200


def test_organization_users_removal_preserves_other_memberships_and_authored_content(organization, workspace):
    actor = browser(user("owner", organization, org_role="owner"))
    person = user("author", organization, workspace, "editor")
    membership = person.org_memberships.get()
    other = Workspace.objects.create(organization=organization, name="Other studio")
    archived = Workspace.objects.create(organization=organization, name="Archive studio", is_archived=True)
    foreign = Organization.objects.create(name="Foreign org")
    foreign_ws = Workspace.objects.create(organization=foreign, name="Foreign workspace")
    OrgMembership.objects.create(organization=foreign, user=person)
    for item in (other, archived, foreign_ws):
        WorkspaceMembership.objects.create(workspace=item, user=person, workspace_role="editor")
    content = Post.objects.create(workspace=workspace, author=person, title="Retained content")
    comment = PostComment.objects.create(post=content, author=person, body="Retained comment")
    url = reverse("members:organization_users")
    page = actor.get(url)
    row = next(row for row in page.context["rows"] if row["member"].pk == membership.pk)
    assert row["workspaces"] == [workspace, other, archived]
    assert [item for _, item in row["removable_assignments"]] == [workspace, other]
    assert foreign_ws.name.encode() not in page.content

    data = {"organization_id": organization.pk}
    response = actor.post(
        url,
        {**data, "action": "remove_workspace", "assignment": person.workspace_memberships.get(workspace=workspace).pk},
    )
    assert response.status_code == 302
    assert OrgMembership.objects.filter(pk=membership.pk).exists()
    assert set(person.workspace_memberships.values_list("workspace_id", flat=True)) == {
        other.pk,
        archived.pk,
        foreign_ws.pk,
    }

    deletion = {**data, "action": "delete", "member": membership.pk, "revision": row["removal_revision"]}
    assert actor.post(url, deletion).status_code == 422
    page = actor.get(url)
    row = next(row for row in page.context["rows"] if row["member"].pk == membership.pk)
    assert actor.post(url, {**deletion, "revision": row["removal_revision"]}).status_code == 302
    assert list(person.org_memberships.values_list("organization_id", flat=True)) == [foreign.pk]
    assert list(person.workspace_memberships.values_list("workspace_id", flat=True)) == [foreign_ws.pk]
    assert Post.objects.filter(pk=content.pk, author=person).exists()
    assert PostComment.objects.filter(pk=comment.pk, author=person).exists()


def test_admin_cannot_delete_an_organization_owner_even_with_another_owner_present(organization, workspace):
    owner = user("owner", organization, org_role="owner")
    second_owner = user("second-owner", organization, org_role="owner")
    admin = user("admin", organization, org_role="admin")
    owner_row = owner.org_memberships.get()
    owner_client = browser(second_owner)
    admin_client = browser(admin)
    url = reverse("members:organization_users")
    row = next(row for row in owner_client.get(url).context["rows"] if row["member"].pk == owner_row.pk)
    assert not next(row for row in admin_client.get(url).context["rows"] if row["member"].pk == owner_row.pk)[
        "can_manage_org_user"
    ]
    data = {
        "organization_id": organization.pk,
        "action": "delete",
        "member": owner_row.pk,
        "revision": row["removal_revision"],
    }
    assert admin_client.post(url, data).status_code == 403
    assert admin_client.post(reverse("members:remove", args=[owner_row.pk]), data).status_code == 403
    assert OrgMembership.objects.filter(pk=owner_row.pk).exists()
