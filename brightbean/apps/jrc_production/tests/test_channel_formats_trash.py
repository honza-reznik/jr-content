"""P2-B26: channel configuration and reversible output deletion across entry points."""

import importlib
import uuid
from datetime import timedelta
from unittest.mock import patch

import pytest
from django.apps import apps
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.db.migrations.exceptions import IrreversibleError
from django.urls import reverse
from django.utils import timezone

from apps.composer.models import PlatformPost, Post
from apps.composer.output_formats import channel_allows_images, channel_default, channel_formats
from apps.jrc_channels.services import change_channel_format, create_manual_channel
from apps.jrc_production.services import add_content_channel, addable_outputs, create_content, remove_content_channel
from apps.jrc_production.trash import manage_output_trash, manage_trash, trash_content, trash_output
from apps.jrc_texts import services as texts
from apps.jrc_texts.models import TextDocument
from apps.jrc_thumbnails.models import ChannelThumbnail
from apps.jrc_video.models import VideoAsset, VideoVersion
from apps.members.models import WorkspaceMembership
from apps.publisher.engine import PublishEngine

pytestmark = pytest.mark.django_db


@pytest.fixture
def channel(workspace):
    return create_manual_channel(workspace, "instagram", "Test channel")


@pytest.fixture
def content(workspace, user, channel):
    return create_content(workspace, "Saved output", user, social_account_ids=[channel.pk])


def test_formats_default_order_images_and_removal(channel, content, user):
    assert channel_default(channel) == "short_form"
    assert channel_allows_images(channel, "post")
    assert not channel_allows_images(channel, "short_form")
    change_channel_format(channel, "default", "story")
    assert list(channel_formats(channel)) == ["story", "short_form", "post"]
    change_channel_format(channel, "down", "short_form")
    assert list(channel_formats(channel)) == ["story", "post", "short_form"]
    change_channel_format(channel, "images", "story", allows_images=False)
    assert not channel_allows_images(channel, "story")
    change_channel_format(channel, "remove", "short_form")
    assert content.platform_posts.get().output_format == "short_form"
    assert all(row["output_format"] != "short_form" for row in addable_outputs(content))
    with pytest.raises(ValidationError):
        add_content_channel(content, channel.pk, user, "short_form")
    change_channel_format(channel, "remove", "post")
    with pytest.raises(ValidationError, match="at least one"):
        change_channel_format(channel, "remove", "story")
    with pytest.raises(ValidationError):
        change_channel_format(channel, "add", "long_form")
    change_channel_format(channel, "add", "post")
    assert channel_allows_images(channel, "post")


def test_new_content_and_bulk_model_defaults_use_channel(channel, workspace, user):
    change_channel_format(channel, "default", "post")
    post = create_content(workspace, "Default", user, social_account_ids=[channel.pk])
    assert post.platform_posts.get().output_format == "post"
    another = Post.objects.create(workspace=workspace, author=user)
    PlatformPost.objects.bulk_create([PlatformPost(post=another, social_account=channel)])
    assert another.platform_posts.get().output_format == "post"
    post = create_content(workspace, "Selected", user, social_account_ids=[f"{channel.pk}:story", f"{channel.pk}:post"])
    assert set(post.platform_posts.values_list("output_format", flat=True)) == {"story", "post"}


def test_settings_and_creation_ui_use_channel(client, channel, workspace, user, content):
    change_channel_format(channel, "remove", "short_form")
    client.force_login(user)
    response = client.get(reverse("jrc_channels:profile", args=[workspace.pk]))
    assert b"used by 1 outputs" in response.content
    assert b"Allows images" in response.content
    calendar = client.get(reverse("calendar:calendar", args=[workspace.pk]), {"mode": "list", "tab": "drafts"})
    output = content.platform_posts.get()
    assert f"outputId: '{output.pk}'".encode() in calendar.content
    assert reverse("calendar:bulk_platform_action", args=[workspace.pk]).encode() in calendar.content
    assert b"This moves the whole content" not in calendar.content
    for url in [
        reverse("jrc_production:new_content"),
        reverse("jrc_production:board"),
        reverse("jrc_production:new_content") + "?date=2026-12-01&time=10:00",
    ]:
        response = client.get(url)
        assert f"{channel.pk}:post".encode() in response.content
        assert f"{channel.pk}:short_form".encode() not in response.content
    response = client.post(
        reverse("jrc_production:create"),
        {"workspace": workspace.pk, "title": "Explicit story", "channels": [f"{channel.pk}:story"]},
    )
    assert response.status_code == 302
    assert Post.objects.get(title="Explicit story").platform_posts.get().output_format == "story"
    change_channel_format(channel, "default", "post")
    response = client.get(reverse("jrc_production:new_content"), {"account": channel.pk})
    assert f'value="{channel.pk}:post" checked'.encode() in response.content


def test_trash_and_restore_keep_all_saved_work(content, channel, user):
    output = content.platform_posts.get()
    sibling = add_content_channel(content, channel.pk, user, "story")
    date = timezone.now() - timedelta(hours=1)
    output.status, output.scheduled_at = "scheduled", date
    output.save()
    texts.save_caption(content.pk, output.pk, user, "Caption retained")
    asset = VideoAsset.objects.create(platform_post=output, ff_asset_id=uuid.uuid4())
    version = VideoVersion.objects.create(video=asset, number=1, ff_version_id=uuid.uuid4(), uploaded_by=user)
    thumbnail = ChannelThumbnail.objects.create(
        post=content,
        platform_post=output,
        number=1,
        image="keep.png",
        content_type="image/png",
        size=10,
        width=2,
        height=2,
        uploaded_by=user,
    )
    trash_output(output, user)
    assert not PlatformPost.objects.filter(pk=output.pk).exists()
    assert PlatformPost.objects.filter(pk=sibling.pk).exists()
    assert Post.objects.filter(pk=content.pk).exists()
    assert not any(row.pk == output.pk for row in PublishEngine()._get_due_platform_posts())
    manage_output_trash(output.pk, user)
    restored = PlatformPost.objects.get(pk=output.pk)
    assert restored.scheduled_at == date
    assert restored.status == "draft"
    assert restored.platform_specific_caption == "Caption retained"
    assert restored.jrc_video.versions.get().pk == version.pk
    assert restored.jrc_thumbnails.get().pk == thumbnail.pk
    assert restored.jrc_texts.get().versions.exists()


def test_remove_last_output_and_reserved_pair(content, channel, user):
    output = content.platform_posts.get()
    remove_content_channel(content, output.pk, user)
    assert Post.objects.filter(pk=content.pk).exists()
    assert not content.platform_posts.exists()
    with pytest.raises(ValidationError, match="in Trash"):
        add_content_channel(content, channel.pk, user)
    manage_output_trash(output.pk, user)
    assert content.platform_posts.get().pk == output.pk


def test_output_survives_parent_trash_roundtrip(content, user):
    output = content.platform_posts.get()
    trash_output(output, user)
    trash_content(content, user)
    manage_trash(content.pk, user)
    assert not content.platform_posts.exists()
    manage_output_trash(output.pk, user)
    assert content.platform_posts.get().pk == output.pk


def test_publishing_output_cannot_be_trashed(content, user):
    output = content.platform_posts.get()
    output.status = "publishing"
    output.save()
    with pytest.raises(ValidationError, match="publishing"):
        trash_output(output, user)


@pytest.mark.parametrize(
    "role,allowed", [("owner", True), ("manager", True), ("editor", True), ("viewer", False), ("client", False)]
)
def test_trash_permissions(content, user, workspace, role, allowed):
    output = content.platform_posts.get()
    membership = WorkspaceMembership.objects.get(workspace=workspace, user=user)
    membership.workspace_role = role
    membership.save()
    if allowed:
        trash_output(output, user)
        manage_output_trash(output.pk, user)
    else:
        with pytest.raises(PermissionDenied):
            trash_output(output, user)


def test_common_trash_filter_dialog_restore_and_nonmember(client, content, user, workspace, django_user_model):
    output = content.platform_posts.get()
    trash_output(output, user)
    whole = create_content(workspace, "Whole content", user)
    trash_content(whole, user)
    client.force_login(user)
    response = client.get(reverse("jrc_production:trash"))
    assert b"Output" in response.content and b"Whole content" in response.content
    response = client.get(reverse("jrc_production:trash") + "?type=output")
    assert b"Whole content" not in response.content
    response = client.get(reverse("jrc_production:trash") + f"?post={content.pk}&dialog=1", HTTP_HX_REQUEST="true")
    assert b"Saved output" in response.content and b"<html" not in response.content
    response = client.post(
        reverse("jrc_production:trash_action") + f"?post={content.pk}&dialog=1",
        {"type": "output", "id": output.pk, "action": "restore"},
        HTTP_HX_REQUEST="true",
    )
    assert response.headers["HX-Trigger"] == "jrc:trash-changed"
    assert content.platform_posts.exists()
    trash_output(output, user)
    outsider = django_user_model.objects.create_user(
        email="outsider@example.invalid", password="x", tos_accepted_at=timezone.now()
    )
    client.force_login(outsider)
    assert client.get(reverse("jrc_production:trash") + f"?post={content.pk}&dialog=1").status_code == 404
    assert (
        client.post(
            reverse("jrc_production:trash_action"), {"type": "output", "id": output.pk, "action": "purge"}
        ).status_code
        == 404
    )
    assert PlatformPost.all_objects.filter(pk=output.pk).exists()


def test_output_purge_keeps_sibling_and_requests_remote_cleanup(
    content, user, channel, django_capture_on_commit_callbacks
):
    output = content.platform_posts.get()
    sibling = add_content_channel(content, channel.pk, user, "story")
    asset = VideoAsset.objects.create(platform_post=output, ff_asset_id=uuid.uuid4())
    # Caption history and thumbnails restrict deleting a lone output; Trash purge removes them with it.
    texts.save_caption(content.pk, output.pk, user, "Caption to drop")
    ChannelThumbnail.objects.create(
        post=content,
        platform_post=output,
        number=1,
        image="drop.png",
        content_type="image/png",
        size=10,
        width=2,
        height=2,
        uploaded_by=user,
    )
    trash_output(output, user)
    with (
        patch("apps.jrc_production.trash.delete_remote_video") as cleanup,
        django_capture_on_commit_callbacks(execute=True),
    ):
        manage_output_trash(output.pk, user, permanently=True)
    cleanup.assert_called_once_with(asset.ff_asset_id)
    assert not PlatformPost.all_objects.filter(pk=output.pk).exists()
    assert not ChannelThumbnail.objects.filter(platform_post_id=output.pk).exists()
    assert not TextDocument.objects.filter(platform_post_id=output.pk).exists()
    assert PlatformPost.objects.filter(pk=sibling.pk).exists()


def test_migration_reverse_guards(content, user, channel):
    formats = importlib.import_module("apps.jrc_channels.migrations.0005_channelprofile_output_formats")
    outputs = importlib.import_module("apps.composer.migrations.0026_platformpost_trashed_at")
    formats.guard_reverse(apps, None)
    outputs.guard_reverse(apps, None)
    change_channel_format(channel, "default", "post")
    with pytest.raises(IrreversibleError):
        formats.guard_reverse(apps, None)
    trash_output(content.platform_posts.get(), user)
    with pytest.raises(IrreversibleError):
        outputs.guard_reverse(apps, None)


def test_channel_api_uses_configuration(client, workspace, user, org_owner, channel, content):
    from apps.api.tests.test_content_api import api, make_key

    change_channel_format(channel, "default", "post")
    change_channel_format(channel, "remove", "story")
    key = make_key(workspace, user, accounts=[channel])
    response = api(key, "post", f"{content.pk}/channels", {"social_account_id": str(channel.pk)})
    assert response.status_code == 200
    assert content.platform_posts.filter(output_format="post").exists()
    response = api(
        key, "post", f"{content.pk}/channels", {"social_account_id": str(channel.pk), "output_format": "story"}
    )
    assert response.status_code == 422
    response = client.get("/api/v1/accounts/", secure=True, HTTP_AUTHORIZATION=f"Bearer {key.plaintext_token}")
    assert response.status_code == 200
    assert response.json()["accounts"][0]["output_formats"] == [
        {"format": "post", "name": "Post", "allows_images": True},
        {"format": "short_form", "name": "Reel", "allows_images": False},
    ]


def test_formats_endpoint_permissions(client, workspace, channel, user, django_user_model):
    url = reverse("jrc_channels:formats", args=[workspace.pk, channel.pk])
    client.force_login(user)
    assert client.post(url, {"action": "default", "format": "post"}).status_code == 302
    channel.refresh_from_db()
    assert channel_default(channel) == "post"
    membership = WorkspaceMembership.objects.get(workspace=workspace, user=user)
    membership.workspace_role = "viewer"
    membership.save()
    assert client.post(url, {"action": "remove", "format": "post"}).status_code == 403
    outsider = django_user_model.objects.create_user(
        email="formats-nonmember@example.invalid", password="x", tos_accepted_at=timezone.now()
    )
    client.force_login(outsider)
    assert client.post(url, {"action": "remove", "format": "post"}).status_code == 404


def test_publisher_retry_snapshot_cannot_publish_trashed_output(content, user, channel):
    from apps.jrc_channels.models import ChannelProfile

    # Use the same account without its manual-channel marker to exercise the publisher's retry path.
    ChannelProfile.objects.filter(social_account=channel).delete()
    output = content.platform_posts.get()
    output.status = "scheduled"
    output.retry_count = 1
    output.next_retry_at = timezone.now() - timedelta(minutes=1)
    output.scheduled_at = output.next_retry_at
    output.save()
    trash_output(output, user)
    # Simulate the retry iterator already having materialized this object before Trash.
    with (
        patch.object(PlatformPost.objects, "filter") as query,
        patch.object(PublishEngine, "_publish_platform_post") as publish,
    ):
        query.return_value.exclude.return_value.exclude.return_value.select_related.return_value = [output]
        PublishEngine()._process_retries()
    publish.assert_not_called()


def test_no_channel_filters_include_content_whose_last_output_is_in_trash(client, content, user, workspace):
    trash_output(content.platform_posts.get(), user)
    client.force_login(user)
    response = client.get(reverse("jrc_production:board"), {"channel": "none"})
    assert content.title.encode() in response.content
    response = client.get(
        reverse("calendar:calendar", args=[workspace.pk]), {"mode": "list", "tab": "drafts", "channel": "none"}
    )
    assert content.title.encode() in response.content


@pytest.mark.django_db(transaction=True)
def test_migrations_backward_forward_preserve_existing_content(workspace, user):
    from django.db.migrations.executor import MigrationExecutor

    channel = create_manual_channel(workspace, "youtube", "Migration channel")
    post = create_content(workspace, "Keep migration data", user, social_account_ids=[channel.pk])
    output = post.platform_posts.get()
    output.platform_specific_caption = "Caption"
    output.save()
    targets = [("composer", "0025_platformpost_output_format"), ("jrc_channels", "0004_channel_color_favicon")]
    latest = MigrationExecutor(connection).loader.graph.leaf_nodes()
    try:
        MigrationExecutor(connection).migrate(targets)
        MigrationExecutor(connection).migrate(latest)
        from apps.jrc_channels.models import ChannelProfile

        assert ChannelProfile.objects.get(social_account_id=channel.pk).output_formats == [
            {"format": "long_form", "allows_images": False},
            {"format": "short_form", "allows_images": False},
        ]
        MigrationExecutor(connection).migrate(targets)
        MigrationExecutor(connection).migrate(latest)
        assert PlatformPost.all_objects.get(pk=output.pk).platform_specific_caption == "Caption"
        assert Post.all_objects.get(pk=post.pk).title == "Keep migration data"
    finally:
        MigrationExecutor(connection).migrate(latest)
