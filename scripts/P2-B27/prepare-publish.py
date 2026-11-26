"""Doplnění smyšlených captionů a obrázku; pouze náš ověřovací projekt."""

import io
import json
import os

from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from apps.accounts.models import User
from apps.composer.models import Post
from apps.jrc_thumbnails.services import upload_thumbnail
from apps.members.access import effective_workspace_membership

assert os.environ["JRC_PROJECT"] == "jrc-p2b27"
fixture = json.loads(input())
post = Post.objects.get(pk=fixture["post"])
for variant in post.platform_posts.all():
    variant.platform_specific_caption = "Příliš žluťoučký kůň — caption for " + variant.output_title
    variant.save(update_fields=["platform_specific_caption"])

owner = User.objects.get(email=fixture["owner"]["email"])
buffer = io.BytesIO()
Image.new("RGB", (1280, 720), "#0e7490").save(buffer, format="PNG")
variant = post.platform_posts.filter(jrc_video__isnull=False).first()
upload_thumbnail(
    post,
    variant,
    owner,
    SimpleUploadedFile("Thumbnail.png", buffer.getvalue(), content_type="image/png"),
    effective_workspace_membership(owner, post.workspace),
)
print("Smyšlené captiony a thumbnail připraveny.")
