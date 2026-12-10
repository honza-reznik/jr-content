from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.composer.models import ContentCategory, Post
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.board_presets import BOARD_QUERY_KEY, DEFAULT_PROPERTIES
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
    viewer_user = member(workspace, "viewer")
    viewer = board(viewer_user, workspace)

    shared = create_preset(client, workspace, "For all", "shared", properties="category,author")
    assert shared.owner_id is None
    assert b"Save for all" in client.get(BOARD, {"client": workspace.pk}).content
    assert b"Save as new view" in client.get(BOARD, {"client": workspace.pk}).content
    owner_page = client.get(BOARD, {"client": workspace.pk}).content
    assert b'data-view-action="create"' not in owner_page
    assert b">+</button>" not in owner_page and ">⋯</summary>".encode() in owner_page
    # P2-B45: board-presets.js recognises a shared view by this attribute, not by its accessible text.
    assert b'data-preset-scope="shared"' in client.get(BOARD, {"client": workspace.pk}).content
    assert b"data-preset-properties" in owner_page
    assert b'data-view-action="rename" data-view-id=' in owner_page
    assert f'data-view-action="update" data-view-id="{shared.pk}"'.encode() in owner_page
    assert b'aria-label="View options"' not in owner_page
    assert change(editor, shared, "rename", name="Renewed").status_code == 200
    assert change(owner, shared, "update", properties="thumbnail,channels").status_code == 200
    assert change(client, shared, "default", enabled="1").status_code == 200
    page = viewer.get(BOARD)
    assert page.context["active_preset"] == shared
    assert b'data-board-properties="thumbnail channels"' in page.content
    assert b"Save as new view" in page.content
    assert b"Save for all" not in page.content
    assert b"Everyone in this client" not in page.content
    assert f'data-view-action="update" data-view-id="{shared.pk}"'.encode() not in page.content
    assert f'data-view-action="rename" data-view-id="{shared.pk}"'.encode() not in page.content
    assert f'data-view-action="delete" data-view-id="{shared.pk}"'.encode() not in page.content
    assert b'aria-label="View options"' not in page.content
    assert change(viewer, shared, "create", scope="shared").status_code == 403
    for action in ("rename", "update", "default", "delete"):
        assert change(viewer, shared, action).status_code == 403
    personal = create_preset(viewer, workspace, "Mine", "personal")
    assert personal.owner_id == viewer_user.pk
    viewer_page = viewer.get(BOARD)
    assert f'data-view-action="update" data-view-id="{personal.pk}"'.encode() in viewer_page.content
    assert change(viewer, personal, "rename", name="My view").status_code == 200
    assert change(viewer, personal, "update", properties="author").status_code == 200
    assert change(viewer, personal, "default", enabled="1").status_code == 200
    assert viewer.get(BOARD).context["active_preset"] == personal
    assert change(viewer, personal, "delete").status_code == 200
    assert viewer.get(BOARD).context["active_preset"] == shared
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
    personal_default_page = client.get(BOARD)
    assert personal_default_page.context["active_preset"] == last
    assert b'<span class="board-sr"> (default)</span>' in personal_default_page.content
    assert owner.get(BOARD).context["active_preset"] == shared
    assert last not in owner.get(BOARD).context["board_presets"]
    unavailable = owner.get(BOARD, {"view": last.pk, "filters": "1", "only_mine": "1", "properties": ""})
    assert unavailable.status_code == 200
    assert unavailable.context["active_preset"] == shared
    assert b"That view is unavailable." in unavailable.content
    assert str(last.pk) not in owner.session[BOARD_QUERY_KEY]
    assert "only_mine" not in owner.session[BOARD_QUERY_KEY]
    assert "properties" not in owner.session[BOARD_QUERY_KEY]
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
        invalid = http.get(BOARD, {field: value})
        assert invalid.status_code == 400
        assert invalid["Content-Type"].startswith("text/plain")
        assert change(http, preset, "update", properties="", **{field: value}).status_code == 400
    assert change(http, preset, "update", properties="channels,unknown").status_code == 400
    assert (
        change(http, preset, "update", properties="", date_from="2026-12-01", date_to="2026-11-01").status_code == 400
    )

    assert http.get(BOARD, {"client": other.pk}).context["board_presets"] == []
    unavailable = http.get(BOARD, {"view": preset.pk})
    assert unavailable.status_code == 200
    assert unavailable.context["board_view_key"] == "board"
    assert unavailable.context["board_view_unavailable"]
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


def test_board_can_be_the_personal_default_even_with_a_shared_default(workspace, user):
    owner = board(user, workspace)
    viewer_user = member(workspace, "viewer")
    viewer = board(viewer_user, workspace)
    shared = create_preset(owner, workspace, "Shared default", "shared")
    personal = create_preset(viewer, workspace, "Personal default", "personal")
    assert change(owner, shared, "default", enabled="1").status_code == 200
    assert change(viewer, personal, "default", enabled="1").status_code == 200

    def set_board(enabled):
        return viewer.post(SAVE, {"workspace": workspace.pk, "id": "board", "action": "default", "enabled": enabled})

    assert set_board("1").status_code == 200
    assert set_board("1").status_code == 200
    page = board(viewer_user, workspace).get(BOARD)
    assert page.context["board_view_key"] == "board"
    assert page.context["board_presets"] == [personal, shared]
    assert b"Remove personal default" in page.content
    assert b'<span class="board-sr"> (default)</span>' in page.content
    assert owner.get(BOARD).context["active_preset"] == shared
    assert change(viewer, personal, "default", enabled="1").status_code == 200
    assert not BoardPreset.objects.filter(workspace=workspace, owner=viewer_user, is_builtin=True).exists()
    assert set_board("1").status_code == 200
    assert set_board("0").status_code == 200
    assert viewer.get(BOARD).context["active_preset"] == shared


def test_stage_options_follow_board_columns_when_approvals_are_disabled(workspace, user):
    workspace.approval_workflow_mode = "optional"
    workspace.save(update_fields=["approval_workflow_mode"])
    http = board(user, workspace)
    channel = create_manual_channel(workspace, "instagram", "Local channel")
    post = create_content(workspace, "Previously approved", user, social_account_ids=[channel.pk])
    post.platform_posts.update(status="approved")
    preset = create_preset(http, workspace, "Pending review", "personal", stage="review")
    assert http.get(BOARD, {"view": preset.pk}).context["selected_stage"] == "review"

    workspace.approval_workflow_mode = "none"
    workspace.save(update_fields=["approval_workflow_mode"])
    page = http.get(BOARD, {"view": preset.pk})
    columns = {column["value"]: column["cards"] for column in page.context["columns"]}
    stages = dict(page.context["board_filter_form"].fields["stage"].choices)
    assert set(columns) == stages.keys() - {""}
    assert not {"review", "approved"}.intersection(columns)
    assert page.context["selected_stage"] == ""
    assert [card["post"] for card in columns["editing"]] == [post]
    assert change(http, preset, "update", properties="", stage="review").status_code == 400


def test_session_recovers_removed_filters_and_keeps_valid_overrides(workspace, user):
    http = board(user, workspace)
    category = ContentCategory.objects.create(workspace=workspace, name="Removed")
    channel = create_manual_channel(workspace, "instagram", "Removed")
    preset = create_preset(http, workspace, "Filter changes", "personal", stage="idea")
    response = http.get(BOARD, {"view": preset.pk, "category": category.pk, "channel": channel.pk, "only_mine": "1"})
    assert response.status_code == 200
    category.delete()
    channel.delete()

    stored = http.session[BOARD_QUERY_KEY]
    response = http.get(f"{BOARD}?{stored}")
    assert response.status_code == 200
    assert response.context["board_view_key"] == str(preset.pk)
    assert response.context["selected_stage"] == "idea"
    assert response.context["board_filter_form"].cleaned_data["only_mine"]
    query = parse_qs(http.session[BOARD_QUERY_KEY])
    assert "category" not in query and "channel" not in query
    assert query["only_mine"] == ["1"]


def test_session_properties_survive_a_move_without_javascript(workspace, user):
    http = board(user, workspace)
    post = create_content(workspace, "Move this card", user)
    preset = create_preset(http, workspace, "Filtered", "personal", properties="thumbnail", only_mine="1")
    assert http.get(BOARD, {"view": preset.pk}).status_code == 200
    source = http.session[BOARD_QUERY_KEY]
    properties = {"workspace": workspace.pk, "action": "remember_properties", "source": source, "properties": ""}
    assert http.post(SAVE, properties).status_code == 204
    assert http.post(SAVE, {**properties, "properties": "invalid"}).status_code == 400
    response = http.post(
        reverse("jrc_production:move", kwargs={"workspace_id": workspace.pk, "post_id": post.pk}),
        {"stage": "script", "expected_stage": "idea"},
        follow=True,
    )
    assert response.context["board_view_key"] == str(preset.pk)
    assert response.context["board_filter_form"].cleaned_data["only_mine"]
    assert response.context["visible_properties"] == ""
    assert parse_qs(urlsplit(response.redirect_chain[0][0]).query)["view"] == [str(preset.pk)]
    assert http.get(BOARD, {"view": "board"}).status_code == 200
    assert http.post(SAVE, properties).status_code == 204
    assert "properties" not in http.session[BOARD_QUERY_KEY]


def test_save_for_me_updates_personal_preset_after_switching_views(workspace, user):
    http = board(user, workspace)
    preset = create_preset(http, workspace, "My view", "personal", properties="thumbnail", only_mine="1")
    assert http.get(BOARD, {"view": "board"}).status_code == 200

    rejected = change(http, preset, "save_personal_properties", properties="unknown")
    assert rejected.status_code == 400
    preset.refresh_from_db()
    assert preset.properties == ["thumbnail"]
    saved = change(http, preset, "save_personal_properties", properties="category")
    assert saved.status_code == 200 and saved.json()["saved"] is True
    page = board(user, workspace).get(BOARD, {"view": preset.pk})
    assert page.context["visible_properties"] == "category"
    assert page.context["board_filter_form"].cleaned_data["only_mine"]


def test_save_for_me_for_shared_and_builtin_views_is_private(workspace, user):
    owner = board(user, workspace)
    viewer_user = member(workspace, "viewer")
    viewer = board(viewer_user, workspace)
    shared = create_preset(owner, workspace, "Shared", "shared", properties="thumbnail")
    owner_private = create_preset(owner, workspace, "Private", "personal", properties="author")

    assert change(viewer, owner_private, "save_personal_properties", properties="category").status_code == 404
    assert change(viewer, shared, "save_personal_properties", properties="").json() == {"saved": True}
    assert viewer.post(
        SAVE,
        {"workspace": workspace.pk, "id": "board", "action": "save_personal_properties", "properties": "category"},
    ).json() == {"saved": True}

    fresh = board(viewer_user, workspace)
    assert fresh.get(BOARD, {"view": shared.pk}).context["visible_properties"] == ""
    assert fresh.get(BOARD, {"view": "board"}).context["visible_properties"] == "category"
    assert owner.get(BOARD, {"view": shared.pk}).context["visible_properties"] == "thumbnail"
    assert owner.get(BOARD, {"view": "board"}).context["visible_properties"] == " ".join(DEFAULT_PROPERTIES)


def test_save_for_all_replaces_only_the_saving_users_override_for_that_view(workspace, user):
    owner = board(user, workspace)
    viewer = board(member(workspace, "viewer"), workspace)
    shared = create_preset(owner, workspace, "Shared", "shared", properties="thumbnail")
    other = create_preset(owner, workspace, "Other view", "shared", properties="thumbnail")

    assert change(owner, shared, "save_personal_properties", properties="category").status_code == 200
    assert change(owner, other, "save_personal_properties", properties="author").status_code == 200
    assert change(viewer, shared, "save_personal_properties", properties="comments").status_code == 200
    assert owner.get(BOARD, {"view": shared.pk}).context["visible_properties"] == "category"

    rejected = change(owner, shared, "update", properties="invalid")
    assert rejected.status_code == 400
    assert owner.get(BOARD, {"view": shared.pk}).context["visible_properties"] == "category"

    saved = change(owner, shared, "update", properties="channels")
    assert saved.status_code == 200
    url = saved.json()["url"]
    assert owner.get(url).context["visible_properties"] == "channels"
    assert board(user, workspace).get(url).context["visible_properties"] == "channels"
    assert viewer.get(url).context["visible_properties"] == "comments"
    assert owner.get(BOARD, {"view": other.pk}).context["visible_properties"] == "author"
