"""Seed the Users browser regression in the isolated P2-B65 project."""

import json
import os
import secrets

from allauth.account.models import EmailAddress
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

assert os.environ["JRC_PROJECT"] == "jrc-p2b65"
organization = Organization.objects.create(name="TEST P2-B65 Users regressions")
workspace = Workspace.objects.create(organization=organization, name="Users regressions")
password = secrets.token_urlsafe(24)
owner = User.objects.create_user(
    email=f"p2b65-{secrets.token_hex(8)}@example.invalid",
    password=password,
    name="Test Owner",
    tos_accepted_at=timezone.now(),
)
EmailAddress.objects.create(user=owner, email=owner.email, verified=True, primary=True)
OrgMembership.objects.create(organization=organization, user=owner, org_role="owner")
WorkspaceMembership.objects.create(workspace=workspace, user=owner, workspace_role="owner")
other_organization = Organization.objects.create(name="TEST P2-B65 Switch destination")
other_workspace = Workspace.objects.create(organization=other_organization, name="Switch destination")
OrgMembership.objects.create(organization=other_organization, user=owner, org_role="owner")
WorkspaceMembership.objects.create(workspace=other_workspace, user=owner, workspace_role="owner")

for name in ("Assigned Member", "Unassigned Member"):
    member = User.objects.create_user(email=f"p2b65-{secrets.token_hex(8)}@example.invalid", name=name)
    OrgMembership.objects.create(organization=organization, user=member)
    if name == "Assigned Member":
        WorkspaceMembership.objects.create(workspace=workspace, user=member, workspace_role="viewer")

print(
    json.dumps(
        {
            "email": owner.email,
            "password": password,
            "usersPath": reverse("members:workspace_users", args=[workspace.pk]),
            "otherOrganization": other_organization.name,
            "switchPath": reverse("organizations:switch"),
        }
    )
)
