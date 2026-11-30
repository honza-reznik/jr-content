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
    assert third.display_name == "Reel 3"
    assert shotlist.items_for(post, str(third.pk)) == []
    manage_output_trash(second.pk, user)
    second.refresh_from_db()
    assert second.output_number == 2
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
    targets_before = [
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
        date = timezone.now()
        story = old_outputs.create(post=post, social_account_id=account.pk, output_format="story", scheduled_at=date)
        items = old.get_model("jrc_production", "ShotlistItem").objects
        shot = items.create(post=post, text="Legacy shot", output_format="short_form")
        snapshot = old.get_model("jrc_production", "ShotlistVersion").objects.create(
            post=post, output_format="short_form", number=1, content=[{"id": str(shot.pk), "text": shot.text}]
        )
        queue = old.get_model("calendar", "Queue").objects.create(
            workspace_id=workspace.pk, social_account_id=account.pk, name="Legacy queue"
        )
        entry = old.get_model("calendar", "QueueEntry").objects.create(
            queue=queue, post=post, assigned_slot_datetime=date
        )
    finally:
        MigrationExecutor(connection).migrate(targets_after)

    from apps.calendar.models import QueueEntry
    from apps.composer.models import PlatformPost
    from apps.jrc_production.models import BoardPropertyPreference, ShotlistItem, ShotlistVersion

    migrated = PlatformPost.objects.get(pk=reel.pk)
    assert migrated.output_number == 0 and migrated.display_name == "Reel"
    assert migrated.effective_caption == "Old caption"
    assert ShotlistItem.objects.get(pk=shot.pk).platform_post_id == reel.pk
    migrated_snapshot = ShotlistVersion.objects.get(pk=snapshot.pk)
    assert migrated_snapshot.platform_post_id == reel.pk and migrated_snapshot.content == snapshot.content
    assert QueueEntry.objects.get(pk=entry.pk).platform_post_id == story.pk
    assert BoardPropertyPreference.objects.get(pk=preference.pk).properties == preference.properties
