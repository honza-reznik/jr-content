"""P1-B29: one rule decides which workspaces a person is offered (P2-B30: owner/admin of the organization see all)."""

import pytest
from django.utils import timezone

from apps.accounts.models import User
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.members.services import member_workspaces
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

pytestmark = pytest.mark.django_db


def _user(email):
    return User.objects.create_user(email=email, password="testpass123", name=email, tos_accepted_at=timezone.now())


def test_only_member_non_archived_workspaces_of_the_organization():
    org, other = Organization.objects.create(name="A"), Organization.objects.create(name="B")
    user = _user("mw@example.com")
    # A regular organization member: the organization role adds no workspace (P2-B30 keeps this).
    OrgMembership.objects.create(user=user, organization=org, org_role="member")
    mine = Workspace.objects.create(organization=org, name="Mine")
    archived = Workspace.objects.create(organization=org, name="Archived", is_archived=True)
    not_member = Workspace.objects.create(organization=org, name="Not member")
    elsewhere = Workspace.objects.create(organization=other, name="Elsewhere")
    for ws in (mine, archived, elsewhere):
        WorkspaceMembership.objects.create(user=user, workspace=ws, workspace_role="owner")
    result = list(member_workspaces(user, org))
    assert result == [mine]
    assert not_member not in result and list(member_workspaces(user, other)) == [elsewhere]


def test_ordered_by_name_without_duplicates():
    org = Organization.objects.create(name="A")
    user = _user("mw2@example.com")
    for name in ("Zeta", "Alpha", "Mid"):
        WorkspaceMembership.objects.create(
            user=user, workspace=Workspace.objects.create(organization=org, name=name), workspace_role="editor"
        )
    assert [w.name for w in member_workspaces(user, org)] == ["Alpha", "Mid", "Zeta"]


def test_no_user_or_organization_gives_nothing():
    from django.contrib.auth.models import AnonymousUser

    org = Organization.objects.create(name="A")
    Workspace.objects.create(organization=org, name="W")
    assert not member_workspaces(None, org).exists()
    assert not member_workspaces(AnonymousUser(), org).exists()
    assert not member_workspaces(_user("mw3@example.com"), None).exists()


@pytest.mark.parametrize("org_role", ["owner", "admin"])
def test_organization_owner_and_admin_get_every_active_workspace_of_their_organization(org_role):
    """P2-B30 (JRC-55): full access without a membership row, never in another organization."""
    org, other = Organization.objects.create(name="A"), Organization.objects.create(name="B")
    user = _user(f"mw-{org_role}@example.com")
    OrgMembership.objects.create(user=user, organization=org, org_role=org_role)
    OrgMembership.objects.create(user=user, organization=other, org_role="member")
    alpha = Workspace.objects.create(organization=org, name="Alpha")
    beta = Workspace.objects.create(organization=org, name="Beta")
    Workspace.objects.create(organization=org, name="Archived", is_archived=True)
    Workspace.objects.create(organization=other, name="Elsewhere")
    assert list(member_workspaces(user, org)) == [alpha, beta]
    assert not member_workspaces(user, other).exists()
    assert not WorkspaceMembership.objects.filter(user=user).exists()


def test_sidebar_context_uses_the_same_rule(rf):
    from apps.common.context_processors import sidebar_context as sidebar

    org = Organization.objects.create(name="A")
    user = _user("mw4@example.com")
    OrgMembership.objects.create(user=user, organization=org, org_role="member")
    mine = Workspace.objects.create(organization=org, name="Mine")
    Workspace.objects.create(organization=org, name="Not mine")
    WorkspaceMembership.objects.create(user=user, workspace=mine, workspace_role="owner")
    request = rf.get("/")
    request.user, request.org = user, org
    assert sidebar(request)["sidebar_workspaces"] == [mine]
    OrgMembership.objects.filter(user=user).update(org_role="admin")
    assert [w.name for w in sidebar(request)["sidebar_workspaces"]] == ["Mine", "Not mine"]
