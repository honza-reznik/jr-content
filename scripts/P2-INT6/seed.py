"""Vymyšlená data pro ověření INT6, pouze vlastní projekt jrc-p2int6."""

import io
import json
import os
from importlib import import_module
from pathlib import Path

from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.accounts.models import User
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.services import create_content
from apps.jrc_texts.models import TextDocument, TextVersion
from apps.jrc_video import carousel
from apps.jrc_video.services import sync_workspace
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

assert os.environ.get("JRC_PROJECT") == "jrc-p2int6"
org = Organization.objects.create(name="INT6 test studio")
workspace = Workspace.objects.create(organization=org, name="Carousel test", approval_workflow_mode="optional")
user = User.objects.create(email="owner-int6@example.invalid", name="Olga Tester", tos_accepted_at=timezone.now())
user.set_unusable_password()
user.last_workspace = workspace
user.save()
OrgMembership.objects.create(organization=org, user=user, org_role="owner")
WorkspaceMembership.objects.create(workspace=workspace, user=user, workspace_role="owner")
account = create_manual_channel(workspace, "instagram", "Test Instagram")
profile = account.jrc_channel
profile.output_formats = [{"format": "short_form", "allows_images": True}]
profile.save()
post = create_content(workspace, "Garden carousel — video and images", user, social_account_ids=[account.pk])
post.proposed_publish_at = timezone.now()
post.save(update_fields=["proposed_publish_at"])
output = post.platform_posts.get()
document = TextDocument.objects.create(
    post=post, workspace=workspace, platform_post=output, kind="caption", format="plain"
)
for number, text in [(1, "Historical caption"), (2, "Current caption")]:
    TextVersion.objects.create(
        document=document,
        number=number,
        state="final",
        content={"text": text},
        text=text,
        created_by=user,
        finalized_at=timezone.now(),
    )
output.platform_specific_caption = "Current caption"
output.save(update_fields=["platform_specific_caption"])
image = io.BytesIO()
Image.new("RGB", (320, 240), "teal").save(image, "PNG")
carousel.upload_image(post, output, user, SimpleUploadedFile("garden.png", image.getvalue(), content_type="image/png"))
sync_workspace(workspace.pk)
session = import_module(settings.SESSION_ENGINE).SessionStore()
session[SESSION_KEY] = str(user.pk)
session[BACKEND_SESSION_KEY] = settings.AUTHENTICATION_BACKENDS[0]
session[HASH_SESSION_KEY] = user.get_session_auth_hash()
session.save()
fixture = {
    "workspace": str(workspace.pk),
    "post": str(post.pk),
    "output": str(output.pk),
    "cookie": {"name": settings.SESSION_COOKIE_NAME, "value": session.session_key},
    "detail": reverse("jrc_production:content_detail", args=[workspace.pk, post.pk]),
    "calendar": reverse("calendar:calendar", args=[workspace.pk]),
}
Path("/app/.cache").mkdir(exist_ok=True)
Path("/app/.cache/int6-fixture.json").write_text(json.dumps(fixture))
os.chmod("/app/.cache/int6-fixture.json", 0o600)
print("INT6: testovací data a lokální relace připraveny.")
