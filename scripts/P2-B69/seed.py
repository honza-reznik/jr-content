"""Create independent fixtures for both formats table viewports in the block project."""

import json
import os
import secrets
from datetime import timedelta

from allauth.account.models import EmailAddress
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.composer.models import PlatformPost
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.services import create_content
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

assert os.environ["JRC_PROJECT"] == "jrc-p2b69"
tag = secrets.token_hex(6)
email = f"b69-{tag}@example.invalid"
password = secrets.token_urlsafe(24)
user = User.objects.create_user(email=email, password=password, name="Test Owner", tos_accepted_at=timezone.now())
EmailAddress.objects.create(user=user, email=email, verified=True, primary=True)
organization = Organization.objects.create(name=f"Format table tests {tag}")
OrgMembership.objects.create(organization=organization, user=user, org_role="owner")

fixtures = {}
for width, accent in ((1440, "#BE185D"), (390, "#0F766E")):
    workspace = Workspace.objects.create(organization=organization, name=f"Test Studio {width}", primary_color=accent)
    WorkspaceMembership.objects.create(workspace=workspace, user=user, workspace_role="owner")
    youtube = create_manual_channel(workspace, "youtube", "Test YouTube")
    instagram = create_manual_channel(workspace, "instagram", "Studio A")
    second_instagram = create_manual_channel(workspace, "instagram", "Studio B")
    post = create_content(
        workspace,
        "TEST P2-B69 Format table",
        user,
        stage="editing",
        social_account_ids=[youtube.pk, instagram.pk, second_instagram.pk],
    )
    saved = post.platform_posts.get(social_account=youtube)
    target = post.platform_posts.get(social_account=instagram)
    PlatformPost.objects.filter(pk=saved.pk).update(proposed_publish_at=timezone.now() + timedelta(days=6))
    fixtures[width] = {
        "detail": reverse("jrc_production:content_detail", args=[workspace.pk, post.pk]),
        "board": reverse("jrc_production:board") + f"?client={workspace.pk}",
        "target": str(target.pk),
    }

tomorrow = timezone.now() + timedelta(days=1)
print(
    json.dumps(
        {
            "email": email,
            "password": password,
            "cases": fixtures,
            "date": tomorrow.strftime("%Y-%m-%dT15:22"),
            "changed_date": (tomorrow + timedelta(days=1)).strftime("%Y-%m-%dT12:05"),
        }
    )
)
