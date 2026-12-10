"""Create independent calendar drag fixtures in the block project."""

import json
import os
import secrets
from datetime import UTC, datetime, time, timedelta

from allauth.account.models import EmailAddress
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.composer.models import PlatformPost
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.models import ManualPublication
from apps.jrc_production.services import create_content
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

assert os.environ["JRC_PROJECT"] == "jrc-p2b67"
tag = secrets.token_hex(6)
email = f"b67-{tag}@example.invalid"
password = secrets.token_urlsafe(24)
user = User.objects.create_user(email=email, password=password, name="Test Owner", tos_accepted_at=timezone.now())
EmailAddress.objects.create(user=user, email=email, verified=True, primary=True)
organization = Organization.objects.create(name=f"Calendar drag tests {tag}")
OrgMembership.objects.create(organization=organization, user=user, org_role="owner")

today = timezone.now().date()
first = (today + timedelta(days=32)).replace(day=1)
monday = first + timedelta(days=(-first.weekday()) % 7)
anchor_day = monday + timedelta(days=1)
other_day = monday + timedelta(days=2)
past_day = today.replace(day=1) - timedelta(days=14)
fixtures = {}
for width, accent in ((1440, "#BE185D"), (390, "#0F766E")):
    workspace = Workspace.objects.create(organization=organization, name=f"Test Studio {width}", primary_color=accent)
    WorkspaceMembership.objects.create(workspace=workspace, user=user, workspace_role="owner")
    youtube = create_manual_channel(workspace, "youtube", "Test YouTube")
    instagram = create_manual_channel(workspace, "instagram", "Test Instagram")

    def output(label, day, hour, minute, channel, *, published=False, studio=workspace):
        post = create_content(studio, f"TEST P2-B67 {label}", user, stage="editing", social_account_ids=[channel.pk])
        copy = post.platform_posts.get()
        at = datetime.combine(day, time(hour, minute), tzinfo=UTC)
        if published:
            PlatformPost.objects.filter(pk=copy.pk).update(status=PlatformPost.Status.PUBLISHED, published_at=at)
            ManualPublication.objects.create(platform_post=copy, published_by=user, published_at=at)
        else:
            PlatformPost.objects.filter(pk=copy.pk).update(proposed_publish_at=at)
        return {"id": str(copy.pk), "at": at.isoformat(timespec="minutes")[:16]}

    fixtures[width] = {
        "calendar": reverse("calendar:calendar", args=[workspace.pk]),
        "board": reverse("jrc_production:board") + f"?client={workspace.pk}",
        "anchor": output("Trail review", anchor_day, 10, 25, youtube),
        "other": output("Field notes", other_day, 11, 40, instagram),
        "late_week": output("Trail update", other_day + timedelta(days=1), 12, 35, youtube),
        "friday": output("Friday field notes", monday + timedelta(days=4), 11, 40, instagram),
        "saturday": output("Saturday route", monday + timedelta(days=5), 10, 25, youtube),
        "same_day": output("Weekend route", anchor_day, 9, 15, instagram),
        "reject_other": output("Morning guide", past_day, 9, 15, youtube),
        "reject_anchor": output("Packing list", past_day + timedelta(days=2), 10, 30, instagram, published=True),
    }

print(json.dumps({"email": email, "password": password, "cases": fixtures}))
