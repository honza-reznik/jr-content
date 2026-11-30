"""Create disposable workspaces for the text color browser test."""

import json
import os
import secrets

from allauth.account.models import EmailAddress
from django.utils import timezone

from apps.accounts.models import User
from apps.composer.models import Post
from apps.jrc_texts.services import autosave_text, create_document, plain_text_to_content
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

assert os.environ["JRC_PROJECT"] == "jrc-p2b50"
tag = secrets.token_hex(6)
organization = Organization.objects.create(name=f"Text color tests {tag}")
users = {}
credentials = {}
for role in ("owner", "client", "viewer"):
    email = f"b50-{role}-{tag}@example.invalid"
    password = secrets.token_urlsafe(24)
    user = User.objects.create_user(email=email, password=password, name=f"Test {role}", tos_accepted_at=timezone.now())
    EmailAddress.objects.create(user=user, email=email, verified=True, primary=True)
    OrgMembership.objects.create(
        organization=organization, user=user, org_role="owner" if role == "owner" else "member"
    )
    users[role] = user
    credentials[role] = {"email": email, "password": password}

posts = {}
for name, accent in (("Violet", "#7E22CE"), ("Yellow", "#EAB308"), ("White", "#FFFFFF")):
    workspace = Workspace.objects.create(organization=organization, name=name, primary_color=accent)
    roles = users if name == "Violet" else ("owner",)
    for role in roles:
        WorkspaceMembership.objects.create(workspace=workspace, user=users[role], workspace_role=role)
    post = Post.objects.create(workspace=workspace, author=users["owner"], title=f"{name} script")
    document = create_document(post.pk, users["owner"], markdown="Older text")
    version = document.versions.get()
    autosave_text(
        post.pk,
        users["owner"],
        kind="script",
        content=plain_text_to_content("Alpha Beta"),
        base_version_id=version.pk,
        revision=version.revision,
        device="browser-test-seed",
    )
    posts[name.lower()] = f"/workspace/{workspace.pk}/content/{post.pk}/"

print(json.dumps({"posts": posts, "credentials": credentials}))
