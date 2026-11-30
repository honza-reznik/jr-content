"""Proposed publishing datetime — service + composer-view behaviour.

The Schedule Post panel can set an optional content Target date for a draft.
Scheduling stores a separate output date and keeps the Target date.
"""

from datetime import datetime, time, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.composer.models import PlatformPost, Post
from apps.composer.services import create_post
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace

BERLIN = ZoneInfo("Europe/Berlin")
# 2027-09-01 is CEST (UTC+2), so 09:00 local == 07:00 UTC — an unambiguous instant.
PROPOSED_LOCAL = datetime(2027, 9, 1, 9, 0, tzinfo=BERLIN)


def _make_workspace():
    org = Organization.objects.create(name="Org")
    ws = Workspace.objects.create(organization=org, name="WS", timezone="Europe/Berlin")
    sa = SocialAccount.objects.create(
        workspace=ws,
        platform="linkedin_personal",
        account_platform_id="li-1",
        account_name="Acct",
        connection_status=SocialAccount.ConnectionStatus.CONNECTED,
    )
    return org, ws, sa


class ProposedPublishAtServiceTests(TestCase):
    """create_post stores the optional proposal independent of status."""

    def setUp(self):
        self.org, self.ws, self.sa = _make_workspace()

    def test_create_post_stores_proposed(self):
        post = create_post(
            workspace=self.ws,
            social_account=self.sa,
            caption="hi",
            status="draft",
            proposed_publish_at=PROPOSED_LOCAL,
        )
        # Re-fetch so this proves persistence, not just the in-memory attribute
        # (a missing migration/column would otherwise pass silently).
        post = Post.objects.get(pk=post.pk)
        self.assertEqual(post.proposed_publish_at, PROPOSED_LOCAL)

    def test_create_post_defaults_to_none(self):
        post = create_post(workspace=self.ws, social_account=self.sa, caption="hi", status="draft")
        self.assertIsNone(post.proposed_publish_at)

    def test_scheduling_keeps_target_date(self):
        when = timezone.now() + timedelta(days=10)
        post = create_post(
            workspace=self.ws,
            social_account=self.sa,
            caption="hi",
            status="scheduled",
            scheduled_at=when,
            proposed_publish_at=PROPOSED_LOCAL,
        )
        post = Post.objects.get(pk=post.pk)
        self.assertEqual(post.scheduled_at, when)
        self.assertEqual(post.proposed_publish_at, PROPOSED_LOCAL)


# JR Content (P2-B03): the JR UI sends the composer page to the content detail; these tests render the page itself.
@patch("apps.composer.views._jrc_detail_redirect", new=lambda *args: None)
class ProposedPublishAtSaveTests(TestCase):
    """POST /workspace/<id>/composer/compose/save/ proposed-time handling."""

    def setUp(self):
        self.user = User.objects.create_user(
            email="owner@example.com",
            password="testpass123",
            tos_accepted_at=timezone.now(),
        )
        self.org, self.ws, self.sa = _make_workspace()
        OrgMembership.objects.create(user=self.user, organization=self.org, org_role=OrgMembership.OrgRole.OWNER)
        WorkspaceMembership.objects.create(
            user=self.user, workspace=self.ws, workspace_role=WorkspaceMembership.WorkspaceRole.OWNER
        )
        self.client.force_login(self.user)
        self.save_url = reverse("composer:save_post", kwargs={"workspace_id": self.ws.id})

    def _edit_save_url(self, post_id):
        return reverse("composer:save_post_edit", kwargs={"workspace_id": self.ws.id, "post_id": post_id})

    def _latest(self):
        return Post.objects.filter(workspace=self.ws).order_by("-created_at").first()

    def test_save_draft_captures_proposed_in_workspace_tz(self):
        resp = self.client.post(
            self.save_url,
            data={
                "action": "save_draft",
                "title": "t",
                "caption": "body",
                "tags": "",
                "selected_accounts": str(self.sa.id),
                "scheduled_date": "2027-09-01",
                "scheduled_time": "09:00",
            },
        )
        self.assertIn(resp.status_code, (200, 204, 302))
        post = self._latest()
        self.assertEqual(post.proposed_publish_at, PROPOSED_LOCAL)
        # A proposal is NOT a schedule — the publisher column stays empty.
        self.assertIsNone(post.scheduled_at)

    def test_save_draft_blank_clears_proposed(self):
        post = create_post(
            workspace=self.ws,
            social_account=self.sa,
            caption="body",
            status="draft",
            proposed_publish_at=PROPOSED_LOCAL,
            author=self.user,
        )
        output = post.platform_posts.get()
        output.proposed_publish_at = PROPOSED_LOCAL + timedelta(days=1)
        output.save(update_fields=["proposed_publish_at"])
        resp = self.client.post(
            self._edit_save_url(post.id),
            data={
                "action": "save_draft",
                "caption": "body",
                "tags": "",
                "selected_accounts": str(self.sa.id),
                "scheduled_date": "",
                "scheduled_time": "",
            },
        )
        self.assertIn(resp.status_code, (200, 204, 302))
        post.refresh_from_db()
        self.assertIsNone(post.proposed_publish_at)
        output.refresh_from_db()
        # P2-B48 (JRC-91): the post's date is the content's Target date; the output keeps its own date.
        self.assertEqual(output.publication_timing.at, PROPOSED_LOCAL + timedelta(days=1))

    def _post_with_output_date(self, proposed=PROPOSED_LOCAL):
        post = create_post(
            workspace=self.ws,
            social_account=self.sa,
            caption="body",
            status="draft",
            proposed_publish_at=proposed,
            author=self.user,
        )
        output = post.platform_posts.get()
        output.proposed_publish_at = PROPOSED_LOCAL + timedelta(days=2)
        output.save(update_fields=["proposed_publish_at"])
        return post, output

    def _save_with_panel(self, post, action, panel_time="09:00"):
        return self.client.post(
            self._edit_save_url(post.id),
            data={
                "action": action,
                "caption": "body",
                "tags": "",
                "selected_accounts": str(self.sa.id),
                "scheduled_date": "2027-09-01",
                "scheduled_time": panel_time,
            },
        )

    def test_unchanged_panel_keeps_the_outputs_own_dates(self):
        # P2-B42: the panel is pre-filled with the shared proposal. Saving it untouched must not
        # clear a date moved for one output alone (e.g. Instagram dragged to Friday in the calendar).
        self.ws.approval_workflow_mode = "optional"
        self.ws.save(update_fields=["approval_workflow_mode"])
        for action in ("save_draft", "submit_for_approval"):
            with self.subTest(action=action):
                post, output = self._post_with_output_date()
                resp = self._save_with_panel(post, action)
                self.assertIn(resp.status_code, (200, 204, 302))
                post.refresh_from_db()
                output.refresh_from_db()
                self.assertEqual(post.proposed_publish_at, PROPOSED_LOCAL)
                self.assertEqual(output.proposed_publish_at, PROPOSED_LOCAL + timedelta(days=2))

    def test_panel_shows_minutes_so_stored_seconds_count_as_unchanged(self):
        stored = PROPOSED_LOCAL + timedelta(seconds=30)
        post, output = self._post_with_output_date(proposed=stored)
        resp = self._save_with_panel(post, "save_draft")
        self.assertIn(resp.status_code, (200, 204, 302))
        post.refresh_from_db()
        output.refresh_from_db()
        self.assertEqual(post.proposed_publish_at, stored)
        self.assertEqual(output.proposed_publish_at, PROPOSED_LOCAL + timedelta(days=2))

    def test_changed_panel_changes_the_target_date_and_keeps_the_outputs_own_dates(self):
        # P2-B48 (JRC-91): the panel edits the content's Target date; each output keeps its own date.
        post, output = self._post_with_output_date()
        resp = self._save_with_panel(post, "save_draft", panel_time="10:00")
        self.assertIn(resp.status_code, (200, 204, 302))
        post.refresh_from_db()
        output.refresh_from_db()
        self.assertEqual(post.proposed_publish_at, PROPOSED_LOCAL + timedelta(hours=1))
        self.assertEqual(output.proposed_publish_at, PROPOSED_LOCAL + timedelta(days=2))
        self.assertEqual(output.publication_timing.at, PROPOSED_LOCAL + timedelta(days=2))

    def test_schedule_sets_output_date_and_keeps_target_date(self):
        post = create_post(
            workspace=self.ws,
            social_account=self.sa,
            caption="body",
            status="draft",
            proposed_publish_at=PROPOSED_LOCAL,
            author=self.user,
        )
        resp = self.client.post(
            self._edit_save_url(post.id),
            data={
                "action": "schedule",
                "caption": "body",
                "tags": "",
                "selected_accounts": str(self.sa.id),
                "scheduled_date": "2027-09-01",
                "scheduled_time": "09:00",
            },
        )
        self.assertIn(resp.status_code, (200, 204, 302))
        post.refresh_from_db()
        self.assertEqual(post.proposed_publish_at, PROPOSED_LOCAL)
        self.assertEqual(post.platform_posts.get(status="scheduled").scheduled_at, post.scheduled_at)

    def test_save_draft_on_scheduled_post_leaves_schedule_untouched(self):
        when = timezone.now().astimezone(BERLIN).replace(microsecond=0) + timedelta(days=30)
        post = Post.objects.create(workspace=self.ws, author=self.user, caption="x", scheduled_at=when)
        PlatformPost.objects.create(post=post, social_account=self.sa, status="scheduled", scheduled_at=when)
        resp = self.client.post(
            self._edit_save_url(post.id),
            data={
                "action": "save_draft",
                "caption": "x",
                "tags": "",
                "selected_accounts": str(self.sa.id),
                "scheduled_date": "2027-09-01",
                "scheduled_time": "09:00",
            },
        )
        self.assertIn(resp.status_code, (200, 204, 302))
        post.refresh_from_db()
        # Already-scheduled → the panel is the live schedule, not a proposal.
        self.assertIsNone(post.proposed_publish_at)
        self.assertEqual(post.scheduled_at, when)
        self.assertTrue(post.platform_posts.filter(status="scheduled").exists())

    def test_edit_prefills_proposed_and_sets_flag(self):
        post = create_post(
            workspace=self.ws,
            social_account=self.sa,
            caption="x",
            status="draft",
            proposed_publish_at=PROPOSED_LOCAL,
            author=self.user,
        )
        resp = self.client.get(
            reverse("composer:compose_edit", kwargs={"workspace_id": self.ws.id, "post_id": post.id})
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context["schedule_prefill_is_proposed"])
        self.assertFalse(resp.context["post_is_scheduled"])
        body = resp.content.decode("utf-8")
        self.assertIn('value="2027-09-01"', body)
        self.assertIn("prefillIsProposed = true", body)

    def test_drafts_list_renders_proposed_badge(self):
        post = create_post(
            workspace=self.ws,
            social_account=self.sa,
            caption="x",
            status="draft",
            proposed_publish_at=PROPOSED_LOCAL,
            author=self.user,
        )
        self.assertEqual(post.platform_posts.get().status, "draft")
        resp = self.client.get(reverse("composer:drafts_list", kwargs={"workspace_id": self.ws.id}))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode("utf-8")
        # The proposed-time badge renders with its distinguishing title + accent
        # and the "Proposed Publishing <datetime>" copy.
        self.assertIn('title="Proposed publishing time"', body)
        self.assertIn("Proposed Publishing", body)
        # Rendered in the workspace timezone (Europe/Berlin, UTC+2 on this date),
        # not server/UTC time.
        self.assertIn("Sep 1, 9:00", body)
        self.assertNotIn("Sep 1, 7:00", body)

    def test_submit_for_approval_with_blank_panel_preserves_proposed(self):
        # A proposal set via the API must survive being routed through approval
        # even when the submit POST carries no schedule-panel values.
        # P1-B32: routing through approval needs a mode with a review step.
        self.ws.approval_workflow_mode = "optional"
        self.ws.save(update_fields=["approval_workflow_mode"])
        post = create_post(
            workspace=self.ws,
            social_account=self.sa,
            caption="body",
            status="draft",
            proposed_publish_at=PROPOSED_LOCAL,
            author=self.user,
        )
        resp = self.client.post(
            self._edit_save_url(post.id),
            data={
                "action": "submit_for_approval",
                "caption": "body",
                "tags": "",
                "selected_accounts": str(self.sa.id),
                "scheduled_date": "",
                "scheduled_time": "",
            },
        )
        self.assertIn(resp.status_code, (200, 204, 302))
        post.refresh_from_db()
        self.assertEqual(post.proposed_publish_at, PROPOSED_LOCAL)
        self.assertTrue(post.platform_posts.filter(status="pending_review").exists())

    def test_chip_transition_commits_the_outputs_proposal_and_keeps_target_date(self):
        post = create_post(
            workspace=self.ws,
            social_account=self.sa,
            caption="body",
            status="draft",
            proposed_publish_at=PROPOSED_LOCAL,
            author=self.user,
        )
        pp = post.platform_posts.get()
        pp.proposed_publish_at = PROPOSED_LOCAL + timedelta(days=1)
        pp.save(update_fields=["proposed_publish_at"])
        url = reverse(
            "composer:transition_platform_post",
            kwargs={"workspace_id": self.ws.id, "post_id": post.id, "platform_post_id": pp.id},
        )
        resp = self.client.post(url, data={"target_status": "scheduled"})
        self.assertEqual(resp.status_code, 200)
        post.refresh_from_db()
        self.assertEqual(post.proposed_publish_at, PROPOSED_LOCAL)
        pp.refresh_from_db()
        self.assertEqual(pp.status, "scheduled")
        self.assertEqual(pp.scheduled_at, PROPOSED_LOCAL + timedelta(days=1))
        self.assertEqual(post.scheduled_at, pp.scheduled_at)
        self.assertIsNone(pp.proposed_publish_at)

    def test_chip_cannot_schedule_an_output_without_its_own_date(self):
        post = create_post(workspace=self.ws, social_account=self.sa, caption="body", author=self.user)
        output = post.platform_posts.get()
        Post.objects.filter(pk=post.pk).update(scheduled_at=PROPOSED_LOCAL)
        url = reverse("composer:transition_platform_post", args=[self.ws.pk, post.pk, output.pk])
        response = self.client.post(url, data={"target_status": "scheduled"})
        self.assertEqual(response.status_code, 400)
        output.refresh_from_db()
        self.assertEqual(output.status, PlatformPost.Status.DRAFT)
        self.assertIsNone(output.scheduled_at)

    def test_publisher_uses_the_outputs_own_schedule(self):
        from apps.publisher.engine import PublishEngine

        past = timezone.now() - timedelta(minutes=5)
        post = Post.objects.create(workspace=self.ws, author=self.user, caption="x", scheduled_at=past)
        pp = PlatformPost.objects.create(post=post, social_account=self.sa, status="scheduled", scheduled_at=None)
        self.assertNotIn(pp.id, {output.id for output in PublishEngine()._get_due_platform_posts()})
        PlatformPost.objects.filter(pk=pp.pk).update(scheduled_at=past)
        self.assertIn(pp.id, {output.id for output in PublishEngine()._get_due_platform_posts()})

    # --- Queue actions must ignore the prefilled Schedule-panel date ----------
    # Editing a draft prefills scheduled_date/time from its proposed/scheduled
    # time. The queue actions must NOT treat that date as a slot floor (which
    # bumped posts to next week); "Next Available" and "Prioritise" both use the
    # soonest open slot.

    def _setup_daily_slots_and_queue(self):
        """Give the account a 09:00 slot every day + a queue, so the soonest
        open slot is always within ~1 day — well before any far-future floor."""
        from apps.calendar.models import PostingSlot, Queue

        for day in range(7):
            PostingSlot.objects.create(social_account=self.sa, day_of_week=day, time=time(9, 0))
        return Queue.objects.create(workspace=self.ws, name="Q", social_account=self.sa)

    def test_add_to_queue_ignores_prefilled_schedule_date_as_floor(self):
        self._setup_daily_slots_and_queue()
        floor = timezone.now() + timedelta(days=14)
        local = floor.astimezone(BERLIN)
        post = create_post(
            workspace=self.ws,
            social_account=self.sa,
            caption="body",
            status="draft",
            proposed_publish_at=floor,
            author=self.user,
        )
        resp = self.client.post(
            self._edit_save_url(post.id),
            data={
                "action": "add_to_queue",
                "caption": "body",
                "tags": "",
                "selected_accounts": str(self.sa.id),
                # The real prefilled form submits these (from the proposed time).
                "scheduled_date": local.strftime("%Y-%m-%d"),
                "scheduled_time": local.strftime("%H:%M"),
            },
        )
        self.assertIn(resp.status_code, (200, 204, 302))
        pp = post.platform_posts.get(social_account=self.sa)
        pp.refresh_from_db()
        self.assertIsNotNone(pp.scheduled_at)
        # Soonest 09:00 slot is within ~1 day — NOT floored to +14d.
        self.assertLess(pp.scheduled_at, timezone.now() + timedelta(days=3))

    def test_add_to_queue_priority_ignores_prefilled_schedule_date_as_floor(self):
        self._setup_daily_slots_and_queue()
        floor = timezone.now() + timedelta(days=14)
        local = floor.astimezone(BERLIN)
        post = create_post(
            workspace=self.ws,
            social_account=self.sa,
            caption="body",
            status="draft",
            proposed_publish_at=floor,
            author=self.user,
        )
        resp = self.client.post(
            self._edit_save_url(post.id),
            data={
                "action": "add_to_queue_priority",
                "caption": "body",
                "tags": "",
                "selected_accounts": str(self.sa.id),
                "scheduled_date": local.strftime("%Y-%m-%d"),
                "scheduled_time": local.strftime("%H:%M"),
            },
        )
        self.assertIn(resp.status_code, (200, 204, 302))
        pp = post.platform_posts.get(social_account=self.sa)
        pp.refresh_from_db()
        self.assertIsNotNone(pp.scheduled_at)
        # Prioritise lands on the earliest slot, ignoring the prefilled date.
        self.assertLess(pp.scheduled_at, timezone.now() + timedelta(days=3))

    def test_add_to_queue_new_post_uses_global_next_slot(self):
        # The calendar "+" CTA opens a NEW post with scheduled_date prefilled to
        # the clicked day. After dropping the floor, queueing uses the global
        # next slot and no longer biases toward that day.
        self._setup_daily_slots_and_queue()
        clicked_day = timezone.now() + timedelta(days=10)
        local = clicked_day.astimezone(BERLIN)
        resp = self.client.post(
            self.save_url,
            data={
                "action": "add_to_queue",
                "caption": "body",
                "tags": "",
                "selected_accounts": str(self.sa.id),
                "scheduled_date": local.strftime("%Y-%m-%d"),
                "scheduled_time": local.strftime("%H:%M"),
            },
        )
        self.assertIn(resp.status_code, (200, 204, 302))
        post = self._latest()
        pp = post.platform_posts.get(social_account=self.sa)
        self.assertIsNotNone(pp.scheduled_at)
        self.assertLess(pp.scheduled_at, timezone.now() + timedelta(days=3))
