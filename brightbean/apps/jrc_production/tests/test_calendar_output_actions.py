import json
import re
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.calendar.drag import date_revision
from apps.calendar.models import QueueEntry
from apps.calendar.services import create_default_queue_and_slots, repair_future_published_scheduled_at
from apps.composer.models import PlatformPost, Post
from apps.composer.services import add_platform_post
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.models import ManualPublication
from apps.jrc_production.services import create_content
from apps.members.models import CustomRole, OrgMembership, WorkspaceMembership


@pytest.mark.django_db
def test_queue_labels_use_the_channel_name_without_a_repeated_platform(client, workspace, user):
    channel = create_manual_channel(workspace, "instagram", "Instagram - Ella - Instagram")
    queue = create_default_queue_and_slots(channel)
    assert queue.name == "Instagram · Ella Queue"
    queue.name = "Instagram - Ella - Instagram Queue"
    queue.save(update_fields=["name"])
    client.force_login(user)
    list_url = reverse("calendar:queue_list", args=[workspace.pk])
    detail_url = reverse("calendar:queue_detail", args=[workspace.pk, queue.pk])
    for url in (list_url, detail_url):
        page = client.get(url)
        assert page.status_code == 200
        assert "Instagram · Ella Queue".encode() in page.content
        assert b"Instagram - Ella - Instagram" not in page.content
    queue.refresh_from_db()
    assert queue.name == "Instagram - Ella - Instagram Queue"
    queue.name = "Weekend"
    assert queue.display_name == "Weekend"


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
    assert sibling.scheduled_at is None and sibling.proposed_publish_at == source
    assert post.proposed_publish_at is None

    page = client.get(calendar, {"mode": "calendar", "view": "day", "date": date(2035, 5, 10), "tz": tz.key})
    assert str(reel.pk) in page.content.decode()
    assert str(sibling.pk) not in page.content.decode()
    page = client.get(calendar, {"mode": "calendar", "view": "day", "date": source.date(), "tz": tz.key})
    assert str(sibling.pk) in page.content.decode()
    assert str(reel.pk) not in page.content.decode()
    detail = client.get(reverse("jrc_production:content_detail", args=[workspace.pk, post.pk]), {"tab": "publish"})
    channels = {item["variant"].pk: item for item in detail.context["publish_channels"]}
    assert channels[reel.pk]["scheduled_at"] == target
    assert channels[sibling.pk]["scheduled_at"] == source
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
        ("contributor", False, False),
        ("client", True, True),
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
        # P2-B48 (JRC-91): each output keeps its own date; the content's Target date is not touched.
        post.refresh_from_db()
        assert post.proposed_publish_at is None
        moved = datetime(2035, 5, 10, 11, tzinfo=ZoneInfo(workspace.effective_timezone))
        assert set(post.platform_posts.values_list("proposed_publish_at", flat=True)) == {moved}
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
@pytest.mark.parametrize("status", ["draft", "pending_client", "scheduled"])
def test_client_changes_existing_output_date_without_changing_workflow(
    client, workspace, outputs, status, django_user_model
):
    post, reel, sibling = outputs
    workspace.approval_workflow_mode = "required_internal_and_client"
    workspace.save(update_fields=["approval_workflow_mode"])
    actor = django_user_model.objects.create_user(email="dates@example.invalid", tos_accepted_at=timezone.now())
    WorkspaceMembership.objects.create(workspace=workspace, user=actor, workspace_role="client")
    client.force_login(actor)

    tz = ZoneInfo(workspace.effective_timezone)
    old = datetime(2035, 5, 8, 9, tzinfo=tz)
    new = datetime(2035, 5, 10, 11, tzinfo=tz)
    reel.status = status
    if status == "scheduled":
        reel.scheduled_at = post.scheduled_at = old
    else:
        reel.proposed_publish_at = old  # P2-B48: the output's own date
    post.save(update_fields=["scheduled_at", "proposed_publish_at"])
    reel.save(update_fields=["status", "scheduled_at", "proposed_publish_at"])

    calendar = reverse("calendar:calendar", args=[workspace.pk])
    for view in ("month", "week", "day"):
        response = client.get(calendar, {"mode": "calendar", "view": view, "date": old.date(), "tz": tz.key})
        assert f'data-platform-post-id="{reel.pk}"' in response.content.decode()

    url = reverse("calendar:reschedule", args=[workspace.pk])
    fields = {"platform_post_id": reel.pk, "date_only": "1", "timezone": tz.key}
    moved = client.post(url, dict(fields, new_date=new.date().isoformat(), with_undo="1"), HTTP_HX_REQUEST="true")
    assert moved.status_code == 200, moved.content
    reel.refresh_from_db()
    assert reel.status == status and reel.publication_timing.at == new.replace(hour=old.hour)
    undone = client.post(url, dict(fields, action="undo_date", token=moved.json()["undo"]))
    assert undone.status_code == 200, undone.content
    reel.refresh_from_db()
    assert reel.status == status and reel.publication_timing.at == old

    detail = reverse("jrc_production:content_detail", args=[workspace.pk, post.pk])
    response = client.get(detail)
    # P2-B48 (AK1): the client changes the output's date from its tag in the header.
    tag_action = "change_output_date" if status == "scheduled" else "change_proposed_output_date"
    assert f'name="action" value="{tag_action}"' in response.content.decode()
    assert b"data-target-date" not in response.content
    sibling = PlatformPost.objects.get(pk=sibling.pk)
    assert sibling.publication_timing.at is None

    data = {"platform_post": reel.pk, "scheduled_at": "2035-05-11T13:30"}
    publish = f"{detail}?tab=publish&output={reel.pk}"
    response = client.get(publish)
    action = "change_output_date" if status == "scheduled" else "change_proposed_output_date"
    assert f'value="{action}"' in response.content.decode()
    # P2-B49 (JRC-78): the client may also plan (Schedule publication, test_approval_outputs); changing the
    # existing date keeps the workflow status, which is what this test is about.
    assert client.post(publish, dict(data, action=action)).status_code == 302
    reel.refresh_from_db()
    assert reel.status == status and reel.publication_timing.at == datetime(2035, 5, 11, 13, 30, tzinfo=tz)
    assert (reel.scheduled_at is not None) == (status == "scheduled")

    bulk = reverse("calendar:bulk_platform_action", args=[workspace.pk])
    assert client.post(bulk, {"action": "publish", "platform_post_ids": reel.pk}).status_code == 403


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["editor", "contributor", "viewer"])
@pytest.mark.parametrize("scheduled", [False, True])
def test_detail_rejects_date_only_output_edits_without_planning_rights(
    client, workspace, user, outputs, role, scheduled
):
    post, reel, _ = outputs
    WorkspaceMembership.objects.filter(workspace=workspace, user=user).update(workspace_role=role)
    client.force_login(user)
    old = datetime(2035, 5, 8, 9, tzinfo=ZoneInfo(workspace.effective_timezone))
    if scheduled:
        reel.status = "scheduled"
        reel.scheduled_at = old
    else:
        reel.proposed_publish_at = old
    reel.save(update_fields=["status", "scheduled_at", "proposed_publish_at"])

    detail = reverse("jrc_production:content_detail", args=[workspace.pk, post.pk])
    publish = f"{detail}?tab=publish&output={reel.pk}"
    page = client.get(publish)
    assert b'value="change_output_date"' not in page.content
    assert b'value="change_proposed_output_date"' not in page.content
    assert b"data-output-date-form" not in page.content
    for action in ("change_output_date", "change_proposed_output_date"):
        data = {"action": action, "platform_post": reel.pk, "scheduled_at": "2035-05-10T11:00"}
        assert client.post(publish, data).status_code == 403
    reel.refresh_from_db()
    assert reel.publication_timing.at == old


@pytest.mark.django_db
@pytest.mark.parametrize("grant", [False, True])
def test_custom_client_dates_follow_its_grants(client, workspace, user, outputs, grant):
    post, reel, _ = outputs
    custom = CustomRole.objects.create(
        organization=workspace.organization, name="Date access", permissions={"publish_directly": grant}
    )
    membership = WorkspaceMembership.objects.get(workspace=workspace, user=user)
    membership.workspace_role = "client"
    membership.custom_role = custom
    membership.save(update_fields=["workspace_role", "custom_role"])
    client.force_login(user)
    post.proposed_publish_at = datetime(2035, 5, 8, 9, tzinfo=ZoneInfo(workspace.effective_timezone))
    post.save(update_fields=["proposed_publish_at"])
    PlatformPost.objects.filter(pk=reel.pk).update(proposed_publish_at=post.proposed_publish_at)  # P2-B48
    calendar = reverse("calendar:calendar", args=[workspace.pk])
    response = client.get(calendar, {"mode": "calendar", "date": post.proposed_publish_at.date()})
    assert (f'data-platform-post-id="{reel.pk}"' in response.content.decode()) == grant
    reschedule = reverse("calendar:reschedule", args=[workspace.pk])
    data = {"platform_post_id": reel.pk, "new_datetime": "2035-05-10T11:00"}
    assert client.post(reschedule, {**data, "date_only": "1"}).status_code == (204 if grant else 403)
    assert client.post(reschedule, data).status_code == 403

    detail = reverse("jrc_production:content_detail", args=[workspace.pk, post.pk])
    publish = f"{detail}?tab=publish&output={reel.pk}"
    page = client.get(publish)
    assert (b'value="change_proposed_output_date"' in page.content) == grant
    assert b"data-proposal-form" not in page.content
    edit = {"platform_post": reel.pk, "scheduled_at": "2035-05-11T11:00"}
    assert client.post(publish, {**edit, "action": "change_proposed_output_date"}).status_code == (
        302 if grant else 403
    )
    reel.refresh_from_db()
    assert reel.status == "draft" and reel.scheduled_at is None

    # P2-B49: planning follows the same grant (publish_directly) for a client with a custom role.
    planned = client.post(publish, {**edit, "action": "set_date"})
    assert planned.status_code == (302 if grant else 403)
    reel.refresh_from_db()
    assert reel.status == ("scheduled" if grant else "draft")


@pytest.mark.django_db
def test_team_can_change_an_existing_date_on_an_automatic_channel(client, workspace, user, outputs):
    post, reel, _ = outputs
    profile = reel.social_account.jrc_channel
    profile.kind = "connected"
    profile.save(update_fields=["kind"])
    reel.status = "scheduled"
    tz = ZoneInfo(workspace.effective_timezone)
    reel.scheduled_at = datetime(2035, 5, 8, 9, tzinfo=tz)
    reel.save(update_fields=["status", "scheduled_at"])
    client.force_login(user)
    detail = reverse("jrc_production:content_detail", args=[workspace.pk, post.pk])
    publish = f"{detail}?tab=publish&output={reel.pk}"
    page = client.get(publish)
    assert page.status_code == 200 and b'value="change_output_date"' in page.content
    data = {"action": "change_output_date", "platform_post": reel.pk, "scheduled_at": "2035-05-10T11:00"}
    assert client.post(publish, data).status_code == 302
    reel.refresh_from_db()
    assert reel.status == "scheduled" and reel.scheduled_at == datetime(2035, 5, 10, 11, tzinfo=tz)


@pytest.mark.django_db
@pytest.mark.parametrize("status", ["draft", "approved"])
def test_team_with_schedule_rights_can_schedule_output_with_fixed_proposal(
    client, workspace, user, outputs, status, django_user_model
):
    post, reel, _ = outputs
    actor = django_user_model.objects.create_user(email="scheduler@example.invalid", tos_accepted_at=timezone.now())
    custom = CustomRole.objects.create(
        organization=workspace.organization,
        name="Scheduler without edit rights",
        permissions={"publish_directly": True},
    )
    WorkspaceMembership.objects.create(workspace=workspace, user=actor, workspace_role="editor", custom_role=custom)
    reel.status = status
    reel.proposed_publish_at = datetime(2035, 5, 8, 9, 0, 15, tzinfo=ZoneInfo(workspace.effective_timezone))
    reel.save(update_fields=["status", "proposed_publish_at"])
    client.force_login(actor)

    detail = reverse("jrc_production:content_detail", args=[workspace.pk, post.pk])
    page = client.get(detail, {"tab": "publish", "output": reel.pk})

    assert page.status_code == 200
    channel = page.context["publish_channels"][0]
    assert not channel["date_action"] and channel["can_confirm_manual"]
    assert b'value="set_date"' in page.content
    assert b'value="change_proposed_output_date"' not in page.content
    original_date = reel.proposed_publish_at
    assert f'name="scheduled_at" value="{original_date.isoformat()}"'.encode() in page.content
    data = {"action": "set_date", "platform_post": reel.pk, "scheduled_at": original_date.isoformat()}
    new_date = original_date + timedelta(days=1)
    assert client.post(detail, {**data, "scheduled_at": new_date.isoformat()}).status_code == 403
    assert client.post(detail, data).status_code == 302
    reel.refresh_from_db()
    assert reel.status == "scheduled" and reel.scheduled_at == original_date


@pytest.mark.django_db
@pytest.mark.parametrize("blocked", ["on_hold", "published", "publishing", "undated"])
def test_client_cannot_change_ineligible_dates(client, workspace, outputs, blocked, django_user_model):
    post, reel, sibling = outputs
    actor = django_user_model.objects.create_user(email="date-blocked@example.invalid", tos_accepted_at=timezone.now())
    WorkspaceMembership.objects.create(workspace=workspace, user=actor, workspace_role="client")
    client.force_login(actor)
    old = datetime(2035, 5, 8, 9, tzinfo=ZoneInfo("UTC"))
    reel.status = "draft" if blocked == "undated" else blocked
    reel.proposed_publish_at = None if blocked == "undated" else old
    reel.save(update_fields=["status", "proposed_publish_at"])
    sibling.proposed_publish_at = old
    sibling.save(update_fields=["proposed_publish_at"])
    response = client.post(
        reverse("calendar:reschedule", args=[workspace.pk]),
        {"date_only": "1", "platform_post_ids": [reel.pk, sibling.pk], "new_datetime": "2035-05-10T11:00"},
    )
    assert response.status_code == 400
    sibling.refresh_from_db()
    assert sibling.proposed_publish_at == old


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("status", "has_stale_proposal"), [("draft", False), ("scheduled", False), ("scheduled", True)]
)
def test_move_and_undo_a_committed_output_leave_the_siblings_own_date(
    client, workspace, user, outputs, status, has_stale_proposal
):
    post, reel, sibling = outputs
    old = datetime(2035, 5, 8, 9, tzinfo=ZoneInfo("UTC"))
    new = datetime(2035, 5, 10, 9, tzinfo=ZoneInfo("UTC"))
    reel.scheduled_at = old
    reel.status = "scheduled"
    reel.manual_schedule_for = old
    reel.manual_schedule_recorded_at = timezone.now()
    reel.manual_schedule_recorded_by = user
    reel.save()
    sibling.status = status
    if has_stale_proposal:
        sibling.proposed_publish_at = datetime(2035, 5, 9, 9, tzinfo=ZoneInfo("UTC"))
    sibling.save(update_fields=["status", "proposed_publish_at"])
    post.scheduled_at = old
    post.save(update_fields=["scheduled_at"])
    target = datetime(2035, 5, 12, 9, tzinfo=ZoneInfo("UTC"))
    Post.objects.filter(pk=post.pk).update(proposed_publish_at=target)
    client.force_login(user)
    url = reverse("calendar:reschedule", args=[workspace.pk])
    fields = {"platform_post_id": reel.pk, "date_only": "1"}
    response = client.post(url, {**fields, "new_datetime": new.isoformat(), "with_undo": "1"})
    assert response.status_code == 200
    reel.refresh_from_db()
    assert reel.scheduled_at == new and reel.status == "scheduled"
    assert not reel.manually_scheduled
    third = add_platform_post(post, create_manual_channel(workspace, "custom", "Third"))
    undone = client.post(url, {**fields, "action": "undo_date", "token": response.json()["undo"]})
    assert undone.status_code == 200
    reel.refresh_from_db()
    sibling.refresh_from_db()
    post.refresh_from_db()
    assert reel.scheduled_at == old and post.scheduled_at == old and post.proposed_publish_at == target
    assert reel.manually_scheduled and reel.manual_schedule_recorded_by == user
    assert sibling.status == status and sibling.scheduled_at is None
    assert sibling.proposed_publish_at == (old + timedelta(days=1) if has_stale_proposal else None)
    assert third.publication_timing.at is None


@pytest.mark.django_db
def test_move_all_committed_outputs_updates_content_immediately(client, workspace, user, outputs):
    post, reel, sibling = outputs
    old = datetime(2035, 5, 8, 9, tzinfo=ZoneInfo("UTC"))
    new = datetime(2035, 5, 10, 9, tzinfo=ZoneInfo("UTC"))
    for output in (reel, sibling):
        output.status = "scheduled"
        output.scheduled_at = old
        output.save(update_fields=["status", "scheduled_at"])
    post.scheduled_at = old
    post.save(update_fields=["scheduled_at"])
    client.force_login(user)

    response = client.post(
        reverse("calendar:reschedule", args=[workspace.pk]),
        {
            "platform_post_ids": [reel.pk, sibling.pk],
            "new_datetime": new.isoformat(),
            "date_only": "1",
        },
    )

    assert response.status_code == 204
    post.refresh_from_db()
    reel.refresh_from_db()
    sibling.refresh_from_db()
    assert post.scheduled_at == new and post.proposed_publish_at is None
    assert reel.scheduled_at == sibling.scheduled_at == new


@pytest.mark.django_db
def test_scheduled_output_does_not_appear_as_a_proposal_for_an_undated_draft(client, workspace, user, outputs):
    post, reel, sibling = outputs
    when = datetime(2035, 5, 8, 9, tzinfo=ZoneInfo("UTC"))
    reel.status = "scheduled"
    reel.scheduled_at = when
    reel.save(update_fields=["scheduled_at", "status"])
    post.scheduled_at = when
    post.save(update_fields=["scheduled_at"])
    client.force_login(user)

    drafts = client.get(reverse("calendar:publish_tab_drafts", args=[workspace.pk]))
    assert b"Proposed Publishing" not in drafts.content
    assert b"Scheduled publication" not in drafts.content
    detail = client.get(reverse("jrc_production:content_detail", args=[workspace.pk, post.pk]), {"tab": "publish"})
    channels = {item["variant"].pk: item for item in detail.context["publish_channels"]}
    assert channels[reel.pk]["scheduled_at"] == when
    assert channels[sibling.pk]["scheduled_at"] is None
    assert channels[reel.pk]["date"].state == "proposed"
    assert channels[sibling.pk]["date"].state == "no_date"
    assert b'value="propose_output_date"' in detail.content


@pytest.mark.django_db
@pytest.mark.parametrize("change", ["header", "calendar", "scheduled_calendar"])
def test_a_date_change_leaves_the_date_of_an_output_in_trash(client, workspace, user, outputs, change):
    """P2-B48 (JRC-91): outputs own their dates; a restored output comes back on its own date."""
    post, reel, sibling = outputs
    old = datetime(2035, 5, 8, 9, tzinfo=ZoneInfo("UTC"))
    new = datetime(2035, 5, 10, 9, tzinfo=ZoneInfo(workspace.effective_timezone))
    sibling.trashed_at = timezone.now()
    sibling.proposed_publish_at = old
    sibling.save(update_fields=["proposed_publish_at", "trashed_at"])
    client.force_login(user)
    if change == "header":
        response = client.post(
            reverse("jrc_production:content_detail", args=[workspace.pk, post.pk]),
            {
                "action": "propose_output_date",
                "from_header": "1",
                "platform_post": reel.pk,
                "date_revision": date_revision(reel),
                "scheduled_at": new.strftime("%Y-%m-%dT%H:%M"),
            },
        )
        assert response.status_code == 302
    else:
        if change == "scheduled_calendar":
            reel.status = "scheduled"
            reel.scheduled_at = old
            reel.save(update_fields=["scheduled_at", "status"])
        response = client.post(
            reverse("calendar:reschedule", args=[workspace.pk]),
            {"platform_post_id": reel.pk, "new_datetime": new.isoformat(), "date_only": "1"},
        )
        assert response.status_code == 204
    restored = client.post(
        reverse("calendar:bulk_platform_action", args=[workspace.pk]),
        {"platform_post_ids": sibling.pk, "action": "restore"},
    )
    assert restored.status_code == 200
    sibling.refresh_from_db()
    assert sibling.proposed_publish_at == old and sibling.publication_timing.at == old
    post.refresh_from_db()
    reel.refresh_from_db()
    if change == "header":
        assert post.proposed_publish_at is None and reel.proposed_publish_at == new
    elif change == "scheduled_calendar":
        assert post.scheduled_at == new and post.proposed_publish_at is None and reel.scheduled_at == new
    else:
        assert post.proposed_publish_at is None and reel.proposed_publish_at == new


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


@pytest.mark.django_db
def test_past_month_drop_reports_past_day_before_resolving_missing_dst_time(client, workspace, user, outputs):
    _, reel, _ = outputs
    tz = ZoneInfo("Europe/Prague")
    source = datetime(2035, 3, 27, 2, 30, tzinfo=tz)
    reel.proposed_publish_at = source
    reel.save(update_fields=["proposed_publish_at"])
    now = datetime(2035, 3, 26, 10, tzinfo=tz).astimezone(ZoneInfo("UTC"))
    with patch("django.utils.timezone.now", return_value=now):
        client.force_login(user)
        response = client.post(
            reverse("calendar:reschedule", args=[workspace.pk]),
            {"platform_post_id": reel.pk, "date_only": "1", "new_date": "2035-03-25", "timezone": tz.key},
        )
    assert response.status_code == 400
    assert response.json()["error"] == "Can't move to 2035-03-25 – the date is in the past."
    reel.refresh_from_db()
    assert reel.proposed_publish_at == source


@pytest.mark.django_db
def test_published_output_can_correct_its_past_publication_date_and_undo(client, workspace, user, outputs):
    post, reel, _ = outputs
    client.force_login(user)
    zone = ZoneInfo("Europe/Prague")
    initial = timezone.now().astimezone(zone).replace(hour=10, minute=30, second=0, microsecond=0) - timedelta(days=2)
    corrected = initial - timedelta(days=1)
    reel.status = PlatformPost.Status.APPROVED
    reel.platform_specific_caption = "A saved caption"
    reel.save(update_fields=["status", "platform_specific_caption"])
    with patch("django.utils.timezone.now", return_value=initial):
        marked = client.post(
            reverse("jrc_production:mark_published", args=[workspace.pk, post.pk]), {"platform_post": reel.pk}
        )
    assert marked.status_code == 302
    reel.refresh_from_db()
    assert reel.status == PlatformPost.Status.PUBLISHED
    assert reel.scheduled_at is None
    assert reel.jrc_publication.published_at == initial
    calendar = reverse("calendar:calendar", args=[workspace.pk])

    def day_page(day):
        return client.get(calendar, {"mode": "calendar", "view": "day", "date": day, "tz": zone.key}).content.decode()

    assert f'data-platform-post-id="{reel.pk}"' in day_page(initial.date())
    assert f'data-output-date="{initial:%Y-%m-%dT%H:%M}"' in day_page(initial.date())
    url = reverse("calendar:reschedule", args=[workspace.pk])

    moved = client.post(
        url,
        {
            "date_only": "1",
            "with_undo": "1",
            "platform_post_id": reel.pk,
            "new_date": corrected.date().isoformat(),
            "timezone": zone.key,
        },
    )
    assert moved.status_code == 200
    reel.refresh_from_db()
    assert reel.status == PlatformPost.Status.PUBLISHED
    assert reel.published_at == corrected
    assert reel.jrc_publication.published_at == corrected
    assert reel.scheduled_at is None
    assert f'data-platform-post-id="{reel.pk}"' not in day_page(initial.date())
    assert f'data-output-date="{corrected:%Y-%m-%dT%H:%M}"' in day_page(corrected.date())
    detail = client.get(reverse("jrc_production:content_detail", args=[workspace.pk, post.pk]))
    tag = next(tag for tag in detail.context["format_rows"] if tag["output"].pk == reel.pk)
    assert tag["date"].at == corrected and tag["action"] == "change_output_date"

    undone = client.post(
        url,
        {
            "date_only": "1",
            "action": "undo_date",
            "platform_post_id": reel.pk,
            "token": moved.json()["undo"],
        },
    )
    assert undone.status_code == 200, undone.json()
    reel.refresh_from_db()
    assert reel.published_at == initial
    assert reel.jrc_publication.published_at == initial
    assert reel.scheduled_at is None
    assert f'data-platform-post-id="{reel.pk}"' in day_page(initial.date())


@pytest.mark.django_db
@pytest.mark.parametrize("active_sibling", [True, False])
def test_correcting_publication_leaves_the_entire_plan_intact(client, workspace, user, outputs, active_sibling):
    post, reel, sibling = outputs
    client.force_login(user)
    plan = timezone.now() + timedelta(days=12)
    actual = timezone.now().replace(second=0, microsecond=0) - timedelta(days=2)
    _publish(reel, actual)
    reel.scheduled_at = plan
    reel.save(update_fields=["scheduled_at"])
    post.scheduled_at = plan
    post.save(update_fields=["scheduled_at"])
    queue = create_default_queue_and_slots(reel.social_account)
    entry = QueueEntry.objects.create(post=post, queue=queue, assigned_slot_datetime=plan)
    archive_channel = create_manual_channel(workspace, "instagram", "Archived output channel")
    archived = PlatformPost.all_objects.create(
        post=post, social_account=archive_channel, proposed_publish_at=plan, trashed_at=timezone.now()
    )
    sibling.status = PlatformPost.Status.SCHEDULED
    sibling.scheduled_at = plan + timedelta(days=1)
    sibling.trashed_at = None if active_sibling else timezone.now()
    sibling.save(update_fields=["status", "scheduled_at", "trashed_at"])

    def assert_plan():
        post.refresh_from_db()
        reel.refresh_from_db()
        sibling.refresh_from_db()
        archived.refresh_from_db()
        entry.refresh_from_db()
        assert post.scheduled_at == reel.scheduled_at == entry.assigned_slot_datetime == plan
        assert sibling.scheduled_at == plan + timedelta(days=1)
        assert archived.proposed_publish_at == plan

    corrected = actual - timedelta(days=1)
    url = reverse("calendar:reschedule", args=[workspace.pk])
    fields = {"platform_post_id": reel.pk, "date_only": "1", "timezone": "UTC"}
    moved = client.post(url, {**fields, "with_undo": "1", "new_date": corrected.date().isoformat()})
    assert moved.status_code == 200, moved.content
    assert_plan()
    assert reel.published_at == reel.jrc_publication.published_at == corrected
    assert not repair_future_published_scheduled_at(workspace_id=workspace.pk, apply=False)["rows"]
    undone = client.post(url, {**fields, "action": "undo_date", "token": moved.json()["undo"]})
    assert undone.status_code == 200, undone.content
    assert_plan()
    assert reel.published_at == reel.jrc_publication.published_at == actual


@pytest.mark.django_db
def test_planned_output_past_drop_returns_date_specific_error(client, workspace, user, outputs):
    _, reel, _ = outputs
    client.force_login(user)
    response = client.post(
        reverse("calendar:reschedule", args=[workspace.pk]),
        {"date_only": "1", "platform_post_id": reel.pk, "new_datetime": "2000-01-02T09:00:00+00:00"},
    )
    assert response.status_code == 400
    assert response.json()["error"] == "Can't move to 2000-01-02 – the date is in the past."
    reel.refresh_from_db()
    assert reel.scheduled_at is None and reel.proposed_publish_at is None


PUBLISHED_FUTURE = "A published output's date can only be corrected to a past date or time."


def _publish(output, when):
    output.status = PlatformPost.Status.PUBLISHED
    output.published_at = when
    output.save(update_fields=["status", "published_at"])
    ManualPublication.objects.create(platform_post=output, published_at=when)


@pytest.mark.django_db
def test_client_header_offers_each_editable_date_by_output(client, workspace, user, outputs):
    post, published, scheduled = outputs
    WorkspaceMembership.objects.filter(workspace=workspace, user=user).update(workspace_role="client")
    client.force_login(user)
    actual = timezone.now() - timedelta(days=1)
    old_plan = actual - timedelta(hours=3)
    future = timezone.now() + timedelta(days=3)
    _publish(published, actual)
    published.scheduled_at = old_plan
    published.save(update_fields=["scheduled_at"])
    scheduled.status = PlatformPost.Status.SCHEDULED
    scheduled.scheduled_at = future
    scheduled.save(update_fields=["status", "scheduled_at"])

    detail = reverse("jrc_production:content_detail", args=[workspace.pk, post.pk])
    header = client.get(detail, {"tab": "publish", "output": published.pk})
    assert header.status_code == 200 and b"Correct publication date" in header.content
    tags = {tag["output"].pk: tag for tag in header.context["format_rows"]}
    assert tags[published.pk]["date"].at == actual and tags[published.pk]["action"] == "change_output_date"
    assert tags[scheduled.pk]["date"].at == future and tags[scheduled.pk]["action"] == "change_output_date"
    rows = {item["variant"].pk: item for item in header.context["publish_channels"]}
    assert not rows[scheduled.pk]["date_open"]
    assert rows[published.pk]["published"] and rows[published.pk]["date_action"] == "change_output_date"


@pytest.mark.django_db
def test_automatic_publication_cannot_be_corrected_or_undone(client, workspace, user, outputs):
    _, automatic, manual = outputs
    client.force_login(user)
    original = timezone.now() - timedelta(days=1)
    automatic.status = PlatformPost.Status.PUBLISHED
    automatic.published_at = automatic.scheduled_at = original
    automatic.save(update_fields=["status", "published_at", "scheduled_at"])
    _publish(manual, original)
    calendar = reverse("calendar:calendar", args=[workspace.pk])
    content = client.get(calendar, {"mode": "calendar", "view": "week", "date": original.date()}).content.decode()
    assert f'data-calendar-output="{automatic.pk}" data-can-date=""' in content
    assert f'data-platform-post-id="{automatic.pk}"' not in content
    assert f'data-platform-post-id="{manual.pk}"' in content

    url = reverse("calendar:reschedule", args=[workspace.pk])
    date = {"date_only": "1", "with_undo": "1", "new_datetime": (original - timedelta(days=1)).isoformat()}
    assert client.post(url, {**date, "platform_post_id": automatic.pk}).status_code == 400
    token = client.post(url, {**date, "platform_post_id": manual.pk}).json()["undo"]
    manual.jrc_publication.delete()
    assert (
        client.post(
            url, {"date_only": "1", "action": "undo_date", "token": token, "platform_post_id": manual.pk}
        ).status_code
        == 400
    )
    automatic.refresh_from_db()
    assert automatic.published_at == original


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        # A later day or a future hour of today would put the publication into the future.
        ({"new_date": "2035-05-11"}, None),
        ({"new_datetime": "2035-05-10T17:00"}, None),
        ({"new_datetime": "2035-06-01T09:00"}, None),
        # Today keeps the original time when it has passed, otherwise it becomes "now".
        ({"new_date": "2035-05-10", "origin": (8, 10, 20)}, datetime(2035, 5, 10, 10, 20, tzinfo=ZoneInfo("UTC"))),
        ({"new_date": "2035-05-10", "origin": (8, 18, 20)}, datetime(2035, 5, 10, 16, 34, tzinfo=ZoneInfo("UTC"))),
        ({"new_datetime": "2035-05-10T15:00"}, datetime(2035, 5, 10, 15, tzinfo=ZoneInfo("UTC"))),
        ({"new_date": "2035-05-09"}, datetime(2035, 5, 9, 18, 20, tzinfo=ZoneInfo("UTC"))),
    ],
)
def test_published_output_date_is_only_corrected_into_the_past(client, workspace, user, outputs, fields, expected):
    _, reel, _ = outputs
    day, hour, minute = fields.pop("origin", (8, 18, 20))
    original = datetime(2035, 5, day, hour, minute, tzinfo=ZoneInfo("UTC"))
    _publish(reel, original)
    now = datetime(2035, 5, 10, 16, 34, 45, tzinfo=ZoneInfo("UTC"))
    with patch("django.utils.timezone.now", return_value=now):
        client.force_login(user)
        response = client.post(
            reverse("calendar:reschedule", args=[workspace.pk]),
            {"platform_post_id": reel.pk, "date_only": "1", "timezone": "UTC", **fields},
        )
    reel.refresh_from_db()
    if expected is None:
        assert response.status_code == 400
        assert response.json()["error"] == PUBLISHED_FUTURE
        assert reel.published_at == reel.jrc_publication.published_at == original
    else:
        assert response.status_code == 204, response.content
        assert reel.published_at == reel.jrc_publication.published_at == expected
        assert reel.published_at <= now
    assert reel.status == PlatformPost.Status.PUBLISHED
    assert reel.scheduled_at is None


@pytest.mark.django_db
@pytest.mark.parametrize("target", ["2035-05-12T09:00", "2035-05-09T09:00"])
def test_selection_with_published_and_planned_outputs_is_refused_as_a_whole(client, workspace, user, outputs, target):
    """No target suits both: the planned output needs a future date, the published one a past date."""
    post, reel, sibling = outputs
    published = datetime(2035, 5, 8, 9, tzinfo=ZoneInfo("UTC"))
    planned = datetime(2035, 5, 11, 9, tzinfo=ZoneInfo("UTC"))
    _publish(reel, published)
    sibling.proposed_publish_at = planned
    sibling.save(update_fields=["proposed_publish_at"])
    with patch("django.utils.timezone.now", return_value=datetime(2035, 5, 10, 12, tzinfo=ZoneInfo("UTC"))):
        client.force_login(user)
        response = client.post(
            reverse("calendar:reschedule", args=[workspace.pk]),
            {"platform_post_ids": [reel.pk, sibling.pk], "date_only": "1", "timezone": "UTC", "new_datetime": target},
        )
    assert response.status_code == 400
    future = target > "2035-05-10"
    assert response.json()["error"] == (
        PUBLISHED_FUTURE if future else "Can't move to 2035-05-09 – the date is in the past."
    )
    reel.refresh_from_db()
    sibling.refresh_from_db()
    assert reel.published_at == reel.jrc_publication.published_at == published
    assert reel.scheduled_at is None
    assert sibling.proposed_publish_at == planned and sibling.scheduled_at is None


@pytest.mark.django_db
@pytest.mark.parametrize(("role", "status"), [("client", 200), ("manager", 200), ("editor", 403), ("viewer", 403)])
def test_published_date_correction_follows_calendar_date_rights(
    client, workspace, outputs, role, status, django_user_model
):
    _, reel, _ = outputs
    original = timezone.now() - timedelta(days=1)
    corrected = original - timedelta(days=1)
    _publish(reel, original)
    actor = django_user_model.objects.create_user(email=f"{role}-fix@example.invalid", tos_accepted_at=timezone.now())
    WorkspaceMembership.objects.create(workspace=workspace, user=actor, workspace_role=role)
    client.force_login(actor)
    response = client.post(
        reverse("calendar:reschedule", args=[workspace.pk]),
        {"platform_post_id": reel.pk, "date_only": "1", "with_undo": "1", "new_datetime": corrected.isoformat()},
    )
    assert response.status_code == status, response.content
    reel.refresh_from_db()
    assert reel.published_at == (corrected if status == 200 else original)


@pytest.mark.django_db
def test_detail_date_change_cannot_move_a_published_output_into_the_future(client, workspace, user, outputs):
    post, reel, _ = outputs
    original = timezone.now() - timedelta(days=1)
    _publish(reel, original)
    client.force_login(user)
    detail = reverse("jrc_production:content_detail", args=[workspace.pk, post.pk]) + "?tab=publish"
    future = (timezone.now() + timedelta(days=3)).astimezone(ZoneInfo(workspace.effective_timezone))
    response = client.post(
        detail,
        {"action": "change_output_date", "platform_post": reel.pk, "scheduled_at": future.strftime("%Y-%m-%dT%H:%M")},
    )
    assert response.status_code == 200
    channels = {item["variant"].pk: item for item in response.context["publish_channels"]}
    assert channels[reel.pk]["date_error"] == PUBLISHED_FUTURE
    reel.refresh_from_db()
    assert reel.published_at == reel.jrc_publication.published_at == original
    assert reel.scheduled_at is None

    corrected = original.replace(second=0, microsecond=0) - timedelta(days=1)
    local_date = corrected.astimezone(ZoneInfo(workspace.effective_timezone)).strftime("%Y-%m-%dT%H:%M")
    response = client.post(
        detail, {"action": "change_output_date", "platform_post": reel.pk, "scheduled_at": local_date}
    )
    assert response.status_code == 302
    reel.refresh_from_db()
    assert reel.published_at == reel.jrc_publication.published_at == corrected
    assert reel.scheduled_at is None


@pytest.mark.django_db
def test_planned_output_dropped_on_a_passed_hour_of_today_names_the_time(client, workspace, user, outputs):
    _, reel, _ = outputs
    with patch("django.utils.timezone.now", return_value=datetime(2035, 5, 10, 16, 34, tzinfo=ZoneInfo("UTC"))):
        client.force_login(user)
        response = client.post(
            reverse("calendar:reschedule", args=[workspace.pk]),
            {"platform_post_id": reel.pk, "date_only": "1", "timezone": "UTC", "new_datetime": "2035-05-10T09:00"},
        )
    assert response.status_code == 400
    assert response.json()["error"] == "Can't move to 2035-05-10 09:00 – the time is in the past."


@pytest.mark.django_db
def test_past_calendar_cells_remain_drop_targets_in_month_week_and_day(client, workspace, user):
    from zoneinfo import ZoneInfo

    client.force_login(user)
    past = timezone.now().astimezone(ZoneInfo(workspace.effective_timezone)).date() - timedelta(days=3)
    calendar = reverse("calendar:calendar", args=[workspace.pk])
    month = client.get(calendar, {"mode": "calendar", "view": "month", "date": past})
    assert f'data-drop-date="{past.isoformat()}"'.encode() in month.content
    week = client.get(calendar, {"mode": "calendar", "view": "week", "date": past})
    assert f'data-drop-datetime="{past.isoformat()}T09:00"'.encode() in week.content
    day = client.get(calendar, {"mode": "calendar", "view": "day", "date": past})
    assert f'data-drop-datetime="{past.isoformat()}T09:00"'.encode() in day.content
    assert f'data-agenda-date="{past.isoformat()}" data-drop-date="{past.isoformat()}"'.encode() in week.content


@pytest.mark.django_db
def test_calendar_dates_are_shared_with_the_board_and_detail_and_can_be_cleared(client, workspace, user, outputs):
    post, reel, sibling = outputs
    client.force_login(user)
    tz = ZoneInfo(workspace.effective_timezone)
    initial = datetime(2035, 5, 14, 9, tzinfo=tz)
    earlier = datetime(2035, 5, 10, 18, 15, tzinfo=tz)
    next_date = datetime(2035, 5, 18, 13, 30, tzinfo=tz)
    PlatformPost.objects.filter(post=post).update(proposed_publish_at=initial)
    reschedule = reverse("calendar:reschedule", args=[workspace.pk])
    detail_url = reverse("jrc_production:content_detail", args=[workspace.pk, post.pk])

    def change_date(ids, target):
        response = client.post(
            reschedule, {"platform_post_ids": ids, "date_only": "1", "new_datetime": target.isoformat()}
        )
        assert response.status_code == 204

    change_date([reel.pk], earlier)
    board = client.get(reverse("jrc_production:board"), {"client": workspace.pk})
    card = next(card for column in board.context["columns"] for card in column["cards"] if card["post"] == post)
    assert card["date"] == earlier and card["date_label"] == "Proposed" and card["date_more"] == 1
    detail = client.get(detail_url, {"tab": "publish"})
    assert b"data-target-date" not in detail.content
    tags = {tag["output"].pk: tag["date"].at for tag in detail.context["format_rows"]}
    assert tags == {reel.pk: earlier, sibling.pk: initial}
    assert {item["variant"].pk: item["scheduled_at"] for item in detail.context["publish_channels"]} == {
        reel.pk: earlier,
        sibling.pk: initial,
    }

    change_date([reel.pk, sibling.pk], next_date)
    post.refresh_from_db()
    assert post.proposed_publish_at is None
    assert set(post.platform_posts.values_list("proposed_publish_at", flat=True)) == {next_date}
    calendar = reverse("calendar:calendar", args=[workspace.pk])
    params = {"mode": "calendar", "view": "day", "date": next_date.date()}
    html = client.get(calendar, params).content.decode()
    assert all(f'data-calendar-output="{output.pk}"' in html for output in (reel, sibling))
    for day in [initial.date(), earlier.date()]:
        html = client.get(calendar, {**params, "date": day}).content.decode()
        assert all(f'data-calendar-output="{output.pk}"' not in html for output in (reel, sibling))


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("day", "origin_hour", "expected"),
    [
        ("2035-05-10", 10, "2035-05-10T17:00:00"),
        ("2035-05-10", 18, "2035-05-10T18:20:00"),
        ("2035-05-11", 10, "2035-05-11T10:20:00"),
        ("2035-05-09", 18, None),
    ],
)
def test_month_drop_preserves_the_local_time_or_moves_to_next_hour_today(
    client, workspace, user, outputs, day, origin_hour, expected
):
    _, reel, _ = outputs
    tz = ZoneInfo("Asia/Kolkata")
    old = datetime(2035, 5, 8, origin_hour, 20, tzinfo=tz)
    reel.proposed_publish_at = old
    reel.save(update_fields=["proposed_publish_at"])
    now = datetime(2035, 5, 10, 16, 34, tzinfo=tz).astimezone(ZoneInfo("UTC"))
    with patch("django.utils.timezone.now", return_value=now):
        client.force_login(user)
        response = client.post(
            reverse("calendar:reschedule", args=[workspace.pk]),
            {"platform_post_id": reel.pk, "date_only": "1", "new_date": day, "timezone": tz.key},
        )
    assert response.status_code == (204 if expected else 400)
    reel.refresh_from_db()
    assert reel.proposed_publish_at == (datetime.fromisoformat(expected).replace(tzinfo=tz) if expected else old)


@pytest.mark.django_db
def test_moving_failed_output_resets_retry_without_retrying(client, workspace, user, outputs):
    _, reel, _ = outputs
    reel.status = PlatformPost.Status.FAILED
    reel.scheduled_at = reel.next_retry_at = datetime(2035, 5, 8, 10, tzinfo=ZoneInfo("UTC"))
    reel.retry_count = 3
    reel.save()
    client.force_login(user)
    response = client.post(
        reverse("calendar:reschedule", args=[workspace.pk]),
        {"platform_post_id": reel.pk, "date_only": "1", "new_datetime": "2035-05-11T18:00+00:00"},
    )
    assert response.status_code == 204
    reel.refresh_from_db()
    assert reel.status == PlatformPost.Status.FAILED
    assert reel.scheduled_at == datetime(2035, 5, 11, 18, tzinfo=ZoneInfo("UTC"))
    assert reel.retry_count == 0 and reel.next_retry_at is None


@pytest.mark.django_db(transaction=True)
def test_migration_refuses_to_drop_saved_output_dates(outputs):
    from django.db import connection
    from django.db.migrations.exceptions import IrreversibleError
    from django.db.migrations.executor import MigrationExecutor

    _, reel, _ = outputs
    reel.proposed_publish_at = datetime(2035, 5, 10, tzinfo=ZoneInfo("UTC"))
    reel.save(update_fields=["proposed_publish_at"])
    try:
        with pytest.raises(IrreversibleError, match="discard proposed dates"):
            MigrationExecutor(connection).migrate([("composer", "0026_platformpost_trashed_at")])
    finally:
        # Unapplying back to 0026 first reverts every later composer migration (e.g. P2-B38's
        # 0028_add_trash_actor) before 0027 refuses; re-apply the whole graph for the next tests.
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
    reel.refresh_from_db()
    assert reel.proposed_publish_at == datetime(2035, 5, 10, tzinfo=ZoneInfo("UTC"))


@pytest.mark.django_db
def test_undo_calendar_move_restores_the_output_date_and_rejects_a_stale_move(client, workspace, user, outputs):
    post, reel, sibling = outputs
    old = datetime(2035, 5, 8, 9, tzinfo=ZoneInfo("UTC"))
    PlatformPost.objects.filter(post=post).update(proposed_publish_at=old)
    client.force_login(user)
    url = reverse("calendar:reschedule", args=[workspace.pk])
    common = {"platform_post_id": reel.pk, "date_only": "1"}
    move = {**common, "new_datetime": "2035-05-10T09:00:00+00:00", "with_undo": "1"}
    first = client.post(url, move).json()
    reel.refresh_from_db()
    assert reel.proposed_publish_at != old and reel.proposed_publish_at is not None
    undo = {**common, "action": "undo_date", "token": first["undo"]}
    assert client.post(url, undo).status_code == 200
    for output in (reel, sibling):
        output.refresh_from_db()
        assert output.proposed_publish_at == old
        assert output.publication_timing.at == old
        assert output.status == "draft"
    assert client.post(url, undo).status_code == 409

    stale = client.post(url, move).json()["undo"]
    assert client.post(url, {**move, "new_datetime": "2035-05-11T09:00:00+00:00"}).status_code == 200
    response = client.post(url, {**undo, "token": stale})
    assert response.status_code == 409
    assert "changed since this move" in response.json()["error"]


def date_revisions(dates):
    return json.dumps({str(output.pk): at.astimezone(UTC).isoformat() for output, at in dates})


@pytest.mark.django_db
@pytest.mark.parametrize("offset,refused", [(2, False), (5, True)])
def test_calendar_drag_shifts_and_undos_the_whole_selection_or_refuses_it(
    client, workspace, user, outputs, offset, refused
):
    post, reel, sibling = outputs
    zone = ZoneInfo("Europe/Prague")
    now = datetime(2035, 3, 29, 12, tzinfo=zone)
    planned_at = datetime(2035, 3, 30, 11, 25, tzinfo=zone)
    published_at = datetime(2035, 3, 25, 16, 50, tzinfo=zone)
    reel.status = "scheduled"
    reel.scheduled_at = planned_at
    reel.save()
    sibling.status = "published"
    sibling.published_at = published_at
    sibling.save()
    publication = ManualPublication.objects.create(platform_post=sibling, published_by=user, published_at=published_at)
    entry = QueueEntry.objects.create(
        queue=create_default_queue_and_slots(reel.social_account),
        post=post,
        platform_post=reel,
        position=1,
        assigned_slot_datetime=planned_at,
    )
    url = reverse("calendar:reschedule", args=[workspace.pk])
    form = {
        "date_only": "1",
        "action": "shift_date",
        "anchor": reel.pk,
        "timezone": zone.key,
        "platform_post_ids": [reel.pk, sibling.pk],
        "source_revisions": date_revisions([(reel, planned_at), (sibling, published_at)]),
        "new_date": (planned_at + timedelta(days=offset)).date().isoformat(),
    }
    with patch("django.utils.timezone.now", return_value=now):
        client.force_login(user)
        response = client.post(url, form)
        if refused:
            assert response.status_code == 400
            assert "only be corrected to a past" in response.json()["error"]
            reel.refresh_from_db()
            sibling.refresh_from_db()
            publication.refresh_from_db()
            entry.refresh_from_db()
            assert reel.scheduled_at == entry.assigned_slot_datetime == planned_at
            assert sibling.published_at == publication.published_at == published_at
            return
        assert response.status_code == 200, response.content
        result = response.json()
        assert set(result["ids"]) == {str(reel.pk), str(sibling.pk)}
        reel.refresh_from_db()
        sibling.refresh_from_db()
        publication.refresh_from_db()
        entry.refresh_from_db()
        assert reel.scheduled_at == entry.assigned_slot_datetime == planned_at + timedelta(days=offset)
        assert sibling.published_at == publication.published_at == published_at + timedelta(days=offset)
        undo = {"date_only": "1", "action": "undo_date", "platform_post_ids": result["ids"], "token": result["undo"]}
        assert client.post(url, undo).status_code == 200
    reel.refresh_from_db()
    sibling.refresh_from_db()
    publication.refresh_from_db()
    entry.refresh_from_db()
    assert reel.scheduled_at == entry.assigned_slot_datetime == planned_at
    assert sibling.published_at == publication.published_at == published_at


@pytest.mark.django_db
@pytest.mark.parametrize("status,undo_status", [("failed", 200), ("scheduled", 409)])
def test_calendar_drag_undo_of_past_date_depends_on_automatic_publication(
    client, workspace, user, outputs, status, undo_status
):
    _, automatic, other = outputs
    now = datetime(2035, 5, 10, 12, tzinfo=ZoneInfo("UTC"))
    old_date, other_date = now - timedelta(days=1), now + timedelta(days=1)
    offset = timedelta(days=3)
    profile = automatic.social_account.jrc_channel
    profile.kind = "connected"
    profile.save(update_fields=["kind"])
    automatic.status = status
    automatic.scheduled_at = automatic.next_retry_at = old_date
    automatic.retry_count = 3
    automatic.save()
    other.status = "scheduled"
    other.scheduled_at = other_date
    other.save()
    url = reverse("calendar:reschedule", args=[workspace.pk])
    with patch("django.utils.timezone.now", return_value=now):
        client.force_login(user)
        moved = client.post(
            url,
            {
                "date_only": "1",
                "action": "shift_date",
                "anchor": automatic.pk,
                "timezone": "UTC",
                "platform_post_ids": [automatic.pk, other.pk],
                "source_revisions": date_revisions([(automatic, old_date), (other, other_date)]),
                "new_date": (old_date + offset).date().isoformat(),
            },
        )
        assert moved.status_code == 200, moved.content
        result = moved.json()
        assert set(result["ids"]) == {str(automatic.pk), str(other.pk)}
        undone = client.post(
            url, {"date_only": "1", "action": "undo_date", "platform_post_ids": result["ids"], "token": result["undo"]}
        )
    assert undone.status_code == undo_status, undone.content
    automatic.refresh_from_db()
    other.refresh_from_db()
    assert automatic.status == status
    if status == "failed":
        assert automatic.scheduled_at == automatic.next_retry_at == old_date
        assert automatic.retry_count == 3
        assert other.scheduled_at == other_date
    else:
        assert "previous publication time has passed" in undone.json()["error"]
        assert automatic.scheduled_at == old_date + offset
        assert other.scheduled_at == other_date + offset


@pytest.mark.django_db
def test_calendar_drag_reports_past_date_and_leaves_all_dates_unchanged(client, workspace, user, outputs):
    _, reel, sibling = outputs
    now = datetime(2035, 5, 5, 12, tzinfo=ZoneInfo("UTC"))
    reel.proposed_publish_at = now + timedelta(days=4)
    sibling.proposed_publish_at = now + timedelta(days=1, hours=2)
    reel.save()
    sibling.save()
    with patch("django.utils.timezone.now", return_value=now):
        client.force_login(user)
        response = client.post(
            reverse("calendar:reschedule", args=[workspace.pk]),
            {
                "date_only": "1",
                "action": "shift_date",
                "anchor": reel.pk,
                "timezone": "UTC",
                "platform_post_ids": [reel.pk, sibling.pk],
                "source_revisions": date_revisions(
                    [(reel, reel.proposed_publish_at), (sibling, sibling.proposed_publish_at)]
                ),
                "new_date": "2035-05-07",
            },
        )
    assert response.status_code == 400, response.content
    assert "the date is in the past" in response.json()["error"]
    reel.refresh_from_db()
    sibling.refresh_from_db()
    assert reel.proposed_publish_at == now + timedelta(days=4)
    assert sibling.proposed_publish_at == now + timedelta(days=1, hours=2)


@pytest.mark.django_db
def test_calendar_drag_applies_effective_date_rights_per_output(client, workspace, user, outputs, django_user_model):
    _, allowed, _ = outputs
    other_author = django_user_model.objects.create_user(email="calendar-other@example.invalid")
    other_post = create_content(
        workspace, "Another author's output", user, social_account_ids=[allowed.social_account_id]
    )
    Post.objects.filter(pk=other_post.pk).update(author=other_author)
    refused = other_post.platform_posts.get()
    start = datetime(2035, 5, 8, 10, tzinfo=ZoneInfo("UTC"))
    PlatformPost.objects.filter(pk__in=[allowed.pk, refused.pk]).update(proposed_publish_at=start)
    role = CustomRole.objects.create(
        name="Plan own outputs",
        organization=workspace.organization,
        base_role="manager",
        permissions={"create_posts": True, "publish_directly": True, "change_dates": True, "edit_others_posts": False},
    )
    WorkspaceMembership.objects.filter(workspace=workspace, user=user).update(
        workspace_role="manager", custom_role=role
    )
    client.force_login(user)
    response = client.post(
        reverse("calendar:reschedule", args=[workspace.pk]),
        {
            "date_only": "1",
            "action": "shift_date",
            "anchor": allowed.pk,
            "platform_post_ids": [allowed.pk, refused.pk],
            "source_revisions": date_revisions([(allowed, start), (refused, start)]),
            "new_date": "2035-05-10",
            "timezone": "UTC",
        },
    )
    assert response.status_code == 403
    assert "permission" in response.json()["error"]
    allowed.refresh_from_db()
    refused.refresh_from_db()
    assert allowed.proposed_publish_at == refused.proposed_publish_at == start


@pytest.mark.django_db
def test_calendar_hourly_drag_keeps_each_outputs_minutes_and_can_be_undone(client, workspace, user, outputs):
    _, reel, sibling = outputs
    first = datetime(2035, 5, 9, 10, 25, 30, tzinfo=ZoneInfo("UTC"))
    second = first + timedelta(hours=2, minutes=15)
    PlatformPost.objects.filter(pk=reel.pk).update(proposed_publish_at=first)
    PlatformPost.objects.filter(pk=sibling.pk).update(proposed_publish_at=second)
    url = reverse("calendar:reschedule", args=[workspace.pk])
    form = {
        "date_only": "1",
        "action": "shift_date",
        "anchor": reel.pk,
        "platform_post_ids": [reel.pk, sibling.pk],
        "source_revisions": date_revisions([(reel, first), (sibling, second)]),
        "new_datetime": "2035-05-09T11:25",
        "timezone": "UTC",
    }
    with patch("django.utils.timezone.now", return_value=first - timedelta(days=1)):
        client.force_login(user)
        response = client.post(
            url, {**form, "source_revisions": date_revisions([(reel, first - timedelta(minutes=1)), (sibling, second)])}
        )
        assert response.status_code == 409
        response = client.post(url, form)
        assert response.status_code == 200, response.content
        reel.refresh_from_db()
        sibling.refresh_from_db()
        assert reel.proposed_publish_at == first + timedelta(hours=1)
        assert sibling.proposed_publish_at == second + timedelta(hours=1)
        result = response.json()
        undo = {"date_only": "1", "action": "undo_date", "platform_post_ids": result["ids"], "token": result["undo"]}
        assert client.post(url, undo).status_code == 200
    reel.refresh_from_db()
    sibling.refresh_from_db()
    assert reel.proposed_publish_at == first
    assert sibling.proposed_publish_at == second


@pytest.mark.django_db
def test_calendar_group_drag_revision_preserves_microseconds_from_rendered_calendar(client, workspace, user, outputs):
    _, anchor, sibling = outputs
    first = datetime(2035, 5, 8, 10, 25, 30, 123456, tzinfo=UTC)
    second = first + timedelta(days=1, microseconds=654321)
    PlatformPost.objects.filter(pk=anchor.pk).update(proposed_publish_at=first)
    PlatformPost.objects.filter(pk=sibling.pk).update(proposed_publish_at=second)
    client.force_login(user)
    calendar = client.get(
        reverse("calendar:calendar", args=[workspace.pk]),
        {"mode": "calendar", "view": "week", "date": first.date(), "tz": "UTC"},
    )
    assert calendar.status_code == 200
    html = calendar.content.decode()
    revisions = {
        str(output.pk): re.search(
            rf'data-calendar-output="{output.pk}".*?data-output-date-revision="([^"]+)"', html, re.S
        ).group(1)
        for output in (anchor, sibling)
    }
    assert revisions == {str(anchor.pk): first.isoformat(), str(sibling.pk): second.isoformat()}

    client = Client()
    with patch("django.utils.timezone.now", return_value=first - timedelta(days=1)):
        client.force_login(user)
        response = client.post(
            reverse("calendar:reschedule", args=[workspace.pk]),
            {
                "date_only": "1",
                "action": "shift_date",
                "anchor": anchor.pk,
                "platform_post_ids": [anchor.pk, sibling.pk],
                "source_revisions": json.dumps(revisions),
                "new_date": "2035-05-10",
                "timezone": "UTC",
            },
        )
    assert response.status_code == 200, response.content
    anchor.refresh_from_db()
    sibling.refresh_from_db()
    assert anchor.proposed_publish_at == first + timedelta(days=2)
    assert sibling.proposed_publish_at == second + timedelta(days=2)


@pytest.mark.django_db
@pytest.mark.parametrize("changed", [timedelta(days=1), timedelta(minutes=1), timedelta(microseconds=1), None])
def test_calendar_drag_refuses_changed_or_missing_revision_for_another_selected_output(
    client, workspace, user, outputs, changed
):
    _, anchor, sibling = outputs
    old = datetime(2035, 5, 8, 10, 25, tzinfo=UTC)
    sibling_date = old + timedelta(days=1)
    PlatformPost.objects.filter(pk=anchor.pk).update(proposed_publish_at=old)
    PlatformPost.objects.filter(pk=sibling.pk).update(proposed_publish_at=sibling_date + (changed or timedelta()))
    revisions = [(anchor, old)]
    if changed is not None:
        revisions.append((sibling, sibling_date))

    with patch("django.utils.timezone.now", return_value=old - timedelta(days=1)):
        client.force_login(user)
        response = client.post(
            reverse("calendar:reschedule", args=[workspace.pk]),
            {
                "date_only": "1",
                "action": "shift_date",
                "anchor": anchor.pk,
                "platform_post_ids": [anchor.pk, sibling.pk],
                "source_revisions": date_revisions(revisions),
                "new_date": "2035-05-10",
                "timezone": "UTC",
            },
        )
    assert response.status_code == 409
    assert "Refresh the calendar" in response.json()["error"]
    anchor.refresh_from_db()
    sibling.refresh_from_db()
    assert anchor.proposed_publish_at == old
    assert sibling.proposed_publish_at == sibling_date + (changed or timedelta())


@pytest.mark.django_db
@pytest.mark.parametrize("scheduled", [False, True])
def test_move_and_undo_keep_the_date_of_an_output_in_trash(client, workspace, user, outputs, scheduled):
    """A move and its undo are confined to active selected outputs."""
    _, reel, sibling = outputs
    old = datetime(2035, 5, 8, 9, tzinfo=ZoneInfo("UTC"))
    new = datetime(2035, 5, 10, 9, tzinfo=ZoneInfo("UTC"))
    sibling.trashed_at = timezone.now()
    sibling.proposed_publish_at = old
    sibling.save(update_fields=["proposed_publish_at", "trashed_at"])
    if scheduled:
        reel.status = PlatformPost.Status.SCHEDULED
        reel.scheduled_at = old
        reel.save(update_fields=["status", "scheduled_at"])
    else:
        reel.proposed_publish_at = old
        reel.save(update_fields=["proposed_publish_at"])
    client.force_login(user)
    url = reverse("calendar:reschedule", args=[workspace.pk])
    common = {"platform_post_id": reel.pk, "date_only": "1"}
    moved = client.post(url, {**common, "new_datetime": new.isoformat(), "with_undo": "1"})
    assert moved.status_code == 200, moved.content
    sibling.refresh_from_db()
    reel.refresh_from_db()
    assert reel.publication_timing.at == new
    assert sibling.proposed_publish_at == old

    undone = client.post(url, {**common, "action": "undo_date", "token": moved.json()["undo"]})
    assert undone.status_code == 200, undone.content
    sibling.refresh_from_db()
    reel.refresh_from_db()
    assert sibling.proposed_publish_at == old and sibling.trashed_at is not None
    assert reel.publication_timing.at == old
