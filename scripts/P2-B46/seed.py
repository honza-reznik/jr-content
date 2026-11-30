"""Create an empty carousel for the interrupted-upload browser test."""

import json
import os
import secrets

from allauth.account.models import EmailAddress
from django.utils import timezone

from apps.accounts.models import User
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.services import create_content
from apps.jrc_video.services import sync_workspace
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

assert os.environ["JRC_PROJECT"] == "jrc-p2b46"
tag = secrets.token_hex(6)
email = f"p2b46-upload-{tag}@example.invalid"
password = secrets.token_urlsafe(24)
organization = Organization.objects.create(name=f"Upload recovery {tag}")
workspace = Workspace.objects.create(organization=organization, name="Upload recovery")
owner = User.objects.create_user(email=email, password=password, name="Test owner", tos_accepted_at=timezone.now())
EmailAddress.objects.create(user=owner, email=email, verified=True, primary=True)
OrgMembership.objects.create(organization=organization, user=owner, org_role="owner")
WorkspaceMembership.objects.create(workspace=workspace, user=owner, workspace_role="owner")
account = create_manual_channel(workspace, "instagram", "Test Instagram")
post = create_content(workspace, "Interrupted upload", owner, social_account_ids=[f"{account.pk}:story"])
output = post.platform_posts.get(output_format="story")
sync_workspace(workspace.pk)
print(
    json.dumps(
        {
            "email": email,
            "password": password,
            "workspace": str(workspace.pk),
            "post": str(post.pk),
            "output": str(output.pk),
        }
    )
)
