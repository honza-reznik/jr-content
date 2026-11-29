"""P2-B51 (JRC-66): greyed sections of the New content page open the detail's own section of new content."""

from datetime import timedelta
from urllib.parse import urlencode

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.composer.models import Post
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production import new_content
from apps.jrc_production.models import ShotlistItem
from apps.jrc_production.services import create_content
from apps.jrc_production.views import TABS
from apps.members.models import WorkspaceMembership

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
    assert response.status_code == 302 and response.url == detail(post, f"?tab={tab}")
    return post


def test_page_shows_greyed_sections_that_create_the_content(http, workspace):
    html = http.get(reverse(NEW), {"client": workspace.pk, "stage": "script"}).content.decode()
    assert "jrc-content-tabs--new" in html
    for tab in TABS:
        assert f'form="new-content-form" name="open_tab" value="{tab}"' in html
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


def test_a_section_needs_the_title_like_create_content(http, workspace):
    response = http.post(
        reverse(CREATE), {"workspace": workspace.pk, "origin": "page", "title": " ", "open_tab": "concept"}
    )
    assert response.status_code == 400 and "Enter a content title." in response.content.decode()
    assert not Post.objects.filter(workspace=workspace).exists()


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


def test_cancel_deletes_new_content_without_saved_work(http, workspace, channel):
    post = open_section(http, workspace, "content", channels=[channel.pk])
    response = http.post(action("discard", post), **XHR)
    assert response.status_code == 200 and response.json()["url"] == reverse(BOARD) + f"?client={workspace.pk}"
    assert not Post.objects.filter(pk=post.pk).exists()


def test_cancel_without_javascript_returns_to_the_board(http, workspace):
    post = open_section(http, workspace, "history")
    response = http.post(action("discard", post))
    assert response.status_code == 302 and response.url == reverse(BOARD) + f"?client={workspace.pk}"
    assert not Post.objects.filter(pk=post.pk).exists()


def test_cancel_asks_before_moving_saved_work_to_trash(http, workspace):
    post = open_section(http, workspace, "concept", description="Saved concept")
    response = http.post(action("discard", post), **XHR)
    assert response.status_code == 200 and "already has saved work" in response.json()["confirm"]
    assert Post.objects.get(pk=post.pk).trashed_at is None
    response = http.post(action("discard", post), {"trash": "1"}, **XHR)
    assert response.status_code == 200
    assert Post._base_manager.get(pk=post.pk).trashed_at is not None


def test_saved_work_counts_shotlist_changes_but_not_the_automatic_thumbnail_item(workspace, user):
    post = create_content(workspace, "Empty", user)
    assert not new_content.has_saved_work(post)
    ShotlistItem.objects.filter(post=post).update(is_done=True)
    assert new_content.has_saved_work(post)


def test_only_the_author_sees_it_as_new_and_can_cancel(http, client, workspace, user):
    post = open_section(http, workspace, "concept")
    other = User.objects.create_user(email="other@example.invalid", password="x", tos_accepted_at=timezone.now())
    WorkspaceMembership.objects.create(workspace=workspace, user=other, workspace_role="owner")
    client.force_login(other)
    assert client.post(action("discard", post)).status_code == 404
    assert client.get(detail(post, "?tab=concept")).context["new_draft"] is False
    assert Post.objects.filter(pk=post.pk).exists()


def test_abandoned_new_content_is_removed_when_still_empty(http, workspace):
    empty = open_section(http, workspace, "concept", title="Left empty")
    worked = open_section(http, workspace, "concept", title="Left with work", description="Kept")
    # The board waits: the content may still be filled in another tab.
    http.get(reverse(BOARD), {"client": workspace.pk})
    assert Post.objects.filter(pk=empty.pk).exists()
    Post.objects.filter(pk__in=[empty.pk, worked.pk]).update(created_at=timezone.now() - timedelta(hours=1))
    http.get(reverse(BOARD), {"client": workspace.pk})
    assert not Post.objects.filter(pk=empty.pk).exists()
    # Content with saved work stays and becomes ordinary content.
    assert http.get(detail(worked, "?tab=concept")).context["new_draft"] is False
    # Starting new content again removes the previous empty one right away.
    fresh = open_section(http, workspace, "content", title="Started again")
    http.get(reverse(NEW), {"client": workspace.pk})
    assert not Post.objects.filter(pk=fresh.pk).exists()
