"""Create independent browser fixtures in the P2-B68 Docker project."""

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

assert os.environ["JRC_PROJECT"] == "jrc-p2b68"

tag = secrets.token_hex(6)
email = f"b68-{tag}@example.invalid"
password = secrets.token_urlsafe(24)
user = User.objects.create_user(
    email=email, password=password, name="Test owner", tos_accepted_at=timezone.now()
)
EmailAddress.objects.create(user=user, email=email, verified=True, primary=True)
organization = Organization.objects.create(name=f"Format settings tests {tag}")
OrgMembership.objects.create(organization=organization, user=user, org_role="owner")

channels = {}
for width in (1440, 390):
    workspace = Workspace.objects.create(
        organization=organization, name=f"TEST P2-B68 {width}", primary_color="#047857"
    )
    WorkspaceMembership.objects.create(
        workspace=workspace, user=user, workspace_role="owner"
    )
    channel = create_manual_channel(workspace, "custom", "TEST P2-B68 Channel")
    instagram = create_manual_channel(
        workspace,
        "instagram",
        "TEST P2-B68 Instagram",
        profile_url="https://example.invalid/ig",
    )
    change_channel_format(channel, "remove", "story")
    for number in range(1, 8):
        change_channel_format(
            channel,
            "add_custom",
            "",
            allows_images=False,
            name=f"Reference format {number}",
        )
    channels[width] = {
        tab: reverse(
            "jrc_channels:channel_settings", args=[workspace.pk, channel.pk, tab]
        )
        for tab in ("general", "formats", "colours")
    }
    for tab in ("general", "formats"):
        channels[width][f"instagram_{tab}"] = reverse(
            "jrc_channels:channel_settings", args=[workspace.pk, instagram.pk, tab]
        )
    channels[width]["workspace"] = reverse("workspaces:settings", args=[workspace.pk])
    channels[width]["profile"] = reverse("jrc_channels:profile", args=[workspace.pk])

print(json.dumps({"email": email, "password": password, "channels": channels}))
