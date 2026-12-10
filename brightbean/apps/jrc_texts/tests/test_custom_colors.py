"""P2-B50 (JRC-46): custom text colors shared by the whole workspace."""

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.composer.models import Post
from apps.jrc_texts import services
from apps.jrc_texts.content import content_to_markdown, markdown_to_content, normalize_content
from apps.jrc_texts.models import WorkspaceTextColors
from apps.members.models import WorkspaceMembership
from apps.workspaces.models import Workspace

pytestmark = pytest.mark.django_db

PALETTE = ["#112233", "#223344", "#334455", "#445566", "#556677", "#667788", "#778899", "#8899aa", "#99aabb"]


@pytest.fixture
def post(workspace, user):
    return Post.objects.create(workspace=workspace, author=user, title="Colors")


def url(post, kind="script"):
    return reverse(f"jrc_texts:{kind}", kwargs={"workspace_id": post.workspace_id, "post_id": post.pk})


def add(client, post, color, kind="script"):
    return client.post(url(post, kind), {"action": "custom_color", "color": color}, content_type="application/json")


def add_highlight(client, post, color, kind="script"):
    return client.post(
        url(post, kind),
        {"action": "custom_color", "kind": "highlight", "color": color},
        content_type="application/json",
    )


def member(workspace, role, name):
    person = User.objects.create_user(email=f"{name}@example.invalid", name=name, tos_accepted_at=timezone.now())
    WorkspaceMembership.objects.create(workspace=workspace, user=person, workspace_role=role)
    return person


def test_first_free_slot_then_oldest_is_replaced_and_others_keep_position(client, user, post):
    client.force_login(user)
    assert client.get(url(post)).json()["custom_colors"] == []
    for color in PALETTE[:8]:
        response = add(client, post, color)
        assert response.status_code == 200
    assert response.json()["custom_colors"] == PALETTE[:8]
    assert add(client, post, PALETTE[8]).json()["custom_colors"] == [PALETTE[8], *PALETTE[1:8]]
    assert add(client, post, "#AABBCC").json()["custom_colors"] == [PALETTE[8], "#aabbcc", *PALETTE[2:8]]
    assert client.get(url(post)).json()["custom_colors"] == [PALETTE[8], "#aabbcc", *PALETTE[2:8]]
    assert WorkspaceTextColors.objects.filter(workspace=post.workspace).count() == 1


def test_same_color_does_not_use_a_second_slot(client, user, post):
    client.force_login(user)
    add(client, post, "#123456")
    assert add(client, post, "#123456").json()["custom_colors"] == ["#123456"]


def test_highlight_slots_are_independent_from_text_slots_and_replace_oldest(client, user, post):
    client.force_login(user)
    for color in PALETTE[:8]:
        assert add_highlight(client, post, color).status_code == 200
    assert add(client, post, "#abcdef").json()["custom_colors"] == ["#abcdef"]
    assert add_highlight(client, post, PALETTE[8]).json()["custom_highlight_colors"] == [PALETTE[8], *PALETTE[1:8]]
    snapshot = client.get(url(post)).json()
    assert snapshot["custom_colors"] == ["#abcdef"]
    assert snapshot["custom_highlight_colors"] == [PALETTE[8], *PALETTE[1:8]]


@pytest.mark.parametrize("bad", ["red", "#12345", "#1234567", "#12345g", "", None, 123, "#123456; x", ["#123456"]])
def test_invalid_color_is_refused_and_nothing_is_stored(client, user, post, bad):
    client.force_login(user)
    assert add(client, post, bad).status_code == 400
    assert services.workspace_text_colors(post.workspace_id) == []


def test_concept_editor_uses_the_same_workspace_slots(client, user, post):
    client.force_login(user)
    add(client, post, "#0a0b0c", kind="concept")
    assert client.get(url(post)).json()["custom_colors"] == ["#0a0b0c"]
    assert client.get(url(post, "concept")).json()["custom_colors"] == ["#0a0b0c"]


@pytest.mark.parametrize(
    ("role", "can_edit"),
    [
        ("owner", True),
        ("manager", True),
        ("editor", True),
        ("contributor", False),
        ("viewer", False),
        ("client", False),
    ],
)
def test_who_may_change_slots_and_everyone_sees_them(client, user, workspace, post, role, can_edit):
    client.force_login(user)
    add(client, post, "#abcdef")
    person = member(workspace, role, f"{role}-reader")
    client.force_login(person)
    assert client.get(url(post)).json()["custom_colors"] == ["#abcdef"]
    # a contributor edits only their own posts (the shared rule for texts); the post author is the owner here
    response = add(client, post, "#fedcba")
    assert response.status_code == (200 if can_edit else 403)
    expected = ["#abcdef", "#fedcba"] if can_edit else ["#abcdef"]
    assert services.workspace_text_colors(workspace.id) == expected


def test_non_member_cannot_read_or_write(client, post):
    stranger = User.objects.create_user(email="x@example.invalid", name="X", tos_accepted_at=timezone.now())
    client.force_login(stranger)
    assert client.get(url(post)).status_code in (403, 404)
    assert add(client, post, "#123456").status_code in (403, 404)
    assert not WorkspaceTextColors.objects.exists()


def test_slots_do_not_leak_between_workspaces(client, user, organization, post):
    other = Workspace.objects.create(organization=organization, name="Other client")
    WorkspaceMembership.objects.create(workspace=other, user=user, workspace_role="owner")
    other_post = Post.objects.create(workspace=other, author=user, title="Other")
    client.force_login(user)
    add(client, post, "#111111")
    assert client.get(url(other_post)).json()["custom_colors"] == []
    add(client, other_post, "#222222")
    assert client.get(url(post)).json()["custom_colors"] == ["#111111"]
    assert client.get(url(other_post)).json()["custom_colors"] == ["#222222"]
    # a workspace member of one client cannot write into the other client's slots through a foreign post id
    only_first = member(post.workspace, "owner", "only-first")
    client.force_login(only_first)
    assert add(client, other_post, "#333333").status_code in (403, 404)
    assert services.workspace_text_colors(other.id) == ["#222222"]


def test_slots_are_removed_with_the_workspace(user, post):
    services.add_workspace_text_color(post.workspace_id, "#123456")
    post.workspace.delete()
    assert not WorkspaceTextColors.objects.exists()


def test_editor_palettes_show_black_and_white_and_a_crossed_no_highlight_swatch():
    from pathlib import Path

    app = Path(__file__).resolve().parents[1]
    template = (app.parents[1] / "templates/jrc_texts/script.html").read_text()
    css = (app / "static/jrc_texts/script.css").read_text()
    extensions = (app / "editor/extensions.mjs").read_text()
    server_colors = (app / "editor_colors.py").read_text()
    assert "'#000000'" in extensions and "'#ffffff'" in extensions
    assert '"#000000"' in server_colors and '"#ffffff"' in server_colors
    assert 'data-color-kind="text" data-color="">None' not in template
    assert 'data-color-kind="highlight" data-color="" aria-label="No highlight"' in template
    assert 'data-custom-slots data-color-kind="highlight"' in template
    assert 'data-custom-form data-color-kind="highlight"' in template
    assert ".script-swatch-none::before" in css
    assert "script-palette > button:first-child" not in css


def _doc(color):
    return {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "content": [
                    {"type": "text", "text": "Hi", "marks": [{"type": "textColor", "attrs": {"color": color}}]}
                ],
            }
        ],
    }


def test_any_lowercase_hex_color_survives_the_server_schema_and_markdown():
    content, text = normalize_content(content=_doc("#1a2b3c"))
    assert content["content"][0]["content"][0]["marks"] == [{"type": "textColor", "attrs": {"color": "#1a2b3c"}}]
    assert 'data-jrc-text-color="#1a2b3c"' in text
    assert markdown_to_content(text)["content"][0]["content"][0]["marks"][0]["attrs"]["color"] == "#1a2b3c"


@pytest.mark.parametrize("bad", ["#1A2B3C", "#123", "red", "#1a2b3c; background:url(x)", "rgb(1,2,3)"])
def test_only_exact_hex_colors_are_kept(bad):
    content = normalize_content(content=_doc(bad))[0]
    assert "marks" not in content["content"][0]["content"][0]
    assert "style=" not in content_to_markdown(_doc(bad))


def test_custom_highlight_color_roundtrips_through_schema_and_markdown():
    doc = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "content": [
                    {"type": "text", "text": "Hi", "marks": [{"type": "highlightColor", "attrs": {"color": "#1a2b3c"}}]}
                ],
            }
        ],
    }
    content, markdown = normalize_content(content=doc)
    assert content["content"][0]["content"][0]["marks"] == [{"type": "highlightColor", "attrs": {"color": "#1a2b3c"}}]
    assert 'data-jrc-highlight="#1a2b3c"' in markdown
    assert markdown_to_content(markdown) == content
