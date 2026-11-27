from urllib.parse import urlencode

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.composer.models import PlatformPost, Post
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.services import create_content
from apps.jrc_production.trash import trash_content, trash_output
from apps.jrc_texts.services import create_initial_concept, version_action
from apps.jrc_thumbnails.models import ChannelThumbnail
from apps.jrc_thumbnails.services import trash_thumbnail
from apps.jrc_video.carousel import change_items
from apps.jrc_video.models import ContentItem
from apps.members.models import WorkspaceMembership

pytestmark = pytest.mark.django_db


@pytest.fixture
def draft(workspace, user):
    channel = create_manual_channel(workspace, "instagram", "Test channel")
    post = create_content(workspace, "Test content", user, social_account_ids=[channel.pk])
    output = post.platform_posts.get()
    profile = channel.jrc_channel
    profile.output_formats = [{"format": output.output_format, "allows_images": True}]
    profile.save(update_fields=["output_formats"])
    return post, output


def move_request(client, kind, post, output, user):
    args = [post.workspace_id, post.pk]
    if kind == "content":
        return post, client.post(reverse("composer:post_delete", args=args)), lambda: trash_content(post, user)
    if kind == "output":
        response = client.post(
            reverse("jrc_production:channels", args=args), {"action": "remove_channel", "platform_post": output.pk}
        )
        return output, response, lambda: trash_output(output, user)
    if kind == "version":
        version = create_initial_concept(post, user, "Initial concept")
        version_action(version.pk, user, "duplicate")
        response = client.post(
            reverse("jrc_texts:version_action", args=[*args, version.pk]),
            {"action": "trash"},
            content_type="application/json",
        )
        return version, response, lambda: version_action(version.pk, user, "trash")
    if kind == "item":
        item = ContentItem.objects.create(platform_post=output, kind="image", position=1)
        response = client.post(
            reverse("jrc_video:items_action", args=[*args, output.pk]), {"action": "trash", "item": item.pk}
        )
        return item, response, lambda: change_items(post, output, user, trash_id=item.pk)
    thumbnail = ChannelThumbnail.objects.create(
        post=post, platform_post=output, number=1, content_type="image/png", size=1, width=1, height=1
    )
    response = client.post(reverse("jrc_thumbnails:trash", args=[*args, output.pk, thumbnail.pk]))
    return thumbnail, response, lambda: trash_thumbnail(thumbnail, user)


@pytest.mark.parametrize("role", ["owner", "client", "viewer"])
@pytest.mark.parametrize("kind", ["content", "output", "version", "item", "thumbnail"])
def test_trash_role_matrix_on_http(client, draft, user, django_user_model, role, kind):
    post, output = draft
    actor = django_user_model.objects.create_user(
        email="trash-actor@example.invalid", name="Trash actor", tos_accepted_at=timezone.now()
    )
    WorkspaceMembership.objects.create(user=actor, workspace=post.workspace, workspace_role=role)
    client.force_login(actor)
    item, response, move_as_owner = move_request(client, kind, post, output, user)
    item.refresh_from_db()
    can_manage = role != "viewer"
    if can_manage:
        assert response.status_code in {200, 204, 302}
        assert item.trashed_at is not None
    else:
        assert response.status_code in {403, 404}
        assert item.trashed_at is None
        move_as_owner()
        item.refresh_from_db()

    entries = {"client": post.workspace_id, "type": kind}
    dialog = {**entries, "post": post.pk, "dialog": "1"}
    for query in (entries, dialog):
        page = client.get(reverse("jrc_production:trash"), query)
        assert page.status_code == 200
        [record] = page.context["cards"]
        assert record["id"] == item.pk
        assert record["date"] == item.trashed_at
        assert record["actor"] == (actor if can_manage else user)
        assert b"<time datetime=" in page.content
        for button in (b">Restore<", b">Restore all<", b">Delete permanently<", b">Empty trash<"):
            assert (button in page.content) == can_manage

    action_url = reverse("jrc_production:trash_action") + "?" + urlencode(dialog)
    payload = client.get(reverse("jrc_production:trash"), dialog, HTTP_ACCEPT="application/json").json()
    assert payload["can_manage"] == can_manage
    [record] = payload["items"]
    assert record["id"] == str(item.pk)
    assert record["trashed_by"] == (actor if can_manage else user).display_name
    for operation in ("restore", "restore_all", "purge", "empty"):
        response = client.post(
            action_url,
            {"action": operation, "type": kind, "id": str(item.pk)},
            content_type="application/json",
            HTTP_ACCEPT="application/json",
        )
        if not can_manage:
            assert response.status_code == 403
            item.refresh_from_db()
            assert item.trashed_at is not None
        elif operation in {"restore", "restore_all"}:
            assert response.status_code == 200, operation
            item.refresh_from_db()
            assert item.trashed_at is None
            assert getattr(item, "trashed_by_id", None) is None
            move_as_owner()
        else:
            assert response.status_code == 200, operation
            with pytest.raises(type(item).DoesNotExist):
                item.refresh_from_db()
            break


@pytest.mark.parametrize("role", ["owner", "client"])
def test_bulk_trash_actions_keep_the_filter_and_show_unknown_actor(client, draft, user, role):
    post, output = draft
    other = Post.all_objects.create(
        workspace=post.workspace, author=user, title="Older content", trashed_at=timezone.now()
    )
    PlatformPost.all_objects.filter(pk=output.pk).update(trashed_at=timezone.now())
    WorkspaceMembership.objects.filter(workspace=post.workspace, user=user).update(workspace_role=role)
    client.force_login(user)
    url = reverse("jrc_production:trash")
    page = client.get(url, {"client": post.workspace_id})
    assert page.status_code == 200
    assert page.content.decode().count("Deleted by —") == 2

    action = reverse("jrc_production:trash_action") + "?" + urlencode({"client": post.workspace_id, "type": "output"})
    assert client.post(action, {"action": "empty"}).status_code == 200
    assert not PlatformPost.all_objects.filter(pk=output.pk).exists()
    assert Post.all_objects.filter(pk=other.pk, trashed_at__isnull=False).exists()
