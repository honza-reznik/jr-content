"""P2-B23: vymyšlená data pro trvalý test nástěnky v prohlížeči (scripts/board/browser.cjs).

Spouštět jen v ověřovacím Docker projektu jrc-<blok>, nikdy v jrc ani jrc-t:
  docker exec -i -e JRC_BOARD_PROJECT=jrc-<blok> jrc-<blok>-jrc-bb-web-1 python manage.py shell < scripts/board/seed.py
Smaže a znovu vytvoří jen vlastní organizaci „Board browser test“; vypíše JSON s přihlašovacími cookies rolí.
"""

import json
import os
from datetime import timedelta

from django.conf import settings
from django.test import Client
from django.utils import timezone

from apps.accounts.models import User
from apps.composer.models import PlatformPost, Post
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.models import PostProduction
from apps.jrc_production.services import create_content
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

project = os.environ.get("JRC_BOARD_PROJECT", "")
assert project.startswith("jrc-") and project != "jrc-t", "Only in an own verification project jrc-<block>."

ORG = "Board browser test"
for old in Organization.objects.filter(name=ORG):
    Post.all_objects.filter(workspace__organization=old).delete()
    Workspace.objects.filter(organization=old).delete()
    old.delete()
organization = Organization.objects.create(name=ORG)
workspace = Workspace.objects.create(
    organization=organization, name="Board test client", timezone="Europe/Prague",
    approval_workflow_mode="required_internal_and_client",
)
people = {}
for role in ("owner", "editor", "contributor", "viewer", "client"):
    email = f"board-{role}@example.invalid"
    User.objects.filter(email=email).delete()
    person = User.objects.create_user(email=email, password=None, name=f"Board {role}", tos_accepted_at=timezone.now())
    OrgMembership.objects.create(organization=organization, user=person, org_role="owner" if role == "owner" else "member")
    WorkspaceMembership.objects.create(workspace=workspace, user=person, workspace_role=role)
    person.last_workspace_id = workspace.pk
    person.save(update_fields=["last_workspace_id"])
    people[role] = person
owner = people["owner"]
# An empty board of a second client (review P2-B23): the first card arrives from the window without a reload.
empty = Workspace.objects.create(
    organization=organization, name="Empty board client", timezone="Europe/Prague", approval_workflow_mode="optional"
)
WorkspaceMembership.objects.create(workspace=empty, user=owner, workspace_role="owner")
create_manual_channel(empty, "instagram", "Empty Instagram")
instagram = create_manual_channel(workspace, "instagram", "Test Instagram")
youtube = create_manual_channel(workspace, "youtube", "Test YouTube")
forendors = create_manual_channel(workspace, "custom", "Forendors")

now = timezone.now()
plan = {
    "idea": ["Five studio rituals", "Morning routine", "Autumn colours", "Desk tour", "Q&A teaser", "Thank-you post",
             "Behind the lens", "Plant care tips"],
    "script": ["Three things I wish I knew", "Packing orders", "Studio playlist", "Old vs new logo", "Tea break talk",
               "Weekly recap"],
    "shooting": ["Product flat lay", "Workshop day", "Unboxing the kiln", "City walk", "Sketchbook flip"],
    "editing": ["Glaze test results", "Market day vlog", "Shop update", "Collab with Mia", "Making of the mug",
                "Customer stories"],
}
outputs = [
    [f"{instagram.pk}:short_form"],
    [f"{youtube.pk}:long_form", f"{youtube.pk}:short_form"],
    [f"{instagram.pk}:story", f"{instagram.pk}:post"],
    [],
    [f"{forendors.pk}:post", f"{instagram.pk}:short_form"],
]
index = 0
for stage, titles in plan.items():
    for title in titles:
        post = create_content(workspace, title, owner, social_account_ids=outputs[index % len(outputs)])
        PostProduction.objects.filter(post=post).update(stage=stage)
        if index % 4 == 0:
            Post.objects.filter(pk=post.pk).update(proposed_publish_at=now + timedelta(days=3 + index))
        index += 1
# Review: Honza's "Intro video FORE" waits for the team (JRC-6); one waits for the client.
for title, status in (("Intro video FORE", "pending_review"), ("Spring launch reel", "pending_review"),
                      ("Client pick: best of", "pending_client")):
    post = create_content(workspace, title, owner, social_account_ids=[f"{forendors.pk}:post"])
    PlatformPost.objects.filter(post=post).update(status=status)
for title in ("Approved reel", "Approved story"):
    post = create_content(workspace, title, owner, social_account_ids=[f"{instagram.pk}:short_form"])
    PlatformPost.objects.filter(post=post).update(status="approved")
post = create_content(workspace, "Planned teaser", owner, social_account_ids=[f"{instagram.pk}:post"])
PlatformPost.objects.filter(post=post).update(status="scheduled", scheduled_at=now + timedelta(days=5))
Post.objects.filter(pk=post.pk).update(scheduled_at=now + timedelta(days=5))
post = create_content(workspace, "Published hello", owner, social_account_ids=[f"{instagram.pk}:post"])
PlatformPost.objects.filter(post=post).update(status="published", published_at=now - timedelta(days=2))

sessions = {}
for role, person in people.items():
    client = Client()
    client.force_login(person)
    sessions[role] = client.cookies[settings.SESSION_COOKIE_NAME].value
print("BOARD_FIXTURE=" + json.dumps({
    "workspace": str(workspace.pk), "empty_workspace": str(empty.pk), "cookie": settings.SESSION_COOKIE_NAME, "sessions": sessions,
    "channels": {"instagram": str(instagram.pk), "youtube": str(youtube.pk), "forendors": str(forendors.pk)},
}))
