"""Seed the two browser viewports with independent channels in the block's project."""

import json
import os
import secrets

from allauth.account.models import EmailAddress
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.jrc_channels.services import change_channel_format, create_manual_channel
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

assert os.environ["JRC_PROJECT"] == "jrc-p2b61"
tag = secrets.token_hex(6)
organization = Organization.objects.create(name=f"Format settings tests {tag}")
accounts = {}
for role in ("owner", "client"):
    email = f"b61-{role}-{tag}@example.invalid"
    password = secrets.token_urlsafe(24)
    user = User.objects.create_user(email=email, password=password, name=f"Test {role}", tos_accepted_at=timezone.now())
    EmailAddress.objects.create(user=user, email=email, verified=True, primary=True)
    OrgMembership.objects.create(
        organization=organization, user=user, org_role="owner" if role == "owner" else "member"
    )
    accounts[role] = (user, {"email": email, "password": password})

profiles = {}
draft_pages = {}
for width in (1440, 390):
    workspace = Workspace.objects.create(organization=organization, name=f"Formats {width}")
    for role, (user, _) in accounts.items():
        WorkspaceMembership.objects.create(workspace=workspace, user=user, workspace_role=role)
    account = create_manual_channel(workspace, "instagram", "Format settings")
    change_channel_format(account, "add_custom", "", allows_images=False, name="Original format")
    profiles[width] = reverse("jrc_channels:profile", args=[workspace.pk]) + f"#formats-{account.pk}"
    draft_pages[width] = reverse("jrc_production:new_content") + f"?client={workspace.pk}"

print(
    json.dumps(
        {
            "credentials": {role: credential for role, (_, credential) in accounts.items()},
            "profiles": profiles,
            "draftPages": draft_pages,
        }
    )
)
