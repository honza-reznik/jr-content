"""P2-B51 (JRC-66): greyed sections of the New content page open the detail's own section of new content."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import connection
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.approvals import services as approvals
from apps.composer.models import Post
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production import new_content
from apps.jrc_production.services import pipeline_stage
from apps.jrc_production.tests.test_composer_captions import (  # noqa: F401 (registers the PostgreSQL DNS fixture)
    _thread_request,
    concurrent_database,
)
from apps.jrc_production.views import TABS
from apps.jrc_texts.models import TextDocument, TextVersion
from apps.members.models import OrgMembership, RolePermissionPolicy, WorkspaceMembership
from apps.notifications.models import Notification

pytestmark = pytest.mark.django_db

XHR = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}
CREATE = "jrc_production:create"
NEW = "jrc_production:new_content"
BOARD = "jrc_production:board"


@pytest.fixture
def http(client, user):
    client.force_login(user)
    return client


@pytest.fixture
def channel(workspace):
    return create_manual_channel(workspace, "instagram", "Ella IG")


def detail(post, query=""):
    url = reverse("jrc_production:content_detail", kwargs={"workspace_id": post.workspace_id, "post_id": post.pk})
    return url + query


def action(name, post):
    return reverse(f"jrc_production:{name}_new_content", kwargs={"workspace_id": post.workspace_id, "post_id": post.pk})


def open_section(http, workspace, tab, **fields):
    data = {"workspace": workspace.pk, "origin": "page", "title": "Started", "open_tab": tab, **fields}
    response = http.post(reverse(CREATE), data)
    post = Post.objects.get(title=data["title"])
    assert response.status_code == 302 and response.url == detail(post, f"?tab={tab}#content-tab-{tab}")
    return post


def test_page_shows_greyed_sections_that_create_the_content(http, workspace):
    html = http.get(reverse(NEW), {"client": workspace.pk, "stage": "script"}).content.decode()
    assert "jrc-content-tabs--new" in html
    for tab in TABS:
        assert f'form="new-content-form" name="open_tab" value="{tab}" formnovalidate' in html
    assert 'name="title" class="field field-title mt-2" required' in html
    # No simplified copies of the sections (P2-B36) on the page: the concept starts as the Description.
    assert (
        'id="new-tab-' not in html and 'id="new-content-script"' not in html and 'id="new-content-shotlist"' not in html
    )
    assert 'name="description"' in html and 'aria-selected="true"' not in html


@pytest.mark.parametrize("stage", ["idea", "script"])
def test_opening_a_section_creates_the_content_and_shows_the_detail_section(http, workspace, channel, stage):
    post = open_section(
        http, workspace, "content", stage=stage, channels=[channel.pk], description="First idea", title=f"In {stage}"
    )
    response = http.get(detail(post, "?tab=content"))
    html = response.content.decode()
    assert response.context["new_draft"] is True and response.context["active_tab"] == "content"
    # The detail's own panel and section tabs, greyed until opened, with Create content and Cancel.
    assert 'data-tab="content"' in html and "jrc-content-tabs--new" in html and "· New content" in html
    assert action("finish", post) in html and action("discard", post) in html
    assert "Move to Trash</button>" not in html and "data-detail-back" not in html
    assert post.jrc_production.stage == stage
    assert post.platform_posts.count() == 1
    # A tab switch loads only the shared panel, as in the detail.
    panel = http.get(detail(post, "?tab=script"), HTTP_X_JRC_TAB="1")
    assert panel["X-JRC-Tab"] == "script" and b"data-new-actions" not in panel.content


def test_a_section_can_start_a_draft_without_a_title(http, workspace):
    response = http.post(
        reverse(CREATE),
        {"workspace": workspace.pk, "origin": "page", "title": " ", "open_tab": "script", "stage": "script"},
    )
    post = Post.objects.get(workspace=workspace)
    assert post.title == "Untitled content"
    assert post.jrc_production.pending_creation is True
    assert post.jrc_production.stage == "script"
    assert response.status_code == 302 and response.url == detail(post, "?tab=script#content-tab-script")
    panel = http.get(detail(post, "?tab=concept"), HTTP_X_JRC_TAB="1")
    assert panel["X-JRC-Tab"] == "concept"
    assert http.post(action("finish", post), {"tab": "concept"}).status_code == 302
    post.jrc_production.refresh_from_db()
    assert post.jrc_production.pending_creation is False


def test_direct_creation_requires_a_title(http, workspace):
    response = http.post(reverse(CREATE), {"workspace": workspace.pk, "origin": "page", "title": " "})
    assert response.status_code == 400 and "Enter a content title." in response.content.decode()
    assert not Post.objects.filter(workspace=workspace).exists()


def test_client_can_name_own_draft_when_creating_content(client, workspace):
    author = User.objects.create_user(email="client@example.invalid", password="x", tos_accepted_at=timezone.now())
    OrgMembership.objects.create(organization=workspace.organization, user=author, org_role="member")
    membership = WorkspaceMembership.objects.create(workspace=workspace, user=author, workspace_role="client")
    assert membership.effective_permissions["create_content"]
    assert not membership.effective_permissions["create_posts"]
    client.force_login(author)
    response = client.post(reverse(CREATE), {"workspace": workspace.pk, "origin": "page", "open_tab": "concept"})
    assert response.status_code == 302
    post = Post.objects.get(workspace=workspace, author=author)
    assert post.title == "Untitled content"
    page = client.get(response.url)
    assert b'name="title" form="finish-new-content"' in page.content

    finish = action("finish", post)
    invalid = client.post(finish, {"tab": "concept", "title": " "}, follow=True)
    assert b"Enter a content title." in invalid.content
    post.refresh_from_db()
    assert post.jrc_production.pending_creation
    assert post.title == "Untitled content"

    created = client.post(finish, {"tab": "concept", "title": "  A client's concept  "}, follow=True)
    post.refresh_from_db()
    assert post.title == "A client's concept"
    assert not post.jrc_production.pending_creation
    assert not created.context["can_rename"]
    assert client.post(finish, {"title": "A later rename"}).status_code == 404
    rename = reverse("jrc_production:rename", args=[workspace.pk, post.pk])
    assert client.post(rename, {"title": "A later rename"}).status_code == 403


def test_create_content_keeps_it_and_opens_the_ordinary_detail(http, workspace):
    post = open_section(http, workspace, "concept")
    response = http.post(action("finish", post), {"tab": "shotlist"})
    board = reverse(BOARD) + f"?client={workspace.pk}"
    assert response.status_code == 302
    assert response.url == detail(post, "?" + urlencode({"tab": "shotlist", "return": board}))
    landed = http.get(response.url)
    assert landed.context["new_draft"] is False and "Content created in Idea." in landed.content.decode()
    assert Post.objects.filter(pk=post.pk).exists()
    # Created content is no longer new: Cancel cannot remove it any more.
    assert http.post(action("discard", post)).status_code == 404


def test_cancel_removes_empty_draft_from_active_content_but_preserves_recovery(http, workspace, channel):
    post = open_section(http, workspace, "content", channels=[channel.pk])
    response = http.post(action("discard", post), **XHR)
    assert response.status_code == 200 and "confirm" in response.json()
    assert Post.objects.filter(pk=post.pk).exists()
    response = http.post(action("discard", post), {"trash": "1"}, **XHR)
    assert response.status_code == 200 and response.json()["url"] == reverse(BOARD) + f"?client={workspace.pk}"
    assert Post._base_manager.get(pk=post.pk).trashed_at is not None
    assert not new_content.resumable(post.author, workspace).filter(pk=post.pk).exists()


@pytest.mark.parametrize("description", ["", "Saved concept"])
def test_cancel_without_javascript_requires_confirmation(http, workspace, description):
    post = open_section(http, workspace, "concept", description=description)
    response = http.post(action("discard", post))
    assert response.status_code == 200
    assert b'name="trash" value="1"' in response.content
    assert b"csrfmiddlewaretoken" in response.content
    assert Post.objects.get(pk=post.pk).trashed_at is None
    response = http.post(action("discard", post), {"trash": "1"})
    assert response.status_code == 302 and response.url == reverse(BOARD) + f"?client={workspace.pk}"
    assert Post._base_manager.get(pk=post.pk).trashed_at is not None


def test_caption_only_is_preserved_in_trash(http, workspace, channel):
    post = open_section(http, workspace, "caption", channels=[channel.pk])
    variant = post.platform_posts.get()
    latest = (
        TextVersion.objects.filter(
            document__platform_post=variant, document__kind=TextDocument.Kind.CAPTION, state="final"
        )
        .order_by("-number")
        .first()
    )
    response = http.post(
        detail(post, "?tab=caption"),
        {
            "action": "save_caption",
            "platform_post": str(variant.pk),
            "caption": "Caption without media",
            "base_version": str(latest.pk) if latest else "",
        },
    )
    assert response.status_code == 302
    assert TextVersion._base_manager.filter(document__post=post, text="Caption without media").exists()
    assert "confirm" in http.post(action("discard", post), **XHR).json()
    response = http.post(action("discard", post), {"trash": "1"}, **XHR)
    assert response.status_code == 200
    assert Post._base_manager.get(pk=post.pk).trashed_at is not None
    assert TextVersion._base_manager.filter(document__post=post, text="Caption without media").exists()


@pytest.mark.parametrize("tab", TABS)
def test_all_sections_use_the_existing_detail_panel(http, workspace, channel, tab):
    post = open_section(http, workspace, tab, channels=[channel.pk])
    response = http.get(detail(post, f"?tab={tab}"), HTTP_X_JRC_TAB="1")
    assert response.status_code == 200 and response["X-JRC-Tab"] == tab
    assert f'data-tab="{tab}"'.encode() in response.content


def test_only_the_author_can_open_or_finish_or_cancel_pending_content(http, client, workspace, user):
    post = open_section(http, workspace, "concept")
    other = User.objects.create_user(email="other@example.invalid", password="x", tos_accepted_at=timezone.now())
    WorkspaceMembership.objects.create(workspace=workspace, user=other, workspace_role="owner")
    client.force_login(other)
    assert client.post(action("discard", post), {"trash": "1"}).status_code == 404
    assert client.post(action("finish", post), {"title": "Someone else's draft"}).status_code == 404
    assert client.get(detail(post, "?tab=concept")).status_code == 404
    board = client.get(reverse(BOARD), {"client": workspace.pk})
    assert board.context["total"] == 0
    page = client.get(reverse(NEW), {"client": workspace.pk})
    assert not page.context["resumable_drafts"].filter(pk=post.pk).exists()
    assert Post.objects.filter(pk=post.pk, jrc_production__pending_creation=True).exists()


@pytest.mark.parametrize("operation", ["finish", "discard"])
def test_current_create_permission_is_required_inside_transition(http, workspace, monkeypatch, operation):
    post = open_section(http, workspace, "concept")
    monkeypatch.setattr(new_content, "can_create_content", lambda membership: False)
    assert http.post(action(operation, post), {"trash": "1"}).status_code == 403
    assert Post.objects.filter(pk=post.pk, jrc_production__pending_creation=True).exists()


@pytest.mark.parametrize("operation", ["finish", "discard"])
def test_membership_revoked_before_transition(http, workspace, monkeypatch, operation):
    post = open_section(http, workspace, "concept")
    # Simulate the membership lookup under the lifecycle lock, independently
    # of the earlier browser middleware check.
    monkeypatch.setattr(new_content, "effective_workspace_membership", lambda *args: None)
    assert http.post(action(operation, post), {"trash": "1"}).status_code == 404
    assert Post.objects.filter(pk=post.pk, jrc_production__pending_creation=True).exists()


@pytest.mark.parametrize("operation", ["finish", "discard"])
def test_wrong_workspace_and_csrf_do_not_change_draft(http, workspace, user, operation):
    post = open_section(http, workspace, "concept")
    wrong = reverse(
        f"jrc_production:{operation}_new_content",
        kwargs={
            "workspace_id": uuid4(),
            "post_id": post.pk,
        },
    )
    assert http.post(wrong, {"trash": "1"}).status_code in {403, 404}
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(user)
    assert strict.post(action(operation, post), {"trash": "1"}).status_code == 403
    assert Post.objects.filter(pk=post.pk, jrc_production__pending_creation=True).exists()


def test_reads_and_multiple_tabs_never_discard_or_finish_a_draft(http, workspace):
    empty = open_section(http, workspace, "concept", title="Left empty")
    worked = open_section(http, workspace, "concept", title="Left with work", description="Kept")
    Post.objects.filter(pk__in=[empty.pk, worked.pk]).update(created_at=timezone.now() - timedelta(hours=1))
    for _ in range(2):
        board = http.get(reverse(BOARD), {"client": workspace.pk})
        assert board.status_code == 200 and board.context["total"] == 0
        page = http.get(reverse(NEW), {"client": workspace.pk})
        assert set(page.context["resumable_drafts"].values_list("pk", flat=True)) == {empty.pk, worked.pk}
        assert http.get(detail(empty, "?tab=content")).context["new_draft"] is True
        assert http.get(detail(worked, "?tab=concept")).context["new_draft"] is True
    assert Post.objects.filter(pk__in=[empty.pk, worked.pk], jrc_production__pending_creation=True).count() == 2


def test_creation_and_pending_marker_roll_back_together(http, workspace, monkeypatch):
    def fail(*args, **kwargs):
        raise ValidationError("Test failure while writing the first version.")

    monkeypatch.setattr("apps.jrc_texts.services.create_initial_concept", fail)
    response = http.post(
        reverse(CREATE),
        {
            "workspace": workspace.pk,
            "origin": "page",
            "title": "Atomic draft",
            "description": "First version",
            "open_tab": "concept",
        },
    )
    assert response.status_code == 400
    assert not Post._base_manager.filter(workspace=workspace, title="Atomic draft").exists()


def test_pending_workflow_actions_require_finish(http, workspace, channel):
    post = open_section(http, workspace, "content", channels=[channel.pk])
    for name in ("move", "mark_published", "approval_decision"):
        url = reverse(f"jrc_production:{name}", kwargs={"workspace_id": workspace.pk, "post_id": post.pk})
        assert http.post(url, {"stage": "review", "decision": "approve"}).status_code == 403
    variant = post.platform_posts.get()
    for date_action in ("set_date", "change_proposed_output_date", "change_output_date", "propose_output_date"):
        response = http.post(
            detail(post, "?tab=publish"),
            {"action": date_action, "platform_post": str(variant.pk)},
        )
        assert response.status_code == 403
    assert Post.objects.filter(pk=post.pk, jrc_production__pending_creation=True).exists()


def test_pending_approval_previews_output_without_workflow_actions(http, workspace, channel, user):
    workspace.approval_workflow_mode = "required_internal"
    workspace.save(update_fields=["approval_workflow_mode"])
    post = open_section(http, workspace, "approval", channels=[channel.pk])
    output = post.platform_posts.get()
    response = http.get(detail(post, "?tab=approval"), HTTP_X_JRC_TAB="1")
    panel = response.context["approval_panel"]
    assert panel["output"] == output
    assert not panel["can_submit"] and not panel["can_approve"] and not panel["can_request_changes"]
    assert not response.context["approval_waiting"]

    with pytest.raises(PermissionDenied, match="Create the content first"):
        approvals.approve_post([output], user, workspace)

    assert http.post(action("finish", post), {"tab": "approval"}).status_code == 302
    response = http.get(detail(post, "?tab=approval"), HTTP_X_JRC_TAB="1")
    assert response.context["approval_panel"]["can_submit"]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("operations", [("finish", "discard"), ("discard", "discard")])
@pytest.mark.usefixtures("concurrent_database")
def test_concurrent_lifecycle_transitions_are_serialized(http, workspace, user, operations):
    if connection.vendor != "postgresql":
        pytest.skip("This test requires PostgreSQL row locks.")
    post = open_section(http, workspace, "concept")
    start = Barrier(2)

    def perform(operation):
        def request(browser):
            start.wait(timeout=15)
            return browser.post(action(operation, post), {"trash": "1"}, **XHR).status_code

        return _thread_request(user, request)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(perform, operation) for operation in operations]
        statuses = sorted(f.result(timeout=30) for f in futures)
    stored = Post._base_manager.get(pk=post.pk)
    assert not stored.jrc_production.pending_creation
    if stored.trashed_at is None:
        assert statuses == [302, 404]
    else:
        assert statuses == [200, 404]


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("concurrent_database")
def test_caption_and_cancel_cannot_lose_a_successful_save(http, workspace, user, channel):
    if connection.vendor != "postgresql":
        pytest.skip("This test requires PostgreSQL row locks.")
    post = open_section(http, workspace, "caption", channels=[channel.pk])
    variant = post.platform_posts.get()
    latest = (
        TextVersion.objects.filter(
            document__platform_post=variant, document__kind=TextDocument.Kind.CAPTION, state="final"
        )
        .order_by("-number")
        .first()
    )
    payload = {
        "action": "save_caption",
        "platform_post": str(variant.pk),
        "caption": "Concurrent caption",
        "base_version": str(latest.pk) if latest else "",
    }
    start = Barrier(2)

    def perform(cancel):
        def request(browser):
            start.wait(timeout=15)
            if cancel:
                return browser.post(action("discard", post), {"trash": "1"}, **XHR).status_code
            return browser.post(detail(post, "?tab=caption"), payload).status_code

        return _thread_request(user, request)

    with ThreadPoolExecutor(max_workers=2) as pool:
        saving = pool.submit(perform, False)
        cancelling = pool.submit(perform, True)
        saved, cancelled = saving.result(timeout=30), cancelling.result(timeout=30)
    assert cancelled == 200
    assert Post._base_manager.get(pk=post.pk).trashed_at is not None
    assert saved in {302, 404}
    if saved == 302:
        assert TextVersion._base_manager.filter(document__post=post, text="Concurrent caption").exists()


@pytest.mark.parametrize("stage", ["approved", "published"])
def test_opening_a_section_cannot_start_approval_or_publication(http, workspace, channel, stage):
    response = http.post(
        reverse(CREATE),
        {
            "workspace": workspace.pk,
            "origin": "page",
            "title": "External stage",
            "open_tab": "content",
            "stage": stage,
            "channels": [str(channel.pk)],
            "publish_at": "2027-01-15T12:00",
        },
    )
    assert response.status_code == 400
    assert not Post._base_manager.filter(workspace=workspace, title="External stage").exists()


@pytest.mark.parametrize(
    ("stage", "mode", "status"),
    [
        ("review", "required_internal", "pending_review"),
        ("ready", "none", "scheduled"),
    ],
)
def test_review_and_ready_only_take_effect_on_finish(http, workspace, channel, stage, mode, status):
    workspace.approval_workflow_mode = mode
    workspace.save(update_fields=["approval_workflow_mode"])
    proposed = timezone.localtime(timezone.now() + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
    post = open_section(http, workspace, "content", stage=stage, channels=[channel.pk], publish_at=proposed)
    output = post.platform_posts.get()
    assert output.status == "draft" and output.scheduled_at is None
    assert post.jrc_production.pending_stage == stage

    assert http.post(action("finish", post), {"tab": "content"}).status_code == 302
    output.refresh_from_db()
    post.refresh_from_db()
    assert not post.jrc_production.pending_creation
    assert post.jrc_production.pending_stage == ""
    assert pipeline_stage(post) == stage and output.status == status
    if stage == "ready":
        assert output.scheduled_at is not None
        assert post.proposed_publish_at is None


def test_failed_finish_keeps_the_draft_and_explains_the_rule(http, workspace):
    workspace.approval_workflow_mode = "required_internal"
    workspace.save(update_fields=["approval_workflow_mode"])
    post = open_section(http, workspace, "concept", stage="review")
    response = http.post(action("finish", post), {"tab": "concept", "title": "New title"}, follow=True)
    assert response.context["new_draft"]
    assert b"Add a channel" in response.content
    assert post.jrc_production.pending_creation
    stored = Post._base_manager.get(pk=post.pk)
    assert stored.jrc_production.pending_stage == "review"
    assert stored.title == post.title


def test_overview_calendar_and_team_alerts_only_show_finished_content(http, workspace, user, channel):
    other = User.objects.create_user(email="reviewer@example.invalid", password="x", tos_accepted_at=timezone.now())
    OrgMembership.objects.create(organization=workspace.organization, user=other, org_role="admin")
    WorkspaceMembership.objects.create(workspace=workspace, user=other, workspace_role="owner")
    post = open_section(http, workspace, "concept", channels=[channel.pk], description="Private idea text")
    colleague = Client()
    colleague.force_login(other)
    overview_url = reverse("jrc_production:overview_content", args=[post.pk])
    calendar_url = reverse("calendar:publish_tab_drafts", args=[workspace.pk])
    assert colleague.get(overview_url).status_code == 404
    assert str(post.pk).encode() not in colleague.get(calendar_url).content
    assert not Notification.objects.filter(user=other, data__post_id=str(post.pk)).exists()

    assert http.post(action("finish", post)).status_code == 302
    overview = colleague.get(overview_url)
    assert overview.status_code == 200 and b"Private idea text" in overview.content
    assert str(post.pk).encode() in colleague.get(calendar_url).content
    assert Notification.objects.filter(user=other, data__post_id=str(post.pk)).count() == 1


def test_pending_content_cannot_be_submitted_from_board_or_scheduled_from_calendar(http, workspace, channel):
    post = open_section(http, workspace, "content", channels=[channel.pk])
    output = post.platform_posts.get()
    response = http.post(
        reverse("jrc_production:board_actions"),
        json.dumps({"action": "move", "stage": "review", "items": [{"id": str(post.pk), "expected_stage": "idea"}]}),
        content_type="application/json",
    )
    assert response.status_code in {200, 409}
    assert not response.json()["results"][0]["ok"]
    assert (
        http.post(
            reverse("calendar:reschedule", args=[workspace.pk]),
            {"platform_post_id": output.pk, "new_datetime": (timezone.now() + timedelta(days=2)).isoformat()},
        ).status_code
        == 404
    )
    output.refresh_from_db()
    assert output.status == "draft" and output.scheduled_at is None


def test_author_can_discard_a_draft_even_without_regular_trash_permission(workspace, channel):
    editor = User.objects.create_user(email="editor@example.invalid", password="x", tos_accepted_at=timezone.now())
    OrgMembership.objects.create(organization=workspace.organization, user=editor, org_role="member")
    membership = WorkspaceMembership.objects.create(workspace=workspace, user=editor, workspace_role="editor")
    RolePermissionPolicy.objects.create(
        organization=workspace.organization, overrides={"editor": {"move_to_trash": False}}
    )
    assert not membership.effective_permissions["move_to_trash"]
    browser = Client()
    browser.force_login(editor)
    post = open_section(browser, workspace, "content", channels=[channel.pk], description="Keep this")
    assert browser.post(action("discard", post), {"trash": "1"}, **XHR).status_code == 200
    assert Post.all_objects.get(pk=post.pk).trashed_at is not None
    assert TextVersion.all_objects.filter(document__post=post, text="Keep this").exists()


def test_board_new_draft_keeps_multiple_formats_and_changes_starter_stage(http, workspace, channel):
    post = open_section(http, workspace, "content", stage="editing", outputs=[str(channel.pk), f"{channel.pk}:story"])
    url = detail(post, "?tab=content")
    assert post.platform_posts.count() == 2
    assert b'<select id="content-stage" name="stage"' in http.get(url).content
    assert http.post(url, {"action": "change_pending_stage", "stage": "script"}).status_code == 302
    assert http.post(action("finish", post), {"tab": "content"}).status_code == 302
    post.refresh_from_db()
    assert pipeline_stage(post) == "script"
    assert post.platform_posts.count() == 2
