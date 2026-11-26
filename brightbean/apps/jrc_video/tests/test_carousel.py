# ruff: noqa: F401, F811
"""Carousel boundaries: mixed items, independent video history, review and private image threads."""

import io
import uuid
import zipfile

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from apps.approvals import comments
from apps.composer.models import PlatformPost
from apps.jrc_video import carousel, uploads
from apps.jrc_video.carousel_views import can_download_image
from apps.jrc_video.models import ContentItem, ImageVersion, VideoAsset, VideoVersion
from apps.jrc_video.tests.test_sync import api as sync_api
from apps.jrc_video.tests.test_upload import _channels_on, ff, make_user, post_json, setup, start, url, workspace  # noqa: F401
from apps.members.access import effective_workspace_membership

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def files(settings, tmp_path):
    settings.STORAGES = {
        **settings.STORAGES,
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage", "OPTIONS": {"location": str(tmp_path)}},
    }


@pytest.fixture
def output(setup):
    output = setup.platform_posts.select_related("social_account__jrc_channel").first()
    profile = output.social_account.jrc_channel
    profile.output_formats = [{"format": output.output_format, "allows_images": True}]
    profile.save()
    return output


def image(name="photo.png", color="red"):
    stream = io.BytesIO()
    Image.new("RGB", (24, 18), color).save(stream, "PNG")
    return SimpleUploadedFile(name, stream.getvalue(), content_type="image/png")


def action_url(post, output):
    return reverse(
        "jrc_video:items_action",
        kwargs={"workspace_id": post.workspace_id, "post_id": post.pk, "platform_post_id": output.pk},
    )


def test_images_have_independent_versions_and_validate_bytes(output, setup, user):
    a = carousel.upload_image(setup, output, user, image())
    b = carousel.upload_image(setup, output, user, image("second.png"))
    c = carousel.upload_image(setup, output, user, image("replacement.png", "blue"), item_id=a.item_id)
    assert a.item_id != b.item_id and c.item_id == a.item_id and c.number == 2
    assert list(carousel.items(output).values_list("pk", flat=True)) == [a.item_id, b.item_id]
    a.item.refresh_from_db()
    assert a.item.final_image_id == c.pk
    with pytest.raises(ValidationError):
        carousel.upload_image(
            setup, output, user, SimpleUploadedFile("fake.png", b"not an image", content_type="image/png")
        )
    assert ContentItem.objects.count() == 2


def test_video_only_format_refuses_images_and_append(client, output, setup, user, ff):
    profile = output.social_account.jrc_channel
    profile.output_formats[0]["allows_images"] = False
    profile.save()
    with pytest.raises(ValidationError):
        carousel.upload_image(setup, output, user, image())
    client.force_login(user)
    assert start(client, setup.workspace, setup, channel="append:" + str(output.pk)).status_code == 409
    assert not ff.calls


def test_two_videos_have_distinct_freeframe_assets_and_item_targeted_versions(client, output, setup, user, ff):
    client.force_login(user)
    first = start(client, setup.workspace, setup).json()
    VideoVersion.objects.filter(pk=first["version"]).update(status="ready")
    second = start(client, setup.workspace, setup, channel="append:" + str(output.pk)).json()
    VideoVersion.objects.filter(pk=second["version"]).update(status="ready")
    a, b = list(carousel.items(output))
    assert a.video.ff_asset_id != b.video.ff_asset_id
    third = start(client, setup.workspace, setup, channel="item:" + str(a.pk)).json()
    assert VideoVersion.objects.get(pk=third["version"]).video_id == a.video_id
    assert b.video.versions.count() == 1
    cards = uploads.channel_cards(user, setup, effective_workspace_membership(user, setup.workspace))
    assert len([c for c in cards if c["versions"]]) == 2
    assert len({c["player_path"] for c in cards if c["versions"]}) == 2


@pytest.mark.parametrize(
    "role,allowed",
    [
        ("owner", True),
        ("manager", True),
        ("editor", True),
        ("contributor", False),
        ("client", False),
        ("viewer", False),
    ],
)
def test_image_write_roles_and_direct_route(client, output, setup, role, allowed):
    person = make_user(setup.workspace, f"{role}@example.invalid", role)
    client.force_login(person)
    response = client.post(action_url(setup, output), {"action": "image", "image": image()})
    assert response.status_code == (302 if allowed else 403)
    assert ImageVersion.objects.exists() == allowed


def test_image_thread_visibility_version_badges_and_idor(output, setup, user):
    a = carousel.upload_image(setup, output, user, image())
    b = carousel.upload_image(setup, output, user, image())
    client = make_user(setup.workspace, "client@example.invalid", "client")
    viewer = make_user(setup.workspace, "viewer@example.invalid", "viewer")
    secret = comments.create_comment(setup, user, "Private", image_version_id=a.pk)
    public = comments.create_comment(setup, user, "Public", visibility="external", image_version_id=a.pk)
    reply = comments.create_comment(
        setup, client, "Reply", parent_id=public.pk, image_version_id=a.pk, visibility="internal"
    )
    assert reply.visibility == "external" and public.version_label == "Image · V1"
    assert not comments.can_view_comment(secret, client)
    assert comments.can_view_comment(public, client)
    assert comments.get_comments_for_post(setup, client)[0].pk == public.pk
    with pytest.raises(ValueError):
        comments.create_comment(setup, client, "Leak", parent_id=secret.pk, image_version_id=a.pk)
    with pytest.raises(ValueError):
        comments.create_comment(setup, user, "Wrong item", parent_id=public.pk, image_version_id=b.pk)
    with pytest.raises(PermissionError):
        comments.create_comment(setup, viewer, "No", image_version_id=a.pk)


def test_reorder_trash_restore_and_approval_return(output, setup, user):
    setup.workspace.approval_workflow_mode = "required_internal"
    setup.workspace.save(update_fields=["approval_workflow_mode"])
    a = carousel.upload_image(setup, output, user, image())
    b = carousel.upload_image(setup, output, user, image())
    PlatformPost.objects.filter(pk=output.pk).update(status="approved")
    carousel.change_items(setup, output, user, order=[str(b.item_id), str(a.item_id)])
    assert list(carousel.items(output).values_list("pk", flat=True)) == [b.item_id, a.item_id]
    output.refresh_from_db()
    assert output.status == "pending_review"
    with pytest.raises(ValidationError):
        carousel.change_items(setup, output, user, order=[str(a.item_id)] * 2)
    carousel.change_items(setup, output, user, trash_id=a.item_id)
    assert carousel.items(output).count() == 1 and a.item.image_versions.count() == 1
    carousel.manage_item_trash(a.item_id, user)
    assert carousel.items(output).count() == 2
    carousel.change_items(setup, output, user, trash_id=a.item_id)
    carousel.manage_item_trash(a.item_id, user, permanently=True)
    assert not ImageVersion.objects.filter(pk=a.pk).exists()


def test_client_download_requires_whole_output_approval_and_only_final(output, setup, user):
    a = carousel.upload_image(setup, output, user, image())
    b = carousel.upload_image(setup, output, user, image(), item_id=a.item_id)
    person = make_user(setup.workspace, "client@example.invalid", "client")
    membership = effective_workspace_membership(person, setup.workspace)
    assert not can_download_image(membership, b)
    PlatformPost.objects.filter(pk=output.pk).update(status="approved", platform_specific_caption="Caption")
    b = ImageVersion.objects.select_related("item__platform_post__post__workspace").get(pk=b.pk)
    a = ImageVersion.objects.select_related("item__platform_post__post__workspace").get(pk=a.pk)
    assert can_download_image(membership, b)
    assert not can_download_image(membership, a)


def test_zip_is_ordered_and_contains_every_image(client, output, setup, user):
    a = carousel.upload_image(setup, output, user, image("a.png"))
    b = carousel.upload_image(setup, output, user, image("b.png", "blue"))
    carousel.change_items(setup, output, user, order=[str(b.item_id), str(a.item_id)])
    PlatformPost.objects.filter(pk=output.pk).update(status="approved", platform_specific_caption="Caption")
    client.force_login(user)
    address = reverse(
        "jrc_video:items_zip",
        kwargs={"workspace_id": setup.workspace_id, "post_id": setup.pk, "platform_post_id": output.pk},
    )
    response = client.get(address)
    assert response.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content)))
    assert archive.namelist() == ["001-b.png", "002-a.png"]
    assert archive.read("002-a.png") == a.image.read()


def test_content_alias_publish_and_image_comments_render(client, output, setup, user):
    a = carousel.upload_image(setup, output, user, image())
    comments.create_comment(setup, user, "Image comment", image_version_id=a.pk)
    client.force_login(user)
    detail = reverse("jrc_production:content_detail", kwargs={"workspace_id": setup.workspace_id, "post_id": setup.pk})
    for tab in ("content", "video", "approval", "publish"):
        response = client.get(detail + "?tab=" + tab)
        assert response.status_code == 200
        assert b"Content" in response.content
        if tab in ("content", "video"):
            assert b'data-tab="content"' in response.content
            assert b"Image comment" in response.content


@pytest.mark.django_db(transaction=True)
def test_migration_roundtrip_keeps_legacy_video_ids_versions_and_final(setup, output, user):
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    from apps.jrc_video.models import VideoAsset

    asset = VideoAsset.objects.create(platform_post=output, ff_asset_id=uuid.uuid4())
    version = VideoVersion.objects.create(
        video=asset, number=1, ff_version_id=uuid.uuid4(), uploaded_by=user, status="ready"
    )
    asset.final_version = version
    asset.save()
    target = [("jrc_video", "0010_queue_org_access_sync"), ("approvals", "0007_approvalaction_on_behalf_of_client")]
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate(target)
        old = MigrationExecutor(connection).loader.project_state(target).apps
        legacy = old.get_model("jrc_video", "VideoAsset").objects.get(pk=asset.pk)
        assert legacy.ff_asset_id == asset.ff_asset_id and legacy.final_version_id == version.pk
        MigrationExecutor(connection).migrate(latest)
        item = ContentItem.objects.get(video_id=asset.pk)
        assert item.platform_post_id == output.pk and item.position == 1
        assert VideoVersion.objects.get(pk=version.pk).ff_version_id == version.ff_version_id
        assert VideoAsset.objects.get(pk=asset.pk).final_version_id == version.pk
    finally:
        MigrationExecutor(connection).migrate(latest)


@pytest.mark.django_db(transaction=True)
def test_reverse_refuses_before_losing_images_or_comment_links(setup, output, user):
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    version = carousel.upload_image(setup, output, user, image())
    comment = comments.create_comment(setup, user, "Keep link", image_version_id=version.pk)
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        with pytest.raises(RuntimeError, match="Cannot reverse carousel"):
            MigrationExecutor(connection).migrate([("approvals", "0008_remove_postcomment_comment_one_version_type")])
        comment.refresh_from_db()
        assert comment.image_version_id == version.pk
        assert ImageVersion.objects.filter(pk=version.pk).exists()
    finally:
        MigrationExecutor(connection).migrate(latest)


def test_mixed_zip_streams_videos_and_images_in_order(client, output, setup, user):
    from unittest.mock import patch

    from django.http import StreamingHttpResponse

    from apps.jrc_video.models import VideoAsset

    carousel.upload_image(setup, output, user, image("photo.png"))
    asset = VideoAsset.objects.create(platform_post=output, ff_asset_id=uuid.uuid4())
    version = VideoVersion.objects.create(
        video=asset,
        number=1,
        ff_version_id=uuid.uuid4(),
        uploaded_by=user,
        status="ready",
        original_filename="clip.mp4",
    )
    asset.final_version = version
    asset.save()
    PlatformPost.objects.filter(pk=output.pk).update(status="approved", platform_specific_caption="Caption")
    client.force_login(user)
    address = reverse(
        "jrc_video:items_zip",
        kwargs={"workspace_id": setup.workspace_id, "post_id": setup.pk, "platform_post_id": output.pk},
    )
    with patch(
        "apps.jrc_video.carousel_views._video_download", return_value=StreamingHttpResponse(iter([b"video-", b"bytes"]))
    ) as download:
        response = client.get(address)
        archive = zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content)))
    assert archive.namelist() == ["001-photo.png", "002-clip.mp4"]
    assert archive.read("002-clip.mp4") == b"video-bytes"
    assert download.call_args.args[1:] == (asset.ff_asset_id, version.ff_version_id)


def test_trashed_video_is_hidden_and_direct_version_actions_are_refused(client, output, setup, user, ff):
    client.force_login(user)
    data = start(client, setup.workspace, setup).json()
    version = VideoVersion.objects.get(pk=data["version"])
    VideoVersion.objects.filter(pk=version.pk).update(status="ready")
    item = ContentItem.objects.get(video_id=version.video_id)
    carousel.change_items(setup, output, user, trash_id=item.pk)
    assert not VideoAsset.objects.filter(pk=version.video_id).exists()
    assert VideoAsset.all_objects.filter(pk=version.video_id).exists()
    assert client.get(url("version_download", setup.workspace, setup, ("version_id", version.pk))).status_code == 404
    assert client.post(url("transcript", setup.workspace, setup, ("version_id", version.pk)), {}).status_code == 404
    assert (
        post_json(client, url("video_final", setup.workspace, setup, ("version_id", version.pk)), {}).status_code == 404
    )
    carousel.manage_item_trash(item.pk, user)
    assert VideoAsset.objects.filter(pk=version.video_id).exists()


def test_image_direct_download_idor_csrf_and_original_gateway(client, output, setup, user):
    from django.test import Client

    from apps.jrc_storage.views import _authorized

    a = carousel.upload_image(setup, output, user, image())
    viewer = make_user(setup.workspace, "read-only@example.invalid", "viewer")
    client.force_login(viewer)
    address = reverse(
        "jrc_video:image_file", kwargs={"workspace_id": setup.workspace_id, "post_id": setup.pk, "version_id": a.pk}
    )
    assert client.get(address).status_code == 403
    from django.http import Http404

    with pytest.raises(Http404):
        _authorized(viewer, a.image.name)
    # A viewer may see the bounded preview, without receiving the original key's access.
    _authorized(viewer, a.small_image.name)
    csrf = Client(enforce_csrf_checks=True)
    csrf.force_login(user)
    assert csrf.post(action_url(setup, output), {"action": "image", "image": image()}).status_code == 403
    outsider = make_user(setup.workspace, "outsider@example.invalid", "editor")
    from apps.members.models import WorkspaceMembership

    WorkspaceMembership.objects.filter(user=outsider).delete()
    client.force_login(outsider)
    assert client.get(address).status_code == 404
    assert client.post(action_url(setup, output), {"action": "trash", "item": a.item_id}).status_code == 404


def test_role_revocation_synchronizes_the_project_of_every_carousel_video(output, setup, user, sync_api):
    from apps.jrc_video.models import VideoAccount
    from apps.jrc_video.services import sync_workspace
    from apps.members.models import WorkspaceMembership

    sync_workspace(setup.workspace_id, api=sync_api)
    assets = [VideoAsset.objects.create(platform_post=output, ff_asset_id=uuid.uuid4()) for _ in range(2)]
    identifiers = [asset.ff_asset_id for asset in assets]
    membership = WorkspaceMembership.objects.get(workspace=setup.workspace, user=user)
    membership.workspace_role = "viewer"
    membership.save()
    sync_workspace(setup.workspace_id, api=sync_api)
    account = VideoAccount.objects.get(user=user)
    assert sync_api.members[str(account.ff_user_id)] == "viewer"
    membership.delete()
    sync_workspace(setup.workspace_id, api=sync_api)
    assert sync_api.members == {sync_api.service_id: "owner"}
    assert set(VideoAsset.objects.filter(platform_post=output).values_list("ff_asset_id", flat=True)) == set(
        identifiers
    )
