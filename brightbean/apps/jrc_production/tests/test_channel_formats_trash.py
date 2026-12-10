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
from apps.jrc_channels.services import change_channel_format, create_manual_channel, formats_revision
from apps.jrc_production.services import add_content_channel, addable_outputs, create_content, remove_content_channel
from apps.jrc_production.trash import manage_output_trash, manage_trash, trash_content, trash_output
from apps.jrc_texts import services as texts
from apps.jrc_texts.models import TextDocument
from apps.jrc_thumbnails.models import ChannelThumbnail
from apps.jrc_video.models import ContentItem, VideoAsset, VideoVersion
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
    assert b"Manage settings" in response.content
    response = client.get(reverse("jrc_channels:channel_settings", args=[workspace.pk, channel.pk, "formats"]))
    assert b"Reel (1 existing output)" in response.content
    assert b"Content type" in response.content and b"Video + images" in response.content
    assert b"Allows images" not in response.content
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


@pytest.mark.parametrize("action", ["images", "remove"])
def test_format_change_requires_current_count_of_outputs_with_images(client, channel, workspace, user, action):
    def new_output(title):
        return create_content(workspace, title, user, social_account_ids=[f"{channel.pk}:post"]).platform_posts.get()

    first = new_output("Two images")
    ContentItem.objects.create(platform_post=first, kind=ContentItem.Kind.IMAGE, position=1)
    ContentItem.objects.create(platform_post=first, kind=ContentItem.Kind.IMAGE, position=2)
    new_output("No images")
    client.force_login(user)
    url = reverse("jrc_channels:formats", args=[workspace.pk, channel.pk])
    data = {"action": action, "format": "post", "revision": formats_revision(channel.jrc_channel)}
    response = client.post(url, data)
    assert b"1 saved output has images" in response.content
    assert b"Existing images will stay" in response.content
    assert channel_allows_images(channel, "post")

    second = new_output("Added during confirmation")
    ContentItem.objects.create(platform_post=second, kind=ContentItem.Kind.IMAGE)
    response = client.post(url, {**data, "confirmed_outputs": "1"})
    assert b"2 saved outputs have images" in response.content
    assert channel_allows_images(channel, "post")

    response = client.post(url, {**data, "confirmed_outputs": "2"})
    assert response.status_code == 302
    assert response["Location"].endswith(f"/channels/{channel.pk}/settings/formats/")
    channel.refresh_from_db()
    assert ("post" in channel_formats(channel)) == (action == "images")
    assert not channel_allows_images(channel, "post")
    assert ContentItem.objects.filter(platform_post__in=[first, second]).count() == 3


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


def test_remove_last_output_and_add_same_format_before_restore(content, channel, user):
    output = content.platform_posts.get()
    remove_content_channel(content, output.pk, user)
    assert Post.objects.filter(pk=content.pk).exists()
    assert not content.platform_posts.exists()
    new_output = add_content_channel(content, channel.pk, user)
    assert new_output.display_name == "Reel 1"
    manage_output_trash(output.pk, user)
    output.refresh_from_db()
    new_output.refresh_from_db()
    assert output.display_name == "Reel"
    assert new_output.display_name == "Reel 1"
    assert set(content.platform_posts.values_list("pk", flat=True)) == {output.pk, new_output.pk}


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
    "role,allowed", [("owner", True), ("manager", True), ("editor", True), ("viewer", False), ("client", True)]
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


@pytest.mark.parametrize("role, can_manage", [("client", True), ("viewer", False), ("editor", True)])
def test_trash_visibility_on_board_detail_page_dialog_and_action(
    client, content, user, workspace, django_user_model, role, can_manage
):
    output = content.platform_posts.get()
    trash_output(output, user)
    member = django_user_model.objects.create_user(
        email=f"{role}@example.invalid", password="x", tos_accepted_at=timezone.now()
    )
    WorkspaceMembership.objects.create(workspace=workspace, user=member, workspace_role=role)
    client.force_login(member)
    trash_url = reverse("jrc_production:trash")
    board = client.get(reverse("jrc_production:board"), {"client": workspace.pk})
    assert f'href="{trash_url}"'.encode() in board.content
    detail = client.get(reverse("jrc_production:content_detail", args=[workspace.pk, content.pk]))
    assert b"Trash (1)" in detail.content
    for query in ({}, {"client": workspace.pk}, {"client": workspace.pk, "post": content.pk, "dialog": "1"}):
        response = client.get(trash_url, query)
        assert response.status_code == 200
        assert (b"Empty trash" in response.content) == can_manage
    response = client.post(
        reverse("jrc_production:trash_action") + f"?client={workspace.pk}",
        {"type": "output", "id": output.pk, "action": "restore"},
    )
    assert response.status_code == (200 if can_manage else 403)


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
    assert (
        client.post(
            url, {"action": "default", "format": "post", "revision": formats_revision(channel.jrc_channel)}
        ).status_code
        == 302
    )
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


def test_format_autosave_rejects_another_windows_stale_revision(client, workspace, channel, user):
    url = reverse("jrc_channels:formats", args=[workspace.pk, channel.pk])
    client.force_login(user)
    original = formats_revision(channel.jrc_channel)
    headers = {"Accept": "application/json"}
    settings_url = reverse("jrc_channels:channel_settings", args=[workspace.pk, channel.pk, "formats"])
    response = client.get(settings_url)
    assert f'name="revision" value="{original}"'.encode() in response.content

    data = {"action": "add_custom", "name": "Live <Q&A>", "revision": original}
    response = client.post(url, data, headers=headers)
    assert response.status_code == 200
    channel.refresh_from_db()
    current = formats_revision(channel.jrc_channel)
    assert f'name="revision" value="{current}"' in response.json()["html"]
    assert "Live &lt;Q&amp;A&gt;" in response.json()["html"]

    custom = next(key for key in channel_formats(channel) if key.startswith("custom_"))
    rename = {"action": "rename_custom", "format": custom, "name": "Interview", "revision": current}
    response = client.post(url, rename, headers=headers)
    assert response.status_code == 200
    for data in ({**rename, "name": "Stale edit"}, {"action": "remove", "format": custom}):
        response = client.post(url, data, headers=headers)
        assert response.status_code == 409 and response.json()["reload"] is True
    channel.refresh_from_db()
    assert channel_formats(channel)[custom] == "Interview"

    response = client.post(
        url, {**rename, "name": "Reel", "revision": formats_revision(channel.jrc_channel)}, headers=headers
    )
    assert response.status_code == 400
    assert "already has a format with that name" in response.json()["error"]


def test_format_autosave_does_not_apply_stale_confirmation(client, workspace, channel, user):
    output = create_content(workspace, "With photos", user, social_account_ids=[f"{channel.pk}:post"])
    ContentItem.objects.create(platform_post=output.platform_posts.get(), kind=ContentItem.Kind.IMAGE)
    client.force_login(user)
    url = reverse("jrc_channels:formats", args=[workspace.pk, channel.pk])
    headers = {"Accept": "application/json"}
    revision = formats_revision(channel.jrc_channel)
    restriction = {"action": "images", "format": "post", "allows_images": "0", "revision": revision}

    response = client.post(url, restriction, headers=headers)
    assert response.status_code == 409
    assert response.json()["confirmation"]["count"] == 1
    assert (
        client.post(url, {"action": "default", "format": "post", "revision": revision}, headers=headers).status_code
        == 200
    )
    response = client.post(url, {**restriction, "confirmed_outputs": "1"}, headers=headers)
    assert response.status_code == 409 and response.json()["reload"] is True

    channel.refresh_from_db()
    assert channel_default(channel) == "post"
    assert channel_allows_images(channel, "post")
    response = client.post(
        url,
        {**restriction, "confirmed_outputs": "1", "revision": formats_revision(channel.jrc_channel)},
        headers=headers,
    )
    assert response.status_code == 200
    channel.refresh_from_db()
    assert not channel_allows_images(channel, "post")


@pytest.mark.parametrize("retry", [False, True])
def test_publisher_snapshot_cannot_publish_output_trashed_before_lock(content, user, channel, retry):
    from apps.jrc_channels.models import ChannelProfile

    ChannelProfile.objects.filter(social_account=channel).delete()
    output = content.platform_posts.get()
    output.status = "scheduled"
    output.retry_count = 1 if retry else 0
    output.next_retry_at = timezone.now() - timedelta(minutes=1) if retry else None
    output.scheduled_at = timezone.now() - timedelta(minutes=1)
    output.save()
    engine = PublishEngine()
    due = list(engine._get_due_platform_posts())
    assert [row.pk for row in due] == [output.pk]
    original_lock = Post.objects.select_for_update
    trashed = False

    def trash_before_claim(*args, **kwargs):
        nonlocal trashed
        # Run the real Trash mutation just as the publisher is about to lock the parent,
        # after it has read the due/retry snapshot. All querysets stay real.
        if not trashed:
            trashed = True
            trash_output(output, user)
        return original_lock(*args, **kwargs)

    with (
        patch.object(Post.objects, "select_for_update", side_effect=trash_before_claim),
        patch.object(engine, "_publish_platform_post") as publish,
    ):
        if retry:
            engine._process_retries()
        else:
            assert engine._publish_post_group(content, due) is False
    assert trashed
    publish.assert_not_called()
    assert PlatformPost.all_objects.get(pk=output.pk).trashed_at is not None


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


@pytest.mark.parametrize(
    "saved",
    [
        [],
        [{"format": "removed_format", "allows_images": False}],
        [{"format": "removed_format", "allows_images": False}, {"format": "post", "allows_images": True}],
    ],
)
def test_invalid_stored_formats_fall_back_and_skip_unknown(channel, workspace, user, client, saved):
    from apps.api.schemas import AccountSummary
    from apps.jrc_channels.models import ChannelProfile

    ChannelProfile.objects.filter(social_account=channel).update(output_formats=saved)
    channel.refresh_from_db()
    expected = ["post"] if len(saved) == 2 else ["short_form", "story", "post"]
    assert list(channel_formats(channel)) == expected
    assert channel_default(channel) == expected[0]
    assert [row["format"] for row in AccountSummary.from_social_account(channel).output_formats] == expected
    post = create_content(workspace, "Recovered defaults", user, social_account_ids=[channel.pk])
    assert post.platform_posts.get().output_format == expected[0]
    client.force_login(user)
    assert client.get(reverse("jrc_channels:profile", args=[workspace.pk])).status_code == 200
    # Saving a setting repairs data bypassing normal profile validation.
    change_channel_format(channel, "default", "post")
    assert channel_default(channel) == "post"


@pytest.mark.parametrize("status", ["published", "publishing"])
def test_protected_output_rejected_by_service_detail_api_and_calendar(
    content, channel, user, workspace, client, org_owner, status
):
    from apps.api.tests.test_content_api import api, make_key

    output = content.platform_posts.get()
    output.status = status
    output.save()
    with pytest.raises(ValidationError, match="published or publishing"):
        remove_content_channel(content, output.pk, user)
    key = make_key(workspace, user, accounts=[channel])
    assert api(key, "delete", f"{content.pk}/channels/{output.pk}").status_code == 422
    client.force_login(user)
    url = reverse("jrc_production:content_detail", args=[workspace.pk, content.pk])
    response = client.post(url, {"action": "remove_channel", "platform_post": output.pk})
    assert response.status_code == 200
    assert b"published or publishing" in response.content
    response = client.post(
        reverse("calendar:bulk_platform_action", args=[workspace.pk]),
        {"action": "delete", "platform_post_ids": [output.pk]},
    )
    assert response.status_code == 200 and response.json()["count"] == 0
    output.refresh_from_db()
    assert output.status == status and output.trashed_at is None


def test_queue_survives_until_last_active_output_on_account_is_trashed(content, user, channel, workspace):
    from apps.calendar.models import Queue, QueueEntry

    sibling = add_content_channel(content, channel.pk, user, "story")
    output = content.platform_posts.get(output_format="short_form")
    queue = Queue.objects.create(workspace=workspace, social_account=channel, name="Shared account queue")
    date = timezone.now() + timedelta(days=1)
    entry = QueueEntry.objects.create(queue=queue, post=content, assigned_slot_datetime=date)
    sibling.status, sibling.scheduled_at = "scheduled", date
    sibling.save()
    trash_output(output, user)
    assert QueueEntry.objects.get(pk=entry.pk).assigned_slot_datetime == date
    sibling.refresh_from_db()
    assert sibling.status == "scheduled" and sibling.scheduled_at == date
    trash_output(sibling, user)
    assert not QueueEntry.objects.filter(pk=entry.pk).exists()


@pytest.mark.parametrize("status", ["pending_review", "pending_client"])
def test_trashed_output_does_not_send_reminders_or_enter_bulk_decisions(content, user, channel, status):
    from apps.approvals.models import ApprovalReminder
    from apps.approvals.services import bulk_approve, bulk_reject
    from apps.approvals.tasks import check_approval_reminders

    output = content.platform_posts.get()
    # A draft sibling must not satisfy the active-output predicate on behalf of the trashed row.
    add_content_channel(content, channel.pk, user, "story")
    output.status = status
    output.save()
    trash_output(output, user)
    Post.objects.filter(pk=content.pk).update(updated_at=timezone.now() - timedelta(days=5))
    with patch("apps.approvals.tasks.notify") as notify:
        check_approval_reminders()
    notify.assert_not_called()
    assert not ApprovalReminder.objects.filter(post=content).exists()
    assert bulk_approve([content.pk], user, content.workspace) == []
    assert bulk_reject([content.pk], user, content.workspace, "Rejected") == []
    output.refresh_from_db()
    assert output.status == status and output.trashed_at is not None


@pytest.mark.parametrize("status", ["pending_client", "approved", "on_hold", "published"])
def test_portal_lists_and_counts_exclude_trashed_outputs(
    content, user, channel, workspace, client, django_user_model, status
):
    from apps.client_portal.models import MagicLinkToken

    output = content.platform_posts.get()
    add_content_channel(content, channel.pk, user, "story")
    output.status = status
    output.save()
    # Published historical data can already be in Trash from before the guard was introduced.
    PlatformPost.objects.filter(pk=output.pk).update(trashed_at=timezone.now())
    portal_user = django_user_model.objects.create_user(email="portal@example.invalid", tos_accepted_at=timezone.now())
    WorkspaceMembership.objects.create(user=portal_user, workspace=workspace, workspace_role="client")
    token = MagicLinkToken.objects.create(user=portal_user, workspace=workspace)
    client.post(reverse("client_portal:magic_link_entry", args=[token.token]))
    dashboard = client.get(reverse("client_portal:dashboard"))
    assert dashboard.status_code == 200
    assert dashboard.context["pending_count"] == 0
    assert list(dashboard.context["recent_published"]) == []
    queue = client.get(reverse("client_portal:approval_queue"))
    assert queue.status_code == 200
    assert content.title.encode() not in queue.content
    published = client.get(reverse("client_portal:published"))
    assert published.status_code == 200
    assert content.title.encode() not in published.content


def test_trash_dialog_keeps_address_client_across_other_tab_and_filter(content, user, workspace, organization, client):
    from apps.workspaces.models import Workspace

    other = Workspace.objects.create(organization=organization, name="Other tab")
    WorkspaceMembership.objects.create(user=user, workspace=other, workspace_role="owner")
    output = content.platform_posts.get()
    trash_output(output, user)
    client.force_login(user)
    detail = client.get(reverse("jrc_production:content_detail", args=[workspace.pk, content.pk]))
    assert f"?client={workspace.pk}&amp;post={content.pk}".encode() in detail.content
    client.get(reverse("jrc_production:board"), {"client": other.pk})
    query = f"?client={workspace.pk}&post={content.pk}&dialog=1&type=output"
    response = client.get(reverse("jrc_production:trash") + query, HTTP_HX_REQUEST="true")
    assert response.status_code == 200 and content.title.encode() in response.content
    assert f'name="client" value="{workspace.pk}"'.encode() in response.content
    assert f"?client={workspace.pk}&amp;post={content.pk}".encode() in response.content
    client.get(reverse("jrc_production:board"), {"client": other.pk})
    response = client.post(
        reverse("jrc_production:trash_action") + query,
        {"type": "output", "id": output.pk, "action": "restore"},
        HTTP_HX_REQUEST="true",
    )
    assert response.status_code == 200 and content.platform_posts.exists()
    client.get(reverse("jrc_production:board"), {"client": other.pk})
    assert client.get(reverse("jrc_production:trash"), {"client": uuid.uuid4()}).status_code == 404


@pytest.mark.parametrize("view", ["month", "week"])
def test_calendar_views_hide_trashed_outputs_but_keep_active_sibling(content, user, channel, workspace, client, view):
    sibling = add_content_channel(content, channel.pk, user, "story")
    output = content.platform_posts.get(output_format="short_form")
    date = timezone.now() + timedelta(days=1)
    for row in [output, sibling]:
        row.status, row.scheduled_at = "scheduled", date
        row.save()
    trash_output(output, user)
    client.force_login(user)
    response = client.get(
        reverse("calendar:calendar", args=[workspace.pk]),
        {"mode": "calendar", "view": view, "date": date.date().isoformat()},
    )
    assert response.status_code == 200
    assert str(output.pk).encode() not in response.content
    assert str(sibling.pk).encode() in response.content


def test_organization_overview_hides_video_versions_of_trashed_output(content, user, client, org_owner):
    output = content.platform_posts.get()
    asset = VideoAsset.objects.create(platform_post=output, ff_asset_id=uuid.uuid4())
    VideoVersion.objects.create(video=asset, number=1, ff_version_id=uuid.uuid4(), status="ready")
    client.force_login(user)
    url = reverse("jrc_production:overview_content", args=[content.pk])
    response = client.get(url)
    assert response.status_code == 200 and len(response.context["videos"]) == 1
    trash_output(output, user)
    response = client.get(url)
    assert response.status_code == 200 and response.context["videos"] == []
