"""P1-B10: image bytes, channel history, live permissions and all three screens."""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO, StringIO
from threading import Event
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest
from background_task.models import CompletedTask, Task
from background_task.tasks import tasks
from botocore.exceptions import ClientError
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import DatabaseError, connection, connections
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from apps.composer.models import PlatformPost, Post
from apps.composer.services import ChannelRemovalError, remove_platform_posts
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_storage import views as files
from apps.jrc_texts.models import TextDocument, TextVersion
from apps.jrc_thumbnails import services
from apps.jrc_thumbnails import tasks as thumbnail_tasks
from apps.jrc_thumbnails.models import ChannelThumbnail
from apps.jrc_thumbnails.tasks import render_thumbnail_previews
from apps.jrc_video.models import VideoAccount, VideoAsset, VideoVersion
from apps.members.models import CustomRole, WorkspaceMembership
from apps.workspaces.models import Workspace

pytestmark = pytest.mark.django_db


def image_upload(fmt="PNG", size=(32, 24)):
    stream = BytesIO()
    Image.new("RGB", size, "orange").save(stream, format=fmt)
    mime, extension = services.FORMATS[fmt]
    return SimpleUploadedFile(f"photo.{extension}", stream.getvalue(), content_type=mime)


def upload(post, variant, user, image=None):
    return services.upload_thumbnail(
        post, variant, user, image or image_upload(), services.member(post.workspace, user)
    )


def url(action, post, variant, thumbnail=None):
    kwargs = {"workspace_id": post.workspace_id, "post_id": post.pk, "platform_post_id": variant.pk}
    if thumbnail is not None:
        kwargs["thumbnail_id"] = thumbnail.pk
    return reverse(f"jrc_thumbnails:{action}", kwargs=kwargs)


def detail(post):
    return reverse("jrc_production:content_detail", kwargs={"workspace_id": post.workspace_id, "post_id": post.pk})


@pytest.fixture
def gateway(monkeypatch):
    client = Mock()
    client.head_object.return_value = {"ContentLength": 10}
    client.get_object.side_effect = lambda **kwargs: {"Body": BytesIO(b"0123456789")}
    monkeypatch.setattr(files, "_storage", lambda: (client, "jrc-app"))
    monkeypatch.setattr(files, "acquire", lambda user, *, preview=False: lambda: None)
    return client


@pytest.fixture
def stored_gateway(monkeypatch):
    """The private file gateway reading the stored derivatives."""
    from django.core.files.storage import default_storage

    client = Mock()
    client.head_object.side_effect = lambda **params: {"ContentLength": default_storage.size(params["Key"])}
    client.get_object.side_effect = lambda **params: {"Body": default_storage.open(params["Key"], "rb")}
    monkeypatch.setattr(files, "_storage", lambda: (client, "jrc-app"))
    leases = []
    monkeypatch.setattr(files, "acquire", lambda user, *, preview=False: leases.append(preview) or (lambda: None))
    client.leases = leases
    return client


def run_preview_tasks():
    """Run the queued preview tasks as the worker does (result, retry or failure); other queued work is left."""
    queued = list(Task.objects.filter(task_name=render_thumbnail_previews.name))
    assert queued
    for task in queued:
        tasks.run_task(task)


def streamed_image(response):
    # Consuming the stream closes the response; an explicit close() would also close the test database connection.
    data = b"".join(response.streaming_content) if response.streaming else response.content
    return Image.open(BytesIO(data))


@pytest.fixture
def downloadable(variant):
    variant.status = PlatformPost.Status.APPROVED
    variant.platform_specific_caption = "A saved caption"
    variant.save(update_fields=["status", "platform_specific_caption"])
    video = VideoAsset.objects.create(platform_post=variant, ff_asset_id=uuid4())
    video.final_version = VideoVersion.objects.create(
        video=video, number=1, ff_version_id=uuid4(), status=VideoVersion.Status.READY
    )
    video.save(update_fields=["final_version"])
    return video


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_supported_images_are_stored_with_verified_metadata(post, variant, user, fmt):
    picture = image_upload(fmt, size=(1200, 600))
    data = picture.read()
    picture.seek(0)
    thumbnail = upload(post, variant, user, picture)
    assert (thumbnail.number, thumbnail.width, thumbnail.height, thumbnail.size) == (1, 1200, 600, len(data))
    assert thumbnail.content_type == services.FORMATS[fmt][0]
    assert thumbnail.image.name.startswith(f"jrc_thumbnails/{post.workspace_id}/{variant.pk}/")
    assert thumbnail.image.name.endswith("." + services.FORMATS[fmt][1])
    assert thumbnail.small_image.name.endswith(f"{thumbnail.pk}-small.jpg")
    assert thumbnail.uploaded_by == user
    with thumbnail.image.open("rb") as stored:
        assert stored.read() == data
    with thumbnail.small_image.open("rb") as stored, Image.open(stored) as preview:
        assert preview.format == "JPEG"
        assert max(preview.size) <= services.SMALL_IMAGE_MAX_SIDE
        assert preview.size == (480, 240)


def test_replacement_keeps_history_and_channels_independent(post, variant, workspace, user):
    other = PlatformPost.objects.create(post=post, social_account=create_manual_channel(workspace, "youtube", "Other"))
    first = upload(post, variant, user)
    second = upload(post, variant, user, image_upload("WEBP"))
    separate = upload(post, other, user)
    assert [v.pk for v in variant.jrc_thumbnails.all()] == [second.pk, first.pk]
    assert separate.number == 1
    assert separate.platform_post == other
    with first.image.open("rb") as previous:
        assert previous.read().startswith(b"\x89PNG")


@pytest.mark.parametrize(
    "invalid",
    ["missing", "empty", "html", "gif", "truncated-jpeg", "truncated-png", "oversize", "pixels", "type", "svg", "text"],
)
def test_invalid_upload_creates_no_version_or_file(post, variant, user, invalid, monkeypatch):
    picture = image_upload()
    if invalid == "missing":
        picture = None
    elif invalid == "empty":
        picture = SimpleUploadedFile("a.png", b"", content_type="image/png")
    elif invalid == "html":
        picture = SimpleUploadedFile("a.png", b"<html>fake image</html>", content_type="image/png")
    elif invalid == "gif":
        stream = BytesIO()
        Image.new("RGB", (2, 2)).save(stream, format="GIF")
        picture = SimpleUploadedFile("a.png", stream.getvalue(), content_type="image/png")
    elif invalid.startswith("truncated"):
        original = image_upload("JPEG" if invalid.endswith("jpeg") else "PNG")
        data = original.read()
        picture = SimpleUploadedFile(original.name, data[:-15], content_type=original.content_type)
    elif invalid == "oversize":
        picture.size = services.MAX_BYTES + 1
    elif invalid == "pixels":
        monkeypatch.setattr(services, "MAX_PIXELS", 10)
    elif invalid == "type":
        picture.name, picture.content_type = "a.txt", "text/plain"
    elif invalid == "svg":
        # P1-B26: a vector image is not a raster thumbnail, whatever its name says.
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>'
        picture = SimpleUploadedFile("nahled.png", svg, content_type="image/png")
    elif invalid == "text":
        picture = SimpleUploadedFile("nahled.png", b"not an image at all\n", content_type="image/png")
    with pytest.raises(ValidationError):
        services.upload_thumbnail(post, variant, user, picture, services.member(post.workspace, user))
    assert not ChannelThumbnail.objects.exists()


def test_exact_size_limit_and_canonical_extension(post, variant, user):
    picture = image_upload("PNG")
    picture.size = services.MAX_BYTES
    picture.name, picture.content_type = "phone.jpg", "image/jpeg"
    result = upload(post, variant, user, picture)
    assert result.content_type == "image/png"
    assert result.image.name.endswith(".png")


@pytest.mark.parametrize(
    "role,own,allowed",
    [
        ("owner", False, True),
        ("manager", False, True),
        ("editor", False, True),
        ("contributor", True, True),
        ("contributor", False, False),
        ("client", True, False),
        ("viewer", True, False),
    ],
)
def test_upload_permissions_and_controls(client, post, variant, workspace, user, role, own, allowed):
    WorkspaceMembership.objects.filter(workspace=workspace, user=user).update(workspace_role=role)
    if not own:
        post.author = None
        post.save(update_fields=["author"])
    client.force_login(user)
    response = client.post(url("upload", post, variant), {"image": image_upload(), "tab": "publish"})
    assert response.status_code == (302 if allowed else 403)
    assert ChannelThumbnail.objects.exists() == allowed
    for tab in ("thumbnails", "publish"):
        response = client.get(detail(post), {"tab": tab})
        assert response.status_code == 200
        marker = b"data-thumbnail-add-form" if tab == "thumbnails" else b"data-thumbnail-form"
        assert (marker in response.content) == allowed
        if allowed:
            assert b'accept="image/jpeg,image/png,image/webp,.jpg,.jpeg,.png,.webp"' in response.content


@pytest.mark.parametrize(
    "role,allowed",
    [
        ("owner", True),
        ("manager", True),
        ("editor", False),
        ("contributor", False),
        ("client", True),
        ("viewer", False),
    ],
)
def test_download_reuses_publication_permissions(
    client, post, variant, workspace, user, gateway, downloadable, role, allowed
):
    thumbnail = upload(post, variant, user)
    WorkspaceMembership.objects.filter(workspace=workspace, user=user).update(workspace_role=role)
    client.force_login(user)
    content = client.get(detail(post), {"tab": "publish"}).content
    assert (b"data-thumbnail-download" in content) == allowed
    assert b"data-thumbnail-image" in content
    response = client.get(url("download", post, variant, thumbnail))
    assert response.status_code == (200 if allowed else 403)
    if allowed:
        assert response["Content-Disposition"].startswith('attachment; filename="plant-care-')
        assert response["Content-Type"] == "image/png"
        assert response["Cache-Control"] == "private, no-store"
        assert b"".join(response.streaming_content) == b"0123456789"
        response.close()
        assert gateway.get_object.call_args.kwargs["Key"] == thumbnail.image.name
    else:
        gateway.head_object.assert_not_called()


@pytest.mark.parametrize("field_name", ["small_image", "preview_image"])
def test_thumbnail_files_use_private_file_access(client, post, variant, user, gateway, field_name):
    thumbnail = upload(post, variant, user)
    client.force_login(user)
    image_field = getattr(thumbnail, field_name)
    response = client.get(reverse("jrc_private_file", kwargs={"path": image_field.name}))
    assert response.status_code == 200
    assert b"".join(response.streaming_content) == b"0123456789"
    response.close()


def test_thumbnail_original_is_served_only_by_the_download_view(client, post, variant, user, gateway):
    thumbnail = upload(post, variant, user)
    client.force_login(user)
    response = client.get(reverse("jrc_private_file", kwargs={"path": thumbnail.image.name}))
    assert response.status_code == 404
    gateway.head_object.assert_not_called()


@pytest.mark.parametrize(
    "role,permission,allowed",
    [("editor", False, False), ("contributor", True, True), ("client", False, True), ("viewer", True, False)],
)
def test_custom_role_download_permissions(
    client, post, variant, workspace, organization, user, gateway, downloadable, role, permission, allowed
):
    thumbnail = upload(post, variant, user)
    custom = CustomRole.objects.create(
        organization=organization, name="Custom", permissions={"publish_directly": permission}
    )
    WorkspaceMembership.objects.filter(workspace=workspace, user=user).update(workspace_role=role, custom_role=custom)
    client.force_login(user)
    response = client.get(url("download", post, variant, thumbnail))
    assert response.status_code == (200 if allowed else 403)
    response.close()


@pytest.mark.parametrize("role", ["owner", "client"])
@pytest.mark.parametrize(
    "missing",
    [
        # P2-B49 (JRC-78): no "draft" here: the owner and the client publish directly without approval.
        "pending_review",
        "rejected",
        "empty-caption",
        "whitespace-caption",
        "empty-saved-caption",
        "no-video",
        "no-final",
        "uploading",
        "processing",
        "failed",
    ],
)
def test_download_conditions_match_final_video(
    client, post, variant, workspace, user, gateway, downloadable, role, missing
):
    previous = upload(post, variant, user)
    current = upload(post, variant, user)
    if missing in {"draft", "pending_review", "rejected"}:
        variant.status = missing
        variant.save(update_fields=["status"])
        if missing == "draft":
            # P1-B27: a draft is downloadable where the mode does not require approval
            # (test_approval_modes); here the mode requires it.
            workspace.approval_workflow_mode = "required_internal"
            workspace.save(update_fields=["approval_workflow_mode"])
    elif missing in {"empty-caption", "whitespace-caption"}:
        variant.platform_specific_caption = "" if missing == "empty-caption" else " \n\t "
        variant.save(update_fields=["platform_specific_caption"])
    elif missing == "empty-saved-caption":
        document = TextDocument.objects.create(
            workspace=workspace, post=post, platform_post=variant, kind="caption", format="plain"
        )
        TextVersion.objects.create(
            document=document, number=1, state="final", content={}, text=" \n ", finalized_at=timezone.now()
        )
    elif missing == "no-video":
        downloadable.delete()
    elif missing == "no-final":
        downloadable.final_version = None
        downloadable.save(update_fields=["final_version"])
    else:
        downloadable.final_version.status = missing
        downloadable.final_version.save(update_fields=["status"])
    WorkspaceMembership.objects.filter(workspace=workspace, user=user).update(workspace_role=role)
    client.force_login(user)
    final_url = reverse(
        "jrc_video:final_download",
        kwargs={"workspace_id": workspace.pk, "post_id": post.pk, "platform_post_id": variant.pk},
    )
    with patch("apps.jrc_video.client.FreeFrameClient.request") as video_service:
        assert client.get(final_url).status_code == 404
        for thumbnail in (previous, current):
            response = client.get(url("download", post, variant, thumbnail))
            assert response.status_code == 404
        video_service.assert_not_called()
    gateway.head_object.assert_not_called()
    gateway.get_object.assert_not_called()
    for tab in ("thumbnails", "publish"):
        response = client.get(detail(post), {"tab": tab})
        assert response.status_code == 200
        assert b"data-thumbnail-image" in response.content
        assert b"data-thumbnail-download" not in response.content
        if tab == "publish":
            assert b"data-thumbnail-blocked>Download thumbnail</button>" in response.content
            assert b'disabled aria-describedby="thumbnail-download-reason-' in response.content
            # P1-B27: the reason names what is actually missing, from the same rule as the download.
            assert b"To download it: " in response.content
        else:
            assert b"data-thumbnail-blocked" not in response.content
        assert url("download", post, variant, previous).encode() not in response.content
        assert final_url.encode() not in response.content


@pytest.mark.parametrize("role", ["owner", "client"])
@pytest.mark.parametrize(
    "state", [PlatformPost.Status.APPROVED, PlatformPost.Status.SCHEDULED, PlatformPost.Status.PUBLISHED]
)
@pytest.mark.parametrize("caption_source", ["channel", "post", "saved"])
def test_ready_downloads_and_buttons_match_final_video(
    client, post, variant, workspace, user, gateway, downloadable, role, state, caption_source
):
    previous = upload(post, variant, user)
    current = upload(post, variant, user)
    variant.status = state
    if caption_source == "post":
        post.caption = "Fallback caption"
        post.save(update_fields=["caption"])
        variant.platform_specific_caption = None
    elif caption_source == "saved":
        variant.platform_specific_caption = ""
        document = TextDocument.objects.create(
            workspace=workspace, post=post, platform_post=variant, kind="caption", format="plain"
        )
        TextVersion.objects.create(
            document=document, number=1, state="final", content={}, text="Saved caption", finalized_at=timezone.now()
        )
    variant.save(update_fields=["status", "platform_specific_caption"])
    WorkspaceMembership.objects.filter(workspace=workspace, user=user).update(workspace_role=role)
    client.force_login(user)
    final_url = reverse(
        "jrc_video:final_download",
        kwargs={"workspace_id": workspace.pk, "post_id": post.pk, "platform_post_id": variant.pk},
    )
    VideoAccount.objects.create(user=user, ff_user_id=uuid4(), synced_at=timezone.now())
    with (
        patch("apps.jrc_video.client.FreeFrameClient.request", return_value={"filename": "final.mp4"}),
        patch("apps.jrc_storage.views.proxy_video_file", return_value=HttpResponse(b"video")),
    ):
        assert client.get(final_url).status_code == 200
    for thumbnail in (previous, current):
        response = client.get(url("download", post, variant, thumbnail))
        assert response.status_code == 200
        assert b"".join(response.streaming_content) == b"0123456789"
    for thumbnail in (previous, current):
        content = client.get(
            detail(post), {"tab": "thumbnails", "output": variant.pk, "thumbnail_version": thumbnail.pk}
        ).content
        assert url("download", post, variant, thumbnail).encode() in content
    content = client.get(detail(post), {"tab": "publish", "output": variant.pk}).content
    assert url("download", post, variant, current).encode() in content
    assert url("download", post, variant, previous).encode() in content
    assert final_url.encode() in content


@pytest.mark.parametrize("state", ["revoked", "archived", "deleted-organization", "inactive"])
def test_stale_links_cannot_read_storage(client, post, variant, workspace, organization, user, gateway, state):
    thumbnail = upload(post, variant, user)
    client.force_login(user)
    if state == "revoked":
        workspace.memberships.all().delete()
    elif state == "archived":
        workspace.is_archived = True
        workspace.save()
    elif state == "deleted-organization":
        organization.deleted_at = timezone.now()
        organization.save()
    else:
        user.is_active = False
        user.save()
    for address in (
        url("download", post, variant, thumbnail),
        reverse("jrc_private_file", kwargs={"path": thumbnail.image.name}),
    ):
        response = client.get(address)
        assert response.status_code in (302, 403, 404)
    assert client.post(url("upload", post, variant), {"image": image_upload()}).status_code in (302, 404)
    gateway.head_object.assert_not_called()
    assert ChannelThumbnail.objects.count() == 1


def test_foreign_workspace_and_mixed_identifiers_are_404(client, post, variant, workspace, organization, user, gateway):
    thumbnail = upload(post, variant, user)
    foreign = Workspace.objects.create(organization=organization, name="Private workspace")
    foreign_post = Post.objects.create(workspace=foreign, title="Other")
    foreign_variant = PlatformPost.objects.create(
        post=foreign_post, social_account=create_manual_channel(foreign, "youtube", "Other")
    )
    client.force_login(user)
    assert client.post(url("upload", foreign_post, foreign_variant), {"image": image_upload()}).status_code == 404
    assert client.get(url("download", foreign_post, foreign_variant, thumbnail)).status_code == 404
    assert client.post(url("upload", post, foreign_variant), {"image": image_upload()}).status_code == 404
    assert client.get(url("download", post, foreign_variant, thumbnail)).status_code == 404
    with pytest.raises(ValidationError):
        upload(post, foreign_variant, user)
    member = WorkspaceMembership.objects.create(workspace=foreign, user=user, workspace_role="owner")
    with pytest.raises(PermissionDenied):
        services.upload_thumbnail(post, variant, user, image_upload(), member)
    gateway.head_object.assert_not_called()


def test_cross_channel_thumbnail_download_is_404(client, post, variant, workspace, user, gateway):
    thumbnail = upload(post, variant, user)
    other = PlatformPost.objects.create(post=post, social_account=create_manual_channel(workspace, "youtube", "Other"))
    client.force_login(user)
    assert client.get(url("download", post, other, thumbnail)).status_code == 404
    gateway.head_object.assert_not_called()


def test_anonymous_and_wrong_methods(client, post, variant, user, gateway):
    thumbnail = upload(post, variant, user)
    assert client.post(url("upload", post, variant), {"image": image_upload()}).status_code == 302
    assert client.get(url("download", post, variant, thumbnail)).status_code == 302
    client.force_login(user)
    assert client.get(url("upload", post, variant)).status_code == 405
    assert client.post(url("download", post, variant, thumbnail)).status_code == 405
    gateway.head_object.assert_not_called()


def test_validation_error_and_return_tab_are_safe(client, post, variant, user):
    VideoAsset.objects.create(platform_post=variant, ff_asset_id=uuid4())
    client.force_login(user)
    response = client.post(url("upload", post, variant), {"tab": "https://external.invalid"}, follow=True)
    assert response.status_code == 200
    assert response.redirect_chain[0][0].endswith(f"?tab=thumbnails&output={variant.pk}#thumbnail-{variant.pk}")
    assert b"Cannot be done: choose an image to upload." in response.content
    assert not ChannelThumbnail.objects.exists()


def test_screens_include_current_and_complete_history(client, post, variant, user):
    thumbnail = upload(post, variant, user)
    # History must not silently hide the first versions once there are more than 20.
    ChannelThumbnail.objects.bulk_create(
        [
            ChannelThumbnail(
                post=post,
                platform_post=variant,
                number=n,
                image=f"jrc_thumbnails/{n}.png",
                small_image=f"jrc_thumbnails/{n}-small.jpg",
                content_type="image/png",
                size=10,
                width=1,
                height=1,
            )
            for n in range(2, 24)
        ]
    )
    client.force_login(user)
    for tab in ("thumbnails", "publish"):
        content = client.get(detail(post), {"tab": tab}).content
        assert (b"Version 23" if tab == "publish" else b"v23") in content
        assert (
            (b"Earlier versions (22)" in content)
            if tab == "publish"
            else (content.count(b"data-thumbnail-version=") == 23)
        )
        current = ChannelThumbnail.objects.get(number=23)
        assert f'src="{current.small_image.url}"'.encode() in content
        assert current.image.url.encode() not in content
        if tab == "thumbnails":
            assert f"thumbnail_version={thumbnail.pk}".encode() in content
            content = client.get(detail(post), {"tab": tab, "thumbnail_version": thumbnail.pk}).content
        # Thumbnails tab: the chosen version's image; Publish: the earlier version opens the 1600 px preview.
        assert (thumbnail.small_image if tab == "thumbnails" else thumbnail.preview_image).url.encode() in content
        assert thumbnail.image.url.encode() not in content
    approval = client.get(detail(post), {"tab": "approval"}).content
    # P2-B49 (JRC-89): Approval shows the current thumbnail (small copy), never the original, and offers no upload.
    assert f'src="{current.small_image.url}"'.encode() in approval
    assert current.image.url.encode() not in approval
    assert b"data-thumbnail-image" not in approval and b"data-thumbnail-form" not in approval


def test_backfill_thumbnail_previews_is_idempotent(post, variant, user):
    thumbnail = upload(post, variant, user)
    thumbnail.small_image.delete(save=False)
    thumbnail.small_image = ""
    thumbnail.save(update_fields=["small_image"])
    first_output = StringIO()
    call_command("backfill_thumbnail_previews", stdout=first_output)
    thumbnail.refresh_from_db()
    assert thumbnail.small_image
    assert "Created previews for 1 thumbnail(s); 0 failed." in first_output.getvalue()
    second_output = StringIO()
    call_command("backfill_thumbnail_previews", stdout=second_output)
    assert "Generating previews for 0 thumbnail(s)" in second_output.getvalue()


def test_channel_removal_preserves_thumbnail_history_and_parent_can_be_deleted(post, variant, user):
    upload(post, variant, user)
    with pytest.raises(ChannelRemovalError, match="thumbnails"):
        remove_platform_posts(post.platform_posts.all())
    assert ChannelThumbnail.objects.count() == 1
    assert PlatformPost.objects.filter(pk=variant.pk).exists()
    post.delete()
    assert not ChannelThumbnail.objects.exists()


def test_deleting_content_removes_thumbnail_files_from_storage(post, variant, user, django_capture_on_commit_callbacks):
    """P2-FABLE: emptying the Trash (``post.delete()``) must not leave the images in the bucket."""
    from django.core.files.storage import default_storage

    first, second = upload(post, variant, user), upload(post, variant, user)
    names = [
        field.name
        for thumbnail in (first, second)
        for field in (thumbnail.image, thumbnail.small_image, thumbnail.preview_image)
    ]
    assert all(names) and all(default_storage.exists(name) for name in names)
    with django_capture_on_commit_callbacks(execute=True):
        post.delete()
    assert not ChannelThumbnail.objects.exists()
    assert not any(default_storage.exists(name) for name in names)


@pytest.mark.parametrize(
    "role,own,allowed",
    [
        ("editor", False, True),
        ("contributor", True, True),
        ("contributor", False, False),
        ("client", True, False),
        ("viewer", True, False),
    ],
)
def test_custom_role_cannot_grant_client_or_viewer_upload(
    client, post, variant, workspace, organization, user, role, own, allowed
):
    custom = CustomRole.objects.create(
        organization=organization, name="Text editor", permissions={"create_posts": True, "edit_others_posts": True}
    )
    WorkspaceMembership.objects.filter(workspace=workspace, user=user).update(workspace_role=role, custom_role=custom)
    if not own:
        post.author = None
        post.save(update_fields=["author"])
    client.force_login(user)
    assert client.post(url("upload", post, variant), {"image": image_upload()}).status_code == (302 if allowed else 403)


@pytest.mark.django_db(transaction=True)
def test_concurrent_uploads_keep_distinct_sequential_versions(post, variant, user):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from django.db import close_old_connections

    barrier = Barrier(2)

    def save_one():
        close_old_connections()
        try:
            barrier.wait(timeout=20)
            return upload(post, variant, user).number
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        numbers = list(pool.map(lambda _: save_one(), range(2)))
    assert sorted(numbers) == [1, 2]
    assert list(variant.jrc_thumbnails.values_list("number", flat=True)) == [2, 1]


@pytest.mark.parametrize("role", ["owner", "client"])
def test_published_thumbnail_download_remains_available(
    client, post, variant, user, workspace, downloadable, gateway, role
):
    from apps.jrc_production.services import mark_published_manually

    thumbnail = upload(post, variant, user)
    WorkspaceMembership.objects.filter(workspace=workspace, user=user).update(workspace_role=role)
    mark_published_manually(post, variant.pk, user)
    client.force_login(user)
    page = client.get(detail(post), {"tab": "publish"})
    assert b"Published manually" in page.content
    assert b"Copy caption" in page.content and b"Download final video" in page.content
    assert b"Download thumbnail" in page.content
    assert client.get(url("download", post, variant, thumbnail)).status_code == 200


def test_invalid_image_error_is_by_the_field_and_keeps_previous_version(client, post, variant, user):
    first = upload(post, variant, user)
    client.force_login(user)
    response = client.post(
        url("upload", post, variant),
        {
            "image": SimpleUploadedFile("video.mov", b"not an image", content_type="video/quicktime"),
        },
        follow=True,
    )
    page = response.content.decode()
    assert 'aria-invalid="true"' in page
    assert "Cannot be done: upload a JPG, PNG or WebP image." in page
    assert list(ChannelThumbnail.objects.values_list("pk", flat=True)) == [first.pk]


def test_small_preview_follows_exif_orientation_and_flattens_transparency(post, variant, user):
    from io import BytesIO

    from django.core.files.uploadedfile import SimpleUploadedFile

    exif = Image.Exif()
    exif[0x0112] = 6  # stored landscape, shown rotated 90° (typical phone photo)
    data = BytesIO()
    Image.new("RGB", (40, 20), "red").save(data, format="JPEG", exif=exif)
    rotated = upload(post, variant, user, SimpleUploadedFile("phone.jpg", data.getvalue(), content_type="image/jpeg"))
    with rotated.small_image.open("rb") as stored, Image.open(stored) as preview:
        assert preview.size == (20, 40)

    data = BytesIO()
    Image.new("RGBA", (10, 10), (0, 0, 0, 0)).save(data, format="PNG")
    clear = upload(post, variant, user, SimpleUploadedFile("clear.png", data.getvalue(), content_type="image/png"))
    with clear.small_image.open("rb") as stored, Image.open(stored) as preview:
        assert preview.mode == "RGB"
        assert preview.getpixel((5, 5)) == (255, 255, 255)


def test_failed_preview_keeps_upload_and_points_to_resized_preview(client, post, variant, user, monkeypatch):
    def broken(_file, *, max_side):
        raise OSError("cannot decode")

    monkeypatch.setattr(services, "generate_small_image", broken)
    thumbnail = upload(post, variant, user)
    assert thumbnail.image
    assert not thumbnail.small_image
    client.force_login(user)
    content = client.get(detail(post), {"tab": "publish"}).content
    assert f'src="{url("preview", post, variant, thumbnail)}"'.encode() in content
    assert f'src="{thumbnail.image.url}"'.encode() not in content


def test_failed_large_preview_preserves_original_and_small_preview(post, variant, user, monkeypatch):
    save = default_storage.save

    def fail_large_preview(name, content, **kwargs):
        if name.endswith("-preview.jpg"):
            raise ClientError({"Error": {"Code": "ServiceUnavailable"}}, "PutObject")
        return save(name, content, **kwargs)

    with monkeypatch.context() as patcher:
        patcher.setattr(default_storage, "save", fail_large_preview)
        thumbnail = upload(post, variant, user, image_upload(size=(1920, 1080)))
    thumbnail.refresh_from_db()
    assert default_storage.exists(thumbnail.image.name)
    assert default_storage.exists(thumbnail.small_image.name)
    assert not thumbnail.preview_image
    render_thumbnail_previews.now(str(thumbnail.pk))
    thumbnail.refresh_from_db()
    assert default_storage.exists(thumbnail.preview_image.name)


def test_failed_thumbnail_database_write_removes_stored_files(post, variant, user, monkeypatch):
    save = default_storage.save
    stored = []

    def record_save(name, content, **kwargs):
        saved = save(name, content, **kwargs)
        stored.append(saved)
        return saved

    monkeypatch.setattr(default_storage, "save", record_save)
    monkeypatch.setattr(ChannelThumbnail, "save", Mock(side_effect=DatabaseError("version write failed")))
    with pytest.raises(DatabaseError, match="version write failed"):
        upload(post, variant, user)
    assert len(stored) == 3
    assert not any(default_storage.exists(name) for name in stored)
    assert not ChannelThumbnail.objects.filter(platform_post=variant).exists()


# P2-B29: thumbnails have their own tab, per-version conversations and reversible deletion.
def test_thumbnail_tab_video_outputs_selection_and_caption_separation(client, post, variant, workspace, user):
    second = PlatformPost.objects.create(
        post=post, social_account=create_manual_channel(workspace, "youtube", "Video B")
    )
    empty = PlatformPost.objects.create(
        post=post, social_account=create_manual_channel(workspace, "facebook", "No video")
    )
    VideoAsset.objects.create(platform_post=second, ff_asset_id=uuid4())
    legacy = upload(post, variant, user)
    client.force_login(user)
    response = client.get(detail(post), {"tab": "thumbnails", "output": second.pk})
    assert response.status_code == 200
    page = response.content.decode()
    assert f'data-output="{second.pk}"' in page
    assert f'data-output-link="{variant.pk}"' in page  # Legacy image without a video remains accessible.
    assert f'data-output-link="{empty.pk}"' not in page
    assert "No thumbnail yet." in page
    panel = page.split('id="content-tabpanel"', 1)[1]
    assert "Upload version" in panel and "+ Add" not in panel
    thumbnail_panel = panel.split("<section data-thumbnail-tab>", 1)[1]
    assert thumbnail_panel.index("Upload version") < thumbnail_panel.index("Versions")
    assert 'class="thumbnail-empty">No thumbnail yet.</p>' in thumbnail_panel
    assert b"data-copy-tab-link" in response.content
    assert b"data-channel-thumbnail" not in client.get(detail(post), {"tab": "caption"}).content
    assert b"data-thumbnail" not in client.get(detail(post), {"tab": "approval"}).content
    fragment = client.get(detail(post), {"tab": "thumbnails", "output": variant.pk}, HTTP_X_JRC_TAB="1")
    assert fragment["X-JRC-Tab"] == "thumbnails"
    assert str(legacy.pk).encode() in fragment.content


@pytest.mark.parametrize(
    "role,own,allowed",
    [
        ("owner", False, True),
        ("manager", False, True),
        ("editor", False, True),
        ("contributor", True, True),
        ("contributor", False, False),
        ("client", True, False),
        ("viewer", True, False),
    ],
)
def test_copy_trash_restore_permissions(client, post, variant, workspace, user, role, own, allowed):
    thumbnail = upload(post, variant, user)
    other = PlatformPost.objects.create(post=post, social_account=create_manual_channel(workspace, "youtube", "Other"))
    VideoAsset.objects.create(platform_post=other, ff_asset_id=uuid4())
    if not own:
        post.author = None
        post.save(update_fields=["author"])
    WorkspaceMembership.objects.filter(workspace=workspace, user=user).update(workspace_role=role)
    client.force_login(user)
    copied = client.post(url("copy", post, variant, thumbnail), {"target": str(other.pk)}, follow=True)
    # P2-B46: a refusal returns to the tab with "Cannot be done: <reason>" instead of a bare 403.
    assert copied.status_code == 200
    assert ("Cannot be done: you cannot upload thumbnails" in copied.content.decode()) == (not allowed)
    assert other.jrc_thumbnails.exists() == allowed
    result = client.post(url("trash", post, variant, thumbnail), follow=True)
    can_trash = allowed or role == "client"
    assert result.status_code == 200
    assert ("Cannot be done: you cannot change thumbnails" in result.content.decode()) == (not can_trash)
    thumbnail.refresh_from_db()
    assert (thumbnail.trashed_at is not None) == can_trash
    if can_trash:
        services.manage_trash(thumbnail.pk, user)
        thumbnail.refresh_from_db()
        assert thumbnail.trashed_at is None
    else:
        ChannelThumbnail.all_objects.filter(pk=thumbnail.pk).update(trashed_at=timezone.now())
        with pytest.raises(PermissionDenied):
            services.manage_trash(thumbnail.pk, user)
        with pytest.raises(PermissionDenied):
            services.manage_trash(thumbnail.pk, user, permanently=True)


def test_copy_creates_independent_bytes_history_and_no_comments(post, variant, workspace, user):
    from apps.approvals.comments import create_comment

    thumbnail = upload(post, variant, user)
    create_comment(post, user, "Source comment", thumbnail_version_id=thumbnail.pk)
    other = PlatformPost.objects.create(post=post, social_account=create_manual_channel(workspace, "youtube", "Other"))
    VideoAsset.objects.create(platform_post=other, ff_asset_id=uuid4())
    copy = services.copy_thumbnail(thumbnail, other, user)
    assert copy.number == 1
    assert copy.image.name != thumbnail.image.name
    assert not copy.comments.exists()
    with thumbnail.image.open("rb") as source, copy.image.open("rb") as target:
        assert source.read() == target.read()
    assert services.copy_thumbnail(thumbnail, other, user).number == 2
    with pytest.raises(ValidationError):
        services.copy_thumbnail(thumbnail, variant, user)
    with pytest.raises(ValidationError):
        services.copy_thumbnail(
            thumbnail,
            PlatformPost.objects.create(
                post=post, social_account=create_manual_channel(workspace, "facebook", "No video")
            ),
            user,
        )


@pytest.mark.parametrize("target", ["same", "other-post", "other-workspace", "trashed", "bad", "missing"])
def test_copy_rejects_cross_boundaries_and_invalid_identity(client, post, variant, workspace, user, target):
    thumbnail = upload(post, variant, user)
    if target == "same":
        identity = variant.pk
    elif target in ("bad", "missing"):
        identity = "not-a-uuid" if target == "bad" else str(uuid4())
    else:
        dest_workspace = workspace
        if target == "other-workspace":
            dest_workspace = Workspace.objects.create(organization=workspace.organization, name="Foreign")
        dest_post = Post.objects.create(workspace=dest_workspace, author=user) if target != "trashed" else post
        other = PlatformPost.objects.create(
            post=dest_post, social_account=create_manual_channel(dest_workspace, "youtube", "Other")
        )
        if target == "trashed":
            other.trashed_at = timezone.now()
            other.save(update_fields=["trashed_at"])
        identity = other.pk
    client.force_login(user)
    result = client.post(url("copy", post, variant, thumbnail), {"target": str(identity)}, follow=True)
    assert result.redirect_chain == [(f"{detail(post)}?tab=thumbnails&output={variant.pk}", 302)]
    assert b"Cannot be done: choose another video output of this content." in result.content
    assert ChannelThumbnail.all_objects.count() == 1


def test_trash_falls_back_in_publish_board_calendar_and_restores_comments(
    client, post, variant, user, gateway, downloadable
):

    from apps.approvals import comments
    from apps.jrc_thumbnails.templatetags.jrc_thumbnails import thumbnail_preview

    first = upload(post, variant, user)
    latest = upload(post, variant, user, image_upload("WEBP"))
    thread = comments.create_comment(post, user, "Version 2 note", thumbnail_version_id=latest.pk)
    client.force_login(user)
    assert thumbnail_preview(post, variant) == latest.small_image.url
    services.trash_thumbnail(latest, user)
    post.refresh_from_db()
    assert thumbnail_preview(post, variant) == first.small_image.url
    assert comments.get_comments_for_post(post, user) == []
    assert client.get(url("download", post, variant, latest)).status_code == 404
    assert client.get(reverse("jrc_private_file", kwargs={"path": latest.image.name})).status_code == 404
    publish = client.get(detail(post), {"tab": "publish"}).content
    assert first.small_image.url.encode() in publish and latest.small_image.url.encode() not in publish
    board = client.get(reverse("jrc_production:board"), {"client": str(post.workspace_id)}).content
    assert b"data-board-thumbnail" in board and first.small_image.url.encode() in board
    variant.scheduled_at = timezone.now()
    variant.save(update_fields=["scheduled_at"])
    calendar_url = reverse("calendar:calendar", args=[post.workspace_id])
    for view in ("month", "week", "day"):
        calendar = client.get(calendar_url, {"mode": "calendar", "view": view})
        assert calendar.status_code == 200
        assert b"data-calendar-thumbnail" in calendar.content
        assert first.small_image.url.encode() in calendar.content
        assert latest.small_image.url.encode() not in calendar.content
        if view == "day":
            continue  # The single-day timeline is also the mobile view; it has no separate agenda.
        agenda = render_to_string(
            "calendar/partials/mobile_agenda.html",
            {
                "workspace": post.workspace,
                "mobile_calendar_days": calendar.context["mobile_calendar_days"],
                "display_timezone": "UTC",
            },
        )
        assert "data-calendar-thumbnail" in agenda and first.small_image.url in agenda
        assert latest.small_image.url not in agenda
        assert "1 item" in agenda
    services.manage_trash(latest.pk, user)
    assert comments.get_comments_for_post(post, user)[0].pk == thread.pk
    assert upload(post, variant, user).number == 3


@pytest.mark.parametrize("role", ["owner", "manager", "editor", "contributor", "client", "viewer"])
def test_thumbnail_version_comments_roles_visibility_threads_and_links(client, post, variant, workspace, user, role):
    from apps.accounts.models import User
    from apps.approvals import comments
    from apps.approvals.models import PostComment

    first = upload(post, variant, user)
    second = upload(post, variant, user)
    internal = comments.create_comment(post, user, "Team secret", thumbnail_version_id=first.pk)
    shared = comments.create_comment(
        post, user, "Shared feedback", visibility="external", thumbnail_version_id=first.pk
    )
    comments.create_comment(post, user, "Other version feedback", visibility="external", thumbnail_version_id=second.pk)
    actor = User.objects.create_user(email=f"thumb-{role}@example.invalid", name=role, tos_accepted_at=timezone.now())
    WorkspaceMembership.objects.create(workspace=workspace, user=actor, workspace_role=role)
    client.force_login(actor)
    panel = reverse("jrc_production:version_comments", args=[workspace.pk, post.pk])
    query = {"kind": "thumbnails", "output": str(variant.pk), "thumbnail_version": str(first.pk)}
    content = client.get(panel, query).content
    assert b"Shared feedback" in content
    assert (b"Team secret" in content) == (role not in ("client", "viewer"))
    assert b"Other version feedback" not in content
    assert b"Thumbnail" in content and b"V1" in content
    result = client.post(panel, {**query, "parent_id": str(shared.pk), "body": "A reply", "visibility": "internal"})
    assert result.status_code == (403 if role == "viewer" else 200)
    if role != "viewer":
        reply = PostComment.objects.get(author=actor)
        assert reply.thumbnail_version_id == first.pk and reply.visibility == "external"
    resolved = client.post(panel, {**query, "action": "resolve", "comment_id": str(shared.pk), "resolved": "true"})
    assert resolved.status_code == (200 if role in ("owner", "manager") else 403)
    badge = reverse("jrc_production:comment_version", args=[workspace.pk, post.pk, shared.pk])
    assert client.get(badge).json()["image"] == first.preview_image.url
    hidden = reverse("jrc_production:comment_version", args=[workspace.pk, post.pk, internal.pk])
    assert client.get(hidden).status_code == (404 if role in ("client", "viewer") else 200)
    assert f"thumbnail_version={first.pk}" in comments.comment_url(shared)
    assert f"output={variant.pk}" in comments.comment_url(shared)
    assert "tab=thumbnails" in comments.comment_url(shared)
    # Replies cannot escape the original thumbnail version.
    invalid = client.post(
        panel, {**query, "thumbnail_version": str(second.pk), "parent_id": str(shared.pk), "body": "Wrong version"}
    )
    assert invalid.status_code == (403 if role == "viewer" else 404)


def test_thumbnail_client_comment_notification_and_mention_privacy(client, post, variant, workspace, user):
    from apps.accounts.models import User
    from apps.approvals import comments
    from apps.notifications.models import EventType, Notification

    version = upload(post, variant, user)
    actor = User.objects.create_user(
        email="thumb-client@example.invalid", name="Client", tos_accepted_at=timezone.now()
    )
    WorkspaceMembership.objects.create(workspace=workspace, user=actor, workspace_role="client")
    comment = comments.create_comment(
        post, actor, f"Please change @{user.email.split('@')[0]}", thumbnail_version_id=version.pk
    )
    notice = Notification.objects.filter(user=user, event_type=EventType.CONTENT_CLIENT_COMMENT).latest("created_at")
    assert notice.data["action_url"] == comments.comment_url(comment)
    assert "Please change" not in notice.body
    assert comments.section_key(comment) == ("thumbnails", str(version.pk))


def test_nonmember_cannot_read_or_mutate_thumbnail_versions(client, post, variant, workspace, user):
    from apps.accounts.models import User

    version = upload(post, variant, user)
    outsider = User.objects.create_user(email="thumb-outsider@example.invalid", tos_accepted_at=timezone.now())
    client.force_login(outsider)
    assert client.get(detail(post), {"tab": "thumbnails"}).status_code == 404
    for action in ("copy", "trash"):
        assert client.post(url(action, post, variant, version), {"target": str(variant.pk)}).status_code == 404
        assert client.get(url(action, post, variant, version)).status_code == 404
    panel = reverse("jrc_production:version_comments", args=[workspace.pk, post.pk])
    assert (
        client.post(
            panel, {"kind": "thumbnails", "output": variant.pk, "thumbnail_version": version.pk, "body": "No"}
        ).status_code
        == 404
    )


def test_thumbnail_trash_registry_scope_and_permanent_cleanup(
    client, post, variant, user, workspace, django_capture_on_commit_callbacks
):
    from django.core.files.storage import default_storage

    from apps.approvals import comments
    from apps.jrc_production.trash_views import content_trash_count

    version = upload(post, variant, user)
    comment = comments.create_comment(post, user, "Keep until purge", thumbnail_version_id=version.pk)
    services.trash_thumbnail(version, user)
    assert content_trash_count(post, services.member(workspace, user)) == 1
    client.force_login(user)
    trash = reverse("jrc_production:trash")
    response = client.get(
        trash, {"client": str(workspace.pk), "post": str(post.pk), "type": "thumbnail", "dialog": "1"}
    )
    assert b"Thumbnail V1" in response.content and b"Restore" in response.content
    names = [version.image.name, version.small_image.name]
    with django_capture_on_commit_callbacks(execute=True):
        services.manage_trash(version.pk, user, permanently=True)
    assert not any(default_storage.exists(name) for name in names)
    assert not ChannelThumbnail.all_objects.exists()
    from apps.approvals.models import PostComment

    assert not PostComment.objects.filter(pk=comment.pk).exists()


def test_trashed_latest_never_reuses_number_and_restore_does_not_replace_newer_version(post, variant, user):
    first = upload(post, variant, user)
    second = upload(post, variant, user)
    services.trash_thumbnail(second, user)
    third = upload(post, variant, user)
    assert third.number == 3
    services.manage_trash(second.pk, user)
    assert list(variant.jrc_thumbnails.values_list("pk", flat=True)) == [third.pk, second.pk, first.pk]


def test_output_purge_removes_active_and_trashed_thumbnails_with_comments(
    post, variant, user, django_capture_on_commit_callbacks
):
    from django.core.files.storage import default_storage

    from apps.approvals import comments
    from apps.approvals.models import PostComment
    from apps.jrc_production.trash import manage_output_trash, trash_output

    first = upload(post, variant, user)
    second = upload(post, variant, user)
    comments.create_comment(post, user, "Active version", thumbnail_version_id=first.pk)
    comments.create_comment(post, user, "Trashed version", thumbnail_version_id=second.pk)
    services.trash_thumbnail(second, user)
    names = [version.image.name for version in (first, second)]
    trash_output(variant, user)
    with django_capture_on_commit_callbacks(execute=True):
        manage_output_trash(variant.pk, user, permanently=True)
    assert not ChannelThumbnail.all_objects.exists()
    assert not PostComment.objects.filter(post=post).exists()
    assert not any(default_storage.exists(name) for name in names)


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("scope", ["version", "output", "post"])
def test_purge_cleans_derivatives_prepared_at_the_same_time(post, variant, user, monkeypatch, scope):
    from apps.jrc_production import trash

    thumbnail = upload(post, variant, user)
    names = [thumbnail.image.name, thumbnail.small_image.name, thumbnail.preview_image.name]
    thumbnail.small_image.delete()
    thumbnail.preview_image.delete()
    if scope == "version":
        services.trash_thumbnail(thumbnail, user)
        purge, target = services.manage_trash, thumbnail.pk
    elif scope == "output":
        trash.trash_output(variant, user)
        purge, target = trash.manage_output_trash, variant.pk
    else:
        trash.trash_content(post, user)
        purge, target = trash.manage_trash, post.pk

    preparing = Event()
    deleting = Event()
    store_preview = services._store_preview

    def pause_worker(*args):
        preparing.set()
        assert deleting.wait(10), "purge did not reach the thumbnail row"
        return store_preview(*args)

    def after_collection(execute, sql, params, many, context):
        if '"jrc_thumbnails_channelthumbnail"' in sql and ("FOR UPDATE" in sql or sql.startswith("DELETE")):
            deleting.set()
        return execute(sql, params, many, context)

    def prepare():
        try:
            return services.prepare_missing_previews(thumbnail.pk)
        finally:
            connections.close_all()

    monkeypatch.setattr(services, "_store_preview", pause_worker)
    with ThreadPoolExecutor(max_workers=1) as thread:
        result = thread.submit(prepare)
        assert preparing.wait(10), "worker did not lock the thumbnail row"
        with connection.execute_wrapper(after_collection):
            purge(target, user, permanently=True)
        assert result.result(timeout=10)

    assert not ChannelThumbnail.all_objects.filter(pk=thumbnail.pk).exists()
    assert not any(default_storage.exists(name) for name in names)


def test_legacy_thumbnail_preview_stays_small_and_keeps_original(client, post, variant, user, stored_gateway):
    thumbnail = upload(post, variant, user, image_upload(size=(1920, 1080)))
    thumbnail.small_image.delete()
    client.force_login(user)
    address = url("preview", post, variant, thumbnail)
    assert client.get(address).status_code == 503
    render_thumbnail_previews.now(str(thumbnail.pk))
    response = client.get(address)
    assert response.status_code == 200
    with streamed_image(response) as preview:
        assert preview.format == "JPEG"
        assert max(preview.size) == services.SMALL_IMAGE_MAX_SIDE
    assert thumbnail.image.storage.exists(thumbnail.image.name)


@pytest.mark.parametrize("legacy", [False, True])
def test_thumbnail_lightbox_uses_larger_derivative(client, post, variant, user, legacy, stored_gateway):
    thumbnail = upload(post, variant, user, image_upload(size=(1920, 1080)))
    with thumbnail.preview_image.open("rb") as stored, Image.open(stored) as preview:
        assert preview.format == "JPEG"
        assert preview.size == (1600, 900)
    client.force_login(user)
    with patch("apps.jrc_thumbnails.templatetags.jrc_thumbnails.services.can_download", return_value=False):
        if legacy:
            thumbnail.preview_image.delete()
            preview_url = url("preview", post, variant, thumbnail) + "?size=large"
        else:
            preview_url = thumbnail.preview_image.url
        content = client.get(detail(post), {"tab": "thumbnails", "output": variant.pk}).content
    assert f'data-src="{preview_url}"'.encode() in content
    assert f'src="{thumbnail.small_image.url}"'.encode() in content
    assert thumbnail.image.url.encode() not in content
    if legacy:
        assert client.get(preview_url).status_code == 503
        render_thumbnail_previews.now(str(thumbnail.pk))
        response = client.get(preview_url)
        assert response.status_code == 200
        with streamed_image(response) as preview:
            assert preview.size == (1600, 900)


def test_make_latest_thumbnail_is_authorized_and_respects_new_uploads(client, post, variant, user):
    from apps.jrc_thumbnails.templatetags.jrc_thumbnails import thumbnail_preview

    first = upload(post, variant, user)
    second = upload(post, variant, user)
    client.force_login(user)
    action = url("latest", post, variant, first)
    assert client.post(action).status_code == 302
    assert thumbnail_preview(post, variant) == first.small_image.url
    services.trash_thumbnail(first, user)
    assert thumbnail_preview(post, variant) == second.small_image.url
    third = upload(post, variant, user)
    services.manage_trash(first.pk, user)
    assert thumbnail_preview(post, variant) == third.small_image.url


# P2-B46 review: previews instead of originals, previews stored once, refusals and the edit guard.
def test_comment_badge_and_version_read_open_the_bounded_preview(client, post, variant, workspace, user, gateway):
    from apps.approvals import comments

    thumbnail = upload(post, variant, user)
    shared = comments.create_comment(post, user, "Shared", visibility="external", thumbnail_version_id=thumbnail.pk)
    client.force_login(user)
    panel = reverse("jrc_production:version_comments", args=[workspace.pk, post.pk])
    query = {"kind": "thumbnails", "output": str(variant.pk), "thumbnail_version": str(thumbnail.pk)}
    content = client.get(panel, query).content.decode()
    assert f'href="{thumbnail.preview_image.url}"' in content
    assert f'data-src="{thumbnail.preview_image.url}"' in content
    assert thumbnail.image.url not in content
    badge = reverse("jrc_production:comment_version", args=[workspace.pk, post.pk, shared.pk])
    address = client.get(badge).json()["image"]
    assert address == thumbnail.preview_image.url
    # The link really opens: the gateway serves the preview (it refuses the original, see above).
    response = client.get(reverse("jrc_private_file", kwargs={"path": thumbnail.preview_image.name}))
    assert response.status_code == 200
    assert b"".join(response.streaming_content) == b"0123456789"
    # A row without the stored preview points at the preview view, never at the original.
    thumbnail.preview_image.delete()
    shared.refresh_from_db()
    assert client.get(badge).json()["image"] == url("preview", post, variant, thumbnail) + "?size=large"


def test_missing_previews_share_one_worker_job_then_use_the_gateway(client, post, variant, user, stored_gateway):
    thumbnail = upload(post, variant, user, image_upload(size=(2000, 1000)))
    thumbnail.small_image.delete()
    thumbnail.preview_image.delete()
    client.force_login(user)
    address = url("preview", post, variant, thumbnail)
    large_address = address + "?size=large"
    with patch.object(services, "generate_small_image", side_effect=AssertionError("decode inside HTTP")):
        for path in (address, large_address, address):
            response = client.get(path)
            assert response.status_code == 503
            assert response["Retry-After"] == "5"
            assert response["Cache-Control"] == "private, no-store"
    [task] = Task.objects.filter(task_name=render_thumbnail_previews.name)
    args, kwargs = task.params()
    render_thumbnail_previews.now(*args, **kwargs)
    assert stored_gateway.leases == []
    thumbnail.refresh_from_db()
    for path, large in ((address, False), (large_address, True)):
        response = client.get(path)
        assert response.status_code == 200
        assert response["Cache-Control"] == "private, no-store"
        assert response["X-Content-Type-Options"] == "nosniff"
        with streamed_image(response) as preview:
            assert max(preview.size) == (services.PREVIEW_IMAGE_MAX_SIDE if large else services.SMALL_IMAGE_MAX_SIDE)
        field = services.derivative_field(large=large)
        assert services.preview_url(thumbnail, large=large) == getattr(thumbnail, field).url
    assert stored_gateway.leases == [True, True]


def test_stored_preview_respects_the_transfer_budget(client, post, variant, user, stored_gateway, monkeypatch):
    from apps.jrc_storage.limits import TransferUnavailableError

    thumbnail = upload(post, variant, user)

    def refused(user, *, preview=False):
        raise TransferUnavailableError(429)

    monkeypatch.setattr(files, "acquire", refused)
    monkeypatch.setattr(services, "generate_small_image", Mock(side_effect=AssertionError("decoded")))
    client.force_login(user)
    response = client.get(url("preview", post, variant, thumbnail))
    assert response.status_code == 429
    assert response["Retry-After"] == "60"
    assert response["Cache-Control"] == "private, no-store"


def test_worker_reports_corrupt_original_and_trashed_output_stays_hidden(client, post, variant, user):
    thumbnail = upload(post, variant, user)
    thumbnail.small_image.delete()
    client.force_login(user)
    with thumbnail.image.open("wb") as stored:
        stored.write(b"not an image any more")
    address = url("preview", post, variant, thumbnail)
    assert client.get(address).status_code == 503
    # Through the queue runner, like the worker: an undecodable original fails at once, without retries.
    run_preview_tasks()
    assert not Task.objects.filter(task_name=render_thumbnail_previews.name).exists()
    [failed] = CompletedTask.objects.failed().filter(task_name=render_thumbnail_previews.name)
    assert "Cannot create previews" in failed.last_error
    # Further visits do not queue the same decode again; the backfill command retries after repair.
    response = client.get(address)
    assert response.status_code == 404
    assert "Retry-After" not in response
    assert response["Cache-Control"] == "private, no-store"
    assert not Task.objects.filter(task_name=render_thumbnail_previews.name).exists()
    PlatformPost.objects.filter(pk=variant.pk).update(trashed_at=timezone.now())
    assert client.get(address).status_code == 404


def test_storage_error_in_worker_is_retried(post, variant, user, monkeypatch):
    thumbnail = upload(post, variant, user)
    thumbnail.preview_image.delete()
    thumbnail_tasks.queue_missing_preview(thumbnail.pk, "preview_image")
    monkeypatch.setattr(
        thumbnail_tasks,
        "prepare_missing_previews",
        Mock(side_effect=ClientError({"Error": {"Code": "ServiceUnavailable"}}, "GetObject")),
    )
    run_preview_tasks()
    [task] = Task.objects.filter(task_name=render_thumbnail_previews.name)
    assert task.attempts == 1 and task.failed_at is None
    assert not CompletedTask.objects.failed().exists()


def test_migration_queues_one_worker_task_per_version_without_previews(post, variant, user):
    from importlib import import_module

    from django.apps import apps

    queue = import_module("apps.jrc_thumbnails.migrations.0007_queue_missing_previews").queue
    complete = upload(post, variant, user)
    legacy = upload(post, variant, user, image_upload(size=(2000, 1000)))
    trashed = upload(post, variant, user)
    legacy.small_image.delete()
    legacy.preview_image.delete()
    trashed.preview_image.delete()
    services.trash_thumbnail(trashed, user)
    with patch.object(services, "generate_small_image", side_effect=AssertionError("decoded in the migration")):
        queue(apps, None)
        queue(apps, None)  # repeated: still one task per version
    queued = Task.objects.filter(task_name=render_thumbnail_previews.name)
    assert sorted(task.params()[0][0] for task in queued) == sorted([str(legacy.pk), str(trashed.pk)])
    assert str(complete.pk) not in {task.params()[0][0] for task in queued}
    # Same identity as a task queued by a request: the preview view finds it and adds none.
    thumbnail_tasks.queue_missing_preview(legacy.pk, "preview_image")
    assert queued.count() == 2
    run_preview_tasks()
    legacy.refresh_from_db()
    with legacy.preview_image.open("rb") as large, Image.open(large) as picture:
        assert picture.size == (1600, 800)
    assert ChannelThumbnail.all_objects.get(pk=trashed.pk).preview_image


def test_backfill_creates_both_previews_for_old_and_trashed_rows(post, variant, user):
    old = upload(post, variant, user, image_upload(size=(2400, 1200)))
    trashed = upload(post, variant, user, image_upload(size=(800, 400)))
    old.small_image.delete()
    old.preview_image.delete()
    trashed.preview_image.delete()
    services.trash_thumbnail(trashed, user)
    output = StringIO()
    call_command("backfill_thumbnail_previews", stdout=output)
    assert "Generating previews for 2 thumbnail(s)" in output.getvalue()
    assert "Created previews for 2 thumbnail(s); 0 failed." in output.getvalue()
    old.refresh_from_db()
    trashed = ChannelThumbnail.all_objects.get(pk=trashed.pk)
    with old.small_image.open("rb") as small, Image.open(small) as picture:
        assert picture.size == (480, 240)
    with old.preview_image.open("rb") as large, Image.open(large) as picture:
        assert picture.size == (1600, 800)
    with trashed.preview_image.open("rb") as large, Image.open(large) as picture:
        assert picture.size == (800, 400)  # never enlarged


def test_make_latest_goes_through_the_edit_guard_like_an_upload(client, post, variant, user):
    from apps.approvals import edits

    first = upload(post, variant, user)
    upload(post, variant, user)
    PlatformPost.objects.filter(pk=variant.pk).update(status=PlatformPost.Status.APPROVED)
    with (
        patch.object(edits, "reviewed_content", wraps=edits.reviewed_content) as before,
        patch.object(edits, "return_edited_to_review", wraps=edits.return_edited_to_review) as guard,
    ):
        client.force_login(user)
        response = client.post(url("latest", post, variant, first), follow=True)
    assert response.status_code == 200
    before.assert_called_once()
    guard.assert_called_once()
    assert guard.call_args.args[0].pk == post.pk
    assert "Thumbnail version 1 made latest." in response.content.decode()
    # Thumbnails are not reviewed content (approvals.edits): the approval stays.
    variant.refresh_from_db()
    assert variant.status == PlatformPost.Status.APPROVED
    # Already the latest: nothing changes and the guard is not needed.
    with patch.object(edits, "return_edited_to_review") as unused:
        assert services.make_latest(first, user).returned == []
    unused.assert_not_called()


@pytest.mark.parametrize("action", ["latest", "trash", "copy"])
def test_refused_thumbnail_actions_return_to_the_tab_with_the_reason(client, post, variant, workspace, user, action):
    other = PlatformPost.objects.create(post=post, social_account=create_manual_channel(workspace, "youtube", "Other"))
    first = upload(post, variant, user)
    upload(post, variant, user)
    refusal = PermissionDenied("You cannot change thumbnails for this content.")
    target = {"latest": "make_latest", "trash": "trash_thumbnail", "copy": "copy_thumbnail"}[action]
    client.force_login(user)
    with patch.object(services, target, side_effect=refusal):
        response = client.post(url(action, post, variant, first), {"target": str(other.pk)})
    assert response.status_code == 302
    assert response["Location"].endswith(f"?tab=thumbnails&output={variant.pk}")
    page = client.get(response["Location"]).content.decode()
    assert "Cannot be done: you cannot change thumbnails for this content." in page


def test_worker_process_registers_the_preview_task():
    """A fresh process (like ``run_studio_worker``) knows the task without importing its module itself.

    django-background-tasks discovers ``<INSTALLED_APPS entry>.tasks``; this app is listed by its
    AppConfig, so a queued preview task would otherwise wait forever.
    """
    import subprocess
    import sys

    code = (
        "import django; django.setup(); "
        "from background_task.tasks import autodiscover, tasks; autodiscover(); "
        f"print({render_thumbnail_previews.name!r} in tasks._tasks)"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False)
    assert result.stdout.strip().splitlines()[-1:] == ["True"], result.stdout + result.stderr
