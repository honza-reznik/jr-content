# JR Content: přidáno 2026-11-25 (blok P2-B30), AGPL-3.0.
"""P2-B30: the organization owner/admin has full team access to every workspace (JRC-55) and may approve
the client's step on behalf of the client (JRC-52).

The role matrix: organization role (owner / admin / member) × with / without a membership row × own /
foreign organization, for the board, the detail, the approval and the API. A regular member without a
membership and anybody from another organization get 404, as before.
"""

import json

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.approvals.models import ApprovalAction, PostComment
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.models import PipelineStage
from apps.jrc_production.services import create_content, move_content, pipeline_stage, request_content_changes
from apps.members.access import (
    accessible_workspaces,
    effective_memberships,
    effective_workspace_membership,
    workspace_access_memberships,
)
from apps.members.models import PERMISSION_KEYS, OrgAccessMembership, OrgMembership, WorkspaceMembership
from apps.members.permissions import can_decide_at_step
from apps.members.services import default_workspace_membership
from apps.notifications.models import EventType, Notification
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

pytestmark = pytest.mark.django_db

TWO_STAGE = "required_internal_and_client"
SINGLE = "required_internal"


def make_user(email, name=""):
    return User.objects.create_user(
        email=email, password="x-pass-123", name=name or email.split("@")[0], tos_accepted_at=timezone.now()
    )


def login(user):
    client = Client()
    client.force_login(user)
    return client


def detail_url(post, tab=""):
    url = reverse("jrc_production:content_detail", kwargs={"workspace_id": post.workspace_id, "post_id": post.pk})
    return f"{url}?tab={tab}" if tab else url


@pytest.fixture
def org():
    return Organization.objects.create(name="Agency")


@pytest.fixture
def foreign_org():
    return Organization.objects.create(name="Other agency")


@pytest.fixture
def ella(org):
    return Workspace.objects.create(organization=org, name="Ella", approval_workflow_mode=TWO_STAGE)


@pytest.fixture
def bruno(org):
    return Workspace.objects.create(organization=org, name="Bruno", approval_workflow_mode="optional")


@pytest.fixture
def foreign(foreign_org):
    return Workspace.objects.create(organization=foreign_org, name="Foreign client", approval_workflow_mode="optional")


@pytest.fixture
def author(org, ella, bruno, foreign_org, foreign):
    person = make_user("author@example.invalid", "Ann Author")
    OrgMembership.objects.create(user=person, organization=org, org_role="member")
    OrgMembership.objects.create(user=person, organization=foreign_org, org_role="member")
    for workspace in (ella, bruno, foreign):
        WorkspaceMembership.objects.create(user=person, workspace=workspace, workspace_role="owner")
    return person


@pytest.fixture
def client_user(ella):
    person = make_user("client@example.invalid", "Cleo Client")
    OrgMembership.objects.create(user=person, organization=ella.organization, org_role="member")
    WorkspaceMembership.objects.create(user=person, workspace=ella, workspace_role="client")
    return person


@pytest.fixture
def posts(author, ella, bruno, foreign):
    result = {}
    for workspace in (ella, bruno, foreign):
        channel = create_manual_channel(workspace, "instagram", f"{workspace.name} IG")
        result[workspace.name] = create_content(
            workspace, f"{workspace.name} reel", author, social_account_ids=[channel.pk]
        )
    return result


def person(org, org_role, ella=None, ws_role=None, email=None):
    user = make_user(email or f"{org_role}-{ws_role or 'none'}@example.invalid", f"{org_role.title()} Person")
    OrgMembership.objects.create(user=user, organization=org, org_role=org_role)
    if ella is not None and ws_role:
        WorkspaceMembership.objects.create(user=user, workspace=ella, workspace_role=ws_role)
    return user


# ---- the one rule ---------------------------------------------------------------------------------


@pytest.mark.parametrize("org_role", ["owner", "admin"])
def test_owner_and_admin_get_owner_access_without_a_row(org, ella, foreign, org_role):
    user = person(org, org_role)
    access = effective_workspace_membership(user, ella)
    assert isinstance(access, OrgAccessMembership) and access.is_org_access
    assert access.workspace_role == "owner" and access.custom_role_id is None and access.pk is None
    assert access.real_membership is None and access.org_role == org_role
    assert all(access.effective_permissions[key] for key in PERMISSION_KEYS)
    assert effective_workspace_membership(user, ella.pk).workspace == ella
    # Never another organization, never a stored row.
    assert effective_workspace_membership(user, foreign) is None
    assert not WorkspaceMembership.objects.filter(user=user).exists()
    with pytest.raises(TypeError):
        access.save()
    with pytest.raises(TypeError):
        access.delete()
    assert not WorkspaceMembership.objects.filter(user=user).exists()


@pytest.mark.parametrize("ws_role", ["viewer", "client", "editor"])
def test_admin_with_a_lower_row_still_works_as_owner(org, ella, ws_role):
    user = person(org, "admin", ella, ws_role)
    access = effective_workspace_membership(user, ella)
    stored = WorkspaceMembership.objects.get(user=user, workspace=ella)
    assert access.is_org_access and access.workspace_role == "owner"
    assert access.real_membership == stored and access.pk == stored.pk and hash(access) == hash(stored)
    stored.refresh_from_db()
    assert stored.workspace_role == ws_role  # the row itself never changes


def test_member_gets_only_the_stored_row_and_nothing_else(org, ella, bruno):
    user = person(org, "member", ella, "editor")
    assert effective_workspace_membership(user, ella) == WorkspaceMembership.objects.get(user=user, workspace=ella)
    assert not effective_workspace_membership(user, ella).is_org_access
    assert effective_workspace_membership(user, bruno) is None
    assert list(accessible_workspaces(user)) == [ella]


def test_losing_the_role_or_the_organization_ends_the_access(org, ella):
    user = person(org, "admin")
    assert effective_workspace_membership(user, ella) is not None
    OrgMembership.objects.filter(user=user).update(org_role="member")
    assert effective_workspace_membership(user, ella) is None
    OrgMembership.objects.filter(user=user).update(org_role="owner")
    org.deleted_at = timezone.now()
    org.save(update_fields=["deleted_at"])
    assert effective_workspace_membership(user, ella) is None
    assert not accessible_workspaces(user).exists()


def test_batch_and_lists_follow_the_same_rule(org, ella, bruno, foreign):
    admin = person(org, "admin", ella, "viewer")
    found = effective_memberships(admin, [ella.pk, bruno.pk, foreign.pk])
    assert set(found) == {ella.pk, bruno.pk}
    assert all(m.is_org_access and m.workspace_role == "owner" for m in found.values())
    archived = Workspace.objects.create(organization=org, name="Old", is_archived=True)
    assert set(accessible_workspaces(admin)) == {ella, bruno}
    assert set(accessible_workspaces(admin, include_archived=True)) == {ella, bruno, archived}
    everyone = {m.user_id: m for m in workspace_access_memberships(bruno)}
    assert everyone[admin.pk].is_org_access and everyone[admin.pk].real_membership is None


def test_default_workspace_for_web_and_mcp(org, ella, bruno):
    admin = person(org, "admin")
    first = default_workspace_membership(admin)
    assert first.is_org_access and first.workspace == bruno  # by name, no stored membership
    admin.last_workspace_id = ella.id
    admin.save(update_fields=["last_workspace_id"])
    assert default_workspace_membership(admin).workspace == ella
    assert default_workspace_membership(admin, org).workspace == ella


# ---- the role matrix over HTTP ------------------------------------------------------------------


@pytest.mark.parametrize("org_role", ["owner", "admin", "member"])
@pytest.mark.parametrize("with_row", [True, False])
def test_matrix_board_detail_and_foreign_organization(org, posts, ella, foreign_org, org_role, with_row):
    user = person(org, org_role, ella, "editor" if with_row else None)
    OrgMembership.objects.create(user=user, organization=foreign_org, org_role=org_role)
    client = login(user)
    allowed = org_role in ("owner", "admin") or with_row
    ella_post, foreign_post = posts["Ella"], posts["Foreign client"]

    assert client.get(detail_url(ella_post)).status_code == (200 if allowed else 404)
    board = client.get(reverse("jrc_production:board"), {"client": ella.id})
    assert board.status_code == (200 if allowed else 404)
    if allowed:
        assert "Ella reel" in board.content.decode()
    assert client.get(reverse("calendar:calendar", kwargs={"workspace_id": ella.id})).status_code == (
        200 if allowed else 404
    )
    # The other organization: the same role there counts there (it is theirs), a member role gives nothing.
    foreign_allowed = org_role in ("owner", "admin")
    assert client.get(detail_url(foreign_post)).status_code == (200 if foreign_allowed else 404)
    # ...and here an admin of the other organization (who is no one in ours) stays a stranger.
    stranger = person(foreign_org, "owner", email=f"stranger-{org_role}-{with_row}@example.invalid")
    assert login(stranger).get(detail_url(ella_post)).status_code == 404
    assert login(stranger).get(reverse("jrc_production:board"), {"client": ella.id}).status_code == 404


@pytest.mark.parametrize("org_role", ["owner", "admin"])
def test_owner_and_admin_see_every_client_in_the_switcher_and_settings(org, ella, bruno, foreign, org_role):
    user = person(org, org_role)
    client = login(user)
    html = client.get(reverse("jrc_production:board"), {"client": bruno.id}).content.decode()
    assert "Bruno" in html and f"?client={ella.id}" in html and "Foreign client" not in html
    assert client.get(reverse("workspaces:settings", kwargs={"workspace_id": ella.id})).status_code == 200
    assert client.get(reverse("workspaces:settings", kwargs={"workspace_id": foreign.id})).status_code == 404


def test_admin_works_on_content_without_membership(org, posts, ella):
    admin = person(org, "admin")
    client = login(admin)
    post = posts["Ella"]
    rename = reverse("jrc_production:rename", kwargs={"workspace_id": ella.id, "post_id": post.pk})
    assert client.post(rename, {"title": "Admin title"}).status_code < 400
    post.refresh_from_db()
    assert post.title == "Admin title"
    # Team only comments are the team's: the admin reads and writes them.
    PostComment.objects.create(post=post, author=post.author, body="TEAM ONLY NOTE", visibility="internal")
    assert "TEAM ONLY NOTE" in client.get(detail_url(post, "discussion")).content.decode()
    assert not WorkspaceMembership.objects.filter(user=admin).exists()


def test_members_page_does_not_list_the_access_as_a_membership(org, ella):
    owner = person(org, "owner")
    admin = person(org, "admin")
    html = login(owner).get(reverse("members:list"), HTTP_X_JRC_ORGANIZATION_ID=str(org.pk)).content.decode()
    assert html.count('data-testid="member-org-access"') == 2
    row = html.split(f'id="member-{OrgMembership.objects.get(user=admin).pk}"', 1)[1].split(
        "<!-- Workspace Assignment", 1
    )[0]
    assert "Full access to every workspace of the organization (as admin)" in row
    assert "Ella" not in row  # no workspace badge: it is not a membership
    assert not WorkspaceMembership.objects.filter(user=admin).exists()


# ---- approval on behalf of the client (JRC-52) ------------------------------------------------------


def to_client_step(post, author):
    move_content(post, PipelineStage.REVIEW, author, expected_stage=pipeline_stage(post))
    move_content(post, PipelineStage.APPROVED, author, expected_stage=pipeline_stage(post))
    assert set(post.platform_posts.values_list("status", flat=True)) == {"pending_client"}


@pytest.mark.parametrize("org_role", ["owner", "admin"])
def test_owner_and_admin_approve_for_the_client_on_the_detail(org, posts, author, client_user, org_role):
    post = posts["Ella"]
    to_client_step(post, author)
    approver = person(org, org_role)
    client = login(approver)
    page = client.get(detail_url(post, "approval"))
    card = page.content.decode()
    panel = page.context["approval_panel"]
    assert "Approve on behalf of the client" in card and "Request changes</button>" not in card
    # P2-B49: the Approval tab decides per output; "Approve all" names the outputs it approves for the client.
    assert 'data-jrc-confirm="Approve the output waiting for your approval:' in card
    assert "you approve on behalf of the client" in card
    Notification.objects.all().delete()
    response = client.post(
        reverse("jrc_production:approval_decision", kwargs={"workspace_id": post.workspace_id, "post_id": post.pk}),
        {
            "decision": "approve",
            "platform_post": panel["output"].pk,
            "expected_status": "pending_client",
            "expected_revision": panel["revision"],
        },
        follow=True,
    )
    assert "Approved on behalf of the client:" in response.content.decode()
    assert set(post.platform_posts.values_list("status", flat=True)) == {"approved"}
    action = ApprovalAction.objects.filter(post=post, action="approved").latest("created_at")
    assert action.on_behalf_of_client and action.user == approver
    summary = f"Approved by {approver.display_name} on behalf of the client"
    assert action.summary() == summary
    assert summary in client.get(detail_url(post, "history")).content.decode()
    latest = client.get(detail_url(post, "approval")).content.decode()
    assert f"by {approver.display_name} on behalf of the client" in latest
    # Notifications as for the client's own approval: the author and the team hear about it.
    told = Notification.objects.filter(event_type=EventType.POST_APPROVED)
    assert set(told.values_list("user__email", flat=True)) == {"author@example.invalid"}
    assert "on behalf of the client" in told.get().body
    assert not Notification.objects.filter(user=client_user).exists()


def test_approval_for_the_client_in_bulk_on_the_board(org, author, ella, client_user):
    channel = create_manual_channel(ella, "custom", "Ella site")
    contents = [create_content(ella, f"Bulk {n}", author, social_account_ids=[channel.pk]) for n in range(3)]
    for post in contents:
        to_client_step(post, author)
    admin = person(org, "admin")
    response = login(admin).post(
        reverse("jrc_production:board_actions"),
        data=json.dumps(
            {"action": "approve", "items": [{"id": str(p.pk), "expected_stage": pipeline_stage(p)} for p in contents]}
        ),
        content_type="application/json",
    )
    results = response.json()["results"]
    assert all(r["ok"] and r["message"] == "Approved on behalf of the client." for r in results)
    assert ApprovalAction.objects.filter(post__in=contents, on_behalf_of_client=True, user=admin).count() == 3


def test_team_step_by_admin_is_not_on_behalf_and_mixed_bundle_is_recorded_per_copy(org, author, ella, client_user):
    post = create_content(ella, "Two outputs", author)
    for name in ("A", "B"):
        from apps.jrc_production.services import add_content_channel

        add_content_channel(post, create_manual_channel(ella, "custom", f"Site {name}").pk, author)
    admin = person(org, "admin")
    move_content(post, PipelineStage.REVIEW, author, expected_stage=pipeline_stage(post))
    first, second = list(post.platform_posts.order_by("pk"))
    from apps.approvals.services import approve_post

    approve_post(first, admin, ella)  # the team's step: pending_review -> pending_client
    assert not ApprovalAction.objects.get(post=post, platform_post=first, action="approved").on_behalf_of_client
    approve_post(post, admin, ella)  # one bundle: the client's step for the first, the team's for the second
    flags = dict(
        ApprovalAction.objects.filter(post=post, action="approved", user=admin)
        .exclude(platform_post=None)
        .order_by("created_at")
        .values_list("platform_post_id", "on_behalf_of_client")
    )
    assert flags == {first.pk: True, second.pk: False}


def test_mixed_bundle_announces_the_approval_for_the_client_and_asks_the_client(org, author, ella, client_user):
    """Review 2 (STŘEDNÍ): one decision approves a copy for the client and passes another to the client.

    The approval on behalf of the client is announced as the client's own (author and team, in-app and by
    e-mail when subscribed); the passed copy asks the client. Neither part swallows the other.
    """
    from django.core import mail
    from django.test import override_settings

    from apps.approvals.services import approve_post
    from apps.common.testing import run_email_queue
    from apps.jrc_production.services import add_content_channel
    from apps.notifications.models import Channel, NotificationPreference

    post = create_content(ella, "Mixed outputs", author)
    for name in ("A", "B"):
        add_content_channel(post, create_manual_channel(ella, "custom", f"Mixed {name}").pk, author)
    manager = person(org, "member", ella, "manager", email="mixed-manager@example.invalid")
    admin = person(org, "admin", email="mixed-admin@example.invalid")
    move_content(post, PipelineStage.REVIEW, author, expected_stage=pipeline_stage(post))
    first, second = list(post.platform_posts.order_by("pk"))
    approve_post(first, manager, ella)  # the team's step for the first copy only
    assert {pp.pk: pp.status for pp in post.platform_posts.all()} == {
        first.pk: "pending_client",
        second.pk: "pending_review",
    }
    Notification.objects.all().delete()
    NotificationPreference.objects.create(
        user=manager, event_type=EventType.POST_APPROVED, channel=Channel.EMAIL, is_enabled=True
    )

    with override_settings(APP_URL="http://127.0.0.1:13000"):
        approve_post(post, admin, ella)
        run_email_queue()

    assert {pp.pk: pp.status for pp in post.platform_posts.all()} == {first.pk: "approved", second.pk: "pending_client"}
    approved = Notification.objects.filter(event_type=EventType.POST_APPROVED)
    by = f"{admin.display_name} on behalf of the client"
    assert {n.user.email: (n.title, n.body) for n in approved} == {
        author.email: ("Post approved", f'Your post "Mixed outputs" was approved by {by}.'),
        manager.email: ("Approved on behalf of the client", f'{by} approved "Mixed outputs".'),
    }
    asked = Notification.objects.filter(event_type=EventType.CLIENT_APPROVAL_REQUESTED)
    assert set(asked.values_list("user__email", flat=True)) == {client_user.email}
    assert not approved.filter(user=client_user).exists()
    sent = [m for m in mail.outbox if m.to == [manager.email]]
    assert len(sent) == 1 and "on behalf of the client" in sent[0].subject + sent[0].body


@pytest.mark.parametrize("ws_role", ["owner", "manager", "editor"])
def test_nobody_else_approves_for_the_client(org, posts, author, client_user, ws_role):
    post = posts["Ella"]
    to_client_step(post, author)
    member = person(org, "member", post.workspace, ws_role)
    membership = effective_workspace_membership(member, post.workspace)
    assert not can_decide_at_step(membership, "pending_client", approving=True)
    response = login(member).post(
        reverse("jrc_production:approval_decision", kwargs={"workspace_id": post.workspace_id, "post_id": post.pk}),
        {
            "decision": "approve",
            "platform_post": post.platform_posts.get().pk,
            "expected_status": "pending_client",
            "expected_revision": "unavailable",
        },
    )
    assert response.status_code == 403
    assert set(post.platform_posts.values_list("status", flat=True)) == {"pending_client"}


def test_admin_does_not_request_changes_for_the_client_and_the_client_still_decides(org, posts, author, client_user):
    post = posts["Ella"]
    to_client_step(post, author)
    admin = person(org, "admin")
    from django.core.exceptions import PermissionDenied

    with pytest.raises(PermissionDenied):
        request_content_changes(post, admin, "Shorter, please", expected_stage="review")
    move_content(post, PipelineStage.APPROVED, client_user, expected_stage="review")
    action = ApprovalAction.objects.filter(post=post, action="approved").latest("created_at")
    assert action.user == client_user and not action.on_behalf_of_client
    assert action.summary() == "Approved by Cleo Client"


def test_single_stage_approval_by_admin_is_a_team_approval(org, bruno, author):
    bruno.approval_workflow_mode = SINGLE
    bruno.save(update_fields=["approval_workflow_mode"])
    post = create_content(bruno, "Single", author, social_account_ids=[create_manual_channel(bruno, "custom", "S").pk])
    move_content(post, PipelineStage.REVIEW, author, expected_stage=pipeline_stage(post))
    admin = person(org, "admin")
    move_content(post, PipelineStage.APPROVED, admin, expected_stage="review")
    action = ApprovalAction.objects.get(post=post, action="approved")
    assert not action.on_behalf_of_client and action.actor_role == "owner"


# ---- API keys and the agent API ------------------------------------------------------------------


def _key(workspace, issuer, permissions=None):
    from apps.api_keys import services as key_services

    channel = workspace.social_accounts.first() or create_manual_channel(workspace, "instagram", "Key channel")
    return key_services.issue_api_key(
        workspace=workspace,
        social_accounts=[channel],
        issued_by=issuer,
        name="p2b30",
        permissions=permissions or list(PERMISSION_KEYS),
    )


@pytest.mark.parametrize("org_role", ["owner", "admin"])
def test_api_key_of_owner_or_admin_works_without_membership_and_dies_with_the_role(org, posts, author, org_role):
    issuer = person(org, org_role)
    post = posts["Ella"]
    to_client_step(post, author)
    key = _key(post.workspace, issuer)
    api = Client(HTTP_AUTHORIZATION=f"Bearer {key.plaintext_token}")
    stage = api.get(f"/api/v1/posts/{post.pk}/stage", secure=True)
    assert stage.status_code == 200, stage.content
    assert "approved" in stage.json()["available_moves"]
    moved = api.post(
        f"/api/v1/posts/{post.pk}/stage",
        data=json.dumps({"stage": "approved", "expected_stage": "review"}),
        content_type="application/json",
        secure=True,
    )
    assert moved.status_code == 200, moved.content
    assert ApprovalAction.objects.filter(post=post, user=issuer, on_behalf_of_client=True).exists()
    # Demoted to a regular member: the key stops at once (no row in this workspace).
    OrgMembership.objects.filter(user=issuer, organization=org).update(org_role="member")
    assert api.get(f"/api/v1/posts/{post.pk}/stage", secure=True).status_code == 401


def test_api_key_cannot_be_issued_for_another_organization_or_by_a_member(org, ella, foreign, foreign_org):
    admin = person(org, "admin")
    with pytest.raises(ValueError):
        _key(foreign, admin)
    member = person(org, "member", email="plain-member@example.invalid")
    with pytest.raises(ValueError):
        _key(ella, member)
    foreign_admin = person(foreign_org, "admin", email="foreign-admin@example.invalid")
    with pytest.raises(ValueError):
        _key(ella, foreign_admin)


def test_oauth_mcp_actor_works_in_the_admins_default_workspace(org, ella, bruno):
    from apps.api.auth import OAuthMcpActor, _resolve_active_membership

    admin = person(org, "admin")
    membership = _resolve_active_membership(admin)
    assert membership.is_org_access and membership.workspace == bruno
    actor = OAuthMcpActor(user=admin, membership=membership)
    assert actor.workspace == bruno and actor.effective_permissions["approve_posts"]


# ---- FreeFrame: the admin is a project member of every workspace ------------------------------------


def _fake_freeframe():
    import uuid
    from unittest.mock import Mock

    service_id, project_id, accounts, members = str(uuid.uuid4()), str(uuid.uuid4()), {}, {}

    def request(method, path, payload=None):
        if path.startswith("/jrc-sync/projects/"):
            return {"id": project_id, "service_user_id": service_id}
        if path.startswith("/jrc-sync/accounts/"):
            return {"id": accounts.setdefault(path, str(uuid.uuid4()))}
        if method == "GET":
            return [{"user_id": key, "role": value} for key, value in members.items()]
        if method == "POST":
            members[payload["user_id"]] = payload["role"]
        if method == "DELETE":
            members.pop(path.rsplit("/", 1)[-1])

    api = Mock()
    api.request.side_effect = request
    api.members = members
    return api


@pytest.mark.parametrize("org_role", ["owner", "admin"])
@pytest.mark.parametrize("how", ["remove_member", "queryset_delete"])
def test_removing_a_freshly_loaded_owner_or_admin_revokes_freeframe(org, ella, bruno, settings, org_role, how):
    """Review P2-B30 (VYSOKÁ): a removed owner/admin without a WorkspaceMembership must leave FreeFrame.

    The row deleted is loaded fresh (no pre_save ever saw it), as the Members page and the admin do.
    """
    from unittest.mock import patch

    from apps.jrc_video.models import VideoAccount, VideoSyncRequest
    from apps.jrc_video.services import sync_workspace
    from apps.members.services import remove_member

    remover = person(org, "owner", email=f"remover-{org_role}-{how}@example.invalid")
    leaving = person(org, org_role, email=f"leaving-{org_role}-{how}@example.invalid")
    api = _fake_freeframe()
    sync_workspace(ella.pk, api=api)
    remote_id = str(VideoAccount.objects.get(user=leaving).ff_user_id)
    assert api.members[remote_id] == "editor"
    assert not WorkspaceMembership.objects.filter(user=leaving).exists()

    settings.JRC_FF_SYNC_ENABLED = True
    VideoSyncRequest.objects.all().delete()
    fresh = OrgMembership.objects.get(user=leaving, organization=org)
    with patch("apps.jrc_video.services.try_sync_workspace"):
        if how == "remove_member":
            remove_member(org, fresh, removed_by=remover)
        else:
            OrgMembership.objects.filter(pk=fresh.pk).delete()
    assert set(VideoSyncRequest.objects.values_list("workspace_id", flat=True)) == {ella.pk, bruno.pk}

    settings.JRC_FF_SYNC_ENABLED = False
    sync_workspace(ella.pk, api=api)
    assert remote_id not in api.members
    assert effective_workspace_membership(leaving, ella) is None


@pytest.mark.parametrize("org_role", ["owner", "admin"])
def test_demoting_a_freshly_loaded_owner_or_admin_revokes_freeframe(org, ella, settings, org_role):
    from unittest.mock import patch

    from apps.jrc_video.models import VideoAccount, VideoSyncRequest
    from apps.jrc_video.services import sync_workspace
    from apps.members.services import update_member_org_role

    caller = person(org, "owner", email=f"caller-{org_role}@example.invalid")
    leaving = person(org, org_role, email=f"demoted-{org_role}@example.invalid")
    api = _fake_freeframe()
    sync_workspace(ella.pk, api=api)
    remote_id = str(VideoAccount.objects.get(user=leaving).ff_user_id)
    settings.JRC_FF_SYNC_ENABLED = True
    VideoSyncRequest.objects.all().delete()
    with patch("apps.jrc_video.services.try_sync_workspace"):
        update_member_org_role(org, OrgMembership.objects.get(user=leaving, organization=org), "member", caller=caller)
    assert VideoSyncRequest.objects.filter(workspace=ella).exists()
    settings.JRC_FF_SYNC_ENABLED = False
    sync_workspace(ella.pk, api=api)
    assert remote_id not in api.members


def test_freeframe_sync_adds_the_admin_and_role_changes_queue_the_workspaces(org, ella, bruno, settings):
    import uuid
    from unittest.mock import Mock

    from apps.jrc_video.models import VideoAccount, VideoProject, VideoSyncRequest
    from apps.jrc_video.services import sync_workspace

    service_id, project_id, accounts, members = str(uuid.uuid4()), str(uuid.uuid4()), {}, {}

    def request(method, path, payload=None):
        if path.startswith("/jrc-sync/projects/"):
            return {"id": project_id, "service_user_id": service_id}
        if path.startswith("/jrc-sync/accounts/"):
            return {"id": accounts.setdefault(path, str(uuid.uuid4()))}
        if method == "GET":
            return [{"user_id": key, "role": value} for key, value in members.items()]
        if method == "POST":
            members[payload["user_id"]] = payload["role"]
        if method == "DELETE":
            members.pop(path.rsplit("/", 1)[-1])

    api = Mock()
    api.request.side_effect = request
    admin = person(org, "admin")
    sync_workspace(ella.pk, api=api)
    assert members == {str(VideoAccount.objects.get(user=admin).ff_user_id): "editor"}
    # A role change queues a new synchronization of every workspace of the organization.
    settings.JRC_FF_SYNC_ENABLED = True
    VideoProject.objects.get_or_create(
        workspace=bruno, defaults={"ff_project_id": uuid.uuid4(), "synced_at": timezone.now()}
    )
    VideoSyncRequest.objects.all().delete()
    from unittest.mock import patch

    from django.db import transaction

    with patch("apps.jrc_video.services.try_sync_workspace"), transaction.atomic():
        membership = OrgMembership.objects.get(user=admin)
        membership.org_role = "member"
        membership.save()
    assert set(VideoSyncRequest.objects.values_list("workspace_id", flat=True)) == {ella.pk, bruno.pk}
    settings.JRC_FF_SYNC_ENABLED = False
    sync_workspace(ella.pk, api=api)
    assert members == {}


def test_video_access_check_follows_the_rule(org, ella, foreign):
    import uuid

    from apps.jrc_video.models import VideoProject
    from apps.jrc_video.views import has_video_access

    project = VideoProject.objects.create(workspace=ella, ff_project_id=uuid.uuid4(), synced_at=timezone.now())
    foreign_project = VideoProject.objects.create(
        workspace=foreign, ff_project_id=uuid.uuid4(), synced_at=timezone.now()
    )
    admin = person(org, "admin")
    member = person(org, "member", email="m@example.invalid")
    assert has_video_access(admin, f"/projects/{project.ff_project_id}")
    assert not has_video_access(admin, f"/projects/{foreign_project.ff_project_id}")
    assert not has_video_access(member, f"/projects/{project.ff_project_id}")
