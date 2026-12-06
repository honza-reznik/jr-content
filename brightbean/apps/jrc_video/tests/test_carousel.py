# ruff: noqa: F401, F811
"""Carousel boundaries: mixed items, independent video history, review and private image threads."""

import io
import uuid
import zipfile
from unittest.mock import patch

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


def image(name="photo.png", color="red", size=(24, 18)):
    stream = io.BytesIO()
    Image.new("RGB", size, color).save(stream, "PNG")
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


def test_reorder_preserves_player_and_upload_identity(client, output, setup, user, ff):
    from apps.jrc_video.presentation import content_outputs

    client.force_login(user)
    first = start(client, setup.workspace, setup).json()
    VideoVersion.objects.filter(pk=first["version"]).update(status="ready")
    second = start(client, setup.workspace, setup, channel="append:" + str(output.pk)).json()
    VideoVersion.objects.filter(pk=second["version"]).update(status="ready")
    a, b = list(carousel.items(output))
    membership = effective_workspace_membership(user, setup.workspace)
    before = {c["key"]: (c["player_path"], c["upload_key"]) for c in uploads.channel_cards(user, setup, membership)}
    carousel.change_items(setup, output, user, order=[str(b.pk), str(a.pk)])
    after = uploads.channel_cards(user, setup, membership)
    assert {c["key"]: (c["player_path"], c["upload_key"]) for c in after} == before
    assert [c["key"] for c in after[:2]] == ["item:" + str(b.pk), "item:" + str(a.pk)]
    assert [r["video_key"] for r in content_outputs(setup, user, membership)[0]["items"]] == [
        c["key"] for c in after[:2]
    ]
    uploaded = start(client, setup.workspace, setup, channel=after[1]["upload_key"]).json()
    assert VideoVersion.objects.get(pk=uploaded["version"]).video_id == a.video_id
    assert b.video.versions.count() == 1


def test_board_and_calendar_load_item_counts_in_bulk(client, output, setup, user):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext
    from django.utils import timezone

    from apps.composer.models import Post

    for index in range(12):
        post = Post.objects.create(workspace=setup.workspace, author=user, title=f"Bulk {index}")
        variant = PlatformPost.objects.create(
            post=post, social_account=output.social_account, proposed_publish_at=timezone.now()
        )
        ContentItem.objects.create(platform_post=variant, kind="image", position=1)
        ContentItem.objects.create(platform_post=variant, kind="image", position=2)
        ContentItem.objects.create(platform_post=variant, kind="image", position=3, trashed_at=timezone.now())
    client.force_login(user)
    for address in [
        reverse("jrc_production:board") + f"?client={setup.workspace_id}",
        reverse("calendar:calendar", args=[setup.workspace_id]),
    ]:
        with CaptureQueriesContext(connection) as queries:
            response = client.get(address)
        assert response.status_code == 200
        assert b"2 items" in response.content
        individual_counts = [
            query["sql"]
            for query in queries
            if "COUNT(" in query["sql"] and "jrc_video_contentitem" in query["sql"] and "GROUP BY" not in query["sql"]
        ]
        assert individual_counts == []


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


def test_reorder_trash_restore_and_approval_return(client, output, setup, user):
    setup.workspace.approval_workflow_mode = "required_internal"
    setup.workspace.save(update_fields=["approval_workflow_mode"])
    a = carousel.upload_image(setup, output, user, image())
    b = carousel.upload_image(setup, output, user, image())
    PlatformPost.objects.filter(pk=output.pk).update(status="approved")
    order = [str(b.item_id), str(a.item_id)]
    client.force_login(user)
    response = client.post(
        action_url(setup, output), {"action": "reorder", "order": order}, HTTP_ACCEPT="application/json"
    )
    assert response.status_code == 200
    detail = reverse("jrc_production:content_detail", args=[setup.workspace_id, setup.pk])
    notice = b"goes back to review for approval because the carousel order changed."
    assert notice.decode() in response.json()["notice"]
    assert list(carousel.items(output).values_list("pk", flat=True)) == [b.item_id, a.item_id]
    output.refresh_from_db()
    assert output.status == "pending_review"
    response = client.get(detail + "?tab=history")
    assert b"Reordered carousel items for" in response.content
    assert b"New order by previous position: 2, 1" in response.content and notice in response.content
    assert setup.jrc_carousel_order_changes.get().user == user
    carousel.change_items(setup, output, user, order=order)
    assert setup.jrc_carousel_order_changes.count() == 1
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
    finally:
        # The refusal comes at approvals 0009; the later thumbnail migration (P2-B29) was already reversed.
        MigrationExecutor(connection).migrate(latest)
    comment.refresh_from_db()
    assert comment.image_version_id == version.pk
    assert ImageVersion.objects.filter(pk=version.pk).exists()


@pytest.fixture
def mixed_zip(client, output, setup, user):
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
    return address, asset, version


def test_mixed_zip_streams_videos_and_images_in_order(client, mixed_zip):
    from django.http import StreamingHttpResponse

    address, asset, version = mixed_zip
    with (
        patch(
            "apps.jrc_video.carousel_views._video_download",
            return_value=StreamingHttpResponse(iter([b"video-", b"bytes"])),
        ) as download,
        patch("apps.jrc_video.carousel_views._video_download_info", return_value={"filename": "clip.mp4"}),
    ):
        response = client.get(address)
        archive = zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content)))
        response.close()
    assert archive.namelist() == ["001-photo.png", "002-clip.mp4"]
    assert archive.read("002-clip.mp4") == b"video-bytes"
    assert download.call_args.args[1:] == (asset.ff_asset_id, version.ff_version_id)


def test_zip_conversion_requires_consent_and_checks_every_video(client, mixed_zip, output, user):
    from django.http import StreamingHttpResponse

    address, asset, version = mixed_zip
    second = VideoAsset.objects.create(platform_post=output, ff_asset_id=uuid.uuid4())
    final = VideoVersion.objects.create(
        video=second,
        number=1,
        ff_version_id=uuid.uuid4(),
        uploaded_by=user,
        status="ready",
        original_filename="second.mov",
    )
    second.final_version = final
    second.save()
    with (
        patch(
            "apps.jrc_video.carousel_views._video_download_info",
            side_effect=[{"filename": "clip.mp4", "download_note": "converted"}, {"filename": "second.mov"}],
        ) as info,
        patch("apps.jrc_video.carousel_views._video_download") as download,
    ):
        response = client.get(address)
        assert response.status_code == 200 and not response.streaming
        assert b"ZIP will contain converted MP4" in response.content
        assert (address + "?converted=1").encode() in response.content
        assert info.call_count == 2
        download.assert_not_called()
    with (
        patch(
            "apps.jrc_video.carousel_views._video_download_info",
            side_effect=[{"filename": "clip.mp4", "download_note": "converted"}, {"filename": "second.mov"}],
        ),
        patch(
            "apps.jrc_video.carousel_views._video_download",
            side_effect=lambda *a, **kw: StreamingHttpResponse(iter([b"video"])),
        ) as download,
    ):
        response = client.get(address + "?converted=1", HTTP_RANGE="bytes=0-1")
        assert response.status_code == 200 and response.streaming
        archive = zipfile.ZipFile(io.BytesIO(b"".join(response.streaming_content)))
        response.close()
        assert archive.namelist() == ["001-photo.png", "002-clip.mp4", "003-second.mov"]
        assert "Range" not in download.call_args.args[0].headers


@pytest.mark.parametrize("failure", ["info", "status", "stream", "truncated", "image"])
def test_zip_fails_before_sending_an_archive_and_closes_sources(client, mixed_zip, failure, output):
    from django.http import HttpResponse, StreamingHttpResponse

    from apps.jrc_video.client import FreeFrameError

    def broken_stream():
        yield b"partial"
        raise OSError("Connection lost")

    address, _, _ = mixed_zip
    response = (
        HttpResponse(status=503)
        if failure == "status"
        else StreamingHttpResponse(
            broken_stream() if failure == "stream" else iter([b"video"]),
            headers={"Content-Length": "100"} if failure == "truncated" else {},
        )
    )
    if failure == "image":
        item = ContentItem.objects.get(platform_post=output, kind="image")
        item.final_image.image.delete(save=False)
    with (
        patch(
            "apps.jrc_video.carousel_views._video_download_info",
            side_effect=FreeFrameError("Unavailable") if failure == "info" else None,
            return_value={"filename": "clip.mp4"},
        ),
        patch("apps.jrc_video.carousel_views._video_download", return_value=response) as download,
    ):
        result = client.get(address)
    assert result.status_code == 503 and not result.streaming
    assert result["Content-Type"] == "text/plain"
    if failure in {"status", "stream", "truncated"}:
        assert response.closed
    else:
        download.assert_not_called()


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
    _authorized(viewer, a.preview_image.name)
    csrf = Client(enforce_csrf_checks=True)
    csrf.force_login(user)
    assert csrf.post(action_url(setup, output), {"action": "image", "image": image()}).status_code == 403
    outsider = make_user(setup.workspace, "outsider@example.invalid", "editor")
    from apps.members.models import WorkspaceMembership

    WorkspaceMembership.objects.filter(user=outsider).delete()
    client.force_login(outsider)
    assert client.get(address).status_code == 404
    with pytest.raises(Http404):
        _authorized(outsider, a.preview_image.name)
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


@pytest.mark.parametrize("kind", ["image", "trashed_image", "trashed_video"])
@pytest.mark.parametrize("endpoint", ["save", "autosave", "autosave_fallback", "composer_delete"])
def test_channel_removal_protects_carousel_history(client, output, setup, user, kind, endpoint):
    from apps.composer.services import channel_removal_blocker
    from apps.jrc_production.tests.test_channel_removal import remove_via

    if kind == "trashed_video":
        asset = VideoAsset.objects.create(platform_post=output, ff_asset_id=uuid.uuid4())
        item = asset.content_item
        saved = VideoVersion.objects.create(video=asset, number=1, ff_version_id=uuid.uuid4(), uploaded_by=user)
    else:
        saved = carousel.upload_image(setup, output, user, image())
        item = saved.item
        comment = comments.create_comment(setup, user, "Preserve image history", image_version_id=saved.pk)
    if kind.startswith("trashed"):
        carousel.change_items(setup, output, user, trash_id=item.pk)
    assert channel_removal_blocker(output) == ("video" if kind == "trashed_video" else "content items")
    client.force_login(user)
    result = remove_via(client, setup, output, endpoint)
    assert result.status_code == (409 if endpoint in {"save", "composer_delete"} else 200)
    assert PlatformPost.objects.filter(pk=output.pk).exists()
    assert ContentItem.objects.filter(pk=item.pk).exists()
    assert type(saved).objects.filter(pk=saved.pk).exists()
    if kind != "trashed_video":
        assert comments.PostComment.objects.get(pk=comment.pk).image_version_id == saved.pk


@pytest.mark.parametrize("role", ["owner", "client", "editor"])
def test_image_history_query_count_does_not_grow_per_item_or_version(output, setup, user, role):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from apps.jrc_video.presentation import content_outputs

    actor = user if role == "owner" else make_user(setup.workspace, f"queries-{role}@example.invalid", role)
    membership = effective_workspace_membership(actor, setup.workspace)
    first = carousel.upload_image(setup, output, user, image())
    PlatformPost.objects.filter(pk=output.pk).update(status="approved", platform_specific_caption="Caption")
    content_outputs(setup, actor, membership)  # warm unrelated lazy workspace relations
    with CaptureQueriesContext(connection) as baseline:
        one = content_outputs(setup, actor, membership)
    for index in range(9):
        version = carousel.upload_image(setup, output, user, image(f"{index}.png"))
        for _number in range(2):
            carousel.upload_image(setup, output, user, image(), item_id=version.item_id)
    carousel.upload_image(setup, output, user, image(), item_id=first.item_id)
    PlatformPost.objects.filter(pk=output.pk).update(status="approved")
    with CaptureQueriesContext(connection) as expanded:
        many = content_outputs(setup, actor, membership)
        for row in many[0]["items"]:
            for entry in row["versions"]:
                assert entry["version"].uploaded_by == user
    assert len(many[0]["items"]) == 10 and len(one[0]["items"]) == 1
    assert len(expanded) == len(baseline), (len(baseline), len(expanded))
    for row in many[0]["items"]:
        for entry in row["versions"]:
            expected = role == "owner" or (role == "client" and row["item"].final_image_id == entry["version"].pk)
            assert bool(entry["download_url"]) == expected


def test_legacy_final_download_uses_first_video_in_carousel_order(output, setup, user):
    from apps.jrc_video.downloads import downloadable_final

    assets = [VideoAsset.objects.create(platform_post=output, ff_asset_id=uuid.uuid4()) for _ in range(2)]
    for asset in assets:
        asset.final_version = VideoVersion.objects.create(
            video=asset, number=1, ff_version_id=uuid.uuid4(), uploaded_by=user, status="ready"
        )
        asset.save()
    membership = effective_workspace_membership(user, setup.workspace)
    PlatformPost.objects.filter(pk=output.pk).update(status="approved", platform_specific_caption="Caption")
    output.refresh_from_db()
    assert downloadable_final(membership, output).pk == assets[0].pk
    order = [str(assets[1].content_item.pk), str(assets[0].content_item.pk)]
    carousel.change_items(setup, output, user, order=order)
    PlatformPost.objects.filter(pk=output.pk).update(status="approved")
    output.refresh_from_db()
    assert downloadable_final(membership, output).pk == assets[1].pk


def test_image_version_trash_hides_comments_and_restores_original_version(client, output, setup, user):
    first = carousel.upload_image(setup, output, user, image("first.png"))
    second = carousel.upload_image(setup, output, user, image("second.png"), item_id=first.item_id)
    note = comments.create_comment(setup, user, "Keep this comment", image_version_id=second.pk)
    client.force_login(user)
    response = client.post(action_url(setup, output), {"action": "trash_version", "version": second.pk})
    assert response.status_code == 302 and f"item={first.item_id}" in response["Location"]
    first.item.refresh_from_db()
    assert first.item.final_image_id == first.pk
    assert not ImageVersion.objects.filter(pk=second.pk).exists()
    second.refresh_from_db()
    assert second.trashed_by == user and second.image.read()
    assert not comments.version_belongs_to_post(note.__class__.objects.get(pk=note.pk))
    assert (
        client.get(url("image_file", setup.workspace, setup, ("version_id", second.pk)) + "?preview=1").status_code
        == 404
    )

    third = carousel.upload_image(setup, output, user, image("third.png"), item_id=first.item_id)
    assert third.number == 3
    trash_url = reverse("jrc_production:trash_action") + f"?client={setup.workspace_id}&post={setup.pk}"
    response = client.post(trash_url, {"type": "image_version", "id": second.pk, "action": "restore"})
    assert response.status_code == 200
    assert ImageVersion.objects.get(pk=second.pk).trashed_by is None
    assert b"Keep this comment" in client.get(comments.comment_url(note)).content
    first.item.refresh_from_db()
    assert first.item.final_image_id == third.pk


def test_video_version_trash_obeys_roles_and_preserves_empty_item(client, output, setup, user):
    from apps.jrc_video.presentation import content_outputs

    def content_item(membership=None):
        # Content shows the latest finished version, independently of the final version for publication.
        membership = membership or effective_workspace_membership(user, setup.workspace)
        fresh = type(output).objects.get(pk=output.pk)  # a new request reads the items again
        return content_outputs(setup, user, membership, outputs=[fresh], for_content=True)[0]["items"][0]

    asset = VideoAsset.objects.create(platform_post=output, ff_asset_id=uuid.uuid4())
    first, second = [
        VideoVersion.objects.create(
            video=asset,
            number=number,
            ff_version_id=uuid.uuid4(),
            status="ready",
            uploaded_by=user,
            transcript="kept.srt" if number == 2 else "",
        )
        for number in (1, 2)
    ]
    asset.final_version = second
    asset.save()

    def endpoint(pk):
        return url("version_action", setup.workspace, setup, ("version_id", pk))

    actor = make_user(setup.workspace, "trash-client@example.invalid", "client")
    viewer = make_user(setup.workspace, "trash-viewer@example.invalid", "viewer")
    client.force_login(viewer)
    assert post_json(client, endpoint(second.pk), {"action": "trash"}).status_code == 403
    client.force_login(actor)
    response = post_json(client, endpoint(second.pk), {"action": "trash"})
    assert response.status_code == 200
    asset.refresh_from_db()
    assert asset.final_version_id is None
    assert list(asset.versions.all()) == [first]
    only = post_json(client, endpoint(first.pk), {"action": "trash"})
    assert only.status_code == 200
    assert not asset.versions.exists()
    assert ContentItem.objects.filter(pk=asset.content_item.pk, trashed_at__isnull=True).exists()
    assert client.get(url("transcript", setup.workspace, setup, ("version_id", second.pk))).status_code == 404

    client.force_login(user)
    detail = reverse("jrc_production:content_detail", args=[setup.workspace_id, setup.pk])
    assert b"Uploaded video v2" in client.get(detail, {"tab": "history"}).content
    empty = client.get(detail, {"tab": "content", "output": output.pk, "item": asset.content_item.pk}).content
    assert b"data-video-upload" in empty

    client.force_login(actor)
    last_undo = only.json()["undo"]
    assert post_json(client, last_undo["url"], {"token": last_undo["token"]}).status_code == 200
    undo = response.json()["undo"]
    restored = post_json(client, undo["url"], {"token": undo["token"]})
    assert restored.status_code == 200
    assert restored.json()["message"] == "Video version restored from Trash. Choose the final version again."
    assert asset.versions.get(pk=second.pk).transcript.name == "kept.srt"
    assert asset.versions.get(pk=second.pk).ff_version_id == second.ff_version_id

    client.force_login(user)
    assert content_item()["number"] == 2
    assert post_json(client, endpoint(first.pk), {"action": "latest"}).status_code == 200
    membership = effective_workspace_membership(user, setup.workspace)
    cards = uploads.channel_cards(user, setup, membership)
    card = next(card for card in cards if card["key"] == f"item:{asset.content_item.pk}")
    assert [row["number"] for row in card["versions"]] == [1, 2]
    assert card["versions"][0]["action_url"] == endpoint(first.pk)
    assert content_item()["number"] == 1
    asset.refresh_from_db()
    assert asset.final_version_id is None

    asset.final_version = second
    asset.save(update_fields=["final_version"])
    poster = reverse("jrc_video:version_poster", args=[setup.workspace_id, setup.pk, first.pk])
    assert card["versions"][0]["poster_url"] == poster
    assert (
        content_outputs(setup, user, membership, outputs=[output], for_content=True)[0]["items"][0]["preview_url"]
        == poster
    )
    item = content_item()
    assert item["number"] == 1  # v1 made latest; v2 is the final


def test_content_names_scope_and_last_image_trash_restore(client, output, setup, user):
    first = carousel.upload_image(setup, output, user, image())
    asset = VideoAsset.objects.create(platform_post=output, ff_asset_id=uuid.uuid4())
    video = VideoVersion.objects.create(video=asset, number=1, ff_version_id=uuid.uuid4(), status="ready")
    item_url = action_url(setup, output)
    video_url = url("version_action", setup.workspace, setup, ("version_id", video.pk))
    client.force_login(make_user(setup.workspace, "rename-viewer@example.invalid", "viewer"))
    headers = {"HTTP_ACCEPT": "application/json"}
    assert (
        client.post(item_url, {"action": "rename_item", "item": first.item_id, "name": "Cover"}, **headers).status_code
        == 403
    )
    assert post_json(client, video_url, {"action": "rename", "name": "Cut"}).status_code == 403
    client.force_login(user)
    assert (
        client.post(
            item_url, {"action": "rename_item", "item": first.item_id, "name": " Cover "}, **headers
        ).status_code
        == 204
    )
    assert (
        client.post(
            item_url, {"action": "rename_version", "version": first.pk, "name": "Retouched"}, **headers
        ).status_code
        == 204
    )
    assert post_json(client, video_url, {"action": "rename", "name": "Cut"}).status_code == 200
    trashed = client.post(item_url, {"action": "trash_version", "version": first.pk}, **headers)
    assert trashed.status_code == 200
    assert not ImageVersion.objects.filter(pk=first.pk).exists()
    first.item.refresh_from_db()
    assert first.item.trashed_at is None and first.item.final_image_id is None
    panel = client.get(trashed.json()["url"], HTTP_X_JRC_TAB="1")
    assert b"data-image-pick" in panel.content and b'class="jrc-image-preview"' not in panel.content
    undo = trashed.json()["undo"]
    assert post_json(client, undo["url"], {"token": undo["token"]}).status_code == 200
    first.item.refresh_from_db()
    assert first.item.final_image_id == first.pk
    first.refresh_from_db()
    video.refresh_from_db()
    assert (first.item.name, first.name, video.name) == ("Cover", "Retouched", "Cut")
    assert post_json(client, video_url, {"action": "rename", "name": ""}).status_code == 200
    video.refresh_from_db()
    assert video.name == ""


def test_undo_restoring_the_last_image_returns_approved_output_to_review(client, output, setup, user):
    setup.workspace.approval_workflow_mode = "required_internal"
    setup.workspace.save(update_fields=["approval_workflow_mode"])
    version = carousel.upload_image(setup, output, user, image())
    client.force_login(user)
    response = client.post(
        action_url(setup, output),
        {"action": "trash_version", "version": version.pk},
        HTTP_ACCEPT="application/json",
    )
    undo = response.json()["undo"]
    PlatformPost.objects.filter(pk=output.pk).update(status="approved")

    restored = post_json(client, undo["url"], {"token": undo["token"]})

    assert restored.status_code == 200
    assert "goes back to review for approval because the image changed." in restored.json()["message"]
    output.refresh_from_db()
    assert output.status == "pending_review"
    version.item.refresh_from_db()
    assert version.item.final_image_id == version.pk


@pytest.mark.parametrize("purge_before_upload", [True, False])
def test_discard_replacement_preserves_the_original_video_card(client, ff, output, setup, user, purge_before_upload):
    from apps.jrc_video.version_actions import change_version, manage_media_version

    client.force_login(user)
    original = start(client, setup.workspace, setup).json()
    version = VideoVersion.objects.get(pk=original["version"])
    version.status = "ready"
    version.save(update_fields=["status"])
    asset = version.video
    item = asset.content_item
    item.name, item.position = "Garden", 3
    item.save(update_fields=["name", "position"])
    ff_asset = str(asset.ff_asset_id)
    change_version(setup, user, "video_version", version.pk, "trash")

    def purge():
        manage_media_version("video_version", version.pk, user, permanently=True)
        ff.versions[ff_asset] = [entry for entry in ff.versions[ff_asset] if entry["id"] != str(version.ff_version_id)]

    channel = f"item:{item.pk}"
    if purge_before_upload:
        purge()
    replacement = start(client, setup.workspace, setup, channel=channel).json()
    if not purge_before_upload:
        purge()
    ff.abort_removes_empty_asset = True
    response = post_json(
        client,
        url("upload_abort", setup.workspace, setup, ("version_id", replacement["version"])),
        {"s3_key": replacement["s3_key"], "upload_id": replacement["upload_id"]},
    )
    assert response.status_code == 200 and response.json() == {"discarded": True}
    item.refresh_from_db()
    assert (item.name, item.position, item.video_id) == ("Garden", 3, asset.pk)
    assert not VideoVersion.all_objects.filter(video=asset).exists()

    retry = start(client, setup.workspace, setup, channel=channel)
    assert retry.status_code == 200, retry.content
    assert retry.json()["item"] == original["item"]
    asset.refresh_from_db()
    assert str(asset.ff_asset_id) != ff_asset


def test_content_image_preview_sizes_and_background_backfill(client, output, setup, user, monkeypatch):
    from apps.jrc_storage import views as storage
    from apps.jrc_video.tasks import render_content_image_preview

    version = carousel.upload_image(setup, output, user, image(size=(2100, 1050)))
    small, large = version.small_image.name, version.preview_image.name
    with version.small_image.open("rb") as file, Image.open(file) as preview:
        assert preview.size == (480, 240)
    with version.preview_image.open("rb") as file, Image.open(file) as preview:
        assert preview.size == (1600, 800)
    client.force_login(user)
    detail = reverse("jrc_production:content_detail", args=[setup.workspace_id, setup.pk])
    panel = client.get(detail, {"tab": "content", "output": output.pk}, HTTP_X_JRC_TAB="1")
    assert b"?preview=small 1x, " in panel.content and b'?preview=1 2x"' in panel.content

    from django.http import HttpResponse

    monkeypatch.setattr(storage, "stored_file", lambda request, key, **kwargs: HttpResponse(key))
    address = url("image_file", setup.workspace, setup, ("version_id", version.pk))
    assert client.get(address, {"preview": "small"}).content.decode() == small
    assert client.get(address, {"preview": "1"}).content.decode() == large
    version.preview_image.delete()
    legacy = client.get(address, {"preview": "1"})
    assert legacy.content.decode() == small
    assert "no-store" in legacy["Cache-Control"]
    render_content_image_preview.now(str(version.pk))
    version.refresh_from_db()
    with version.preview_image.open("rb") as file, Image.open(file) as preview:
        assert preview.size == (1600, 800)
    render_content_image_preview.now(str(version.pk))
    assert client.get(address, {"preview": "1"}).content.decode() == version.preview_image.name


def test_permanent_image_delete_removes_a_preview_created_after_loading_the_row(
    output,
    setup,
    user,
    django_capture_on_commit_callbacks,
):
    from apps.jrc_video.tasks import render_content_image_preview

    version = carousel.upload_image(setup, output, user, image())
    version.preview_image.delete()
    stale = ImageVersion.objects.get(pk=version.pk)
    render_content_image_preview.now(str(version.pk))
    version.refresh_from_db()
    paths = [field.name for field in (version.image, version.small_image, version.preview_image)]
    storage = version.image.storage
    assert all(storage.exists(path) for path in paths)

    with django_capture_on_commit_callbacks(execute=True):
        stale.delete()

    assert not any(storage.exists(path) for path in paths)


def test_refused_image_menu_action_keeps_version_and_shows_reason(client, output, setup, user):
    first = carousel.upload_image(setup, output, user, image())
    current = carousel.upload_image(setup, output, user, image("second.png"), item_id=first.item_id)
    client.force_login(make_user(setup.workspace, "carousel-client@example.invalid", "client"))
    response = client.post(
        action_url(setup, output), {"action": "latest", "item": first.item_id, "version": first.pk}, follow=True
    )
    assert response.status_code == 200
    landing, status = response.redirect_chain[-1]
    assert status == 302
    assert f"item={first.item_id}&version={first.pk}" in landing
    assert b"Cannot be done: you cannot edit versions." in response.content
    assert first.item.image_versions.first().pk == current.pk
    first.refresh_from_db()
    assert first.made_latest_at is None


@pytest.mark.parametrize("invalid_action", [[], {"action": "trash"}])
def test_rejects_non_string_video_version_action(client, output, setup, user, invalid_action):
    asset = VideoAsset.objects.create(platform_post=output, ff_asset_id=uuid.uuid4())
    version = VideoVersion.objects.create(video=asset, number=1, ff_version_id=uuid.uuid4(), status="ready")
    client.force_login(user)
    endpoint = url("version_action", setup.workspace, setup, ("version_id", version.pk))
    response = post_json(client, endpoint, {"action": invalid_action})
    assert response.status_code == 409
    assert response.json()["error"] == "Cannot be done: choose a version action."


def test_copy_image_uses_only_eligible_formats_and_keeps_source(client, output, setup, user):
    from apps.composer.output_formats import OutputFormat
    from apps.jrc_channels.services import create_manual_channel

    target = PlatformPost.objects.create(
        post=setup,
        social_account=create_manual_channel(setup.workspace, "instagram", "Copy target"),
        output_format=OutputFormat.POST,
    )
    video_only = PlatformPost.objects.create(
        post=setup,
        social_account=target.social_account,
        output_format=OutputFormat.SHORT_FORM,
    )
    source = carousel.upload_image(setup, output, user, image())
    client.force_login(user)
    endpoint = action_url(setup, output)
    body = {"action": "copy_image", "version": source.pk}
    denied = client.post(endpoint, {**body, "target": video_only.pk}, HTTP_ACCEPT="application/json")
    assert denied.status_code == 400
    assert denied.json()["error"].startswith("Cannot be done:")
    saved = client.post(endpoint, {**body, "target": target.pk})
    copy = ImageVersion.objects.get(item__platform_post=target)
    assert saved.status_code == 302 and str(copy.item_id) in saved.url
    assert copy.number == 1 and copy.image.name != source.image.name
    assert len(list(source.item.image_versions.all())) == 1
    with source.image.open("rb") as original, copy.image.open("rb") as copied:
        assert original.read() == copied.read()


def test_content_item_shows_the_newest_finished_video_version_from_one_query(output, setup, user):
    """P2-B46 review: an upload still running is not "Video · vN" yet; versions are read for all items at once."""
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from apps.jrc_video.presentation import content_outputs

    asset = VideoAsset.objects.create(platform_post=output, ff_asset_id=uuid.uuid4())
    for number, status in ((1, "ready"), (2, "ready"), (3, "uploading"), (4, "processing")):
        VideoVersion.objects.create(video=asset, number=number, ff_version_id=uuid.uuid4(), status=status)
    carousel.upload_image(setup, output, user, image())
    membership = effective_workspace_membership(user, setup.workspace)
    with CaptureQueriesContext(connection) as queries:
        rows = content_outputs(setup, user, membership, outputs=[output], for_content=True)[0]["items"]
    video = next(row for row in rows if row["item"].kind != "image")
    assert video["number"] == 2
    version_reads = [q["sql"] for q in queries.captured_queries if 'FROM "jrc_video_videoversion"' in q["sql"]]
    assert len(version_reads) == 1


@pytest.mark.parametrize("operation", ["image", "thumbnail"])
def test_background_image_and_thumbnail_replay_returns_same_version(client, setup, output, user, operation):
    from apps.jrc_thumbnails.models import ChannelThumbnail
    from apps.jrc_video.tests.test_upload import background_url
    from apps.notifications.models import EventType, Notification

    client.force_login(user)
    address = background_url(setup, uuid.uuid4(), operation)
    headers = {"X-JRC-Upload-User": str(user.pk)}

    def submit():
        return client.post(address, {"image": image(), "output": str(output.pk)}, headers=headers)

    response = submit()
    assert response.status_code == 200, response.content
    assert submit().json() == response.json()
    model = ImageVersion if operation == "image" else ChannelThumbnail
    assert model.objects.count() == 1
    assert str(model.objects.get().pk) in response.json()["url"]
    assert (
        Notification.objects.get(event_type=EventType.CONTENT_UPLOAD_FINISHED).safe_action_url == response.json()["url"]
    )
