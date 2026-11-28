from datetime import timedelta
from urllib.parse import urlencode

import pytest
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from apps.composer.models import PlatformPost, Post
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.services import create_content
from apps.jrc_production.trash import trash_content, trash_output
from apps.jrc_production.trash_views import TRASH_TYPES
from apps.jrc_texts.services import create_initial_concept, version_action
from apps.jrc_thumbnails.models import ChannelThumbnail
from apps.jrc_thumbnails.services import trash_thumbnail
from apps.jrc_video.carousel import change_items
from apps.jrc_video.models import ContentItem
from apps.members.models import WorkspaceMembership
from apps.members.permissions import can_manage_trash
from apps.workspaces.models import Workspace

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
        version = create_initial_concept(post, post.author, "Initial concept")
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


@pytest.mark.parametrize(
    "role, own, can_manage",
    [
        ("owner", False, True),
        ("client", False, True),
        ("viewer", False, False),
        ("editor", False, True),
        ("contributor", False, False),
        ("contributor", True, True),
    ],
)
@pytest.mark.parametrize("kind", ["content", "output", "version", "item", "thumbnail"])
def test_trash_role_matrix_on_http(client, draft, user, django_user_model, role, own, can_manage, kind):
    post, output = draft
    actor = django_user_model.objects.create_user(
        email="trash-actor@example.invalid", name="Trash actor", tos_accepted_at=timezone.now()
    )
    WorkspaceMembership.objects.create(user=actor, workspace=post.workspace, workspace_role=role)
    if own:
        post.author = actor
        post.save(update_fields=["author"])
    client.force_login(actor)
    item, response, move_as_owner = move_request(client, kind, post, output, user)
    item.refresh_from_db()
    if can_manage:
        assert response.status_code in {200, 204, 302}
        assert item.trashed_at is not None
    else:
        assert response.status_code in {403, 404}
        assert item.trashed_at is None
        move_as_owner()
        item.refresh_from_db()
        manage = TRASH_TYPES[kind][2]
        for permanently in (False, True):
            with pytest.raises(PermissionDenied):
                manage(item.pk, actor, permanently=permanently)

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
    assert payload["can_manage"] is can_manage_trash(
        WorkspaceMembership.objects.get(user=actor, workspace=post.workspace)
    )
    assert payload["can_manage_items"] is can_manage
    [record] = payload["items"]
    assert record["id"] == str(item.pk)
    assert record["trashed_by"] == (actor if can_manage else user).display_name
    assert record["can_manage"] is can_manage
    operations = ("restore", "restore_all", "purge") if can_manage else ("restore", "restore_all", "purge", "empty")
    for operation in operations:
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


@pytest.mark.parametrize("operation", ["restore_all", "empty"])
def test_contributor_bulk_trash_actions_only_change_own_items(client, draft, user, django_user_model, operation):
    foreign, _ = draft
    contributor = django_user_model.objects.create_user(
        email="trash-contributor@example.invalid", tos_accepted_at=timezone.now()
    )
    WorkspaceMembership.objects.create(user=contributor, workspace=foreign.workspace, workspace_role="contributor")
    own = Post.objects.create(workspace=foreign.workspace, author=contributor, title="Own content")
    trash_content(foreign, user)
    trash_content(own, contributor)
    client.force_login(contributor)
    query = {"client": foreign.workspace_id}
    page = client.get(reverse("jrc_production:trash"), query)
    assert page.content.count(b">Restore<") == 1
    assert b">Restore available items<" in page.content
    assert b">Delete available items<" in page.content
    action = reverse("jrc_production:trash_action") + "?" + urlencode(query)
    response = client.post(
        action, {"action": operation}, content_type="application/json", HTTP_ACCEPT="application/json"
    )
    assert response.status_code == 200
    assert not response.json()["error"]
    [remaining] = response.json()["items"]
    assert remaining["id"] == str(foreign.pk)
    assert not remaining["can_manage"]
    assert Post.all_objects.filter(pk=foreign.pk, trashed_at__isnull=False).exists()
    assert Post.all_objects.filter(pk=own.pk, trashed_at__isnull=True).exists() == (operation == "restore_all")
    assert Post.all_objects.filter(pk=own.pk).exists() == (operation == "restore_all")


def test_trash_uses_the_role_in_the_selected_workspace(client, draft, user, django_user_model):
    client_post, _ = draft
    viewer_workspace = Workspace.objects.create(organization=client_post.workspace.organization, name="Read only")
    actor = django_user_model.objects.create_user(
        email="trash-mixed-role@example.invalid", tos_accepted_at=timezone.now()
    )
    WorkspaceMembership.objects.create(user=actor, workspace=client_post.workspace, workspace_role="client")
    WorkspaceMembership.objects.create(user=actor, workspace=viewer_workspace, workspace_role="viewer")
    trash_content(client_post, user)
    viewer_post = Post.all_objects.create(workspace=viewer_workspace, title="Visible", trashed_at=timezone.now())
    client.force_login(actor)
    trash_url = reverse("jrc_production:trash")
    action_url = reverse("jrc_production:trash_action")
    client_query = {"client": client_post.workspace_id}
    viewer_query = {"client": viewer_workspace.pk}

    for post, query, allowed in ((client_post, client_query, True), (viewer_post, viewer_query, False)):
        response = client.get(trash_url, query, HTTP_ACCEPT="application/json")
        [record] = response.json()["items"]
        assert record["id"] == str(post.pk)
        assert record["can_manage"] is allowed
    payload = {"action": "purge", "type": "content", "id": str(viewer_post.pk)}
    for query, status in ((client_query, 404), (viewer_query, 403)):
        response = client.post(action_url + "?" + urlencode(query), payload, content_type="application/json")
        assert response.status_code == status
    assert client.post(action_url + "?" + urlencode(client_query), {"action": "empty"}).status_code == 200
    assert not Post.all_objects.filter(pk=client_post.pk).exists()
    assert Post.all_objects.filter(pk=viewer_post.pk, trashed_at__isnull=False).exists()


@pytest.mark.parametrize(
    "role,can_keep_schedule",
    [("owner", True), ("editor", False), ("contributor", False), ("client", False)],
)
def test_restoring_planned_output_drops_saved_date_without_schedule_permission(
    draft, user, django_user_model, role, can_keep_schedule
):
    post, output = draft
    date = timezone.now() + timedelta(days=1)
    output.scheduled_at = date
    output.save(update_fields=["scheduled_at"])
    trash_output(output, user)

    actor = django_user_model.objects.create_user(
        email=f"trash-restore-{role}@example.invalid", name="Trash restorer", tos_accepted_at=timezone.now()
    )
    WorkspaceMembership.objects.create(user=actor, workspace=post.workspace, workspace_role=role)
    if role == "contributor":
        post.author = actor
        post.save(update_fields=["author"])

    from apps.jrc_production.trash import manage_output_trash

    manage_output_trash(output.pk, actor)
    output.refresh_from_db()
    assert output.trashed_at is None
    assert output.scheduled_at == (date if can_keep_schedule else None)


def test_detail_trash_undo_is_tied_to_one_removal(client, draft, user):
    post, output = draft
    client.force_login(user)
    url = reverse("jrc_production:channels", args=[post.workspace_id, post.pk])
    remove = {"action": "remove_channel", "platform_post": output.pk}
    first = client.post(url, remove).json()["undo"]
    assert client.post(first["url"], {"token": first["token"]}, content_type="application/json").status_code == 200
    second = client.post(url, remove).json()["undo"]
    assert client.post(first["url"], {"token": first["token"]}, content_type="application/json").status_code == 409
    assert not post.platform_posts.exists()
    assert client.post(second["url"], {"token": second["token"]}, content_type="application/json").status_code == 200
    assert post.platform_posts.get().pk == output.pk
