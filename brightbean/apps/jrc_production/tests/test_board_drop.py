from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.approvals.models import ApprovalAction
from apps.calendar.models import QueueEntry
from apps.calendar.services import add_post_next_available, create_default_queue_and_slots
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.models import ManualPublication
from apps.jrc_production.services import create_content, pipeline_stage
from apps.members.models import CustomRole, WorkspaceMembership
from apps.members.permission_policy import default_permissions

pytestmark = pytest.mark.django_db


@pytest.fixture
def cards(workspace, user, client):
    channels = [create_manual_channel(workspace, kind, kind.title()) for kind in ("instagram", "youtube")]
    client.force_login(user)
    posts = []
    for title in ("First", "Second"):
        post = create_content(workspace, title, user, social_account_ids=[channel.pk for channel in channels])
        post.caption = "A previously published caption"
        post.save(update_fields=["caption"])
        posts.append(post)
    return posts


def action(client, name, posts, stage=None, tokens=None):
    response = client.post(
        reverse("jrc_production:board_actions"),
        {
            "action": name,
            "stage": stage,
            "items": [
                {"id": str(post.pk), "expected_stage": pipeline_stage(post), "token": tokens[index] if tokens else None}
                for index, post in enumerate(posts)
            ],
        },
        content_type="application/json",
    )
    assert response.status_code == 200
    return response.json()["results"]


def confirmed(client, posts, stage, counts):
    preview = action(client, "preview_drop", posts, stage)
    assert all(row["ok"] for row in preview), preview
    assert [row["count"] for row in preview] == counts
    changed = action(client, "drop", posts, stage, [row["drop_token"] for row in preview])
    assert all(row["ok"] for row in changed), changed
    return changed


def test_script_clears_and_restores_distinct_dates_and_queue(client, cards):
    post, _ = cards
    first, second = post.platform_posts.order_by("pk")
    date = timezone.now() + timedelta(days=3)
    first.status = "scheduled"
    first.scheduled_at = date
    first.save()
    second.status = "approved"
    second.proposed_publish_at = date + timedelta(days=1, hours=2)
    second.save()
    post.proposed_publish_at = date - timedelta(days=1)
    post.save(update_fields=["proposed_publish_at"])
    entry = QueueEntry.objects.create(
        queue=create_default_queue_and_slots(first.social_account),
        post=post,
        platform_post=first,
        position=4,
        assigned_slot_datetime=date,
    )
    [changed] = confirmed(client, [post], "script", [2])
    post.refresh_from_db()
    assert pipeline_stage(post) == "script"
    assert post.proposed_publish_at == date - timedelta(days=1)
    assert post.scheduled_at is None
    assert not QueueEntry.objects.filter(pk=entry.pk).exists()
    for output in (first, second):
        output.refresh_from_db()
        assert output.status == "draft"
        assert output.publication_timing.at is None

    [undone] = action(client, "undo_drop", [post], tokens=[changed["drop_undo"]])
    assert undone["ok"], undone
    post.refresh_from_db()
    first.refresh_from_db()
    second.refresh_from_db()
    entry.refresh_from_db()
    assert pipeline_stage(post) == "approved"
    assert first.status == "scheduled" and first.scheduled_at == post.scheduled_at == date
    assert second.status == "approved" and second.proposed_publish_at == date + timedelta(days=1, hours=2)
    assert entry.assigned_slot_datetime == date and entry.position == 4
    assert not action(client, "undo_drop", [post], tokens=[changed["drop_undo"]])[0]["ok"]


@pytest.mark.parametrize("stage", ["script", "published"])
def test_drop_undo_refuses_to_reclaim_an_occupied_queue_slot(client, cards, stage):
    post, other = cards
    output = post.platform_posts.first()
    competing = other.platform_posts.get(social_account_id=output.social_account_id)
    queue = create_default_queue_and_slots(output.social_account)
    output.status = "scheduled"
    output.save(update_fields=["status"])
    entry = add_post_next_available(post, queue, output=output)
    [changed] = confirmed(client, [post], stage, [1 if stage == "script" else 2])
    competing_entry = add_post_next_available(other, queue, output=competing)
    assert competing_entry.assigned_slot_datetime == entry.assigned_slot_datetime

    [refused] = action(client, "undo_drop", [post], tokens=[changed["drop_undo"]])
    assert not refused["ok"] and "is now occupied" in refused["message"]
    post.refresh_from_db()
    assert pipeline_stage(post) == stage
    assert not QueueEntry.objects.filter(pk=entry.pk).exists()
    competing.refresh_from_db()
    assert competing.scheduled_at == entry.assigned_slot_datetime


@pytest.mark.parametrize("number", [1, 2])
def test_mark_published_and_undo_preserve_prior_publication(client, cards, user, number):
    cards = cards[:number]
    existing = cards[0].platform_posts.first()
    existing.status = "published"
    existing.save()
    earlier = ManualPublication.objects.create(
        platform_post=existing, published_by=user, published_at=timezone.now() - timedelta(days=1)
    )
    changed = confirmed(client, cards, "published", [1, 2][:number])
    assert all(pipeline_stage(card) == "published" for card in cards)
    assert ManualPublication.objects.filter(platform_post__post__in=cards).count() == 2 * number
    tokens = [row["drop_undo"] for row in changed]
    assert all(row["ok"] for row in action(client, "undo_drop", cards, tokens=tokens))
    assert list(ManualPublication.objects.filter(platform_post__post__in=cards)) == [earlier]
    assert all(pipeline_stage(card) == "idea" for card in cards)


def test_drop_preview_neither_changes_outputs_nor_authorizes_a_changed_plan(client, cards):
    post = cards[0]
    output = post.platform_posts.first()
    output.proposed_publish_at = timezone.now() + timedelta(days=2)
    output.save()
    [preview] = action(client, "preview_drop", [post], "script")
    assert preview["ok"] and preview["count"] == 1
    assert pipeline_stage(post) == "idea"
    assert not action(client, "drop", [post], "script")[0]["ok"]
    output.proposed_publish_at += timedelta(days=2)
    output.save()
    [stale] = action(client, "drop", [post], "script", [preview["drop_token"]])
    assert not stale["ok"] and "changed" in stale["message"]


@pytest.mark.parametrize(
    "mode,expected", [("required_internal", "approved"), ("required_internal_and_client", "pending_client")]
)
def test_ready_drop_approves_each_waiting_output_without_scheduling(client, workspace, cards, mode, expected):
    workspace.approval_workflow_mode = mode
    workspace.save()
    for post in cards:
        post.platform_posts.update(status="pending_review")
    confirmed(client, cards, "ready", [2, 2])
    for post in cards:
        assert set(post.platform_posts.values_list("status", flat=True)) == {expected}
        assert not post.platform_posts.exclude(scheduled_at=None).exists()
        assert ApprovalAction.objects.filter(post=post, action="approved").exists()


@pytest.mark.parametrize(
    "stage,permission,status",
    [
        ("script", "change_dates", "scheduled"),
        ("ready", "approve_posts", "pending_review"),
        ("published", "mark_published", "draft"),
    ],
)
def test_drop_rechecks_effective_rights_after_confirmation(client, workspace, cards, user, stage, permission, status):
    post = cards[0]
    post.platform_posts.update(status=status, scheduled_at=timezone.now() + timedelta(days=2))
    [preview] = action(client, "preview_drop", [post], stage)
    assert preview["ok"], preview
    role = CustomRole.objects.create(
        organization=workspace.organization,
        name="Restricted",
        base_role="manager",
        permissions={**default_permissions("manager"), permission: False},
    )
    WorkspaceMembership.objects.filter(workspace=workspace, user=user).update(
        workspace_role="manager", custom_role=role
    )
    [refused] = action(client, "drop", [post], stage, [preview["drop_token"]])
    assert not refused["ok"] and "permission" in refused["message"]
    assert set(post.platform_posts.values_list("status", flat=True)) == {status}
