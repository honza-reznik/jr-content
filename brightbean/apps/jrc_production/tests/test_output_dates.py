# JR Content: přidáno 2026-11-29 (blok P2-B48, JRC-91, JRC-85), AGPL-3.0.
"""Publication dates per output: header tags, the optional Target date, board cards, calendar chips."""

import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.urls import reverse
from django.utils import timezone

from apps.composer.models import PlatformPost, Post
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.models import ManualPublication, PostProduction
from apps.jrc_production.output_dates import card_date, output_stage
from apps.jrc_production.services import add_content_channel, create_content
from apps.members.models import WorkspaceMembership


def _at(workspace, *args):
    return datetime(*args, tzinfo=ZoneInfo(workspace.effective_timezone))


@pytest.fixture
def four_outputs(workspace, user):
    """A content with four outputs on different dates, two of them the same format (P2-B47)."""
    instagram = create_manual_channel(workspace, "instagram", "Instagram")
    forendors = create_manual_channel(workspace, "custom", "Forendors")
    post = create_content(workspace, "Four outputs", user, stage="editing", social_account_ids=[instagram.pk])
    reel_1 = post.platform_posts.get()
    reel_2 = add_content_channel(post, instagram.pk, user, reel_1.output_format)
    story = add_content_channel(post, instagram.pk, user, "story")
    forendors_post = add_content_channel(post, forendors.pk, user)
    dates = {
        reel_1: _at(workspace, 2035, 5, 12, 9),
        reel_2: _at(workspace, 2035, 5, 10, 18),
        story: _at(workspace, 2035, 5, 14, 7, 30),
        forendors_post: None,
    }
    for output, when in dates.items():
        PlatformPost.objects.filter(pk=output.pk).update(proposed_publish_at=when)
    return post, reel_1, reel_2, story, forendors_post


def _detail(client, workspace, post, **params):
    return client.get(reverse("jrc_production:content_detail", args=[workspace.pk, post.pk]), params)


def _tag(html, output):
    match = re.search(rf'<li class="channel-tag"[^>]*data-output-tag="{output.pk}".*?</li>', html, re.S)
    assert match, f"no tag for {output.pk}"
    return match.group(0)


@pytest.mark.django_db
def test_header_shows_each_output_with_its_own_date_and_state(client, workspace, user, four_outputs):
    post, reel_1, reel_2, story, forendors_post = four_outputs
    client.force_login(user)
    html = _detail(client, workspace, post).content.decode()
    assert "Proposed publish date" not in html
    assert "data-target-date" not in html  # no Target date set and the content has outputs (AK2)
    assert reel_1.display_name != reel_2.display_name  # Reel 1, Reel 2
    reel_1_tag = _tag(html, reel_1)
    assert reel_1.display_name in reel_1_tag and "May 12, 09:00" in reel_1_tag and "Proposed" in reel_1_tag
    assert 'value="change_proposed_output_date"' in reel_1_tag
    assert "May 10, 18:00" in _tag(html, reel_2)
    assert "May 14, 07:30" in _tag(html, story)
    undated = _tag(html, forendors_post)
    assert "No date" in undated and 'value="propose_output_date"' in undated


@pytest.mark.django_db
def test_a_header_tag_changes_only_its_output_and_returns_to_the_open_tab(client, workspace, user, four_outputs):
    post, reel_1, reel_2, story, forendors_post = four_outputs
    client.force_login(user)
    url = reverse("jrc_production:content_detail", args=[workspace.pk, post.pk]) + "?tab=script"
    response = client.post(
        url,
        {
            "action": "change_proposed_output_date",
            "platform_post": reel_2.pk,
            "scheduled_at": "2035-05-20T08:15",
            "from_header": "1",
        },
    )
    assert response.status_code == 302 and response["Location"] == url
    for output in (reel_1, reel_2, story, forendors_post):
        output.refresh_from_db()
    assert reel_2.proposed_publish_at == _at(workspace, 2035, 5, 20, 8, 15)
    assert reel_1.proposed_publish_at == _at(workspace, 2035, 5, 12, 9)
    assert story.proposed_publish_at == _at(workspace, 2035, 5, 14, 7, 30)
    assert forendors_post.publication_timing.at is None
    post.refresh_from_db()
    assert post.proposed_publish_at is None
    html = client.get(url).content.decode()
    assert "May 20, 08:15" in _tag(html, reel_2)

    # "No date": the first proposed date of an undated output.
    client.post(
        url,
        {
            "action": "propose_output_date",
            "platform_post": forendors_post.pk,
            "scheduled_at": "2035-05-21T10:00",
            "from_header": "1",
        },
    )
    forendors_post.refresh_from_db()
    assert forendors_post.proposed_publish_at == _at(workspace, 2035, 5, 21, 10)
    assert forendors_post.status == "draft" and forendors_post.scheduled_at is None


@pytest.mark.django_db
def test_header_tag_refuses_a_past_date_or_a_stale_form_with_a_message(client, workspace, user, four_outputs):
    post, reel_1, *_rest, forendors_post = four_outputs
    client.force_login(user)
    url = reverse("jrc_production:content_detail", args=[workspace.pk, post.pk])
    past = (timezone.localtime(timezone.now(), ZoneInfo(workspace.effective_timezone)) - timedelta(days=1)).strftime(
        "%Y-%m-%dT%H:%M"
    )
    response = client.post(
        url,
        {"action": "change_proposed_output_date", "platform_post": reel_1.pk, "scheduled_at": past, "from_header": "1"},
        follow=True,
    )
    assert "Choose a future publication date and time." in response.content.decode()
    reel_1.refresh_from_db()
    assert reel_1.proposed_publish_at == _at(workspace, 2035, 5, 12, 9)
    # A form opened when the output had no date, sent after it got one, changes nothing.
    PlatformPost.objects.filter(pk=forendors_post.pk).update(proposed_publish_at=_at(workspace, 2035, 6, 1, 9))
    response = client.post(
        url,
        {
            "action": "propose_output_date",
            "platform_post": forendors_post.pk,
            "scheduled_at": "2035-06-02T09:00",
            "from_header": "1",
        },
        follow=True,
    )
    assert "changed. Refresh and try again." in response.content.decode()
    forendors_post.refresh_from_db()
    assert forendors_post.proposed_publish_at == _at(workspace, 2035, 6, 1, 9)


@pytest.mark.django_db
def test_header_tags_follow_the_date_rights(client, workspace, user, four_outputs, django_user_model):
    post, reel_1, *_rest, forendors_post = four_outputs
    viewer = django_user_model.objects.create_user(
        email="viewer-b48@example.invalid", password="x", tos_accepted_at=timezone.now()
    )
    WorkspaceMembership.objects.create(workspace=workspace, user=viewer, workspace_role="viewer")
    client.force_login(viewer)
    html = _detail(client, workspace, post).content.decode()
    assert "May 12, 09:00" in _tag(html, reel_1)
    assert "data-output-date-form" not in html
    response = client.post(
        reverse("jrc_production:content_detail", args=[workspace.pk, post.pk]),
        {"action": "change_proposed_output_date", "platform_post": reel_1.pk, "scheduled_at": "2035-05-20T08:15"},
    )
    assert response.status_code == 403


@pytest.mark.django_db
def test_published_tags_say_how_the_output_went_out(client, workspace, user, four_outputs):
    post, reel_1, reel_2, story, _forendors = four_outputs
    sent = timezone.now() - timedelta(hours=2)
    PlatformPost.objects.filter(pk=reel_1.pk).update(status="published", published_at=sent, proposed_publish_at=None)
    ManualPublication.objects.create(platform_post_id=reel_1.pk, published_by=user, published_at=sent)
    PlatformPost.objects.filter(pk=reel_2.pk).update(status="published", published_at=sent, proposed_publish_at=None)
    client.force_login(user)
    html = _detail(client, workspace, post).content.decode()
    assert "Published (manually)" in _tag(html, reel_1)
    auto = _tag(html, reel_2)
    assert "Published" in auto and "manually" not in auto and "data-output-date-form" not in auto
    for output in (reel_1, reel_2, story):
        output.refresh_from_db()
    assert output_stage(reel_1)[1] == "Published (manually)"
    assert output_stage(reel_2)[1] == "Published"
    assert output_stage(story)[0] == "editing"


@pytest.mark.django_db
def test_target_date_is_optional_and_not_an_output_date(client, workspace, user):
    client.force_login(user)
    idea = create_content(workspace, "Idea without outputs", user)
    html = _detail(client, workspace, idea).content.decode()
    assert "data-target-date" in html and "Target date" in html  # no outputs: shown even when empty
    header = reverse("jrc_production:proposed_date", args=[workspace.pk, idea.pk])
    assert client.post(header, {"proposed_publish_at": "2035-07-01T09:00"}).status_code == 200
    idea.refresh_from_db()
    assert idea.proposed_publish_at == _at(workspace, 2035, 7, 1, 9)
    assert card_date(idea).label == "Target" and card_date(idea).at == idea.proposed_publish_at

    # A new output starts at the Target date as its own date; changing the Target date later leaves it.
    instagram = create_manual_channel(workspace, "instagram", "Instagram")
    reel = add_content_channel(idea, instagram.pk, user)
    reel.refresh_from_db()
    assert reel.proposed_publish_at == _at(workspace, 2035, 7, 1, 9)
    assert client.post(header, {"proposed_publish_at": "2035-07-05T09:00"}).status_code == 200
    reel.refresh_from_db()
    assert reel.proposed_publish_at == _at(workspace, 2035, 7, 1, 9)
    html = _detail(client, workspace, idea).content.decode()
    assert "data-target-date" in html  # set: still shown next to the outputs
    assert client.post(header, {"proposed_publish_at": ""}).status_code == 200
    html = _detail(client, workspace, idea).content.decode()
    assert "data-target-date" not in html
    reel.refresh_from_db()
    assert reel.proposed_publish_at == _at(workspace, 2035, 7, 1, 9)


@pytest.mark.django_db
def test_an_output_without_its_own_date_does_not_follow_the_target_date(workspace, user):
    instagram = create_manual_channel(workspace, "instagram", "Instagram")
    post = create_content(workspace, "Dated later", user, social_account_ids=[instagram.pk])
    reel = post.platform_posts.get()
    Post.objects.filter(pk=post.pk).update(proposed_publish_at=_at(workspace, 2035, 8, 1, 9))
    post = Post.objects.prefetch_related("platform_posts").get(pk=post.pk)
    reel = post.platform_posts.get()
    assert reel.publication_timing.at is None
    dates = card_date(post)
    assert dates.label == "Target" and dates.at == _at(workspace, 2035, 8, 1, 9) and dates.more == 0


@pytest.mark.django_db
def test_board_card_shows_the_nearest_unpublished_date_and_more(client, workspace, user, four_outputs):
    post, reel_1, reel_2, story, _forendors = four_outputs
    dates = card_date(Post.objects.prefetch_related("platform_posts").get(pk=post.pk))
    assert dates.at == _at(workspace, 2035, 5, 10, 18) and dates.label == "Proposed" and dates.more == 2
    sent = timezone.now() - timedelta(hours=1)
    PlatformPost.objects.filter(pk=reel_2.pk).update(status="published", published_at=sent, proposed_publish_at=None)
    dates = card_date(Post.objects.prefetch_related("platform_posts").get(pk=post.pk))
    assert dates.at == _at(workspace, 2035, 5, 12, 9) and dates.more == 2  # the published one still counts
    client.force_login(user)
    board = client.get(reverse("jrc_production:board"), {"client": workspace.pk})
    card = re.search(rf'<article class="board-card" data-post="{post.pk}".*?</article>', board.content.decode(), re.S)
    assert card and "Proposed May 12" in card.group(0) and "+2" in card.group(0)


def _ready(workspace, user, title, outputs_and_dates):
    channel = create_manual_channel(workspace, "instagram", f"Instagram {title}")
    post = create_content(workspace, title, user, social_account_ids=[channel.pk])
    first = post.platform_posts.get()
    outputs = [first] + [
        add_content_channel(post, channel.pk, user, first.output_format) for _ in outputs_and_dates[1:]
    ]
    for output, when in zip(outputs, outputs_and_dates, strict=True):
        PlatformPost.objects.filter(pk=output.pk).update(status="scheduled", scheduled_at=when)
    PostProduction.objects.filter(post=post).update(stage="editing")
    return post


@pytest.mark.django_db
def test_ready_to_publish_sorts_by_the_nearest_output_date_and_lists_every_dated_output(client, workspace, user):
    late = _ready(workspace, user, "Late start", [_at(workspace, 2035, 6, 20, 9), _at(workspace, 2035, 6, 2, 9)])
    early = _ready(workspace, user, "Early start", [_at(workspace, 2035, 6, 10, 9), _at(workspace, 2035, 6, 5, 9)])
    client.force_login(user)
    response = client.get(reverse("jrc_production:board"), {"client": workspace.pk})
    ready = next(column for column in response.context["columns"] if column["value"] == "ready")
    titles = [card["post"].title for card in ready["cards"]]
    assert titles.index("Late start") < titles.index("Early start")  # June 2 before June 5
    html = response.content.decode()
    card = re.search(rf'<article class="board-card" data-post="{late.pk}".*?</article>', html, re.S).group(0)
    assert card.count("<li ") == 2 and "Jun 2, 09:00" in card and "Jun 20, 09:00" in card
    assert early.pk


@pytest.mark.django_db
def test_calendar_moves_one_of_two_same_format_outputs_and_the_header_and_card_follow(
    client, workspace, user, four_outputs
):
    post, reel_1, reel_2, story, _forendors = four_outputs
    tz = ZoneInfo(workspace.effective_timezone)
    client.force_login(user)
    url = reverse("calendar:reschedule", args=[workspace.pk])
    moved = client.post(
        url,
        {
            "platform_post_id": reel_1.pk,
            "date_only": "1",
            "timezone": tz.key,
            "new_date": "2035-05-09",
            "with_undo": "1",
        },
    )
    assert moved.status_code == 200, moved.content
    for output in (reel_1, reel_2, story):
        output.refresh_from_db()
    assert reel_1.proposed_publish_at == _at(workspace, 2035, 5, 9, 9)
    assert reel_2.proposed_publish_at == _at(workspace, 2035, 5, 10, 18)
    assert story.proposed_publish_at == _at(workspace, 2035, 5, 14, 7, 30)
    html = _detail(client, workspace, post).content.decode()
    assert "May 9, 09:00" in _tag(html, reel_1) and "May 10, 18:00" in _tag(html, reel_2)
    dates = card_date(Post.objects.prefetch_related("platform_posts").get(pk=post.pk))
    assert dates.at == _at(workspace, 2035, 5, 9, 9) and dates.more == 2
    calendar = reverse("calendar:calendar", args=[workspace.pk])
    day = client.get(calendar, {"mode": "calendar", "view": "day", "date": "2035-05-09", "tz": tz.key})
    assert str(reel_1.pk) in day.content.decode() and str(reel_2.pk) not in day.content.decode()


@pytest.mark.django_db
def test_moving_every_output_together_keeps_their_own_dates_and_the_target_date(client, workspace, user):
    instagram = create_manual_channel(workspace, "instagram", "Instagram")
    target = _at(workspace, 2035, 5, 8, 10)
    post = create_content(workspace, "All at once", user, publish_at=target, social_account_ids=[instagram.pk])
    reel = post.platform_posts.get()
    reel.refresh_from_db()
    assert reel.proposed_publish_at == target  # created with the Target date as its own date
    client.force_login(user)
    moved = client.post(
        reverse("calendar:reschedule", args=[workspace.pk]),
        {"platform_post_id": reel.pk, "new_datetime": _at(workspace, 2035, 5, 11, 10).isoformat(), "date_only": "1"},
    )
    assert moved.status_code == 204
    reel.refresh_from_db()
    post.refresh_from_db()
    assert reel.proposed_publish_at == _at(workspace, 2035, 5, 11, 10)
    assert post.proposed_publish_at == target  # the Target date is not an output date


@pytest.mark.django_db
def test_calendar_chip_shows_the_output_state_not_the_content_phase(client, workspace, user, four_outputs):
    post, reel_1, reel_2, story, _forendors = four_outputs
    when = timezone.now() - timedelta(hours=3)
    PlatformPost.objects.filter(pk=reel_1.pk).update(status="published", published_at=when, scheduled_at=when)
    ManualPublication.objects.create(platform_post_id=reel_1.pk, published_by=user, published_at=when)
    PlatformPost.objects.filter(pk=reel_2.pk).update(status="published", published_at=when, scheduled_at=when)
    PlatformPost.objects.filter(pk=story.pk).update(status="scheduled", scheduled_at=when + timedelta(days=30))
    tz = ZoneInfo(workspace.effective_timezone)
    client.force_login(user)
    calendar = reverse("calendar:calendar", args=[workspace.pk])
    page = client.get(calendar, {"mode": "calendar", "view": "day", "date": timezone.localdate(when, tz), "tz": tz.key})
    html = page.content.decode()
    manual = re.search(rf'data-calendar-output="{reel_1.pk}".*?⋯', html, re.S)
    auto = re.search(rf'data-calendar-output="{reel_2.pk}".*?⋯', html, re.S)
    assert manual and "Published (manually)" in manual.group(0)
    assert auto and "Published (manually)" not in auto.group(0) and "Published" in auto.group(0)
    story.refresh_from_db()
    assert output_stage(story) == ("ready", "Planned")


@pytest.mark.django_db
def test_review_return_keeps_each_planned_time_on_its_output(workspace, user):
    from apps.approvals.edits import return_edited_to_review, reviewed_content

    workspace.approval_workflow_mode = "required_internal"
    workspace.save(update_fields=["approval_workflow_mode"])
    instagram = create_manual_channel(workspace, "instagram", "Instagram")
    post = create_content(workspace, "Planned twice", user, social_account_ids=[instagram.pk])
    reel_1 = post.platform_posts.get()
    reel_2 = add_content_channel(post, instagram.pk, user, reel_1.output_format)
    first, second = _at(workspace, 2035, 9, 1, 9), _at(workspace, 2035, 9, 3, 9)
    PlatformPost.objects.filter(pk=reel_1.pk).update(status="scheduled", scheduled_at=first)
    PlatformPost.objects.filter(pk=reel_2.pk).update(status="scheduled", scheduled_at=second)
    Post.objects.filter(pk=post.pk).update(scheduled_at=first)
    post = Post.objects.get(pk=post.pk)
    from django.db import transaction

    with transaction.atomic():
        before = reviewed_content(post)
        post.tags = ["changed"]
        post.save(update_fields=["tags"])
        returned = return_edited_to_review(post, before)
    assert len(returned) == 2
    reel_1.refresh_from_db()
    reel_2.refresh_from_db()
    post.refresh_from_db()
    assert (reel_1.status, reel_1.scheduled_at, reel_1.proposed_publish_at) == ("pending_review", None, first)
    assert (reel_2.status, reel_2.scheduled_at, reel_2.proposed_publish_at) == ("pending_review", None, second)
    assert post.scheduled_at is None and post.proposed_publish_at is None


@pytest.mark.django_db(transaction=True)
def test_migration_gives_outputs_the_content_date_they_followed(workspace, user):
    instagram = create_manual_channel(workspace, "instagram", "Instagram")
    forendors = create_manual_channel(workspace, "custom", "Forendors")
    proposal = datetime(2035, 4, 1, 9, tzinfo=ZoneInfo("UTC"))
    own = datetime(2035, 4, 3, 9, tzinfo=ZoneInfo("UTC"))
    planned = datetime(2035, 4, 5, 9, tzinfo=ZoneInfo("UTC"))
    old = [("composer", "0029_remove_platformpost_uniq_pp_post_account_format_and_more")]
    new = [("composer", "0030_output_dates_from_target_date")]
    executor = MigrationExecutor(connection)
    try:
        executor.migrate(old)
        apps = executor.loader.project_state(old).apps
        historical_post = apps.get_model("composer", "Post")
        historical_output = apps.get_model("composer", "PlatformPost")
        post = historical_post.objects.create(workspace_id=workspace.pk, title="Legacy", proposed_publish_at=proposal)
        idea = historical_post.objects.create(workspace_id=workspace.pk, title="Idea", proposed_publish_at=proposal)
        planned_post = historical_post.objects.create(workspace_id=workspace.pk, title="Planned", scheduled_at=planned)

        def output(parent, account, number, **fields):
            return historical_output.objects.create(
                post_id=parent.pk,
                social_account_id=account.pk,
                output_format="reel" if account == instagram else "post",
                output_number=number,
                **fields,
            ).pk

        follows = output(post, instagram, 1, status="draft")
        keeps_own = output(post, instagram, 2, status="draft", proposed_publish_at=own)
        in_trash = output(post, forendors, 0, status="approved", trashed_at=proposal)
        published = output(post, instagram, 3, status="published", published_at=proposal)
        follows_schedule = output(planned_post, instagram, 0, status="scheduled")
        MigrationExecutor(connection).migrate(new)
        rows = {row.pk: row for row in PlatformPost.all_objects.filter(post__in=[post.pk, planned_post.pk])}
        assert rows[follows].proposed_publish_at == proposal
        assert rows[keeps_own].proposed_publish_at == own
        assert rows[in_trash].proposed_publish_at == proposal
        assert rows[published].proposed_publish_at is None
        assert rows[follows_schedule].proposed_publish_at is None
        assert rows[follows_schedule].publication_timing.at == planned
        assert Post.all_objects.get(pk=post.pk).proposed_publish_at == proposal  # kept as the Target date
        assert Post.all_objects.get(pk=idea.pk).proposed_publish_at == proposal
        # Reversal is lossless: the copies equal the content's date the old code fell back to.
        MigrationExecutor(connection).migrate(old)
    finally:
        latest = MigrationExecutor(connection)
        latest.migrate(latest.loader.graph.leaf_nodes())
