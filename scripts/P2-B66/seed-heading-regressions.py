"""Seed throwaway data for heading-regressions.cjs via manage.py shell."""

import json
import os
import secrets

from allauth.account.models import EmailAddress
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.services import create_content
from apps.jrc_texts.services import autosave_text
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

assert os.environ["JRC_PROJECT"] == "jrc-p2b66"
organization = Organization.objects.create(name="TEST P2-B66 Heading regressions")
workspace = Workspace.objects.create(organization=organization, name="Heading regressions")


def create_editor(name):
    email = f"p2b66-{secrets.token_hex(8)}@example.invalid"
    password = secrets.token_urlsafe(24)
    user = User.objects.create_user(email=email, password=password, name=name, tos_accepted_at=timezone.now())
    EmailAddress.objects.create(user=user, email=email, verified=True, primary=True)
    OrgMembership.objects.create(organization=organization, user=user, org_role="owner")
    WorkspaceMembership.objects.create(workspace=workspace, user=user, workspace_role="owner")
    return user, {"email": email, "password": password}


author, first = create_editor("First editor")
_, second = create_editor("Second editor")
channel = create_manual_channel(workspace, "instagram", "Studio")


def create_script(title):
    post = create_content(
        workspace,
        f"TEST P2-B66 {title}",
        author,
        social_account_ids=[f"{channel.pk}:short_form", f"{channel.pk}:story"],
    )
    headings = [
        {
            "type": "heading",
            "attrs": {
                "level": 2,
                "outputId": str(output.pk),
                "outputLabel": output.output_title,
            },
            "content": [{"type": "text", "text": output.output_title}],
        }
        for output in post.platform_posts.order_by("output_format")
    ]
    paragraph = {
        "type": "paragraph",
        "content": [{"type": "text", "text": "Beginning and end"}],
    }
    autosave_text(
        post.pk,
        author,
        kind="script",
        content={"type": "doc", "content": [*headings, paragraph]},
        base_version_id=None,
        revision=0,
        device="heading-fixture",
    )
    return reverse("jrc_production:content_detail", args=[workspace.pk, post.pk])


print(
    json.dumps(
        {
            "first": first,
            "second": second,
            "sameLevel": create_script("Repeat H2"),
            "concurrent": create_script("Concurrent format heading"),
        }
    )
)
