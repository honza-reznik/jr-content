"""Pouze v manage.py shell projektu jrc-p2b26; vytvoří vymyšlená data pro Chromium."""
import json
import secrets

from django.conf import settings
from django.contrib.sessions.backends.db import SessionStore
from django.utils import timezone

from apps.accounts.models import User
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.services import add_content_channel, create_content
from apps.jrc_texts.services import save_caption
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

assert settings.JRC_PROJECT == "jrc-p2b26"
user = User.objects.create_user(email=f"b26-{secrets.token_hex(4)}@example.invalid", password=secrets.token_urlsafe(24), tos_accepted_at=timezone.now())
organization = Organization.objects.create(name="B26 Test")
OrgMembership.objects.create(organization=organization, user=user, org_role="owner")
workspace = Workspace.objects.create(organization=organization, name="B26 · Testovací klient", approval_workflow_mode="optional")
WorkspaceMembership.objects.create(workspace=workspace, user=user, workspace_role="owner")
channel = create_manual_channel(workspace, "instagram", "Instagram · Dlouhý testovací název kanálu")
posts = []
for device in ["desktop", "mobile"]:
    post = create_content(workspace, f"Výstupy · {device}", user, social_account_ids=[channel.pk])
    output = post.platform_posts.get()
    save_caption(post.pk, output.pk, user, "Saved caption for restore")
    sibling = add_content_channel(post, channel.pk, user, "story")
    posts.append({"post": str(post.pk), "output": str(output.pk), "sibling": str(sibling.pk)})
session = SessionStore()
session["_auth_user_id"] = str(user.pk)
session["_auth_user_backend"] = "django.contrib.auth.backends.ModelBackend"
session["_auth_user_hash"] = user.get_session_auth_hash()
session.save()
print(json.dumps({"workspace": str(workspace.pk), "channel": str(channel.pk), "session": session.session_key, "posts": posts}))
