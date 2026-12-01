# JR Content: přidáno 2026-11-26 (blok P2-B25), AGPL-3.0.
"""P2-B25: the detail header (channels field, Stage instead of Category), the last phase the detail opens
on (JRC-28) and the output the Video tab opens on (JRC-69)."""

import json
import re
import uuid
from datetime import timedelta

import pytest
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.composer.models import ContentCategory, PlatformPost, Post
from apps.composer.output_formats import channel_formats
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.board_actions import stage_moves
from apps.jrc_production.models import ContentCategoryChange, PipelineStage, PostProduction, ShotlistItem
from apps.jrc_production.services import create_content, latest_phase_tab, move_content
from apps.jrc_production.views import _board_card
from apps.jrc_texts import services as text_services
from apps.jrc_video.models import VideoAsset, VideoVersion
from apps.members.models import WorkspaceMembership

ROLES = ("owner", "manager", "editor", "contributor", "client", "viewer")


@pytest.fixture
def channel(workspace):
    return create_manual_channel(workspace, "instagram", "Ella Instagram")


@pytest.fixture
def post(workspace, user, channel):
    return create_content(workspace, "Header reel", user, social_account_ids=[channel.pk])


def detail(post, tab=""):
    url = reverse("jrc_production:content_detail", kwargs={"workspace_id": post.workspace_id, "post_id": post.pk})
    return f"{url}?tab={tab}" if tab else url


def member(workspace, role):
    person = User.objects.create_user(
        email=f"{role}-{uuid.uuid4().hex[:6]}@p2-b25.example.invalid", password="x", tos_accepted_at=timezone.now()
    )
    WorkspaceMembership.objects.create(workspace=workspace, user=person, workspace_role=role)
    return person


def membership(workspace, person):
    return WorkspaceMembership.objects.select_related("custom_role").get(workspace=workspace, user=person)


def opened_tab(page):
    return re.search(r'id="content-tab-(\w+)"[^>]*aria-selected="true"', page).group(1)


def write_script(post, text="Scene one"):
    """A saved script version (a new version from a fresh device when the script exists)."""
    from apps.jrc_texts.models import TextVersion

    latest = (
        TextVersion.objects.filter(document__post=post, document__kind="script", state="final")
        .order_by("-number")
        .first()
    )
    if latest is None:
        text_services.create_document(post.pk, post.author, kind="script", markdown=text)
        return
    paragraph = {"type": "paragraph", "content": [{"type": "text", "text": text}]}
    text_services.autosave_text(
        post.pk,
        post.author,
        kind="script",
        content={"type": "doc", "content": [paragraph]},
        base_version_id=latest.pk,
        revision=latest.revision,
        device=f"p2-b25-{uuid.uuid4().hex[:8]}",
    )


def thumbnail(post, is_done):
    """Every content has its thumbnail line (created with the content)."""
    ShotlistItem.objects.update_or_create(
        post=post, kind=ShotlistItem.Kind.THUMBNAIL, defaults={"text": "Thumbnail", "is_done": is_done}
    )


def shotlist(post, *done):
    """Shot lines with the given done flags; the thumbnail line is done when every shot is."""
    for index, is_done in enumerate(done):
        ShotlistItem.objects.create(post=post, text=f"Shot {index}", is_done=is_done, position=index + 1)
    thumbnail(post, all(done))


def statuses(post, *values):
    variants = list(post.platform_posts.order_by("pk"))
    for variant, value in zip(variants, values, strict=True):
        PlatformPost.objects.filter(pk=variant.pk).update(status=value)
    return Post.objects.get(pk=post.pk)


# ----- AK3 (JRC-28): the last phase -----------------------------------------------------------------------


def test_new_content_opens_on_the_concept(post):
    assert latest_phase_tab(post) == "concept"


def test_an_empty_script_is_not_a_script_yet(post):
    write_script(post, "")
    assert latest_phase_tab(post) == "concept"
    write_script(post)
    assert latest_phase_tab(post) == "script"


def test_only_the_thumbnail_line_is_no_shotlist(post):
    write_script(post)
    thumbnail(post, True)
    assert latest_phase_tab(post) == "script"


@pytest.mark.parametrize(
    ("done", "thumbnail_done", "expected"),
    [
        ((False,), False, "shotlist"),
        ((True, False), False, "shotlist"),
        ((True, True), False, "shotlist"),  # the thumbnail photo is part of the shoot too
        ((True, True), True, "content"),  # all checked off: shot, the Content tab is next
        ((True,), True, "content"),
    ],
)
def test_shotlist_phase(post, done, thumbnail_done, expected):
    for index, is_done in enumerate(done):
        ShotlistItem.objects.create(post=post, text=f"Shot {index}", is_done=is_done, position=index + 1)
    thumbnail(post, thumbnail_done)
    # With or without a script, the shotlist is a later phase.
    assert latest_phase_tab(post) == expected
    write_script(post)
    assert latest_phase_tab(post) == expected


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ("pending_review", "draft", "approval"),
        ("pending_client", "approved", "approval"),  # something still waits: Approval wins
        ("pending_review", "pending_review", "approval"),
        ("approved", "approved", "publish"),
        ("approved", "scheduled", "publish"),
        ("scheduled", "scheduled", "publish"),
        ("published", "published", "publish"),
        ("published", "scheduled", "publish"),
        ("changes_requested", "changes_requested", "content"),  # back with the team: where the work is
        ("rejected", "draft", "content"),
        ("draft", "draft", "content"),
    ],
)
def test_review_and_publication_phases(post, workspace, first, second, expected):
    post.platform_posts.create(social_account=create_manual_channel(workspace, "tiktok", "Ella TikTok"))
    shotlist(post, True, True)
    write_script(post)
    assert latest_phase_tab(statuses(post, first, second)) == expected


def test_the_board_card_and_the_calendar_open_the_last_phase_and_a_tab_link_its_tab(client, user, post):
    client.force_login(user)
    assert opened_tab(client.get(detail(post)).content.decode()) == "concept"
    write_script(post)
    assert opened_tab(client.get(detail(post)).content.decode()) == "script"
    shotlist(post, True)
    # The board card links to the detail without a tab.
    board = client.get(reverse("jrc_production:board")).content.decode()
    assert f'href="{detail(post)}"' in board
    assert opened_tab(client.get(detail(post)).content.decode()) == "content"
    statuses(post, "pending_review")
    assert opened_tab(client.get(detail(post)).content.decode()) == "approval"
    # Copy link (a chosen tab) is unchanged.
    for tab in ("concept", "script", "shotlist", "history"):
        assert opened_tab(client.get(detail(post, tab)).content.decode()) == tab


def test_calendar_links_carry_no_tab_except_the_publish_button(client, user, workspace, post):
    when = timezone.now() + timedelta(days=1)
    post.platform_posts.update(status="scheduled", scheduled_at=when)
    Post.objects.filter(pk=post.pk).update(scheduled_at=when)
    client.force_login(user)
    for view in ("month", "week", "day", "list"):
        html = client.get(reverse("calendar:calendar", kwargs={"workspace_id": workspace.pk}), {"view": view})
        links = set(re.findall(rf'{re.escape(detail(post))}[^"\']*', html.content.decode()))
        assert links <= {detail(post)}, (view, links)


# ----- AK4 (JRC-69): Content opens on the first output with a video ------------------------------


def video(variant, user, status=VideoVersion.Status.READY):
    asset, _ = VideoAsset.objects.get_or_create(platform_post=variant, defaults={"ff_asset_id": uuid.uuid4()})
    number = asset.versions.count() + 1
    return VideoVersion.objects.create(
        video=asset, number=number, ff_version_id=uuid.uuid4(), uploaded_by=user, status=status
    )


@pytest.fixture
def two_outputs(post, workspace):
    post.platform_posts.create(social_account=create_manual_channel(workspace, "custom", "Forendors"))
    return post


def test_content_tab_opens_on_the_first_output_with_a_video(client, user, two_outputs):
    post = two_outputs
    client.force_login(user)

    def page():
        # Bookmarks for the old tab still open Content.
        return client.get(detail(post, "video"))

    initial = page()
    first, second = initial.context["tab_outputs"]
    # No video anywhere: the first output, as before.
    assert initial.context["selected_output"] == first
    # An upload that has not arrived yet is not a video.
    video(second, user, VideoVersion.Status.UPLOADING)
    assert page().context["selected_output"] == first
    later_version = video(second, user, VideoVersion.Status.PROCESSING)
    html = page().content.decode()
    assert opened_tab(html) == "content"
    assert f'data-open-output="item:{later_version.video.content_item.pk}"' in html
    assert re.search(rf'data-output-link="{second.pk}"[^>]*aria-current="page"', html)
    assert re.search(rf'data-output-link="{first.pk}"[^>]*>', html)
    assert not re.search(rf'data-output-link="{first.pk}"[^>]*aria-current="page"', html)
    assert f'data-video-channel="{first.pk}"' not in html
    # Once the first output has a video too, it opens on the first one again.
    first_version = video(first, user)
    assert f'data-open-output="item:{first_version.video.content_item.pk}"' in page().content.decode()


def test_content_tab_explains_when_all_outputs_are_disabled(client, user, post, channel):
    channel.jrc_channel.is_enabled = False
    channel.jrc_channel.save(update_fields=["is_enabled"])
    client.force_login(user)
    page = client.get(detail(post, "content"))
    assert page.context["selected_output"] is None
    assert b"No enabled outputs." in page.content


# ----- AK2 (JRC-48): Stage instead of Category -----------------------------------------------------------


def stage_field(page):
    match = re.search(r"<div[^>]*data-stage-field[^>]*>", page)
    return match.group(0) if match else ""


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("stage", ["idea", "review"])
def test_stage_offers_what_a_drag_on_the_board_offers(client, user, workspace, post, role, stage):
    if stage == "review":
        post = move_content(post, PipelineStage.REVIEW, user, expected_stage="idea")
    person = user if role == "owner" else member(workspace, role)
    member_of = membership(workspace, person)
    card = _board_card(Post.objects.get(pk=post.pk), member_of)
    moves = stage_moves(Post.objects.get(pk=post.pk), member_of)
    assert [value for value, _label in card["moves"]] == moves
    client.force_login(person)
    page = client.get(detail(post)).content.decode()
    field = stage_field(page)
    assert f'data-stage="{stage}"' in field and f'data-moves="{" ".join(moves)}"' in field
    assert f'data-can-approve="{"1" if card["can_approve"] else "0"}"' in field
    if moves:
        # The field is filled with the current stage; every stage can be chosen, as every column is a drop target.
        select = re.search(r'<select id="content-stage"[^>]*>(.*?)</select>', page, re.S).group(1)
        assert re.findall(r'<option value="(\w+)"', select) == list(PipelineStage.values)
        assert re.search(rf'<option value="{stage}" selected>', select)
        assert 'id="board-action-dialog"' in page and "jrc_production/stage-move.js" in page
    else:
        assert 'id="content-stage"' not in page and "data-stage-label" in page
        assert PipelineStage(stage).label in page
        assert 'id="board-action-dialog"' not in page


@pytest.mark.parametrize("role", ROLES)
def test_a_stage_change_uses_the_board_rule_and_explains_a_refusal(client, user, workspace, post, role):
    person = user if role == "owner" else member(workspace, role)
    allowed = "script" in stage_moves(Post.objects.get(pk=post.pk), membership(workspace, person))
    client.force_login(person)
    page = client.get(detail(post)).content.decode()
    action = re.search(r'data-stage-field data-url="([^"]+)"', page).group(1)
    assert action == reverse("jrc_production:board_actions")
    response = client.post(
        action,
        json.dumps({"action": "move", "stage": "script", "items": [{"id": str(post.pk), "expected_stage": "idea"}]}),
        content_type="application/json",
    )
    row = response.json()["results"][0]
    assert row["ok"] is allowed and row["message"]
    assert PostProduction.objects.get(post=post).stage == ("script" if allowed else "idea")


def test_stage_to_approved_needs_the_window_and_follows_the_review_steps(client, user, workspace, post):
    """Approved goes through the same window and rule as on the board: the owner's move asks for approval."""
    client.force_login(user)
    response = client.post(
        reverse("jrc_production:board_actions"),
        json.dumps(
            {
                "action": "move",
                "stage": "approved",
                "comment": "Looks good",
                "items": [{"id": str(post.pk), "expected_stage": "idea"}],
            }
        ),
        content_type="application/json",
    )
    row = response.json()["results"][0]
    assert row["ok"], row
    stage = re.search(r'data-stage="(\w+)"', stage_field(client.get(detail(post)).content.decode())).group(1)
    assert stage in {"review", "approved"}
    stale = client.post(
        reverse("jrc_production:board_actions"),
        json.dumps({"action": "move", "stage": "script", "items": [{"id": str(post.pk), "expected_stage": "idea"}]}),
        content_type="application/json",
    )
    assert stale.json()["results"][0] == {
        "id": str(post.pk),
        "ok": False,
        "message": "This content changed. Refresh the board and try again.",
    }


def test_the_window_and_the_mover_are_one_shared_component(client, user, post):
    client.force_login(user)
    board = client.get(reverse("jrc_production:board")).content.decode()
    page = client.get(detail(post)).content.decode()
    for html in (board, page):
        assert html.count('id="board-action-dialog"') == 1 and "jrc_production/stage-move.js" in html
        assert "jrc_production/stage-move.css" in html
    from pathlib import Path

    static = Path(__file__).resolve().parents[1] / "static/jrc_production"
    board_js = (static / "board.js").read_text()
    # No second copy of the window or of the request in the board script.
    assert "window.jrcStageMove.create" in board_js and "fetch(" not in board_js
    assert "#board-action-dialog" not in (static / "board.css").read_text()
    assert "window.jrcStageMove.create" in (static / "detail-edit.js").read_text()


def test_category_left_the_detail_but_its_data_and_history_stay(client, user, workspace, post):
    category = ContentCategory.objects.create(workspace=workspace, name="News")
    Post.objects.filter(pk=post.pk).update(category=category)
    ContentCategoryChange.objects.create(post=post, old_name="", new_name="News", user=user)
    client.force_login(user)
    page = client.get(detail(post)).content.decode()
    assert "content-category" not in page and ">Category<" not in page and "data-category-form" not in page
    assert ">Stage<" in page
    assert "Category changed from “None” to “News”" in client.get(detail(post, "history")).content.decode()
    assert Post.objects.get(pk=post.pk).category == category
    with pytest.raises(NoReverseMatch):
        reverse("jrc_production:category", args=[workspace.pk, post.pk])


# ----- AK1 (JRC-11): the channels field ----------------------------------------------------------------


def channels_url(post):
    return reverse("jrc_production:channels", kwargs={"workspace_id": post.workspace_id, "post_id": post.pk})


def offered(html):
    return re.findall(r'role="option" id="[^"]+" class="jrc-select-option"[^>]*? data-value="([^"]+)"', html)


def test_the_field_offers_every_format_the_channel_offers_including_added_ones(client, user, workspace, post, channel):
    youtube = create_manual_channel(workspace, "youtube", "Ella YouTube")
    client.force_login(user)
    page = client.get(detail(post)).content.decode()
    assert 'class="channel-field is-editable"' in page and 'role="combobox"' in page
    # The formats come from the channel settings (P2-B26), not a fixed list. P2-B47 AK1: a format the
    # content already has stays on offer, because the same output can be added again (Reel 1, Reel 2…).
    expected = [f"{channel.pk}:{value}" for value in channel_formats(channel)]
    expected += [f"{youtube.pk}:{value}" for value in channel_formats(youtube)]
    assert sorted(offered(page)) == sorted(expected)
    # The tag shows the channel's logo, name and format, and the output's own date and state.
    tag = re.search(r'<li class="channel-tag".*?</li>', page, re.S).group(0)
    assert "Ella" in tag and "Reel" in tag
    assert 'class="output-date-state output-date-state--draft"' in tag
    assert '<span class="output-date-missing">No date</span> · Draft' in tag
    assert "Ella Instagram" not in tag
    # Grouped by channel, each group with its logo.
    assert re.search(r'role="group" aria-label="YouTube · Ella"', page)
    added = client.post(channels_url(post), {"action": "add_channel", "channel": f"{youtube.pk}:short_form"})
    assert added.status_code == 200 and added.json()["message"] == "Output added."
    html = added.json()["html"]
    assert f"{youtube.pk}:short_form" in offered(html) and f"{youtube.pk}:long_form" in offered(html)
    assert 'Ella · <span class="channel-tag-format">Shorts</span>' in html


def test_the_field_still_offers_a_format_the_content_already_has(client, user, workspace):
    # P2-B47 AK1: before, the field disappeared once every format was added; now the same format can be
    # added again, so the only format of the channel stays on offer next to its existing output.
    only = create_manual_channel(workspace, "tiktok", "Ella TikTok")
    post = create_content(workspace, "All outputs", user, social_account_ids=[only.pk])
    client.force_login(user)
    page = client.get(detail(post)).content.decode()
    assert 'role="combobox"' in page and 'id="channel-options"' in page
    assert offered(page) == [f"{only.pk}:{value}" for value in channel_formats(only)]
    assert "Remove output" in page
    added = client.post(channels_url(post), {"action": "add_channel", "channel": offered(page)[0]})
    assert added.status_code == 200 and added.json()["message"] == "Output added."
    assert post.platform_posts.filter(social_account=only).count() == 2


@pytest.mark.parametrize("role", ROLES)
def test_the_field_follows_the_channel_rule_for_each_role(client, user, workspace, post, role):
    person = user if role == "owner" else member(workspace, role)
    client.force_login(person)
    page = client.get(detail(post)).content.decode()
    assert ('role="combobox"' in page) == (role in {"owner", "manager", "editor"})
    assert ("channel-tag-remove" in page) == (role in {"owner", "manager", "editor", "client"})


def test_a_locked_content_shows_its_tags_without_the_field(client, user, post):
    PlatformPost.objects.filter(post=post).update(status="pending_review")
    client.force_login(user)
    page = client.get(detail(post)).content.decode()
    assert 'role="combobox"' not in page and "channel-tag-remove" not in page
    assert "Move the content back to Editing to change its channels." in page


def test_without_javascript_the_field_still_adds_and_removes(client, user, workspace, post, channel):
    client.force_login(user)
    page = client.get(detail(post)).content.decode()
    assert re.search(r"<noscript><form method=\"post\"[^>]*class=\"channel-add-form\"", page)
    response = client.post(detail(post), {"action": "add_channel", "channel": f"{channel.pk}:story"})
    assert response.status_code == 302
    assert post.platform_posts.filter(output_format="story").exists()


def test_channels_with_the_same_name_stay_apart_in_the_field(client, user, workspace):
    """Review P2-B25: groups are channels (accounts), named by platform and name; never merged by name."""
    instagram = create_manual_channel(workspace, "instagram", "Ella")
    facebook = create_manual_channel(workspace, "facebook", "Ella")
    first = create_manual_channel(workspace, "custom", "Ella")
    second = create_manual_channel(workspace, "custom", "Ella")
    post = create_content(workspace, "Same names", user)
    client.force_login(user)
    page = client.get(detail(post)).content.decode()
    groups = re.findall(r'<div role="group" aria-label="([^"]+)" data-channel-group>(.*?)</div>\s*</div>', page, re.S)
    labels = [label for label, _body in groups]
    assert len(labels) == 4 and len(set(labels)) == 4, labels
    assert "Instagram · Ella" in labels and "Facebook · Ella" in labels
    customs = [label for label in labels if label.startswith("Ella · ")]
    assert sorted(customs) == sorted([f"Ella · {str(first.pk)[:8]}", f"Ella · {str(second.pk)[:8]}"])
    # Every group holds only its own channel's outputs, each once, with a name the screen reader can tell apart.
    for account in (instagram, facebook, first, second):
        body = next(body for label, body in groups if f'data-value="{account.pk}:' in body)
        values = re.findall(r'data-value="([^"]+)"', body)
        assert values and all(value.startswith(f"{account.pk}:") for value in values)
        assert len(values) == len(set(values))
    names = re.findall(
        r'role="option" id="[^"]+" class="jrc-select-option" aria-selected="false" aria-label="([^"]+)"', page
    )
    assert len(names) == len(set(names)), names
    assert "Reel · Instagram · Ella" in names and "Reel · Facebook · Ella" in names


def test_same_handles_fall_back_to_the_channel_id():
    from types import SimpleNamespace

    from apps.jrc_production.services import _channel_labels
    from apps.social_accounts.models import SocialAccount

    def channel(pk, platform, name, handle=""):
        account = SocialAccount(pk=pk, platform=platform, account_name=name, account_handle=handle)
        return SimpleNamespace(social_account=account, social_account_id=pk, display_name=name)

    one, two, three = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    labels = _channel_labels(
        [
            channel(one, "instagram", "Ella", "@ella"),
            channel(two, "instagram", "Ella", "@ella"),
            channel(three, "instagram", "Bo"),
        ]
    )
    assert labels[three] == "Instagram · Bo"
    assert labels[one] == f"Instagram · Ella · @ella · {str(one)[:8]}" and labels[one] != labels[two]


def test_direct_instagram_channel_trims_platform_labels_at_both_ends():
    from apps.social_accounts.models import SocialAccount

    account = SocialAccount(platform="instagram_login", account_name="Instagram (Direct) · Ella · Instagram")
    assert account.jrc_channel_name == "Ella"


def test_a_stage_move_first_runs_the_tab_switch_check():
    """Review P2-B25: the move reloads the page, so it first saves open edits and asks before stopping an
    upload (``jrcAutosave.canLeave``, the check of a tab switch). Behaviour in Chromium: see P2-B25.md, sekce 3."""
    from pathlib import Path

    static = Path(__file__).resolve().parents[1] / "static/jrc_production"
    detail_js = (static / "detail-edit.js").read_text()
    assert "beforeSend: async () => (window.jrcAutosave ? window.jrcAutosave.canLeave() : true)" in detail_js
    mover = (static / "stage-move.js").read_text()
    # The check runs before the request, and a declined check counts as cancelled (the Stage reverts).
    assert mover.index("await beforeSend(items, action)") < mover.index("await fetch(url")
    assert "onCancel(items);" in mover


@pytest.mark.parametrize("tab", ["caption", "publish", "thumbnails"])
def test_output_tabs_render_the_linked_output_only(client, user, workspace, post, channel, tab):
    other = create_manual_channel(workspace, "instagram", "Instagram - Studio - Instagram")
    first = post.platform_posts.get(social_account=channel)
    second = post.platform_posts.create(social_account=other)
    if tab == "thumbnails":
        video(first, user)
        video(second, user)
    client.force_login(user)

    response = client.get(detail(post), {"tab": tab, "output": second.pk}, HTTP_X_JRC_TAB="1")
    assert response.status_code == 200
    assert response.context["selected_output"] == second
    assert len(response.context["output_links"]) == 2
    assert response.context["output_links"][1]["qualifier"] == "Studio"
    html = response.content.decode()
    assert f'data-output="{second.pk}"' in html
    assert "Instagram · Reel · Studio" in html
    assert "Instagram - Studio - Instagram" not in html
    assert html.count("data-copy-tab-link ") == 1
    if tab == "caption":
        # P2-B47 AK4: Captions list every output under its own heading, with a contents list on top.
        assert html.count("data-caption-channel ") == 2
        assert f'href="#caption-output-{first.pk}"' in html and f'href="#caption-output-{second.pk}"' in html
    elif tab == "publish":
        assert f'id="publish-output-{first.pk}"' not in html
    else:
        assert f'id="thumbnail-{first.pk}"' not in html

    fallback = client.get(detail(post), {"tab": tab, "output": uuid.uuid4()})
    assert fallback.context["selected_output"] == first

    full_page = client.get(detail(post), {"tab": tab, "output": second.pk})
    for name, query in full_page.context["tab_links"]:
        if name in {"caption", "publish", "thumbnails"}:
            assert f"output={second.pk}" in query
    assert f'action="?tab={tab}&amp;output={second.pk}"'.encode() in full_page.content
    # P2-B49: Approval shows one output at a time too; its caption link keeps that output.
    approval = client.get(detail(post), {"tab": "approval", "output": second.pk})
    assert f'href="?tab=caption&amp;output={second.pk}"'.encode() in approval.content


@pytest.mark.parametrize("tab", ["caption", "publish", "thumbnails"])
def test_single_output_hides_the_output_tabs(client, user, post, tab):
    if tab == "thumbnails":
        video(post.platform_posts.get(), user)
    client.force_login(user)
    assert b'class="jrc-output-tabs"' not in client.get(detail(post, tab)).content


def test_old_caption_comment_link_selects_its_output_by_version(client, user, workspace, post):
    other = create_manual_channel(workspace, "youtube", "Studio")
    variant = post.platform_posts.create(social_account=other)
    saved, _ = text_services.save_caption(post.pk, variant.pk, user, "Second output")
    client.force_login(user)

    response = client.get(detail(post), {"tab": "caption", "version": saved.pk})
    assert response.context["selected_output"] == variant
    assert b"Second output" in response.content


def test_back_keeps_a_same_origin_calendar_view_through_tab_changes(client, user, workspace, post):
    calendar = reverse("calendar:calendar", args=[workspace.pk]) + "?view=week&date=2026-12-15"
    client.force_login(user)

    landed = client.get(detail(post), HTTP_REFERER="http://testserver" + calendar)
    link = dict(landed.context["tab_links"])["caption"]
    assert landed.context["return_to"] == calendar

    switched = client.get(detail(post) + link)
    assert switched.context["return_to"] == calendar

    restored = client.get(detail(post, "discussion"), HTTP_REFERER="http://testserver" + detail(post) + link)
    assert restored.context["return_to"] == calendar


@pytest.mark.parametrize(
    "target",
    [
        "//external.example",
        "https://external.example",
        "/%2fexternal.example",
        "/%5cexternal.example",
        "/board/../accounts/",
    ],
)
def test_back_rejects_an_unsafe_target(client, user, post, target):
    client.force_login(user)
    response = client.get(detail(post), {"return": target}, HTTP_REFERER="https://external.example/board/")
    assert not response.context["return_to"]
    assert response.context["board_url"].startswith(reverse("jrc_production:board"))


@pytest.mark.parametrize("route", ["account_login", "jrc_production:new_content", "jrc_production:board_actions"])
def test_back_skips_forms_and_login_pages(client, user, post, route):
    client.force_login(user)
    source = reverse(route) + f"?next={detail(post)}"
    response = client.get(detail(post), HTTP_REFERER="http://testserver" + source)
    assert response.status_code == 200
    assert not response.context["return_to"]
