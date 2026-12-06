"""P1-B07: compact clickable cards, column order, remembered client and new content in place (P2-B13: one client, P2-B23: the New content window)."""

import re
from datetime import timedelta

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.approvals.models import PostComment
from apps.composer.models import Post
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.services import create_content, move_content, pipeline_stage
from apps.members.models import WorkspaceMembership
from apps.workspaces.models import Workspace

pytestmark = pytest.mark.django_db

BOARD = "jrc_production:board"
CREATE = "jrc_production:create"
XHR = {"HTTP_X_REQUESTED_WITH": "XMLHttpRequest"}


@pytest.fixture
def http(client, user):
    client.force_login(user)
    return client


def only_workspace(user, workspace):
    # Signup also creates a personal workspace for the user.
    WorkspaceMembership.objects.filter(user=user).exclude(workspace=workspace).delete()


def card_html(html, post):
    start = html.index(f'data-post="{post.pk}"')
    return html[start : html.index("</article>", start)]


def column_order(response, stage):
    column = next(c for c in response.context["columns"] if c["value"] == stage)
    return [card["post"].title for card in column["cards"]]


def detail_url(post):
    return reverse("jrc_production:content_detail", kwargs={"workspace_id": post.workspace_id, "post_id": post.pk})


def test_whole_card_links_to_detail_without_tools(http, workspace, user):
    # P2-B23 (JRC-4, 5, 6): no checkbox, "⋯", drag handle or "Move…"; the whole card opens, drags and selects.
    post = create_content(workspace, "Studio tour", user)
    html = http.get(reverse(BOARD)).content.decode()
    card = card_html(html, post)
    assert (
        f'<a class="board-card-link" href="{detail_url(post)}" title="Studio tour" '
        'draggable="false" aria-describedby="board-card-unselected">' in card
    )
    assert '<span id="board-card-unselected" hidden>Not selected</span>' in html
    assert ".board-card-link::after" in html
    for gone in (
        "board-select",
        "data-card-menu",
        "data-drag-handle",
        "board-move",
        "Move…",
        "⋯",
        "⠿",
        'type="checkbox"',
    ):
        assert gone not in card
    assert 'data-moves="script shooting editing"' in card and 'data-selectable="1"' in card


def test_compact_card_shows_only_useful_details(http, workspace, organization, user):
    channel = create_manual_channel(workspace, "instagram", "Ella Instagram")
    with_channel = create_content(workspace, "With channel", user, social_account_ids=[channel.pk])
    without = create_content(workspace, "Without channel", user)
    proposed = timezone.now() + timedelta(days=3)
    Post.objects.filter(pk=without.pk).update(proposed_publish_at=proposed)
    PostComment.objects.create(post=with_channel, author=user, body="Team note", visibility="internal")
    root = PostComment.objects.create(post=with_channel, author=user, body="For Ella", visibility="external")
    PostComment.objects.create(post=with_channel, author=user, body="Reply", visibility="external", parent_comment=root)
    PostComment.objects.create(post=with_channel, author=user, body="Gone", deleted_at=timezone.now())
    other = Workspace.objects.create(organization=organization, name="Other client")
    WorkspaceMembership.objects.create(workspace=other, user=user, workspace_role="owner")
    create_content(other, "Other client idea", user)

    html = http.get(reverse(BOARD), {"client": workspace.pk}).content.decode()
    first, second = card_html(html, with_channel), card_html(html, without)
    # P2-B13: the board shows one client, so its cards never show the client name.
    assert (
        '<div class="board-grid">' in html and "board-grid show-clients" not in html and "Other client idea" not in html
    )
    assert f"background:{workspace.accent_color}" in first
    # P2-B23 (JRC-75): the logo and the format tags; the channel name only in the tooltip and for screen readers.
    assert "Ella" not in re.sub(r"<[^>]+>", "", first) and "No channel" not in first
    assert 'aria-label="Ella: Reel"' in first and 'title="Ella · Reel"' in first
    assert re.search(
        r'<span class="board-format" title="Reel · No date" style="background:[^"]+;color:[^"]+">Reel</span>', first
    )
    assert 'class="board-channel-none"' in second and ">No channel</span>" in second
    assert '3<span class="board-sr"> comments</span>' in first
    assert "board-comments" not in second
    assert "<time" not in second and "<time" not in first


def test_clients_count_only_comments_they_may_read(client, workspace, user):
    post = create_content(workspace, "Client view", user)
    PostComment.objects.create(post=post, author=user, body="Internal", visibility="internal")
    PostComment.objects.create(post=post, author=user, body="External", visibility="external")
    ella = User.objects.create_user(
        email="ella-board@example.invalid", password="test", name="Ella", tos_accepted_at=timezone.now()
    )
    WorkspaceMembership.objects.create(workspace=workspace, user=ella, workspace_role="client")
    client.force_login(ella)
    response = client.get(reverse(BOARD))
    card = card_html(response.content.decode(), post)
    assert '1<span class="board-sr"> comment</span>' in card
    client.force_login(user)
    card = card_html(client.get(reverse(BOARD), {"client": workspace.pk}).content.decode(), post)
    assert '2<span class="board-sr"> comments</span>' in card


def test_single_client_member_does_not_see_client_name(http, workspace, user):
    only_workspace(user, workspace)
    post = create_content(workspace, "One client", user)
    response = http.get(reverse(BOARD))
    assert f'data-client="{workspace.pk}"' in card_html(response.content.decode(), post)
    assert '<div class="board-grid">' in response.content.decode()


def test_board_never_mixes_clients(http, workspace, organization, user):
    # P2-B13 (4f): a member of two clients sees one board per client, never both together.
    other = Workspace.objects.create(organization=organization, name="Zeta client")
    WorkspaceMembership.objects.create(workspace=other, user=user, workspace_role="owner")
    create_content(workspace, "Only in production test", user)
    create_content(other, "Only in Zeta", user)
    for client, shown, hidden in (
        (workspace, "Only in production test", "Only in Zeta"),
        (other, "Only in Zeta", "Only in production test"),
    ):
        html = http.get(reverse(BOARD), {"client": client.pk}).content.decode()
        assert shown in html and hidden not in html and "board-grid show-clients" not in html
    # "?client=" without a value (the old "All clients") keeps the current client.
    html = http.get(reverse(BOARD), {"client": ""}).content.decode()
    assert "Only in Zeta" in html and "Only in production test" not in html


def test_columns_sort_by_publication_date_then_creation_newest_last(http, workspace, user):
    # P2-B03 (1a): undated cards keep their creation order, the newest at the bottom; a change does not lift them.
    now = timezone.now()
    old = create_content(workspace, "Old undated", user)
    new = create_content(workspace, "New undated", user)
    channel = create_manual_channel(workspace, "instagram", "Studio")
    late = create_content(workspace, "Dated later", user, social_account_ids=[channel.pk])
    soon = create_content(workspace, "Dated soon", user, social_account_ids=[channel.pk])
    Post.objects.filter(pk=old.pk).update(updated_at=now - timedelta(days=5))
    Post.objects.filter(pk=new.pk).update(updated_at=now - timedelta(days=1))
    late.platform_posts.update(proposed_publish_at=now + timedelta(days=9))
    soon.platform_posts.update(proposed_publish_at=now + timedelta(days=2))
    Post.objects.filter(pk=late.pk).update(updated_at=now)
    Post.objects.filter(pk=soon.pk).update(updated_at=now - timedelta(days=9))
    response = http.get(reverse(BOARD), {"client": workspace.pk})
    assert column_order(response, "idea") == ["Dated soon", "Dated later", "Old undated", "New undated"]
    html = response.content.decode()
    assert (
        html.index(f'data-post="{soon.pk}"') < html.index(f'data-post="{old.pk}"') < html.index(f'data-post="{new.pk}"')
    )
    assert 'data-dated="1"' in card_html(html, soon) and 'data-dated="0"' in card_html(html, new)


def test_published_column_shows_newest_first(http, workspace, user):
    from apps.jrc_production.views import _sort_cards

    now = timezone.now()
    cards = [
        {"post": Post(title="a", updated_at=now), "date": now - timedelta(days=3)},
        {"post": Post(title="b", updated_at=now), "date": now - timedelta(days=1)},
        {"post": Post(title="c", updated_at=now), "date": None},
    ]
    assert [c["post"].title for c in _sort_cards(list(cards), newest_first=True)] == ["b", "a", "c"]
    assert [c["post"].title for c in _sort_cards(list(cards))] == ["a", "b", "c"]


def test_board_remembers_last_client_in_session(http, workspace, organization, user):
    # P2-B13: the current workspace (as chosen in the menu) is remembered, not a board filter.
    other = Workspace.objects.create(organization=organization, name="Other client")
    WorkspaceMembership.objects.create(workspace=other, user=user, workspace_role="owner")
    create_content(workspace, "Mine", user)
    create_content(other, "Theirs", user)
    url = reverse(BOARD)
    http.get(url, {"client": workspace.pk})
    assert http.get(url).context["selected_client"] == str(workspace.pk)
    http.get(url, {"client": other.pk})
    remembered = http.get(url)
    assert remembered.context["selected_client"] == str(other.pk)
    assert [c["post"].title for col in remembered.context["columns"] for c in col["cards"]] == ["Theirs"]
    user.refresh_from_db()
    assert user.last_workspace_id == other.pk
    # A remembered client the user lost access to is ignored, never an error.
    WorkspaceMembership.objects.filter(workspace=other, user=user).delete()
    response = http.get(url)
    assert response.status_code == 200 and response.context["selected_client"] == str(workspace.pk)


def test_invalid_filter_is_not_remembered(http, workspace, organization, user):
    hidden = Workspace.objects.create(organization=organization, name="Hidden")
    http.get(reverse(BOARD), {"client": workspace.pk})
    assert http.get(reverse(BOARD), {"client": hidden.pk}).status_code == 404
    assert http.get(reverse(BOARD)).context["selected_client"] == str(workspace.pk)


def test_three_new_contents_in_a_row_come_back_as_board_cards(http, workspace, user):
    # P2-B23 (JRC-51): the window stays on the page; the board adds the returned card in place.
    channel = create_manual_channel(workspace, "instagram", "Ella Instagram")
    for title in ("First idea", "Second idea", "Third idea"):
        response = http.post(reverse(CREATE), {"workspace": workspace.pk, "title": f"  {title} "}, **XHR)
        assert response.status_code == 201
        data = response.json()
        assert data["title"] == title and data["stage"] == "idea" and data["accounts"] == []
        assert data["card"].strip().startswith('<article class="board-card"') and title in data["card"]
        assert "Shotlist 0/1 done" in data["card"] and 'data-dated="0"' in data["card"]
        assert data["url"] == detail_url(Post.objects.get(title=title))
    posts = Post.objects.filter(workspace=workspace).order_by("created_at")
    assert [p.title for p in posts] == ["First idea", "Second idea", "Third idea"]
    for post in posts:
        assert pipeline_stage(post) == "idea"
        assert not post.platform_posts.exists()
        assert post.scheduled_at is None and post.proposed_publish_at is None
    assert channel.platform_posts.count() == 0
    # The window announces the content itself; nothing is left for the next page load.
    assert "was added to" not in http.get(reverse(BOARD)).content.decode()


def test_quick_idea_and_its_endpoint_are_gone(http, workspace):
    # P2-B23 (JRC-2): one way to create content on the board, "+ New" (the window) and "+" in a column.
    from django.urls import NoReverseMatch

    with pytest.raises(NoReverseMatch):
        reverse("jrc_production:quick_idea")
    assert http.post("/board/idea/", {"workspace": workspace.pk, "title": "Old"}).status_code == 404
    html = http.get(reverse(BOARD)).content.decode()
    assert 'id="quick-idea"' not in html and "Idea…" not in html and "+ New idea" not in html
    # "+ New" in the menu and in the board header both open the window.
    assert '<button type="button" class="board-primary" data-open-new-content>+ New</button>' in html
    assert '<button type="button" data-open-new-content' in html and 'id="jrc-new-content"' in html


@pytest.mark.parametrize("title", ["", "   ", "x" * 256])
def test_new_content_window_rejects_invalid_title(http, workspace, title):
    response = http.post(reverse(CREATE), {"workspace": workspace.pk, "title": title}, **XHR)
    assert response.status_code == 400
    assert response["Content-Type"].startswith("text/plain")
    assert not Post.objects.exists()


@pytest.mark.parametrize("role,status", [("client", 201), ("viewer", 403), ("outsider", 404)])
def test_new_content_window_permissions(http, workspace, user, role, status):
    if role == "outsider":
        WorkspaceMembership.objects.filter(workspace=workspace, user=user).delete()
    else:
        WorkspaceMembership.objects.filter(workspace=workspace, user=user).update(workspace_role=role)
    response = http.post(reverse(CREATE), {"workspace": workspace.pk, "title": "Client idea"}, **XHR)
    assert response.status_code == status
    assert Post.objects.filter(title="Client idea").exists() is (status == 201)


def test_client_window_is_for_own_workspace_and_concept_only(client, workspace, organization, user):
    ella = User.objects.create_user(
        email="ella-idea@example.invalid", password="test", name="Ella", tos_accepted_at=timezone.now()
    )
    WorkspaceMembership.objects.create(workspace=workspace, user=ella, workspace_role="client")
    only_workspace(ella, workspace)
    foreign = Workspace.objects.create(organization=organization, name="Foreign")
    client.force_login(ella)
    html = client.get(reverse(BOARD)).content.decode()
    window = html.split('<dialog id="jrc-new-content"', 1)[1].split("</dialog>", 1)[0]
    assert f'<input type="hidden" name="workspace" value="{workspace.pk}">' in window
    assert 'name="description"' in window and 'name="script"' not in window and 'name="shotlist"' not in window
    assert client.post(reverse(CREATE), {"workspace": foreign.pk, "title": "Leak"}, **XHR).status_code == 404
    refused = client.post(reverse(CREATE), {"workspace": workspace.pk, "title": "Script", "script": "Hi"}, **XHR)
    assert refused.status_code == 400 and "concept only" in refused.content.decode()
    assert not Post.objects.filter(title__in=["Leak", "Script"]).exists()


def test_viewer_has_no_new_button_or_column_plus(http, workspace, user):
    only_workspace(user, workspace)
    WorkspaceMembership.objects.filter(workspace=workspace, user=user).update(workspace_role="viewer")
    html = http.get(reverse(BOARD)).content.decode()
    assert "data-open-new-content" not in html and 'id="jrc-new-content"' not in html
    assert 'class="board-column-add"' not in html


def test_window_creates_in_the_current_client_only(http, workspace, organization, user):
    # P2-B13 (4g): no client choice; content goes to the client the menu shows.
    other = Workspace.objects.create(organization=organization, name="Zeta client")
    WorkspaceMembership.objects.create(workspace=other, user=user, workspace_role="owner")
    url = reverse(BOARD)
    for client in (other, workspace):
        html = http.get(url, {"client": client.pk}).content.decode()
        window = html.split('<dialog id="jrc-new-content"', 1)[1].split("</dialog>", 1)[0]
        assert f'<input type="hidden" name="workspace" value="{client.pk}">' in window
    # The board shows Production test now: content for Zeta (a stale tab) is refused.
    assert http.post(reverse(CREATE), {"workspace": other.pk, "title": "For Zeta"}, **XHR).status_code == 409
    assert not Post.objects.filter(title="For Zeta").exists()


def test_window_requires_post_login_and_csrf(workspace, user):
    anonymous = Client()
    assert anonymous.post(reverse(CREATE), {"workspace": workspace.pk, "title": "Anon"}).status_code == 302
    secure = Client(enforce_csrf_checks=True)
    secure.force_login(user)
    assert secure.get(reverse(CREATE)).status_code == 405
    assert secure.post(reverse(CREATE), {"workspace": workspace.pk, "title": "No CSRF"}, **XHR).status_code == 403
    assert not Post.objects.exists()


def test_window_reports_the_channels_the_board_filters_by(http, workspace, user):
    channel = create_manual_channel(workspace, "instagram", "Ella Instagram")
    response = http.post(
        reverse(CREATE), {"workspace": workspace.pk, "title": "Filtered idea", "outputs": [f"{channel.pk}:post"]}, **XHR
    )
    assert response.status_code == 201 and response.json()["accounts"] == [str(channel.pk)]
    post = Post.objects.get(title="Filtered idea")
    move_content(post, "script", user, expected_stage="idea")
    assert column_order(http.get(reverse(BOARD), {"client": workspace.pk}), "script") == ["Filtered idea"]
