from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from django.utils import timezone

from apps.approvals.models import PostComment
from apps.calendar.models import RecurrenceRule
from apps.calendar.services import create_default_queue_and_slots
from apps.calendar.tasks import generate_recurring_posts
from apps.composer.models import Post
from apps.composer.output_formats import channel_allows_images, channel_formats
from apps.composer.services import add_platform_post, clone_post
from apps.jrc_channels.services import FormatChangeConfirmationError, change_channel_format, create_manual_channel
from apps.jrc_production import shotlist
from apps.jrc_production.services import add_content_channel, create_content, latest_phase_tab, rename_output
from apps.jrc_production.trash import manage_output_trash, trash_output
from apps.jrc_texts.services import save_caption, script_output_sections
from apps.publisher.engine import PublishEngine
from apps.social_accounts.models import SocialAccount

pytestmark = pytest.mark.django_db


def test_repeated_output_keeps_its_work_and_number_through_trash(workspace, user):
    account = create_manual_channel(workspace, "instagram", "Studio")
    post = create_content(workspace, "Paid partnership", user, social_account_ids=[account.pk])
    first = post.platform_posts.get()
    second = add_content_channel(post, account.pk, user)
    rename_output(post, second.pk, user, "Reel – teaser")
    save_caption(post.pk, first.pk, user, "Launch caption")
    save_caption(post.pk, second.pk, user, "Teaser caption")
    first_key, second_key = str(first.pk), str(second.pk)
    shotlist.add_item(post, user, "Intro", output_format=first_key)
    shotlist.add_item(post, user, "Ending", output_format=second_key)
    before = shotlist.current_version(post, second_key)
    with pytest.raises(ValidationError, match="specific output"):
        shotlist.add_item(post, user, "Ambiguous", output_format="short_form")

    second.refresh_from_db()
    trash_output(second, user)
    third = add_content_channel(post, account.pk, user)
    assert third.display_name == "Reel 2"
    assert shotlist.items_for(post, str(third.pk)) == []
    manage_output_trash(second.pk, user)
    second.refresh_from_db()
    assert second.format_number == 3
    assert second.display_name == "Reel – teaser"
    assert second.effective_caption == "Teaser caption"
    assert shotlist.current_version(post, second_key) == before
    assert [item.text for item in shotlist.items_for(post, second_key)] == ["Ending"]

    first_comment = PostComment.objects.create(
        post=post, author=user, body="Keep", shotlist_version=shotlist.current_version(post, first_key)
    )
    second_comment = PostComment.objects.create(post=post, author=user, body="Purge", shotlist_version=before)
    trash_output(second, user)
    manage_output_trash(second.pk, user, permanently=True)
    assert PostComment.objects.filter(pk=first_comment.pk).exists()
    assert not PostComment.objects.filter(pk=second_comment.pk).exists()
    assert [item.text for item in shotlist.items_for(post, first_key) if item.platform_post_id] == ["Intro"]


def test_channel_custom_format_is_named_by_stable_id_and_kept_after_removal(workspace, user, client):
    account = create_manual_channel(workspace, "instagram", "Studio")
    post = create_content(workspace, "Local show", user)
    change_channel_format(account, "add_custom", None, name="Live", allows_images=True)
    format_id = next(key for key, label in channel_formats(account).items() if label == "Live")
    output = add_content_channel(post, account.pk, user, format_id)
    assert output.display_name == "Live" and output.is_manual_output
    assert channel_allows_images(account, format_id)
    assert PublishEngine()._publish_platform_post(output)["error"] == "This output format is published manually."

    change_channel_format(account, "rename_custom", format_id, name="Live Q&A")
    output = post.platform_posts.select_related("social_account__jrc_channel").get()
    assert output.display_name == "Live Q&A"
    with pytest.raises(FormatChangeConfirmationError) as exc:
        change_channel_format(account, "remove", format_id)
    assert exc.value.output_count == 1
    change_channel_format(account, "remove", format_id, confirmed_outputs="1")
    assert format_id not in channel_formats(account)
    assert channel_allows_images(account, format_id)
    with pytest.raises(ValidationError, match="format this channel offers"):
        add_content_channel(post, account.pk, user, format_id)
    output = post.platform_posts.select_related("social_account__jrc_channel").get()
    assert output.display_name == "Live Q&A"

    client.force_login(user)
    response = client.get(reverse("jrc_production:content_detail", args=[workspace.pk, post.pk]), {"tab": "publish"})
    assert "Live Q&amp;A" in response.content.decode()


def test_script_sections_follow_the_order_of_the_output_tags(workspace, user):
    account = create_manual_channel(workspace, "instagram", "Studio")
    post = create_content(workspace, "Order", user, social_account_ids=[f"{account.pk}:post"])
    add_content_channel(post, account.pk, user, "story")
    add_content_channel(post, account.pk, user, "post")
    tags = [output.display_name for output in sorted(post.platform_posts.all(), key=lambda o: o.output_sort_key)]
    assert tags == ["Story", "Post 1", "Post 2"]
    assert [row["label"] for row in script_output_sections(post)] == [f"Instagram · {name} · Studio" for name in tags]


def test_publish_form_queues_two_automatic_outputs_separately(client, workspace, user):
    account = SocialAccount.objects.create(
        workspace=workspace, platform="linkedin_personal", account_name="LinkedIn", connection_status="connected"
    )
    queue = create_default_queue_and_slots(account)
    post = create_content(workspace, "Two posts", user)
    outputs = [add_platform_post(post, account) for _ in range(2)]
    client.force_login(user)
    path = reverse("jrc_production:content_detail", args=[workspace.pk, post.pk])
    account.connection_status = "disconnected"
    account.save(update_fields=["connection_status"])
    blocked = client.post(path, {"action": "queue_output", "platform_post": outputs[0].pk, "queue": queue.pk})
    assert b"Reconnect this channel before scheduling an output." in blocked.content
    assert not queue.entries.exists()
    account.connection_status = "connected"
    account.save(update_fields=["connection_status"])
    for output in outputs:
        form_path = f"{path}?tab=publish&output={output.pk}"
        assert b"Use next available slot" in client.get(form_path).content
        assert (
            client.post(
                form_path, {"action": "queue_output", "platform_post": output.pk, "queue": queue.pk}
            ).status_code
            == 302
        )
        output.refresh_from_db()
        assert output.status == "scheduled"
        assert queue.entries.get(platform_post=output).assigned_slot_datetime == output.scheduled_at
    assert outputs[0].scheduled_at < outputs[1].scheduled_at


def test_trashed_outputs_do_not_count_toward_shotlist_progress(workspace, user):
    account = create_manual_channel(workspace, "instagram", "Studio")
    post = create_content(workspace, "In production", user, social_account_ids=[account.pk])
    first = post.platform_posts.get()
    second = add_content_channel(post, account.pk, user)
    shotlist.add_item(post, user, "Scene is ready", output_format=str(first.pk))
    post.jrc_shotlist_items.update(is_done=True)
    shotlist.add_item(post, user, "Still to shoot", output_format=str(second.pk))

    def progress():
        annotated = shotlist.with_shotlist_progress(Post.objects.all()).get(pk=post.pk)
        return (annotated.shotlist_done, annotated.shotlist_total, latest_phase_tab(annotated))

    assert progress() == (2, 3, "shotlist")
    trash_output(second, user)
    assert progress() == (2, 2, "content")
    manage_output_trash(second.pk, user)
    assert progress() == (2, 3, "shotlist")


def test_captions_show_disabled_outputs_in_script_order(client, workspace, user):
    instagram = create_manual_channel(workspace, "instagram", "A Studio")
    youtube = create_manual_channel(workspace, "youtube", "Z Studio")
    post = create_content(workspace, "Captions", user, social_account_ids=[instagram.pk, youtube.pk])
    disabled = post.platform_posts.get(social_account=instagram)
    save_caption(post.pk, disabled.pk, user, "Saved before disabling")
    instagram.jrc_channel.is_enabled = False
    instagram.jrc_channel.save(update_fields=["is_enabled"])
    client.force_login(user)
    path = reverse("jrc_production:content_detail", args=[workspace.pk, post.pk])
    result = client.get(path, {"tab": "caption"})
    assert [item["key"] for item in result.context["caption_channels"]] == [
        row["id"] for row in script_output_sections(post)
    ]
    assert b"Saved before disabling</textarea>" in result.content
    assert result.content.count(b"data-autosave-url=") == 1
    versions_path = reverse("jrc_texts:caption_versions", args=[workspace.pk, post.pk, disabled.pk])
    assert client.get(versions_path).json()["can_edit"] is False
    with pytest.raises(ValidationError, match="Enable this channel"):
        save_caption(post.pk, disabled.pk, user, "Change")


def test_cloned_content_numbers_the_copied_outputs(workspace, user):
    account = create_manual_channel(workspace, "instagram", "Studio")
    post = create_content(workspace, "Original", user, social_account_ids=[account.pk])
    first = post.platform_posts.get()
    second = add_content_channel(post, account.pk, user)
    third = add_content_channel(post, account.pk, user)
    rename_output(post, third.pk, user, "Teaser")
    trash_output(first, user)
    copied = list(clone_post(post).platform_posts.order_by("output_number"))
    assert [(output.output_number, output.display_name) for output in copied] == [(1, "Reel 1"), (2, "Teaser")]
    trash_output(second, user)
    copied = clone_post(post).platform_posts.get()
    assert (copied.output_number, copied.display_name) == (0, "Teaser")


def test_recurring_content_numbers_the_copied_outputs(workspace, user):
    account = create_manual_channel(workspace, "instagram", "Studio")
    source = create_content(workspace, "Weekly content", user, social_account_ids=[account.pk])
    first = source.platform_posts.get()
    second = add_content_channel(source, account.pk, user)
    rename_output(source, second.pk, user, "Teaser")
    trash_output(first, user)
    source.scheduled_at = timezone.now() + timedelta(days=1)
    source.save(update_fields=["scheduled_at"])
    RecurrenceRule.objects.create(
        post=source, frequency="daily", end_date=source.scheduled_at.date() + timedelta(days=1)
    )

    assert generate_recurring_posts() > 0
    for copy in Post.objects.filter(workspace=workspace).exclude(pk=source.pk):
        output = copy.platform_posts.get()
        assert (output.output_number, output.display_name) == (0, "Teaser")


@pytest.mark.django_db(transaction=True)
def test_migration_keeps_legacy_outputs_and_links_existing_work(workspace, user):
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor

    account = create_manual_channel(workspace, "instagram", "Legacy channel")
    other = create_manual_channel(workspace, "instagram", "Second legacy channel")
    targets_before = [
        ("approvals", "0010_postcomment_thumbnail_version"),
        ("composer", "0028_add_trash_actor"),
        ("jrc_production", "0014_board_property_preference"),
        ("calendar", "0005_alter_customcalendarevent_color"),
    ]
    executor = MigrationExecutor(connection)
    targets_after = executor.loader.graph.leaf_nodes()
    executor.migrate(targets_before)
    try:
        old = executor.loader.project_state(targets_before).apps
        preference = old.get_model("jrc_production", "BoardPropertyPreference").objects.create(
            workspace_id=workspace.pk, owner_id=user.pk, properties=["title"]
        )
        post = old.get_model("composer", "Post").objects.create(
            workspace_id=workspace.pk, author_id=user.pk, title="Legacy post"
        )
        old_outputs = old.get_model("composer", "PlatformPost")._base_manager
        reel = old_outputs.create(
            post=post, social_account_id=account.pk, output_format="short_form", platform_specific_caption="Old caption"
        )
        second_reel = old_outputs.create(
            post=post, social_account_id=other.pk, output_format="short_form", trashed_at=timezone.now()
        )
        date = timezone.now()
        story = old_outputs.create(post=post, social_account_id=account.pk, output_format="story", scheduled_at=date)
        items = old.get_model("jrc_production", "ShotlistItem").objects
        shot = items.create(post=post, text="Legacy shot", output_format="short_form")
        snapshot = old.get_model("jrc_production", "ShotlistVersion").objects.create(
            post=post, output_format="short_form", number=1, content=[{"id": str(shot.pk), "text": shot.text}]
        )
        comment = old.get_model("approvals", "PostComment").objects.create(
            post=post, author_id=user.pk, body="Shared history", shotlist_version=snapshot
        )
        queue = old.get_model("calendar", "Queue").objects.create(
            workspace_id=workspace.pk, social_account_id=account.pk, name="Legacy queue"
        )
        entry = old.get_model("calendar", "QueueEntry").objects.create(
            queue=queue, post=post, assigned_slot_datetime=date
        )
        ambiguous_post = old.get_model("composer", "Post").objects.create(
            workspace_id=workspace.pk, author_id=user.pk, title="Ambiguous legacy post"
        )
        old_outputs.create(post=ambiguous_post, social_account_id=account.pk, output_format="short_form")
        old_outputs.create(post=ambiguous_post, social_account_id=account.pk, output_format="story")
        ambiguous_entry = old.get_model("calendar", "QueueEntry").objects.create(
            queue=queue, post=ambiguous_post, assigned_slot_datetime=date + timedelta(days=2)
        )
    finally:
        MigrationExecutor(connection).migrate(targets_after)

    from apps.calendar.models import QueueEntry
    from apps.composer.models import PlatformPost
    from apps.jrc_production.models import BoardPropertyPreference, ShotlistItem, ShotlistVersion

    migrated = PlatformPost.objects.get(pk=reel.pk)
    assert migrated.output_number == 0 and migrated.display_name == "Reel"
    assert migrated.effective_caption == "Old caption"
    original_item = ShotlistItem.objects.get(pk=shot.pk)
    assert original_item.platform_post_id is None and original_item.output_format == "legacy:short_form"
    migrated_snapshot = ShotlistVersion.objects.get(pk=snapshot.pk)
    assert migrated_snapshot.platform_post_id is None and migrated_snapshot.content == snapshot.content
    assert migrated_snapshot.output_format == "legacy:short_form"
    migrated_post = Post.objects.get(pk=post.pk)
    copies = [ShotlistItem.objects.get(platform_post_id=pk) for pk in (reel.pk, second_reel.pk)]
    assert len({shot.pk, *(item.pk for item in copies)}) == 3
    for copy in copies:
        assert copy.text == shot.text
        version = shotlist.current_version(migrated_post, str(copy.platform_post_id))
        assert version.content[0]["id"] == str(copy.pk)
    manage_output_trash(second_reel.pk, user, permanently=True)
    assert PostComment.objects.filter(pk=comment.pk, shotlist_version_id=snapshot.pk).exists()
    assert ShotlistVersion.objects.filter(pk=snapshot.pk).exists()
    assert ShotlistItem.objects.filter(pk=copies[0].pk).exists()
    assert QueueEntry.objects.get(pk=entry.pk).platform_post_id == story.pk
    unresolved = QueueEntry.objects.get(pk=ambiguous_entry.pk)
    assert unresolved.platform_post_id is None and unresolved.needs_output_resolution
    assert BoardPropertyPreference.objects.get(pk=preference.pk).properties == preference.properties


@pytest.mark.parametrize("remove_first", [False, True])
def test_survivor_keeps_its_label_after_purge(workspace, user, remove_first):
    account = create_manual_channel(workspace, "instagram", "Studio")
    post = create_content(workspace, "Numbering", user, social_account_ids=[account.pk])
    first = post.platform_posts.get()
    second = add_content_channel(post, account.pk, user)
    removed, kept = (first, second) if remove_first else (second, first)
    kept.refresh_from_db()
    number = kept.format_number
    trash_output(removed, user)
    assert kept.display_name == f"Reel {number}"
    manage_output_trash(removed.pk, user, permanently=True)
    kept.refresh_from_db()
    assert kept.format_number == number
    assert kept.display_name == f"Reel {number}"
    new = add_content_channel(post, account.pk, user)
    assert new.format_number != number
    assert kept.display_name != new.display_name


def test_output_labels_distinguish_custom_collisions(workspace, user):
    from apps.jrc_production.detail_navigation import output_tabs

    account = create_manual_channel(workspace, "instagram", "Studio")
    post = create_content(workspace, "Names", user, social_account_ids=[account.pk])
    first = post.platform_posts.get()
    second = add_content_channel(post, account.pk, user)
    for first_name, second_name in [("Teaser", "Teaser"), ("", "Reel 1")]:
        rename_output(post, first.pk, user, first_name)
        rename_output(post, second.pk, user, second_name)
        outputs = list(post.platform_posts.all())
        assert len({output.display_name for output in outputs}) == 2
        assert len({row["label"] for row in script_output_sections(post)}) == 2
        assert len({tab["format"] for tab in output_tabs(outputs, first, "caption", "")}) == 2


def test_custom_format_name_cannot_bypass_duplicate_check(workspace):
    account = create_manual_channel(workspace, "instagram", "Studio")
    change_channel_format(account, "add_custom", None, name="Live")
    key = next(key for key, label in channel_formats(account).items() if label == "Live")
    for existing, label in [(key, "LIVE"), ("short_form", "reel")]:
        with pytest.raises(ValidationError, match="already has"):
            change_channel_format(account, "add_custom", existing, name=label)


def test_unresolved_slot_never_follows_the_remaining_output(workspace, user, client):
    from apps.calendar.models import Queue, QueueEntry
    from apps.calendar.services import (
        AmbiguousOutputError,
        entry_output,
        queue_entries_of,
        remove_from_queue,
        reorder_queue,
        reslot_to_next_available,
    )

    account = create_manual_channel(workspace, "instagram", "Studio")
    queue = create_default_queue_and_slots(account) or Queue.objects.get(social_account=account)
    post = create_content(workspace, "Legacy", user, social_account_ids=[account.pk])
    first = post.platform_posts.get()
    second = add_content_channel(post, account.pk, user, "story")
    date = timezone.now() + timedelta(days=2)
    entry = QueueEntry.objects.create(
        queue=queue, post=post, assigned_slot_datetime=date, needs_output_resolution=True, position=5
    )
    trash_output(first, user)
    assert not queue_entries_of(second).filter(pk=entry.pk).exists()
    for operation in (entry_output, remove_from_queue, reslot_to_next_available):
        with pytest.raises(AmbiguousOutputError):
            operation(entry)
    with pytest.raises(AmbiguousOutputError):
        reorder_queue(queue, [entry.pk])
    entry.refresh_from_db()
    assert (entry.platform_post_id, entry.assigned_slot_datetime, entry.position) == (None, date, 5)
    manage_output_trash(first.pk, user)
    assert not queue_entries_of(first).filter(pk=entry.pk).exists()
    second.refresh_from_db()
    assert second.scheduled_at is None
    client.force_login(user)
    detail_url = reverse("jrc_production:content_detail", args=[workspace.pk, post.pk])
    blocked = client.post(detail_url, {"action": "queue_output", "platform_post": second.pk, "queue": queue.pk})
    assert blocked.status_code == 200
    assert b"Resolve the unassigned queue entry before planning this content." in blocked.content
    assert list(queue.entries.values_list("pk", flat=True)) == [entry.pk]
    queue_url = reverse("calendar:queue_detail", args=[workspace.pk, queue.pk])
    response = client.get(queue_url)
    assert b"Choose which output this reserved slot belongs to." in response.content
    assert str(first.pk) in response.content.decode()
    assert b'data-entry-id="' + str(entry.pk).encode() + b'"' not in response.content
    resolve_url = reverse("calendar:queue_entry_resolve", args=[workspace.pk, queue.pk, entry.pk])
    assert client.post(resolve_url, {"output": first.pk}).status_code == 302
    resolved = QueueEntry.objects.get(pk=entry.pk)
    assert resolved.platform_post_id == first.pk and not resolved.needs_output_resolution
    assert resolved.assigned_slot_datetime == date


def test_general_thumbnail_does_not_change_output_snapshots(workspace, user):
    from apps.approvals.comments import section_key

    account = create_manual_channel(workspace, "instagram", "Studio")
    post = create_content(workspace, "Thumbnail", user, social_account_ids=[f"{account.pk}:post"])
    output = post.platform_posts.get()
    shotlist.add_item(post, user, "Scene", output_format=str(output.pk))
    before = shotlist.current_version(post, str(output.pk))
    comment = PostComment.objects.create(post=post, author=user, body="Scene", shotlist_version=before)
    thumbnail = shotlist.ensure_thumbnail_item(post)
    shotlist.update_item(post, thumbnail.pk, user, is_done=True)
    general = shotlist.current_version(post, shotlist.GENERAL_KEY)
    note = PostComment.objects.create(post=post, author=user, body="Photo", shotlist_version=general)
    assert section_key(note) == ("shotlist", shotlist.GENERAL_KEY)
    earlier = add_content_channel(post, account.pk, user, "story")
    assert shotlist.current_version(post, str(output.pk)) == before
    trash_output(earlier, user)
    manage_output_trash(earlier.pk, user)
    assert shotlist.current_version(post, str(output.pk)) == before
    assert PostComment.objects.filter(pk=comment.pk, shotlist_version=before).exists()
    assert [item.pk for item in shotlist.items_for(post, shotlist.GENERAL_KEY)] == [thumbnail.pk]


def _script_heading(output):
    return {
        "type": "heading",
        "attrs": {"level": 2, "outputId": str(output.pk)},
        "content": [{"type": "text", "text": "Section"}],
    }


def _script_doc(*blocks):
    return {"type": "doc", "content": list(blocks)}


def test_script_section_deletion_rejected_in_draft_and_autosave(workspace, user):
    from apps.jrc_texts import services as texts

    account = create_manual_channel(workspace, "instagram", "Studio")
    post = create_content(workspace, "Script", user, social_account_ids=[account.pk])
    first = post.platform_posts.get()
    second = add_content_channel(post, account.pk, user)
    paragraph = {"type": "paragraph", "content": [{"type": "text", "text": "Keep this"}]}
    original = _script_doc(_script_heading(first), paragraph, _script_heading(second), paragraph)
    document = texts.create_document(post.pk, user, content=original)
    base = document.versions.get()
    bad = _script_doc(_script_heading(first), paragraph, paragraph)
    draft = texts.edit(base.pk, user)
    for writer in (texts.update_draft, texts.save):
        with pytest.raises(ValidationError, match="cannot be removed"):
            writer(draft.pk, user, expected_revision=0, content=bad)
    texts.discard(draft.pk, user, expected_revision=0)
    with pytest.raises(ValidationError, match="cannot be removed"):
        texts.autosave_text(
            post.pk,
            user,
            kind="script",
            content=bad,
            base_version_id=base.pk,
            revision=base.revision,
            device="test-device",
        )
    base.refresh_from_db()
    assert len(base.content["content"]) == 4


def test_script_rejects_foreign_duplicate_nested_and_concept_ids(workspace, user):
    from apps.jrc_texts import services as texts

    account = create_manual_channel(workspace, "instagram", "Studio")
    post = create_content(workspace, "Script", user, social_account_ids=[account.pk])
    output = post.platform_posts.get()
    other = create_content(workspace, "Other", user, social_account_ids=[account.pk]).platform_posts.get()
    for invalid in (
        _script_doc(_script_heading(other)),
        _script_doc(_script_heading(output), _script_heading(output)),
        _script_doc({"type": "blockquote", "content": [_script_heading(output)]}),
    ):
        with pytest.raises(ValidationError):
            texts.create_document(post.pk, user, content=invalid)
        with pytest.raises(ValidationError):
            texts.autosave_text(
                post.pk, user, kind="script", content=invalid, base_version_id=None, revision=0, device="test-device"
            )
    with pytest.raises(ValidationError):
        texts.create_document(post.pk, user, kind="concept", content=_script_doc(_script_heading(output)))


def test_current_script_projection_and_historical_version(workspace, user):
    from apps.api.routers.content import _script_response
    from apps.jrc_production.services import content_membership
    from apps.jrc_texts import services as texts

    account = create_manual_channel(workspace, "instagram", "Studio")
    post = create_content(workspace, "Script", user, social_account_ids=[account.pk])
    first = post.platform_posts.get()
    document = texts.create_document(post.pk, user, content=_script_doc(_script_heading(first)))
    saved = document.versions.get()
    membership = content_membership(workspace, user)
    second = add_content_channel(post, account.pk, user)
    rename_output(post, first.pk, user, "Opening")
    response = _script_response(post, membership)
    assert "Opening" in response.markdown
    assert set(response.output_headings.values()) == {first.pk, second.pk}
    historical = _script_response(post, membership, saved.pk)
    assert historical.markdown == saved.text
    assert historical.output_headings == {0: first.pk}
    trash_output(first, user)
    response = _script_response(post, membership)
    assert "(removed)" in response.markdown
    assert first.pk in response.output_headings.values()
    saved.refresh_from_db()
    assert saved.content["content"][0]["content"][0]["text"] == "Section"


@pytest.mark.parametrize("connected", [True, False])
def test_custom_format_recurrence_keeps_manual_schedule(workspace, user, connected):
    account = SocialAccount.objects.create(
        workspace=workspace,
        platform="linkedin_personal",
        account_name="LinkedIn",
        connection_status="connected" if connected else "disconnected",
    )
    # The format ID is sufficient to classify a manual output even on an OAuth channel.
    source = create_content(workspace, "Manual recurring", user)
    output = add_platform_post(source, account)
    # Use the actual prefix from the format registry rather than assuming it.
    from apps.composer.output_formats import CUSTOM_FORMAT_PREFIX

    output.output_format = CUSTOM_FORMAT_PREFIX + "a" * 32
    date = timezone.now() + timedelta(days=2)
    output.status = "scheduled"
    output.scheduled_at = date
    output.save(update_fields=["output_format", "status", "scheduled_at"])
    assert output.is_manual_output
    source.scheduled_at = date
    source.save(update_fields=["scheduled_at"])
    RecurrenceRule.objects.create(post=source, frequency="daily", end_date=date.date() + timedelta(days=2))
    assert generate_recurring_posts() > 0
    for clone in Post.objects.filter(workspace=workspace).exclude(pk=source.pk):
        copy = clone.platform_posts.get()
        assert copy.is_manual_output and copy.status == "scheduled"


def test_editing_adds_a_format_when_a_sibling_needs_changes(client, workspace, user):
    account = create_manual_channel(workspace, "instagram", "Studio")
    post = create_content(workspace, "New edit", user, stage="editing", social_account_ids=[account.pk])
    earlier = post.platform_posts.get()
    earlier.status = "changes_requested"
    earlier.save(update_fields=["status"])
    client.force_login(user)

    url = reverse("jrc_production:channels", args=[workspace.pk, post.pk])
    response = client.post(url, {"action": "add_channel", "channel": f"{account.pk}:story"})
    assert response.status_code == 200
    assert "Add format" in response.json()["html"]
    assert earlier.pk in post.platform_posts.values_list("pk", flat=True)
    earlier.refresh_from_db()
    assert earlier.status == "changes_requested"
    assert post.platform_posts.get(output_format="story").status == "draft"


def test_reuses_live_numbers_and_disambiguates_restored_reel(workspace, user):
    account = create_manual_channel(workspace, "instagram", "Studio")
    post = create_content(workspace, "Reel sequence", user)
    first, second = [add_content_channel(post, account.pk, user) for _ in range(2)]
    for output in (first, second):
        trash_output(output, user)

    replacement = add_content_channel(post, account.pk, user)
    assert replacement.display_name == "Reel 1"
    manage_output_trash(first.pk, user)
    first.refresh_from_db()
    assert first.display_name == "Reel 1 (Restored)"
    assert replacement.display_name == "Reel 1"


def test_restore_disambiguates_a_name_already_shared_by_other_formats(workspace, user):
    account = create_manual_channel(workspace, "instagram", "Studio")
    post = create_content(workspace, "Names", user)
    removed, first, second = [add_content_channel(post, account.pk, user) for _ in range(3)]
    for output in (removed, first, second):
        rename_output(post, output.pk, user, "Teaser")
    trash_output(removed, user)

    manage_output_trash(removed.pk, user)

    removed.refresh_from_db()
    assert removed.display_name == "Teaser (Restored)"
