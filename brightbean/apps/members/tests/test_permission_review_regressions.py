"""P2-B52: permission delegation, invitation lifecycle and functional ownership."""

# The pytest fixtures ``organization`` and ``workspace`` are imported from the sibling module.
# ruff: noqa: F401, F811

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone
from ninja.errors import HttpError

from apps.api.routers.content import StageMove, _KeyMembership, stage_move
from apps.composer.models import Post
from apps.jrc_production.trash import trash_content
from apps.members.access import effective_workspace_membership
from apps.members.models import CustomRole, Invitation, OrgMembership, PermissionChange, WorkspaceMembership
from apps.members.permission_management import (
    ensure_organization_owner_remains,
    ensure_workspace_owner_remains,
    may_assign,
)
from apps.members.permission_policy import fixed_permission
from apps.members.permissions import (
    can_change_dates,
    can_manage_trash,
    can_publish_directly,
    can_schedule,
    release_blocker,
)
from apps.members.services import accept_invitation, create_invitation, resend_invitation
from apps.members.tests.test_permission_manager import (
    browser,
    matrix_data,
    matrix_url,
    organization,
    user,
    users_url,
    workspace,
)

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("role", ["owner", "manager", "editor", "contributor", "client", "viewer"])
def test_client_cannot_delegate_administrative_grants_added_to_builtin(organization, workspace, role):
    actor = user("client", organization, workspace, "client")
    admin = browser(user("admin", organization, org_role="owner"))
    if role != "owner" and role != "client":
        assert (
            admin.post(
                matrix_url(organization),
                matrix_data(
                    organization,
                    [
                        (role, "manage_workspace_settings", True),
                        ("client", "manage_workspace_settings", False),
                    ],
                ),
            ).status_code
            == 302
        )
    else:
        assert (
            admin.post(
                matrix_url(organization),
                matrix_data(
                    organization,
                    [
                        ("client", "manage_workspace_settings", False),
                    ],
                ),
            ).status_code
            == 302
        )
    manager = effective_workspace_membership(actor, workspace)
    assert may_assign(manager, role) is (role == "client")
    if role != "client":
        target = user("target", organization, workspace, role)
        client = browser(actor)
        assert (
            client.post(
                users_url(workspace),
                {
                    "action": "remove",
                    "member": target.workspace_memberships.get().pk,
                },
            ).status_code
            == 403
        )


def test_builtin_invite_is_revalidated_after_matrix_change(organization, workspace):
    actor = user("client", organization, workspace, "client")
    invitee = user("invitee", organization)
    admin = browser(user("admin", organization, org_role="owner"))
    with patch("apps.members.services._send_invite_email", return_value=True):
        invitation = create_invitation(
            organization, invitee.email, "member", [{"role": "editor"}], actor, workspace=workspace
        )
    assert (
        admin.post(
            matrix_url(organization),
            matrix_data(
                organization,
                [
                    ("editor", "manage_workspace_settings", True),
                    ("client", "manage_workspace_settings", False),
                ],
            ),
        ).status_code
        == 302
    )
    with pytest.raises(ValueError, match="no longer available"):
        accept_invitation(invitation, invitee)
    assert not invitee.workspace_memberships.exists()
    invitation.refresh_from_db()
    assert invitation.accepted_at is None


def test_custom_viewer_fixed_permissions_match_real_actions(organization, workspace):
    admin = browser(user("admin", organization, org_role="owner"))
    viewer = user("viewer", organization, workspace, "viewer")
    role = CustomRole.objects.create(organization=organization, name="Observer", base_role="viewer")
    WorkspaceMembership.objects.filter(user=viewer, workspace=workspace).update(custom_role=role)
    keys = [
        "create_content",
        "approve_posts",
        "request_changes",
        "publish_directly",
        "mark_published",
        "change_dates",
        "move_to_trash",
        "restore_from_trash",
        "purge_trash",
    ]
    assert all(fixed_permission("viewer", key, custom=True) is False for key in keys)
    data = matrix_data(organization, [(str(role.pk), key, True) for key in keys])
    assert admin.post(matrix_url(organization), data).status_code == 302
    membership = effective_workspace_membership(viewer, workspace)
    assert not any(membership.effective_permissions[key] for key in keys)
    post = Post.objects.create(workspace=workspace, author=viewer)
    assert not can_schedule(membership)
    assert not can_publish_directly(membership)
    assert not can_change_dates(membership, post)
    assert not can_manage_trash(membership, post)
    with pytest.raises(PermissionDenied):
        trash_content(post, viewer)


@pytest.mark.parametrize(("plan", "mark"), [(True, False), (False, True)])
def test_client_manual_publication_and_scheduling_are_distinct(organization, workspace, plan, mark):
    actor = user("client", organization, workspace, "client")
    admin = browser(user("admin", organization, org_role="owner"))
    workspace.approval_workflow_mode = "required_internal_and_client"
    workspace.save(update_fields=["approval_workflow_mode"])
    data = matrix_data(organization, [("client", "publish_directly", plan), ("client", "mark_published", mark)])
    assert admin.post(matrix_url(organization), data).status_code == 302
    membership = effective_workspace_membership(actor, workspace)
    assert can_schedule(membership) is plan
    assert bool(release_blocker(workspace, "draft", membership)) is not plan
    assert can_publish_directly(membership) is mark


def test_api_action_grants_require_scope_and_current_role(organization, workspace):
    actor = user("client", organization, workspace, "client")
    membership = effective_workspace_membership(actor, workspace)
    for scopes in ({}, {"view_analytics": True}):
        key = _KeyMembership(membership, scopes)
        assert not any(
            key.effective_permissions.get(k)
            for k in (
                "create_content",
                "move_stage",
                "mark_published",
                "change_dates",
                "move_to_trash",
            )
        )
        with patch("apps.api.routers.content.enforce_http_rate_limits"), pytest.raises(HttpError) as exc:
            stage_move(
                SimpleNamespace(workspace_membership=key),
                workspace.pk,
                StageMove(stage="script", expected_stage="idea"),
            )
        assert exc.value.status_code == 403
    assert _KeyMembership(membership, {"approve_posts": True}).effective_permissions["move_stage"]
    assert not _KeyMembership(membership, {"approve_posts": True, "move_stage": False}).effective_permissions[
        "move_stage"
    ]
    assert not _KeyMembership(membership, {"approve_posts": True}).effective_permissions["mark_published"]
    admin = browser(user("admin", organization, org_role="owner"))
    assert (
        admin.post(matrix_url(organization), matrix_data(organization, [("client", "move_stage", False)])).status_code
        == 302
    )
    assert not _KeyMembership(
        effective_workspace_membership(actor, workspace), {"approve_posts": True}
    ).effective_permissions["move_stage"]


@pytest.mark.parametrize("with_workspace", [False, True])
def test_legacy_invitation_audits_creation_and_acceptance(organization, workspace, with_workspace):
    owner = user("owner", organization, org_role="owner")
    # The invitee must not already belong to this organization for a legacy invite.
    invitee = user("invitee", organization)
    OrgMembership.objects.filter(user=invitee, organization=organization).delete()
    assignments = [{"workspace_id": str(workspace.pk), "role": "editor"}] if with_workspace else []
    with patch("apps.members.services._send_invite_email", return_value=True):
        invitation = create_invitation(organization, invitee.email, "member", assignments, owner)
    accept_invitation(invitation, invitee)
    assert PermissionChange.objects.filter(organization=organization, actor=owner, action="org_invited").exists()
    assert PermissionChange.objects.filter(
        organization=organization, actor=invitee, action="org_invite_accepted"
    ).exists()
    if with_workspace:
        assert PermissionChange.objects.filter(workspace=workspace, action="workspace_invited").exists()
        assert PermissionChange.objects.filter(workspace=workspace, action="workspace_invite_accepted").exists()


@pytest.mark.parametrize("removed", [False, True])
def test_legacy_admin_invitation_fails_after_inviter_loses_owner_role(organization, workspace, removed):
    owner = user("owner", organization, org_role="owner")
    invitee = user("invitee", organization)
    OrgMembership.objects.filter(user=invitee, organization=organization).delete()
    with patch("apps.members.services._send_invite_email", return_value=True):
        invitation = create_invitation(organization, invitee.email, "admin", [], owner)
    membership = OrgMembership.objects.filter(user=owner, organization=organization)
    if removed:
        membership.delete()
    else:
        membership.update(org_role="admin")
    with pytest.raises(ValueError, match="no longer available"):
        accept_invitation(invitation, invitee)
    with pytest.raises(ValueError, match="no longer available"):
        resend_invitation(invitation, actor=owner)
    assert not OrgMembership.objects.filter(user=invitee, organization=organization).exists()


def test_implicit_org_access_is_visible_only_to_org_admin(organization, workspace):
    owner = user("implicit-owner", organization, org_role="owner")
    admin = user("implicit-admin", organization, org_role="admin")
    client = user("client", organization, workspace, "client")
    response = browser(owner).get(users_url(workspace))
    assert response.status_code == 200 and admin.email.encode() in response.content
    row = next(r for r in response.context["rows"] if r["member"].user_id == admin.pk)
    assert row["org_access"] and row["org_only"] and not row["protected"]
    response = browser(client).get(users_url(workspace))
    assert response.status_code == 200 and admin.email.encode() not in response.content
    assert owner.email.encode() not in response.content


def test_expired_invite_is_transferred_before_resend(organization, workspace, settings):
    settings.INVITE_RESEND_COOLDOWN_SECONDS = 0
    admin = user("admin", organization, org_role="owner")
    invitee = user("invitee", organization)
    role = CustomRole.objects.create(organization=organization, name="Temporary role", base_role="editor")
    with patch("apps.members.services._send_invite_email", return_value=True):
        invitation = create_invitation(
            organization, invitee.email, "member", [{"role": str(role.pk)}], admin, workspace=workspace
        )
    Invitation.objects.filter(pk=invitation.pk).update(expires_at=timezone.now() - timedelta(days=1))
    data = {"action": "delete", "role": str(role.pk)}
    client = browser(admin)
    assert client.post(matrix_url(organization), data).status_code == 422
    assert client.post(matrix_url(organization), {**data, "replacement": "viewer"}).status_code == 302
    invitation.refresh_from_db()
    assert invitation.workspace_assignments[0]["role"] == "viewer"
    assert "custom_role_id" not in invitation.workspace_assignments[0]
    with patch("apps.members.services._send_invite_email", return_value=True):
        resend_invitation(invitation, actor=admin)
    accept_invitation(invitation, invitee)
    assert invitee.workspace_memberships.get(workspace=workspace).workspace_role == "viewer"


def test_inactive_and_custom_nominal_owners_do_not_satisfy_owner_guard(organization, workspace):
    owner = user("owner", organization, workspace, "owner", org_role="owner")
    inactive = user("inactive", organization, workspace, "owner", org_role="owner")
    inactive.is_active = False
    inactive.save(update_fields=["is_active"])
    nominal = user("nominal", organization, workspace, "owner")
    custom = CustomRole.objects.create(organization=organization, name="Legacy owner", permissions={})
    WorkspaceMembership.objects.filter(user=nominal, workspace=workspace).update(custom_role=custom)
    with pytest.raises(ValidationError, match="last workspace owner"):
        ensure_workspace_owner_remains(owner.workspace_memberships.get())
    with pytest.raises(ValidationError, match="last organization owner"):
        ensure_organization_owner_remains(owner.org_memberships.get(), "last organization owner")
    admin = browser(user("admin", organization, org_role="admin"))
    assert (
        admin.post(
            users_url(workspace), {"action": "remove", "member": owner.workspace_memberships.get().pk}
        ).status_code
        == 422
    )
    user("backup-owner", organization, workspace, "owner", org_role="owner")
    ensure_workspace_owner_remains(owner.workspace_memberships.get())
    ensure_organization_owner_remains(owner.org_memberships.get(), "last organization owner")
