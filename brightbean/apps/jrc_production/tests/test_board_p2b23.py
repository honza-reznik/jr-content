"""P2-B23: board – New content window, column "+", selection and action bar, Undo of Trash, refusal reasons, search."""

import json
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.composer.models import Post
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.models import PipelineStage, ShotlistItem, ShotlistVersion
from apps.jrc_production.services import (
    available_moves,
    content_membership,
    create_content,
    move_refusal,
    pipeline_stage,
)
from apps.jrc_texts.models import TextDocument
from apps.members.models import WorkspaceMembership

pytestmark = pytest.mark.django_db

BOARD = reverse("jrc_production:board")
CREATE = reverse("jrc_production:create")
ACTIONS = reverse("jrc_production:board_actions")
XHR = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
ROLES = ["owner", "manager", "editor", "contributor", "client", "viewer"]
GENERIC = "You cannot make this move. Check your permissions and the current stage."


@pytest.fixture
def channel(workspace):
    return create_manual_channel(workspace, "instagram", "Ella IG")


def person(workspace, role, email):
    user = User.objects.create_user(email=email, password="x", name=email.split("@")[0], tos_accepted_at=timezone.now())
    WorkspaceMembership.objects.create(workspace=workspace, user=user, workspace_role=role)
    WorkspaceMembership.objects.filter(user=user).exclude(workspace=workspace).delete()
    return user


def batch(client, actor, posts, action, *, expected_status=200, **extra):
    client.force_login(actor)
    response = client.post(
        ACTIONS,
        data=json.dumps(
            {
                "action": action,
                "items": [{"id": str(p.pk), "expected_stage": pipeline_stage(p)} for p in posts],
                **extra,
            }
        ),
        content_type="application/json",
    )
    assert response.status_code == expected_status
    return response.json()["results"]


# ---- AK4: a concrete reason for every refused move ----------------------------------------------------


def test_intro_video_case_review_back_to_idea_explains_what_to_do(workspace, user, channel, client):
    # Honza's "Intro video FORE" (jrc-t): two-stage approvals, waiting for the team, dragged to Idea by the owner.
    workspace.approval_workflow_mode = "required_internal_and_client"
    workspace.save()
    post = create_content(workspace, "Intro video FORE", user, social_account_ids=[channel.pk])
    post.platform_posts.update(status="pending_review")
    result = batch(client, user, [post], "move", stage="idea")[0]
    assert result["ok"] is False
    assert result["message"] == (
        "It is waiting for approval by the team. Approve it, or request changes on its Approval tab. "
        "After a change request it goes back to Editing, and from there it can move to any production stage."
    )
    assert pipeline_stage(Post.objects.get(pk=post.pk)) == "review"


@pytest.mark.parametrize(
    "setup,actor_role,stage,expected",
    [
        ("draft", "viewer", "script", "Your role (viewer) can view content but not change it."),
        ("draft", "contributor_other", "script", "Only owner-author (the author) or someone who may edit"),
        ("no_channel", "owner", "review", "Add a channel before moving content to Review"),
        ("no_channel", "owner", "ready", "Add a channel first. Only content with a channel can be planned"),
        ("draft", "editor", "ready", "Your role (editor) cannot plan publications."),
        ("no_approvals", "owner", "review", "This client works without approvals, so there is no Review step."),
        # P2-B49: whoever may plan publishes directly, so a draft is no longer refused Ready for a missing approval.
        ("pending_review", "owner", "ready", "It cannot be planned yet. It is waiting for a review decision."),
        ("pending_client", "owner", "idea", "Only the client can approve it or request changes now."),
        ("pending_client", "owner", "approved", "Now it waits for the client's approval, which only the client"),
        ("pending_review", "client", "approved", "waiting for approval by the team first"),
        ("pending_review", "editor", "approved", "Your role (editor) cannot approve content."),
        ("changes_requested", "owner", "idea", "Changes were requested, so it goes back to Editing first."),
        ("approved", "owner", "script", "It is approved, so it goes back to Editing first."),
        ("scheduled", "editor", "editing", "It is planned for publication. Only someone who may plan publications"),
        ("published", "owner", "editing", "It has already been published"),
        ("draft", "owner", "published", "Content gets to Published when it is marked as published"),
        ("draft", "owner", "idea", "It is already in Idea."),
    ],
)
def test_each_refusal_has_its_own_sentence(workspace, user, channel, setup, actor_role, stage, expected):
    author = person(workspace, "owner", "owner-author@example.invalid")
    workspace.approval_workflow_mode = {
        "no_approvals": "none",
        "required": "required_internal",
        "pending_client": "required_internal_and_client",
        "pending_review": "required_internal_and_client",
    }.get(setup, "optional")
    workspace.save()
    post = create_content(workspace, "Case", author, social_account_ids=[] if setup == "no_channel" else [channel.pk])
    status = {"pending_client": "pending_client", "pending_review": "pending_review"}.get(setup, setup)
    if status in {"pending_client", "pending_review", "changes_requested", "approved", "published"}:
        post.platform_posts.update(status=status)
    if status == "scheduled":
        post.platform_posts.update(status="scheduled", scheduled_at=timezone.now() + timedelta(days=2))
    actor = person(workspace, actor_role.split("_")[0], f"{actor_role}@example.invalid")
    post = Post.objects.get(pk=post.pk)
    membership = content_membership(workspace, actor)
    assert stage not in available_moves(post, membership)
    reason = move_refusal(post, membership, stage)
    assert expected in reason and reason != GENERIC
    # The service raises the same sentence.
    from django.core.exceptions import PermissionDenied, ValidationError

    from apps.jrc_production.services import move_content

    with pytest.raises((PermissionDenied, ValidationError)) as refused:
        move_content(post, stage, actor, expected_stage=pipeline_stage(post))
    message = " ".join(refused.value.messages) if isinstance(refused.value, ValidationError) else str(refused.value)
    assert expected in message or "Add a channel" in message


def test_allowed_moves_have_no_reason(workspace, user, channel):
    post = create_content(workspace, "Free", user, social_account_ids=[channel.pk])
    membership = content_membership(workspace, user)
    for stage in PipelineStage.values:
        assert (move_refusal(post, membership, stage) == "") is (stage in available_moves(post, membership))


# ---- AK3: selection, action bar, Undo of Trash ------------------------------------------------------------


@pytest.mark.parametrize("actor_role", ROLES)
def test_role_by_action_matrix(workspace, user, channel, client, actor_role):
    """What each role may do with someone else's draft from the board: move, approve, trash."""
    workspace.approval_workflow_mode = "required_internal"
    workspace.save()
    author = person(workspace, "manager", "author@example.invalid")
    actor = person(workspace, actor_role, f"actor-{actor_role}@example.invalid")
    first = create_content(workspace, "First", author, social_account_ids=[channel.pk])
    second = create_content(workspace, "Second", author, social_account_ids=[channel.pk])
    moved = batch(client, actor, [first], "move", stage="script")[0]
    may_edit = actor_role in {"owner", "manager", "editor"}
    assert moved["ok"] is may_edit
    if not may_edit:
        assert moved["message"] != GENERIC and ("Your role" in moved["message"] or "author" in moved["message"])
    second.platform_posts.update(status="pending_review")
    approved = batch(client, actor, [second], "approve")[0]
    assert approved["ok"] is (actor_role in {"owner", "manager"})
    if not approved["ok"]:
        assert approved["message"] != GENERIC and "approve" in approved["message"]
    trashed = batch(
        client, actor, [Post.objects.get(pk=first.pk)], "trash", expected_status=403 if actor_role == "viewer" else 200
    )[0]
    may_trash = actor_role in {"owner", "manager", "editor", "client"}
    assert trashed["ok"] is may_trash
    assert Post.all_objects.get(pk=first.pk).trashed_at is not None if may_trash else True


def test_undo_restores_exactly_the_trashed_items(workspace, user, channel, client):
    posts = [create_content(workspace, f"Item {n}", user, social_account_ids=[channel.pk]) for n in range(4)]
    already = posts[3]
    batch(client, user, [already], "trash")
    trashed = batch(client, user, posts[:2], "trash")
    assert [row["ok"] for row in trashed] == [True, True]
    assert set(Post.all_objects.filter(trashed_at__isnull=False).values_list("pk", flat=True)) == {
        posts[0].pk,
        posts[1].pk,
        already.pk,
    }
    # Undo sends exactly the items of that notice back.
    restored = batch(client, user, posts[:2], "restore")
    assert [row["ok"] for row in restored] == [True, True]
    assert list(Post.all_objects.filter(trashed_at__isnull=False).values_list("pk", flat=True)) == [already.pk]
    assert pipeline_stage(Post.objects.get(pk=posts[0].pk)) == "idea"


@pytest.mark.parametrize("dated", ["ready", "content_only", "output_only", "undated"])
def test_undo_trash_explains_lost_date_only_when_a_date_was_cleared(workspace, user, channel, client, dated):
    date = timezone.now() + timedelta(days=2)
    post = create_content(
        workspace,
        "Ready for publication",
        user,
        stage="ready" if dated == "ready" else "idea",
        publish_at=date if dated == "ready" else None,
        social_account_ids=[channel.pk],
    )
    if dated == "content_only":
        post.scheduled_at = date
        post.save(update_fields=["scheduled_at"])
    if dated == "output_only":
        post.platform_posts.update(scheduled_at=date)
    clears_date = dated != "undated"
    trashed = batch(client, user, [post], "trash")[0]
    assert trashed["ok"]
    assert trashed.get("clears_publication_date", False) is clears_date

    restored = batch(client, user, [post], "restore", items=[{"id": str(post.pk), "token": trashed["trash_undo"]}])[0]
    assert restored["ok"]
    assert restored["message"] == (
        "Content restored from Trash without a publication schedule." if clears_date else "Content restored from Trash."
    )
    post.refresh_from_db()
    assert post.scheduled_at is None
    assert post.platform_posts.get().scheduled_at is None


def test_board_has_selection_bar_and_no_checkboxes(workspace, user, channel, client):
    create_content(workspace, "Pick me", user, social_account_ids=[channel.pk])
    client.force_login(user)
    html = client.get(BOARD).content.decode()
    bar = html.split('<div class="board-bulk"', 1)[1].split("</div>", 1)[0]
    assert (
        'role="toolbar"' in bar
        and " hidden>" in bar
        and '<span id="selection-count" aria-live="polite">0 selected</span>' in bar
    )
    assert [label for label in (">Move<", ">Approve<", ">Trash<", ">Cancel<") if label in bar] == [
        ">Move<",
        ">Approve<",
        ">Trash<",
        ">Cancel<",
    ]
    assert 'type="checkbox"' not in html.split('<div class="board-grid">', 1)[1].split('<div class="board-bulk"', 1)[0]
    assert "Select visible" not in html and "Clear selection" not in html


def test_viewer_cards_are_not_selectable(workspace, user, channel, client):
    create_content(workspace, "Look only", user, social_account_ids=[channel.pk])
    viewer = person(workspace, "viewer", "viewer@example.invalid")
    client.force_login(viewer)
    html = client.get(BOARD).content.decode()
    assert 'data-selectable="1"' not in html and 'data-moves=""' in html


def test_empty_board_has_the_action_bar_for_cards_added_in_place(workspace, user, channel, client):
    # Review P2-B23: on an empty (or filtered empty) board the first card comes from the New content window
    # without a reload; the bar and all its actions must already be there, the card says which apply.
    client.force_login(user)
    for query in ({}, {"channel": "none", "q": "nothing matches this"}):
        html = client.get(BOARD, query).content.decode()
        assert "data-post=" not in html.split('<div class="board-grid">', 1)[1]
        bar = html.split('<div class="board-bulk"', 1)[1].split("</div>", 1)[0]
        for action in ("data-bulk-move", "data-bulk-approve", "data-bulk-trash", 'id="clear-selection"'):
            assert action in bar
    card = client.post(CREATE, {"workspace": workspace.pk, "title": "First one"}, **XHR).json()["card"]
    assert 'data-selectable="1"' in card and 'data-moves="script shooting editing"' in card
    assert 'data-can-trash="1"' in card


# ---- AK1: the New content window ---------------------------------------------------------------------------


def test_window_saves_outputs_concept_script_and_shotlist(workspace, user, channel, client):
    youtube = create_manual_channel(workspace, "youtube", "Ella YT")
    client.force_login(user)
    window = client.get(BOARD).content.decode().split('<dialog id="jrc-new-content"', 1)[1].split("</dialog>", 1)[0]
    for value in (f"{youtube.pk}:long_form", f"{youtube.pk}:short_form", f"{channel.pk}:story"):
        assert f'value="{value}"' in window
    assert window.index(">Concept<span") < window.index(">Script<span") < window.index(">Shotlist<span")
    assert window.count('aria-expanded="false"') == 3 and window.count("hidden>") >= 3  # live, but folded
    response = client.post(
        CREATE,
        {
            "workspace": workspace.pk,
            "title": "Full start",
            "stage": "script",
            "outputs": [f"{youtube.pk}:short_form", f"{youtube.pk}:long_form", f"{channel.pk}:story"],
            "description": "The idea",
            "script": "Line one\n\nLine two",
            "shotlist": "Wide shot\n\n  Close-up  \nB-roll",
        },
        **XHR,
    )
    assert response.status_code == 201, response.content
    post = Post.objects.get(title="Full start")
    assert pipeline_stage(post) == "script" and response.json()["stage"] == "script"
    outputs = {(copy.social_account_id, copy.output_format) for copy in post.platform_posts.all()}
    assert outputs == {(youtube.pk, "long_form"), (youtube.pk, "short_form"), (channel.pk, "story")}
    concept = TextDocument.objects.get(post=post, kind="concept").versions.get()
    script = TextDocument.objects.get(post=post, kind="script").versions.get()
    assert concept.text.strip() == "The idea" and "Line one" in script.text and "Line two" in script.text
    items = ShotlistItem.objects.filter(post=post, kind=ShotlistItem.Kind.ITEM).order_by("position")
    assert [item.text for item in items] == ["Wide shot", "Close-up", "B-roll"]
    assert ShotlistVersion.objects.filter(post=post).count() == 1


@pytest.mark.parametrize(
    "extra,error",
    [
        ({"outputs": ["{channel}:long_form"]}, "Choose a format this channel offers."),
        ({"outputs": ["not-a-channel:post"]}, "Choose enabled channels of this client."),
        ({"shotlist": "x" * 301}, "Keep the item under 300 characters."),
        ({"stage": "review"}, "Add a channel"),
        ({"stage": "approved"}, "Choose a stage this content can start in."),
    ],
)
def test_window_saves_nothing_when_a_part_fails(workspace, user, channel, client, extra, error):
    client.force_login(user)
    data = {"workspace": workspace.pk, "title": "Atomic", "description": "Kept?", "script": "Body"}
    data.update(
        {
            key: [v.format(channel=channel.pk) for v in value] if isinstance(value, list) else value
            for key, value in extra.items()
        }
    )
    response = client.post(CREATE, data, **XHR)
    assert response.status_code == 400 and error in response.content.decode()
    assert not Post.all_objects.filter(title="Atomic").exists() and not TextDocument.objects.exists()


def test_window_in_ready_needs_a_date_and_plans_it(workspace, user, channel, client):
    workspace.approval_workflow_mode = "none"
    workspace.save()
    client.force_login(user)
    window = client.get(BOARD).content.decode().split('<dialog id="jrc-new-content"', 1)[1].split("</dialog>", 1)[0]
    assert 'value="ready"' in window and 'name="publish_at"' in window
    when = (timezone.now() + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M")
    response = client.post(
        CREATE,
        {
            "workspace": workspace.pk,
            "title": "Planned",
            "stage": "ready",
            "outputs": [f"{channel.pk}:post"],
            "publish_at": when,
        },
        **XHR,
    )
    assert response.status_code == 201 and pipeline_stage(Post.objects.get(title="Planned")) == "ready"
    assert "<time" in response.json()["card"]


# ---- AK2: "+" in a column -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "actor_role,mode,expected",
    [
        ("owner", "optional", {"idea", "script", "shooting", "editing", "review", "ready"}),
        ("owner", "required_internal", {"idea", "script", "shooting", "editing", "review", "ready"}),  # P2-B49
        ("editor", "optional", {"idea", "script", "shooting", "editing", "review"}),
        ("contributor", "none", {"idea", "script", "shooting", "editing"}),
        ("client", "required_internal_and_client", {"idea", "script", "shooting", "editing", "review", "ready"}),
        ("viewer", "optional", set()),
    ],
)
def test_column_plus_only_where_the_role_may_start_content(workspace, user, client, actor_role, mode, expected):
    workspace.approval_workflow_mode = mode
    workspace.save()
    actor = person(workspace, actor_role, f"plus-{actor_role}@example.invalid")
    client.force_login(actor)
    response = client.get(BOARD)
    assert {column["value"] for column in response.context["columns"] if column["can_add"]} == expected
    html = response.content.decode()
    for stage in PipelineStage.values:
        link = f'href="{reverse("jrc_production:new_content")}?stage={stage}&amp;client={workspace.pk}"'
        assert (link in html) is (stage in expected), stage
    assert "approved" not in expected and "published" not in expected


def test_column_plus_opens_the_full_new_content_page_in_that_stage(workspace, user, client):
    client.force_login(user)
    response = client.get(reverse("jrc_production:new_content"), {"stage": "shooting", "client": workspace.pk})
    assert response.status_code == 200
    assert '<option value="shooting" selected>' in response.content.decode()


# ---- AK5, AK7: one search field with Find more; one row of controls ----------------------------------------


def test_find_more_searches_all_content_and_says_so(workspace, user, channel, client):
    from apps.jrc_texts.services import create_initial_concept

    found = create_content(workspace, "Studio day", user)
    create_initial_concept(found, user, "We talk about the purple lamp")
    create_content(workspace, "Unrelated", user)
    client.force_login(user)
    response = client.get(BOARD, {"q": "purple lamp"})
    html = response.content.decode()
    titles = [card["post"].title for column in response.context["columns"] for card in column["cards"]]
    assert titles == ["Studio day"]
    assert "Found 1 item for “purple lamp” in titles, texts, captions and comments." in html
    assert 'value="purple lamp"' in html and 'data-board-query="purple lamp"' in html
    assert html.count('type="search"') == 1 and ">Find more</button>" in html


def test_controls_are_one_row_with_help_behind_question_mark(workspace, user, client):
    client.force_login(user)
    html = client.get(BOARD).content.decode()
    bar = html.split('<header class="board-bar">', 1)[1].split("</header>", 1)[0]
    for part in (
        "<h1>Content board</h1>",
        "+ New</button>",
        'id="filter-channel"',
        'id="quick-search"',
        "Find more",
        ">Trash</a>",
        'aria-controls="board-help"',
    ):
        assert part in bar, part
    assert '<p id="board-help" class="board-help" hidden>' in html
    assert "Apply filters" not in html and "Search all content" not in html


def test_undo_bulk_move_restores_each_original_stage_and_refuses_stale_state(workspace, user, channel, client):
    first = create_content(workspace, "Idea", user, social_account_ids=[channel.pk])
    second = create_content(workspace, "Script", user, stage="script", social_account_ids=[channel.pk])
    third = create_content(workspace, "Changed since move", user, social_account_ids=[channel.pk])
    results = batch(client, user, [first, second, third], "move", stage="shooting")
    assert all(row["ok"] and row["undo"] for row in results)
    batch(client, user, [Post.objects.get(pk=third.pk)], "move", stage="editing")

    undo = {
        "action": "undo_move",
        "items": [{"id": row["id"], "token": row["undo"]} for row in results],
    }
    results = client.post(ACTIONS, undo, content_type="application/json").json()["results"]
    assert [row["ok"] for row in results] == [True, True, False]
    assert "changed since the move" in results[2]["message"]
    posts = [Post.objects.get(pk=post.pk) for post in (first, second, third)]
    assert [pipeline_stage(post) for post in posts] == ["idea", "script", "editing"]
    assert not any(row["ok"] for row in client.post(ACTIONS, undo, content_type="application/json").json()["results"])


def test_scheduled_refusal_offers_editing_only_to_a_planner(workspace, user, channel, client):
    post = create_content(workspace, "Scheduled clip", user, social_account_ids=[channel.pk])
    due = timezone.now() + timedelta(days=2)
    post.platform_posts.update(status="scheduled", scheduled_at=due)
    editor = person(workspace, "editor", "editor-no-plan@example.invalid")
    post.refresh_from_db()
    owner_result = batch(client, user, [post], "move", stage="script")[0]
    assert not owner_result["ok"]
    assert owner_result["alternative"]["stage"] == "editing"
    assert "removes the current publication schedule" in owner_result["alternative"]["explanation"]
    assert "alternative" not in batch(client, editor, [post], "move", stage="script")[0]
    assert post.platform_posts.get().scheduled_at == due
    assert batch(client, user, [post], "move", stage="editing")[0]["ok"]
    assert post.platform_posts.get().scheduled_at is None


@pytest.mark.parametrize("dates,undo", [("shared", True), ("different", False), ("parent_only", False)])
def test_undo_to_ready_requires_one_shared_output_publication_time(workspace, user, channel, client, dates, undo):
    workspace.approval_workflow_mode = "none"
    workspace.save(update_fields=["approval_workflow_mode"])
    other = create_manual_channel(workspace, "custom", "Second channel")
    due = timezone.now() + timedelta(days=2)
    post = create_content(
        workspace, "Planned clip", user, stage="ready", publish_at=due, social_account_ids=[channel.pk, other.pk]
    )
    post.platform_posts.filter(social_account=channel).update(
        manual_schedule_for=due, manual_schedule_recorded_at=timezone.now(), manual_schedule_recorded_by=user
    )
    if dates == "different":
        post.platform_posts.filter(social_account=other).update(scheduled_at=due + timedelta(hours=1))
    if dates == "parent_only":
        post.platform_posts.update(scheduled_at=None)
        assert Post.objects.get(pk=post.pk).scheduled_at == due
    row = batch(client, user, [post], "move", stage="editing")[0]
    assert row["ok"]
    assert ("undo" in row) is undo
    if undo:
        restored = batch(client, user, [post], "undo_move", items=[{"id": row["id"], "token": row["undo"]}])[0]
        assert restored["ok"]
        assert list(post.platform_posts.values_list("status", "scheduled_at")) == [("scheduled", due)] * 2
        assert post.platform_posts.get(social_account=channel).manually_scheduled
        assert not post.platform_posts.get(social_account=other).manually_scheduled


@pytest.mark.parametrize(
    "status,target",
    # P2-B49: scheduled -> editing now offers undo: the owner may plan the draft again in every mode.
    [("draft", "review"), ("pending_review", "approved"), ("approved", "ready")],
)
def test_stage_move_only_offers_undo_for_an_allowed_return(workspace, user, channel, client, status, target):
    workspace.approval_workflow_mode = "required_internal"
    workspace.save(update_fields=["approval_workflow_mode"])
    post = create_content(workspace, "Clip", user, social_account_ids=[channel.pk])
    due = timezone.now() + timedelta(days=2)
    post.platform_posts.update(status=status, scheduled_at=due if status == "scheduled" else None)
    row = batch(client, user, [post], "move", stage=target, scheduled_at=due.strftime("%Y-%m-%dT%H:%M"))[0]
    assert row["ok"], row
    assert row["changed"] and "undo" not in row


@pytest.mark.parametrize(
    "mode,status,role,target,alternative,explanation",
    [
        ("none", "draft", "owner", "published", "ready", "Publish tab"),
        ("required_internal", "draft", "owner", "published", "ready", "Publish tab"),  # P2-B49: publishes directly
        ("required_internal", "pending_review", "owner", "published", None, ""),
        ("none", "draft", "owner", "review", "ready", "without approvals"),
        ("none", "draft", "owner", "approved", "ready", "without approvals"),
        ("required_internal", "draft", "owner", "approved", "review", "go through Review"),
        ("required_internal", "pending_review", "owner", "ready", None, ""),
        ("required_internal", "pending_review", "owner", "script", None, ""),
        ("required_internal_and_client", "pending_client", "owner", "script", None, ""),
        ("required_internal_and_client", "on_hold", "owner", "script", None, ""),
        ("required_internal", "draft", "viewer", "ready", None, ""),
        ("required_internal", "draft", "contributor", "review", None, ""),
        ("required_internal", "no_channel", "owner", "published", None, ""),
        ("required_internal", "approved", "owner", "review", "editing", "already approved"),
        ("required_internal", "changes_requested", "owner", "script", "editing", "Changes were requested"),
        ("required_internal", "rejected", "owner", "script", "editing", "rejected during review"),
        ("required_internal", "failed", "owner", "editing", None, ""),
        ("required_internal", "publishing", "owner", "editing", None, ""),
        ("required_internal", "published", "owner", "editing", None, ""),
        ("required_internal", "draft", "owner", "invalid", None, ""),
    ],
)
def test_refusal_alternative_is_allowed_and_explains_why(
    workspace, user, channel, mode, status, role, target, alternative, explanation
):
    from apps.jrc_production.services import move_alternative

    workspace.approval_workflow_mode = mode
    workspace.save(update_fields=["approval_workflow_mode"])
    post = create_content(workspace, "Clip", user, social_account_ids=[] if status == "no_channel" else [channel.pk])
    post.platform_posts.update(status=status)
    actor = user if role == "owner" else person(workspace, role, f"{role}@example.invalid")
    membership = content_membership(workspace, actor)
    assert move_refusal(post, membership, target)
    result = move_alternative(post, membership, target)
    if alternative is None:
        assert result is None
    else:
        assert result["stage"] == alternative
        assert explanation in result["explanation"]
        assert move_refusal(post, membership, alternative) == ""
