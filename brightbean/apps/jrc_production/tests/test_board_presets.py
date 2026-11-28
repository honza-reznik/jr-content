from datetime import UTC, datetime

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.composer.models import ContentCategory, Post
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.board_presets import DEFAULT_PROPERTIES
from apps.jrc_production.models import BoardPreset
from apps.jrc_production.services import create_content
from apps.members.models import WorkspaceMembership
from apps.workspaces.models import Workspace

pytestmark = pytest.mark.django_db
BOARD = reverse("jrc_production:board")
SAVE = reverse("jrc_production:save_board_preset")


def board(member, workspace):
    http = Client()
    http.force_login(member)
    assert http.get(BOARD, {"client": workspace.pk}).status_code == 200
    return http


def member(workspace, role):
    user = User.objects.create_user(email=f"{role}@views.example.invalid", name=role, tos_accepted_at=timezone.now())
    WorkspaceMembership.objects.create(workspace=workspace, user=user, workspace_role=role)
    return user


def create_preset(http, workspace, name, scope, **settings):
    response = http.post(
        SAVE,
        {"workspace": workspace.pk, "action": "create", "name": name, "scope": scope, "properties": "", **settings},
    )
    assert response.status_code == 200, response.content
    return BoardPreset.objects.get(workspace=workspace, name=name)


def change(http, preset, action, **data):
    return http.post(SAVE, {"workspace": preset.workspace_id, "id": preset.pk, "action": action, **data})


def test_shared_view_management_for_team_and_client_and_read_only_for_viewer(workspace, user):
    owner = board(user, workspace)
    client = board(member(workspace, "client"), workspace)
    editor = board(member(workspace, "editor"), workspace)
    viewer = board(member(workspace, "viewer"), workspace)

    shared = create_preset(client, workspace, "For all", "shared", properties="category,author")
    assert shared.owner_id is None
    assert change(editor, shared, "rename", name="Renewed").status_code == 200
    assert change(owner, shared, "update", properties="thumbnail,channels").status_code == 200
    assert change(client, shared, "default", enabled="1").status_code == 200
    page = viewer.get(BOARD)
    assert page.context["active_preset"] == shared
    assert b'data-board-properties="thumbnail channels"' in page.content
    assert b'aria-label="Save as new view"' not in page.content
    assert b'aria-label="View options"' not in page.content
    for action in ("create", "rename", "update", "default", "delete"):
        assert change(viewer, shared, action, scope="personal").status_code == 403
    assert change(client, shared, "delete").status_code == 200
    assert viewer.get(BOARD).context["active_preset"] is None


def test_personal_views_and_defaults_are_private_and_override_shared_default(workspace, user):
    owner = board(user, workspace)
    client_user = member(workspace, "client")
    client = board(client_user, workspace)
    shared = create_preset(owner, workspace, "Shared", "shared")
    first = create_preset(client, workspace, "First", "personal")
    last = create_preset(client, workspace, "Last", "personal")
    assert last.owner_id == client_user.pk

    assert change(owner, shared, "default", enabled="1").status_code == 200
    assert change(client, first, "default", enabled="1").status_code == 200
    assert change(client, last, "default", enabled="1").status_code == 200
    first.refresh_from_db()
    assert not first.is_default
    assert client.get(BOARD).context["active_preset"] == last
    assert owner.get(BOARD).context["active_preset"] == shared
    assert last not in owner.get(BOARD).context["board_presets"]
    assert owner.get(BOARD, {"view": last.pk}).status_code == 404
    for action in ("rename", "update", "default", "delete"):
        assert change(owner, last, action).status_code == 404

    plain = client.get(BOARD, {"view": "board"})
    assert plain.context["active_preset"] is None
    assert plain.context["visible_properties"].split() == list(DEFAULT_PROPERTIES)
    assert change(client, last, "default", enabled="0").status_code == 200
    assert client.get(BOARD).context["active_preset"] == shared


def test_views_and_filter_ids_are_scoped_to_the_workspace(workspace, organization, user):
    http = board(user, workspace)
    other = Workspace.objects.create(organization=organization, name="Second client")
    WorkspaceMembership.objects.create(workspace=other, user=user, workspace_role="owner")
    preset = create_preset(http, workspace, "First client view", "shared")
    foreign_channel = create_manual_channel(other, "instagram", "Other channel")
    foreign_category = ContentCategory.objects.create(workspace=other, name="Other category")
    for field, value in {"channel": foreign_channel.pk, "category": foreign_category.pk}.items():
        assert http.get(BOARD, {field: value}).status_code == 400
        assert change(http, preset, "update", properties="", **{field: value}).status_code == 400
    assert change(http, preset, "update", properties="channels,unknown").status_code == 400
    assert (
        change(http, preset, "update", properties="", date_from="2026-12-01", date_to="2026-11-01").status_code == 400
    )

    assert http.get(BOARD, {"client": other.pk}).context["board_presets"] == []
    assert http.get(BOARD, {"view": preset.pk}).status_code == 404
    assert change(http, preset, "delete").status_code == 409
    assert http.post(SAVE, {"workspace": other.pk, "action": "delete", "id": preset.pk}).status_code == 404
    assert BoardPreset.objects.filter(pk=preset.pk).exists()


def test_saved_filters_apply_together_and_keep_quick_and_full_search(workspace, user):
    workspace.timezone = "Europe/Prague"
    workspace.save(update_fields=["timezone"])
    http = board(user, workspace)
    colleague = member(workspace, "editor")
    channel = create_manual_channel(workspace, "instagram", "Local channel")
    category = ContentCategory.objects.create(workspace=workspace, name="Interviews")
    for title, changes in {
        "Match": {},
        "Wrong phase": {"stage": "idea"},
        "Previous local day": {"date": datetime(2026, 11, 27, 22, 30, tzinfo=UTC)},
        "Wrong author": {"author": colleague},
        "No category": {"category": None},
        "No channel": {"channels": []},
    }.items():
        author = changes.get("author", user)
        post = create_content(
            workspace,
            title,
            author,
            stage=changes.get("stage", "script"),
            social_account_ids=changes.get("channels", [channel.pk]),
        )
        timing = changes.get("date", datetime(2026, 11, 27, 23, 30, tzinfo=UTC))
        Post.objects.filter(pk=post.pk).update(category=changes.get("category", category), caption="Full text")
        if changes.get("channels") != []:
            post.platform_posts.update(proposed_publish_at=timing)

    preset = create_preset(
        http,
        workspace,
        "Interview script",
        "shared",
        channel=channel.pk,
        category=category.pk,
        author=user.pk,
        stage="script",
        only_mine="1",
        date_from="2026-11-28",
        date_to="2026-11-28",
        q="Full text",
        title="Match",
        properties="author,category",
    )
    response = http.get(BOARD, {"view": preset.pk})
    assert response.context["total"] == 1
    assert response.context["quick_query"] == "Match"
    assert response.context["search_query"] == "Full text"
    assert response.context["selected_stage"] == "script"
    assert b"Match</a></h3>" in response.content
    assert 'board-property="category"' in response.content.decode()
    assert board(colleague, workspace).get(BOARD, {"view": preset.pk}).context["total"] == 0

    # Empty overrides clear saved criteria, even with the view selected.
    response = http.get(BOARD, {"view": preset.pk, "filters": "1", "properties": ""})
    assert response.context["total"] == 6
    assert response.context["visible_properties"] == ""


def test_removed_filter_option_does_not_break_a_saved_view(workspace, user):
    http = board(user, workspace)
    category = ContentCategory.objects.create(workspace=workspace, name="Temporary")
    preset = create_preset(http, workspace, "Category view", "personal", category=category.pk)
    category.delete()
    response = http.get(BOARD, {"view": preset.pk})
    assert response.status_code == 200
    assert response.context["board_filter_form"].cleaned_data["category"] == ""
