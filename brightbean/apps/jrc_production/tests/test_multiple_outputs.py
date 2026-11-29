import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from apps.approvals.models import PostComment
from apps.composer.output_formats import channel_allows_images, channel_formats
from apps.jrc_channels.services import FormatChangeConfirmationError, change_channel_format, create_manual_channel
from apps.jrc_production import shotlist
from apps.jrc_production.services import add_content_channel, create_content, rename_output
from apps.jrc_production.trash import manage_output_trash, trash_output
from apps.jrc_texts.services import save_caption, script_output_sections
from apps.publisher.engine import PublishEngine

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


@pytest.mark.django_db(transaction=True)
def test_migration_keeps_legacy_outputs_and_links_existing_work(workspace, user):
    from django.db import connection
    from django.db.migrations.executor import MigrationExecutor
    from django.utils import timezone

    account = create_manual_channel(workspace, "instagram", "Legacy channel")
    targets_before = [
        ("composer", "0028_add_trash_actor"),
        ("jrc_production", "0013_board_builtin_default"),
        ("calendar", "0005_alter_customcalendarevent_color"),
    ]
    executor = MigrationExecutor(connection)
    targets_after = executor.loader.graph.leaf_nodes()
    executor.migrate(targets_before)
    try:
        old = executor.loader.project_state(targets_before).apps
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
    from apps.jrc_production.models import ShotlistItem, ShotlistVersion

    migrated = PlatformPost.objects.get(pk=reel.pk)
    assert migrated.output_number == 0 and migrated.display_name == "Reel"
    assert migrated.effective_caption == "Old caption"
    assert ShotlistItem.objects.get(pk=shot.pk).platform_post_id == reel.pk
    migrated_snapshot = ShotlistVersion.objects.get(pk=snapshot.pk)
    assert migrated_snapshot.platform_post_id == reel.pk and migrated_snapshot.content == snapshot.content
    assert QueueEntry.objects.get(pk=entry.pk).platform_post_id == story.pk
