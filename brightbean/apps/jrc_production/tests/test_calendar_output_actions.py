from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.composer.models import PlatformPost
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.services import create_content
from apps.members.models import OrgMembership, WorkspaceMembership


@pytest.mark.django_db
@pytest.mark.parametrize("approval_mode", ["none", "required_internal"])
def test_calendar_moves_only_the_chosen_editing_output(client, workspace, user, approval_mode):
    workspace.approval_workflow_mode = approval_mode
    workspace.save(update_fields=["approval_workflow_mode"])
    tz = ZoneInfo(workspace.effective_timezone)
    source = datetime(2035, 5, 8, 10, tzinfo=tz)
    target = datetime(2035, 5, 10, 9, tzinfo=tz)
    instagram = create_manual_channel(workspace, "instagram", "Instagram")
    forendors = create_manual_channel(workspace, "custom", "Forendors")
    post = create_content(
        workspace,
        "Editing both outputs",
        user,
        stage="editing",
        publish_at=source,
        social_account_ids=[instagram.pk, forendors.pk],
    )
    reel = post.platform_posts.get(social_account=instagram)
    sibling = post.platform_posts.get(social_account=forendors)
    client.force_login(user)
    calendar = reverse("calendar:calendar", args=[workspace.pk])
    page = client.get(calendar, {"mode": "calendar", "view": "month", "date": source.date(), "tz": tz.key})
    assert f'data-platform-post-id="{reel.pk}"' in page.content.decode()
    moved = client.post(
        reverse("calendar:reschedule", args=[workspace.pk]),
        {"platform_post_id": reel.pk, "new_datetime": target.isoformat(), "date_only": "1"},
    )
    assert moved.status_code == 204, moved.content
    reel.refresh_from_db()
    sibling.refresh_from_db()
    post.refresh_from_db()
    assert reel.status == sibling.status == "draft"
    assert sibling.scheduled_at is None and post.proposed_publish_at == source

    page = client.get(calendar, {"mode": "calendar", "view": "day", "date": date(2035, 5, 10), "tz": tz.key})
    assert str(reel.pk) in page.content.decode()
    assert str(sibling.pk) not in page.content.decode()
    page = client.get(calendar, {"mode": "calendar", "view": "day", "date": source.date(), "tz": tz.key})
    assert str(sibling.pk) in page.content.decode()
    assert str(reel.pk) not in page.content.decode()
    detail = client.get(reverse("jrc_production:content_detail", args=[workspace.pk, post.pk]), {"tab": "publish"})
    channels = {item["variant"].pk: item for item in detail.context["publish_channels"]}
    assert channels[reel.pk]["scheduled_at"] == target
    assert channels[reel.pk]["can_schedule"]

    updated = client.post(
        reverse("jrc_production:content_detail", args=[workspace.pk, post.pk]) + "?tab=publish",
        {
            "action": "change_proposed_output_date",
            "platform_post": reel.pk,
            "scheduled_at": "2035-05-11T11:30",
        },
    )
    assert updated.status_code == 302
    reel.refresh_from_db()
    assert reel.status == "draft" and reel.scheduled_at is None
    assert reel.proposed_publish_at == datetime(2035, 5, 11, 11, 30, tzinfo=tz)


@pytest.fixture
def outputs(workspace, user):
    channel = create_manual_channel(workspace, "instagram", "Instagram")
    fallback = create_manual_channel(workspace, "custom", "Forendors")
    post = create_content(workspace, "Two outputs", user, social_account_ids=[channel.pk, fallback.pk])
    return post, post.platform_posts.get(social_account=channel), post.platform_posts.get(social_account=fallback)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("role", "date_allowed", "trash_allowed"),
    [
        ("admin", True, True),
        ("manager", True, True),
        ("editor", False, True),
        ("client", False, False),
        ("viewer", False, False),
    ],
)
def test_calendar_selection_actions_follow_workspace_rights(
    client,
    workspace,
    outputs,
    role,
    date_allowed,
    trash_allowed,
    django_user_model,
):
    post, reel, sibling = outputs
    actor = django_user_model.objects.create_user(email=f"{role}@example.invalid", tos_accepted_at=timezone.now())
    if role == "admin":
        OrgMembership.objects.create(organization=workspace.organization, user=actor, org_role="admin")
    else:
        WorkspaceMembership.objects.create(workspace=workspace, user=actor, workspace_role=role)
    client.force_login(actor)
    old = datetime(2035, 5, 8, 9, tzinfo=ZoneInfo(workspace.effective_timezone))
    PlatformPost.objects.filter(post=post).update(proposed_publish_at=old)
    url = reverse("calendar:calendar", args=[workspace.pk])
    response = client.get(url, {"mode": "calendar", "date": old.date()})
    assert response.status_code == 200
    html = response.content.decode()
    assert (f'data-platform-post-id="{reel.pk}"' in html) == date_allowed
    assert ('data-can-trash="1"' in html) == trash_allowed
    selected = [reel.pk, sibling.pk]
    response = client.post(
        reverse("calendar:reschedule", args=[workspace.pk]),
        {"platform_post_ids": selected, "new_datetime": "2035-05-10T11:00", "date_only": "1"},
    )
    assert response.status_code == (204 if date_allowed else 403)
    if date_allowed:
        assert (
            list(post.platform_posts.values_list("proposed_publish_at", flat=True))
            == [datetime(2035, 5, 10, 11, tzinfo=ZoneInfo(workspace.effective_timezone))] * 2
        )
    trash_url = reverse("calendar:bulk_platform_action", args=[workspace.pk])
    response = client.post(trash_url, {"platform_post_ids": selected, "action": "trash"})
    assert response.status_code == (200 if trash_allowed else 403)
    if trash_allowed:
        assert set(response.json()["ids"]) == {str(reel.pk), str(sibling.pk)}
        assert not post.platform_posts.exists()
        response = client.post(trash_url, {"platform_post_ids": selected, "action": "restore"})
        assert response.status_code == 200
    assert set(post.platform_posts.values_list("pk", flat=True)) == {reel.pk, sibling.pk}


@pytest.mark.django_db
def test_move_a_committed_output_keeps_the_inherited_date_of_its_sibling(client, workspace, user, outputs):
    post, reel, sibling = outputs
    old = datetime(2035, 5, 8, 9, tzinfo=ZoneInfo("UTC"))
    new = datetime(2035, 5, 10, 9, tzinfo=ZoneInfo("UTC"))
    reel.scheduled_at = old
    reel.status = "scheduled"
    reel.save()
    post.scheduled_at = old
    post.save(update_fields=["scheduled_at"])
    client.force_login(user)
    response = client.post(
        reverse("calendar:reschedule", args=[workspace.pk]),
        {"platform_post_id": reel.pk, "new_datetime": new.isoformat(), "date_only": "1"},
    )
    assert response.status_code == 204
    reel.refresh_from_db()
    sibling.refresh_from_db()
    assert reel.scheduled_at == new and reel.status == "scheduled"
    assert sibling.proposed_publish_at == old and sibling.scheduled_at is None
    assert sibling.status == "draft"


@pytest.mark.django_db
def test_calendar_batch_refuses_stale_or_protected_outputs_atomically(client, workspace, user, outputs):
    _, reel, sibling = outputs
    sibling.status = "published"
    sibling.save(update_fields=["status"])
    client.force_login(user)
    targets = [reel.pk, sibling.pk]
    resp = client.post(
        reverse("calendar:reschedule", args=[workspace.pk]),
        {"platform_post_ids": targets, "new_datetime": "2035-05-10T11:00", "date_only": "1"},
    )
    assert resp.status_code == 400
    resp = client.post(
        reverse("calendar:bulk_platform_action", args=[workspace.pk]), {"platform_post_ids": targets, "action": "trash"}
    )
    assert resp.status_code == 403
    reel.refresh_from_db()
    assert reel.trashed_at is None and reel.proposed_publish_at is None


@pytest.mark.django_db
def test_calendar_date_uses_the_rendered_timezone_and_refuses_missing_dst_time(client, workspace, user, outputs):
    _, reel, _ = outputs
    client.force_login(user)
    url = reverse("calendar:reschedule", args=[workspace.pk])
    fields = {"platform_post_id": reel.pk, "date_only": "1"}
    response = client.post(url, {**fields, "new_datetime": "2035-03-25T02:30", "timezone": "Europe/Prague"})
    assert response.status_code == 400
    assert "selected time zone" in response.json()["error"]
    reel.refresh_from_db()
    assert reel.proposed_publish_at is None
    response = client.post(url, {**fields, "new_datetime": "2035-05-10T09:00", "timezone": "Asia/Tokyo"})
    assert response.status_code == 204
    reel.refresh_from_db()
    assert reel.proposed_publish_at == datetime(2035, 5, 10, tzinfo=ZoneInfo("UTC"))


@pytest.mark.django_db(transaction=True)
def test_migration_refuses_to_drop_saved_output_dates(outputs):
    from django.db import connection
    from django.db.migrations.exceptions import IrreversibleError
    from django.db.migrations.executor import MigrationExecutor

    _, reel, _ = outputs
    reel.proposed_publish_at = datetime(2035, 5, 10, tzinfo=ZoneInfo("UTC"))
    reel.save(update_fields=["proposed_publish_at"])
    with pytest.raises(IrreversibleError, match="discard proposed dates"):
        MigrationExecutor(connection).migrate([("composer", "0026_platformpost_trashed_at")])
    reel.refresh_from_db()
    assert reel.proposed_publish_at == datetime(2035, 5, 10, tzinfo=ZoneInfo("UTC"))
