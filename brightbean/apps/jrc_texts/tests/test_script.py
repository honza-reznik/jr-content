"""Script HTTP workflow against the real version services and PostgreSQL locks."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from django.db import close_old_connections
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.composer.models import Post
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.services import add_content_channel, rename_output
from apps.jrc_texts.content import content_to_markdown, output_heading_ids
from apps.jrc_texts.models import TextDocument, TextVersion
from apps.members.models import WorkspaceMembership
from apps.workspaces.models import Workspace

pytestmark = pytest.mark.django_db


def content(text):
    return {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]}


@pytest.fixture
def post(workspace, user):
    return Post.objects.create(workspace=workspace, author=user, title="Script workflow")


def url(post):
    return reverse("jrc_texts:script", kwargs={"workspace_id": post.workspace_id, "post_id": post.pk})


@pytest.fixture
def http(client, user):
    client.force_login(user)
    return client


def send(http, post, action, **data):
    return http.post(url(post), {"action": action, **data}, content_type="application/json")


_devices = iter(range(10_000))


def autosave(http, post, text, *, base="latest", revision=None, device=None):
    """P2-B08: one automatic save; a fresh device (by default) always makes a new version."""
    if base == "latest":
        state = http.get(url(post)).json()
        base = state["latest"]
        revision = next((v["revision"] for v in state["versions"] if v["id"] == base), 0)
    device = device or f"test-device-{next(_devices):05d}"
    return send(http, post, "autosave", base=base, revision=revision or 0, device=device, content=content(text))


def test_read_never_creates_document_and_detail_loads_local_bundle(http, post):
    response = http.get(url(post))
    assert response.status_code == 200
    assert response.json()["versions"] == []
    assert response.json()["can_edit"] is True
    assert "no-store" in response["Cache-Control"]
    assert not TextDocument.objects.filter(post=post).exists()
    detail = http.get(reverse("jrc_production:content_detail", args=[post.workspace_id, post.pk]))
    assert b"jrc_texts/dist/script.js" in detail.content
    assert b"Script details will appear here" not in detail.content
    # P2-B08: no Edit or Save button; the text is edited in place and saves automatically.
    assert b"Edit text" not in detail.content and b'id="script-status"' in detail.content
    for color in (b"#b91c1c", b"#c2410c", b"#a16207", b"#15803d", b"#0f766e", b"#0369a1", b"#4338ca", b"#7e22ce"):
        assert color in detail.content


def test_format_picker_receives_custom_logo_when_a_format_is_added(http, post, user):
    assert http.get(url(post)).json()["output_choices"] == []
    account = create_manual_channel(post.workspace, "custom", "Local magazine")
    profile = account.jrc_channel
    profile.icon = f"jrc_channel_icons/{account.pk}/logo.png"
    profile.save(update_fields=["icon"])
    output = add_content_channel(post, account.pk, user)

    (choice,) = http.get(url(post)).json()["output_choices"]
    assert choice["id"] == str(output.pk)
    assert choice["label"] == output.output_title
    assert choice["platform"] == "custom"
    assert choice["icon_url"] == profile.icon.url


def test_autosave_history_and_reading_an_older_version(http, post):
    saved = autosave(http, post, "Updated outline").json()
    assert saved["saved"]["created"] and len(saved["versions"]) == 1
    assert saved["shown"]["number"] == 1 and "draft" not in saved
    second = autosave(http, post, "Second version").json()
    assert second["shown"]["number"] == 2
    old = http.get(url(post), {"version": saved["latest"]}).json()
    assert old["shown"]["content"] == saved["shown"]["content"]
    assert old["latest"] == second["latest"]
    # A base that is no saved version of this text is refused.
    assert autosave(http, post, "x", base=str(post.pk), revision=0).status_code == 409


def test_compare_defaults_to_last_two_versions_and_accepts_two_selected_versions(http, post):
    first_id = autosave(http, post, "First version").json()["latest"]
    second_id = autosave(http, post, "Second version").json()["latest"]
    saved = autosave(http, post, "Third version").json()

    default = http.get(url(post)).json()
    assert default["comparison"]["old"]["id"] == second_id
    assert default["comparison"]["new"]["id"] == saved["latest"]
    assert default["comparison"]["old"]["author"]
    assert default["comparison"]["old"]["saved_at"]

    selected = http.get(url(post), {"compare_old": first_id, "compare_new": saved["latest"]}).json()
    assert selected["comparison"]["old"]["content"] == content("First version")
    assert selected["comparison"]["new"]["content"] == content("Third version")
    same = http.get(url(post), {"compare_old": second_id, "compare_new": second_id}).json()
    assert same["comparison"]["old"]["content"] == same["comparison"]["new"]["content"]
    assert http.get(url(post), {"compare_old": first_id}).status_code == 400


def test_noop_autosave_does_not_add_version(http, post):
    autosave(http, post, "Same text")
    result = autosave(http, post, "Same text").json()
    assert result["saved"]["changed"] is False
    assert len(result["versions"]) == 1


def _output_heading(output, title, *, generated=False):
    attrs = {"level": 2, "outputId": str(output.pk)}
    if generated:
        attrs["outputLabel"] = output.output_title
    return {"type": "heading", "attrs": attrs, "content": [{"type": "text", "text": title}]}


def test_legacy_script_is_projected_in_place_and_history_keeps_original_blocks(http, post, user):
    channel = create_manual_channel(post.workspace, "instagram", "Studio")
    reel = add_content_channel(post, channel.pk, user, "short_form")
    story = add_content_channel(post, channel.pk, user, "story")
    doc = TextDocument.objects.create(post=post, workspace=post.workspace, kind="script", format="rich")
    old_title = story.output_title
    original = {
        "type": "doc",
        "content": [
            *_paragraphs("Introduction"),
            _output_heading(story, old_title),
            {"type": "paragraph", "content": [{"type": "text", "text": "Stage note", "marks": [{"type": "bold"}]}]},
            _output_heading(reel, reel.output_title),
            *_paragraphs("Reel text"),
        ],
    }
    legacy = TextVersion.objects.create(
        document=doc,
        number=1,
        state="final",
        content=original,
        text=content_to_markdown(original),
        created_by=user,
        finalized_at=timezone.now(),
        device="legacy-browser",
    )
    rename_output(post, story.pk, user, "Opening")
    story.refresh_from_db()
    current = http.get(url(post)).json()["shown"]["content"]
    assert output_heading_ids(current) == {0: str(story.pk), 1: str(reel.pk)}
    assert current["content"][1]["content"][0]["text"] == story.output_title
    assert current["content"][1]["attrs"]["outputLabel"] == story.output_title
    for index in (0, 2, 4):
        assert current["content"][index] == original["content"][index]
    legacy.refresh_from_db()
    assert legacy.content == original
    assert http.get(url(post), {"version": legacy.pk}).json()["shown"]["content"] == original


def _paragraphs(text):
    return content(text)["content"]


def test_legacy_script_recovers_unambiguous_unlinked_heading_without_moving_blocks(http, post, user):
    channel = create_manual_channel(post.workspace, "instagram", "Studio")
    reel = add_content_channel(post, channel.pk, user, "short_form")
    add_content_channel(post, channel.pk, user, "story")
    add_content_channel(post, channel.pk, user, "story")
    doc = TextDocument.objects.create(post=post, workspace=post.workspace, kind="script", format="rich")
    original = {
        "type": "doc",
        "content": [
            {"type": "heading", "attrs": {"level": 2}, "content": [{"type": "text", "text": "Story"}]},
            *_paragraphs("Ambiguous"),
            {"type": "heading", "attrs": {"level": 2}, "content": [{"type": "text", "text": "Reel"}]},
            *_paragraphs("Original reel body"),
            {"type": "heading", "attrs": {"level": 2}, "content": [{"type": "text", "text": "Reel"}]},
            *_paragraphs("Another heading with the same title"),
        ],
    }
    version = TextVersion.objects.create(
        document=doc,
        number=1,
        state="final",
        content=original,
        text=content_to_markdown(original),
        created_by=user,
        finalized_at=timezone.now(),
        edited_at=timezone.now(),
        device="test-editor",
        legacy_output_headings=True,
    )
    current = http.get(url(post)).json()["shown"]["content"]
    assert output_heading_ids(current) == {1: str(reel.pk)}
    assert content_to_markdown(current) == version.text
    version.refresh_from_db()
    assert version.content == original

    saved = send(http, post, "autosave", base=str(version.pk), revision=0, device="test-editor", content=original)
    assert saved.status_code == 200, saved.content
    assert saved.json()["saved"]["created"]
    assert output_heading_ids(http.get(url(post)).json()["shown"]["content"]) == {}
    version.refresh_from_db()
    assert version.legacy_output_headings and version.content == original


def test_output_headings_can_be_reordered_repeated_renamed_and_deleted_across_devices(http, post, user):
    channel = create_manual_channel(post.workspace, "instagram", "Studio")
    reel = add_content_channel(post, channel.pk, user, "short_form")
    story = add_content_channel(post, channel.pk, user, "story")

    def save(blocks, device, base=None):
        response = send(
            http,
            post,
            "autosave",
            base=base["id"] if base else None,
            revision=base["revision"] if base else 0,
            device=device,
            content={"type": "doc", "content": blocks},
        )
        assert response.status_code == 200, response.content
        return response.json()

    base = save(
        [
            _output_heading(reel, reel.output_title, generated=True),
            _output_heading(story, story.output_title, generated=True),
        ],
        "initial-browser",
    )["saved"]["version"]
    deleted = save(_paragraphs("A copy without headings"), "second-browser", base)["saved"]["version"]
    edited = save(
        [
            _output_heading(story, story.output_title, generated=True),
            *_paragraphs("Story body"),
            _output_heading(reel, "Custom title", generated=True),
            *_paragraphs("Reel body"),
            _output_heading(reel, reel.output_title, generated=True),
        ],
        "first-browser",
        base,
    )
    assert edited["saved"]["concurrent"]["number"] == deleted["number"]
    assert TextVersion.objects.get(pk=deleted["id"]).content == content("A copy without headings")
    assert output_heading_ids(edited["shown"]["content"]) == {0: str(story.pk), 1: str(reel.pk), 2: str(reel.pk)}

    rename_output(post, reel.pk, user, "New output name")
    reel.refresh_from_db()
    latest = http.get(url(post)).json()["shown"]["content"]["content"]
    assert latest[2]["content"][0]["text"] == "Custom title"
    assert latest[4]["content"][0]["text"] == reel.output_title
    saved = save(_paragraphs("Keep only the text"), "third-browser", edited["saved"]["version"])
    assert saved["shown"]["content"] == content("Keep only the text")
    assert http.get(url(post)).json()["shown"]["content"] == content("Keep only the text")


def test_output_heading_cannot_link_to_another_posts_output(http, post, user):
    other = Post.objects.create(workspace=post.workspace, author=user, title="Another post")
    channel = create_manual_channel(post.workspace, "instagram", "Studio")
    reel = add_content_channel(other, channel.pk, user, "short_form")
    response = send(
        http,
        post,
        "autosave",
        base=None,
        revision=0,
        device="test-browser",
        content={"type": "doc", "content": [_output_heading(reel, reel.output_title, generated=True)]},
    )
    assert response.status_code == 400
    assert not TextDocument.objects.filter(post=post).exists()


def test_comparison_is_read_only_and_rejects_other_posts(http, post, workspace):
    first_id = autosave(http, post, "First version").json()["latest"]
    saved = autosave(http, post, "Updated outline").json()
    reader = User.objects.create_user(
        email="compare-reader@example.invalid", name="Reader", tos_accepted_at=timezone.now()
    )
    WorkspaceMembership.objects.create(workspace=workspace, user=reader, workspace_role="client")
    http.force_login(reader)
    count = TextVersion.objects.count()
    query = {"compare_old": first_id, "compare_new": saved["latest"]}
    response = http.get(url(post), query)
    assert response.status_code == 200
    assert response.json()["comparison"]["new"]["content"] == content("Updated outline")
    assert TextVersion.objects.count() == count
    other = Post.objects.create(workspace=workspace, author=post.author, title="Other script")
    assert http.get(url(other), {"compare_old": first_id, "compare_new": first_id}).status_code == 404
    WorkspaceMembership.objects.filter(workspace=workspace, user=reader).delete()
    assert http.get(url(post), query).status_code == 404


def test_client_reads_color_marks_but_cannot_write(http, post, workspace):
    saved = send(
        http,
        post,
        "autosave",
        base=None,
        revision=0,
        device="color-test",
        content={
            "type": "doc",
            "content": [
                {
                    "type": "paragraph",
                    "content": [
                        {
                            "type": "text",
                            "text": "Blue",
                            "marks": [{"type": "textColor", "attrs": {"color": "#0369a1"}}],
                        }
                    ],
                }
            ],
        },
    ).json()
    client_user = User.objects.create_user(
        email="color-reader@example.invalid", name="Color reader", tos_accepted_at=timezone.now()
    )
    WorkspaceMembership.objects.create(workspace=workspace, user=client_user, workspace_role="client")
    http.force_login(client_user)
    reading = http.get(url(post))
    assert reading.status_code == 200 and reading.json()["can_edit"] is False
    assert reading.json()["shown"]["content"]["content"][0]["content"][0]["marks"][0]["attrs"]["color"] == "#0369a1"
    assert (
        send(
            http, post, "autosave", base=saved["latest"], revision=0, device="client-color", content=content("Changed")
        ).status_code
        == 403
    )


def test_comparison_size_limit_keeps_version_metadata_and_saved_text_readable(http, post):
    first_id = autosave(http, post, "First version").json()["latest"]
    saved = autosave(http, post, "x" * 260_000).json()
    response = http.get(url(post), {"compare_old": first_id, "compare_new": saved["latest"]})
    assert response.status_code == 200
    result = response.json()
    assert "too large" in result["comparison_error"]
    assert result["comparison"]["old"]["id"] == first_id
    assert result["comparison"]["new"]["saved_at"]
    assert "content" not in result["comparison"]["new"]
    assert result["shown"]["content"] == content("x" * 260_000)


@pytest.mark.parametrize("role", ["client", "viewer"])
def test_readers_cannot_autosave(http, post, workspace, role):
    autosave(http, post, "Saved text")
    other = User.objects.create_user(email=f"{role}@example.invalid", name="Reader", tos_accepted_at=timezone.now())
    WorkspaceMembership.objects.create(workspace=workspace, user=other, workspace_role=role)
    http.force_login(other)
    assert http.get(url(post)).json()["can_edit"] is False
    assert autosave(http, post, "Not allowed").status_code == 403
    assert TextVersion.objects.filter(document__post=post).count() == 1


def test_revoked_write_permission_is_checked_for_every_request(http, post, workspace, user):
    autosave(http, post, "Saved text")
    WorkspaceMembership.objects.filter(workspace=workspace, user=user).update(workspace_role="client")
    assert autosave(http, post, "Not any more").status_code == 403
    assert http.get(url(post)).json()["can_edit"] is False


def test_nonmember_archived_workspace_anonymous_and_cross_post(http, post, workspace, user, organization):
    state = autosave(http, post, "Saved text").json()
    other = Post.objects.create(workspace=workspace, author=user, title="Another post")
    assert autosave(http, other, "x", base=state["latest"], revision=0).status_code == 409
    assert http.get(url(other), {"version": state["latest"]}).status_code == 404
    other_workspace = Workspace.objects.create(organization=organization, name="Other client")
    assert http.get(url(post).replace(str(workspace.pk), str(other_workspace.pk))).status_code == 404
    WorkspaceMembership.objects.create(workspace=other_workspace, user=user, workspace_role="owner")
    assert http.get(url(post).replace(str(workspace.pk), str(other_workspace.pk))).status_code == 404
    WorkspaceMembership.objects.filter(workspace=workspace, user=user).delete()
    assert http.get(url(post)).status_code == 404
    assert autosave(http, post, "x", base=None).status_code == 404
    WorkspaceMembership.objects.create(workspace=workspace, user=user, workspace_role="owner")
    workspace.is_archived = True
    workspace.save(update_fields=["is_archived"])
    assert http.get(url(post)).status_code == 404
    http.logout()
    assert http.get(url(post)).status_code == 302
    assert autosave(http, post, "x", base=None).status_code == 302


@pytest.mark.parametrize(
    "body",
    [
        "{broken",
        "[]",
        "null",
        '{"action": []}',
        '{"action": "bad"}',
        '{"action": "edit"}',
        '{"action": "autosave", "device": "test-device-1", "content": []}',
        "[" * 2000 + "]" * 2000,
    ],
)
def test_invalid_requests_are_rejected(http, post, body):
    assert http.post(url(post), body, content_type="application/json").status_code == 400
    assert not TextDocument.objects.filter(post=post).exists()


@pytest.mark.parametrize("revision", [None, -1, True, "0", 0.5])
def test_invalid_revisions_are_rejected(http, post, revision):
    state = autosave(http, post, "Saved text").json()
    response = send(
        http, post, "autosave", base=state["latest"], revision=revision, device="test-device-1", content=content("x")
    )
    assert response.status_code == 400


def test_invalid_schema_and_oversize_keep_the_saved_text(http, post):
    state = autosave(http, post, "Saved text").json()
    data = {"base": state["latest"], "revision": 0, "device": "test-device-2"}
    assert (
        send(http, post, "autosave", **data, content={"type": "doc", "content": [{"type": "unknownNode"}]}).status_code
        == 400
    )
    assert send(http, post, "autosave", **data, content=content("x" * 1_010_000)).status_code == 400
    assert [v.text for v in TextVersion.objects.filter(document__post=post)] == ["Saved text"]
    assert http.get(url(post), {"version": "invalid"}).status_code == 400
    assert http.delete(url(post)).status_code == 405


def test_csrf_is_required(post, user):
    secure = Client(enforce_csrf_checks=True)
    secure.force_login(user)
    assert autosave(secure, post, "x", base=None).status_code == 403
    assert not TextDocument.objects.filter(post=post).exists()


def test_contributor_can_only_edit_their_own_post(http, post, workspace):
    contributor = User.objects.create_user(
        email="writer@example.invalid", name="Writer", tos_accepted_at=timezone.now()
    )
    WorkspaceMembership.objects.create(workspace=workspace, user=contributor, workspace_role="contributor")
    http.force_login(contributor)
    assert http.get(url(post)).json()["can_edit"] is False
    assert autosave(http, post, "x", base=None).status_code == 403
    own = Post.objects.create(workspace=workspace, author=contributor, title="Own script")
    assert http.get(url(own)).json()["can_edit"] is True
    assert autosave(http, own, "Mine", base=None).status_code == 200


@pytest.mark.django_db(transaction=True)
def test_simultaneous_first_autosave_creates_one_document_and_two_versions(post, user):
    barrier = Barrier(2)

    def write(index):
        close_old_connections()
        try:
            http = Client()
            http.force_login(user)
            barrier.wait(timeout=10)
            return autosave(http, post, f"Tab {index}", base=None, device=f"test-device-race{index}").status_code
        finally:
            close_old_connections()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(write, range(2)))
    assert results == [200, 200]
    assert TextDocument.objects.filter(post=post).count() == 1
    assert sorted(TextVersion.objects.filter(document__post=post).values_list("number", flat=True)) == [1, 2]
