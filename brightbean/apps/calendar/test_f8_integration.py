"""F8 calendar pipeline, enabled-channel and personal waiting queue coverage."""

import re
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.approvals.models import ApprovalAction
from apps.calendar.models import PostingSlot
from apps.calendar.views import _day_view_data, _get_filtered_platform_posts, _get_filtered_posts
from apps.composer.models import PlatformPost
from apps.jrc_channels.services import create_manual_channel, set_channel_enabled
from apps.jrc_production.services import create_content
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.social_accounts.models import SocialAccount
from apps.workspaces.models import Workspace


class F8CalendarIntegrationTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            email="f8-owner@example.test", password="testpass123", tos_accepted_at=timezone.now()
        )
        self.client_user = User.objects.create_user(
            email="f8-client@example.test", password="testpass123", tos_accepted_at=timezone.now()
        )
        self.organization = Organization.objects.create(name="F8 test org")
        self.workspace = Workspace.objects.create(organization=self.organization, name="F8 test client")
        OrgMembership.objects.create(
            user=self.owner, organization=self.organization, org_role=OrgMembership.OrgRole.OWNER
        )
        WorkspaceMembership.objects.create(
            user=self.owner, workspace=self.workspace, workspace_role=WorkspaceMembership.WorkspaceRole.OWNER
        )
        WorkspaceMembership.objects.create(
            user=self.client_user,
            workspace=self.workspace,
            workspace_role=WorkspaceMembership.WorkspaceRole.CLIENT,
        )
        self.enabled_account = create_manual_channel(self.workspace, "instagram", "Enabled IG")
        self.disabled_account = create_manual_channel(self.workspace, "youtube", "Hidden YT")
        set_channel_enabled(self.disabled_account, enabled=False)

    def _content(self, title, status, *, scheduled=False):
        post = create_content(
            self.workspace,
            title,
            self.owner,
            social_account_ids=self.workspace.social_accounts.filter(jrc_channel__is_enabled=True).values_list(
                "pk", flat=True
            ),
        )
        child = post.platform_posts.get(social_account=self.enabled_account)
        child.status = status
        if scheduled:
            child.scheduled_at = timezone.now() + timedelta(days=2)
        child.save(update_fields=["status", "scheduled_at", "updated_at"])
        post.refresh_from_db()
        return post

    def test_calendar_chips_use_pipeline_stage_detail_link_and_enabled_channels(self):
        fixed_now = datetime(2026, 6, 14, 12, 0, tzinfo=ZoneInfo("UTC"))
        with patch("django.utils.timezone.now", return_value=fixed_now):
            post = self._content("Calendar pipeline item", PlatformPost.Status.SCHEDULED, scheduled=True)
            schedule_date = post.platform_posts.get(social_account=self.enabled_account).scheduled_at.date().isoformat()
            PlatformPost.objects.create(
                post=post,
                social_account=self.disabled_account,
                status=PlatformPost.Status.SCHEDULED,
                scheduled_at=timezone.now() + timedelta(days=2),
            )
            unprofiled_account = SocialAccount.objects.create(
                workspace=self.workspace,
                platform="facebook",
                account_platform_id="legacy-unprofiled",
                account_name="Legacy account without channel profile",
                connection_status=SocialAccount.ConnectionStatus.CONNECTED,
            )
            PlatformPost.objects.create(
                post=post,
                social_account=unprofiled_account,
                status=PlatformPost.Status.SCHEDULED,
                scheduled_at=timezone.now() + timedelta(days=2),
            )
            slot_day = post.platform_posts.get(social_account=self.enabled_account).scheduled_at.weekday()
            PostingSlot.objects.create(social_account=self.enabled_account, day_of_week=slot_day, time="09:00")
            PostingSlot.objects.create(social_account=self.disabled_account, day_of_week=slot_day, time="10:00")
            PostingSlot.objects.create(social_account=unprofiled_account, day_of_week=slot_day, time="11:00")
            url = reverse("calendar:calendar", args=[self.workspace.pk])
            self.client.force_login(self.owner)

            detail_url = reverse("jrc_production:content_detail", args=[self.workspace.pk, post.pk])
            for view in ("month", "week", "day", "list"):
                with self.subTest(view=view):
                    response = self.client.get(url, {"mode": "calendar", "view": view, "date": schedule_date})
                    self.assertEqual(response.status_code, 200)
                    self.assertContains(response, "Ready to publish")
                    self.assertContains(response, detail_url)
                    self.assertIn(self.enabled_account, response.context["social_accounts"])
                    self.assertNotIn(self.disabled_account, response.context["social_accounts"])
                    self.assertNotIn(unprofiled_account, response.context["social_accounts"])
                    self.assertNotIn(self.disabled_account, response.context["channels_with_posts"])
                    self.assertNotIn(unprofiled_account, response.context["channels_with_posts"])
                    if view == "month":
                        visible_ids = {
                            pp.social_account_id
                            for week in response.context["calendar_weeks"]
                            for day in week
                            for pp in day["posts"]
                        }
                    elif view == "week":
                        visible_ids = {
                            pp.social_account_id
                            for _, cells in response.context["week_slots"]
                            for cell in cells
                            for pp in cell["posts"]
                        }
                    elif view == "day":
                        visible_ids = {
                            pp.social_account_id for cell in response.context["day_slots"] for pp in cell["posts"]
                        }
                        visible_slot_ids = {
                            slot["account"].pk for cell in response.context["day_slots"] for slot in cell["slots"]
                        }
                        self.assertIn(self.enabled_account.pk, visible_slot_ids)
                        self.assertNotIn(self.disabled_account.pk, visible_slot_ids)
                        self.assertNotIn(unprofiled_account.pk, visible_slot_ids)
                    else:
                        visible_ids = {
                            pp.social_account_id for row in response.context["posts"] for pp in row.platform_posts.all()
                        }
                    self.assertIn(self.enabled_account.pk, visible_ids)
                    self.assertNotIn(self.disabled_account.pk, visible_ids)
                    self.assertNotIn(unprofiled_account.pk, visible_ids)

            filtered = self.client.get(
                url,
                {
                    "mode": "calendar",
                    "view": "list",
                    "date": schedule_date,
                    "channel": str(self.enabled_account.pk),
                },
            )
            self.assertEqual(filtered.status_code, 200)
            self.assertEqual([row.pk for row in filtered.context["posts"]], [post.pk])
            filtered_hidden = self.client.get(
                url,
                {
                    "mode": "calendar",
                    "view": "list",
                    "date": schedule_date,
                    "channel": str(self.disabled_account.pk),
                },
            )
            self.assertEqual(filtered_hidden.status_code, 200)
            self.assertEqual(filtered_hidden.context["posts"], [])

    def test_day_view_slots_at_midnight_and_prague_dst_boundaries(self):
        self.workspace.timezone = "Europe/Prague"
        self.workspace.save(update_fields=["timezone"])
        cases = (
            (date(2026, 10, 25), time(0, 0)),
            (date(2026, 10, 25), time(2, 30)),
            (date(2026, 3, 29), time(3, 30)),
        )
        for target_date, slot_time in cases:
            with self.subTest(target_date=target_date, slot_time=slot_time):
                PostingSlot.objects.create(
                    social_account=self.enabled_account,
                    day_of_week=target_date.weekday(),
                    time=slot_time,
                )
                context = {"display_timezone": "Europe/Prague"}
                fixed_now = datetime(2026, 1, 1, 12, 0, tzinfo=ZoneInfo("UTC"))
                with patch("django.utils.timezone.now", return_value=fixed_now):
                    _day_view_data(RequestFactory().get("/"), self.workspace, target_date, context)
                cells = {cell["hour"]: cell for cell in context["day_slots"]}
                slots = cells[slot_time.hour]["slots"]
                self.assertEqual(len(slots), 1)
                self.assertEqual(slots[0]["time_label"], slot_time.strftime("%H:%M"))
                self.assertEqual(slots[0]["compose_date"], target_date.isoformat())
                self.assertEqual(slots[0]["compose_time"], slot_time.strftime("%H:%M"))

    def test_mobile_agenda_keeps_all_posts_and_filters_in_full_and_partial_views(self):
        scheduled_at = datetime(2026, 11, 6, 12, 0, tzinfo=ZoneInfo("UTC"))
        posts = [self._content(f"Agenda item {index}", PlatformPost.Status.SCHEDULED) for index in range(5)]
        PlatformPost.objects.filter(post__in=posts).update(scheduled_at=scheduled_at)
        PlatformPost.objects.create(
            post=posts[0],
            social_account=self.disabled_account,
            status=PlatformPost.Status.SCHEDULED,
            scheduled_at=scheduled_at,
        )
        url = reverse("calendar:calendar", args=[self.workspace.pk])
        for user in (self.owner, self.client_user):
            self.client.force_login(user)
            for view in ("month", "week"):
                for headers in ({}, {"HTTP_HX_REQUEST": "true"}):
                    with self.subTest(user=user.pk, view=view, headers=headers):
                        params = {"mode": "calendar", "view": view, "date": "2026-11-06"}
                        response = self.client.get(url, params, **headers)
                        self.assertEqual(response.status_code, 200)
                        days = response.context["mobile_calendar_days"]
                        if view == "month":
                            # P1-B31: only the days of the shown month, every one of them.
                            self.assertEqual([day["date"] for day in days], [date(2026, 11, d) for d in range(1, 31)])
                        else:
                            self.assertEqual(len(days) % 7, 0)
                            self.assertEqual({day["date"].weekday() for day in days}, set(range(7)))
                        rows = [row for day in days for row in day["all_posts"]]
                        self.assertEqual({row.post_id for row in rows}, {post.pk for post in posts})
                        self.assertEqual(len(rows), 5)
                        self.assertContains(
                            response,
                            '<section class="calendar-mobile-agenda" role="region" aria-label="Calendar by day">',
                        )
                        hidden = self.client.get(url, {**params, "channel": str(self.disabled_account.pk)}, **headers)
                        self.assertFalse(any(day["all_posts"] for day in hidden.context["mobile_calendar_days"]))

    def test_mobile_month_agenda_leaves_out_days_of_neighbouring_months(self):
        # P1-B31: 2026-11-01 is a Sunday, so the grid starts on Monday 2026-10-26.
        self.client.force_login(self.owner)
        url = reverse("calendar:calendar", args=[self.workspace.pk])
        response = self.client.get(url, {"mode": "calendar", "view": "month", "date": "2026-11-06"})
        grid_days = [day for week in response.context["calendar_weeks"] for day in week]
        self.assertTrue(any(not day["is_current_month"] for day in grid_days))
        mobile = {day["date"] for day in response.context["mobile_calendar_days"]}
        self.assertEqual(mobile, {day["date"] for day in grid_days if day["is_current_month"]})
        self.assertNotContains(response, 'data-agenda-date="2026-10-26"')
        self.assertContains(response, 'data-agenda-date="2026-11-01"')
        # The desktop grid still shows the neighbouring days, dimmed.
        self.assertContains(response, 'data-date="2026-10-26"')
        self.assertContains(response, "other-month")

    def test_add_links_have_accessible_names_in_every_calendar_view(self):
        PostingSlot.objects.create(social_account=self.enabled_account, day_of_week=4, time=time(9, 30))
        self.client.force_login(self.owner)
        url = reverse("calendar:calendar", args=[self.workspace.pk])
        for view in ("month", "week", "day"):
            with self.subTest(view=view):
                response = self.client.get(url, {"mode": "calendar", "view": view, "date": "2099-01-02"})
                html = response.content.decode()
                links = re.findall(r"<a\b[^>]*class=\"[^\"]*(?:cal-add-btn|calendar-slot-add)[^\"]*\"[^>]*>", html)
                self.assertTrue(links)
                for link in links:
                    self.assertRegex(link, r'aria-label="[^"]+"')

    def test_calendar_toolbar_is_sticky_on_desktop_and_filters_wrap_on_phones(self):
        css = (Path(__file__).parent / "static/calendar/layout.css").read_text()
        self.assertRegex(
            css,
            r"min-width: 768px\)\s*\{\s*\.calendar-layout \{ --calendar-toolbar-top: var\(--jrc-notices-offset, -16px\); \}"
            r"\s*\.calendar-toolbar \{[^}]*position: sticky; top: var\(--calendar-toolbar-top\);",
        )
        self.assertRegex(
            css,
            r"min-width: 1024px\)\s*\{\s*\.calendar-layout \{ --calendar-toolbar-top: var\(--jrc-notices-offset, -24px\); \}",
        )
        self.assertRegex(
            css,
            r"\.calendar-week-heading \{[^}]*position: sticky; "
            r"top: calc\(var\(--calendar-toolbar-top\) \+ var\(--calendar-toolbar-height, 0px\)\);",
        )
        self.assertRegex(
            css, r"max-width: 767px\)\s*\{[^}]*\.cal-filters-scroll,\s*\.publish-list-filters \{[^}]*flex-wrap: wrap;"
        )
        self.client.force_login(self.owner)
        url = reverse("calendar:calendar", args=[self.workspace.pk])
        for mode in ("calendar", "list"):
            response = self.client.get(url, {"mode": mode})
            self.assertContains(response, "calendar-toolbar" if mode == "calendar" else "publish-list-filters")

    def test_mobile_week_agenda_keeps_slot_compose_timezone_and_empty_days(self):
        self.workspace.timezone = "Europe/Prague"
        self.workspace.save(update_fields=["timezone"])
        PostingSlot.objects.create(social_account=self.enabled_account, day_of_week=4, time=time(9, 30))
        self.client.force_login(self.owner)
        response = self.client.get(
            reverse("calendar:calendar", args=[self.workspace.pk]),
            {"mode": "calendar", "view": "week", "date": "2026-11-06", "tz": "UTC", "_switch_mode": "1"},
            HTTP_HX_REQUEST="true",
        )
        self.assertEqual(response.status_code, 200)
        days = response.context["mobile_calendar_days"]
        self.assertEqual(len(days), 7)
        self.assertEqual([day["date"].weekday() for day in days], list(range(7)))
        self.assertEqual(days[4]["compose_date"], "2026-11-06")
        self.assertEqual(days[4]["compose_time"], "10:00")
        slots = days[4]["slots"]
        self.assertEqual(len(slots), 1)
        self.assertEqual(slots[0]["time_label"], "08:30")
        self.assertEqual(slots[0]["compose_date"], "2026-11-06")
        self.assertEqual(slots[0]["compose_time"], "09:30")

    def test_waiting_for_me_is_workspace_and_role_scoped(self):
        self._content("Team review item", PlatformPost.Status.PENDING_REVIEW)
        client_changes = self._content("Client change item", PlatformPost.Status.CHANGES_REQUESTED)
        self._content("Client approval item", PlatformPost.Status.PENDING_CLIENT)
        disabled_waiting = self._content("Disabled channel approval item", PlatformPost.Status.DRAFT)
        PlatformPost.objects.create(
            post=disabled_waiting,
            social_account=self.disabled_account,
            status=PlatformPost.Status.PENDING_CLIENT,
        )
        other_org = Organization.objects.create(name="F8 second org")
        other_workspace = Workspace.objects.create(organization=other_org, name="F8 second client")
        WorkspaceMembership.objects.create(
            user=self.owner,
            workspace=other_workspace,
            workspace_role=WorkspaceMembership.WorkspaceRole.OWNER,
        )
        other_account = create_manual_channel(other_workspace, "instagram", "Other workspace IG")
        foreign_post = create_content(
            other_workspace,
            "Foreign review item must stay hidden",
            self.owner,
            social_account_ids=other_workspace.social_accounts.filter(jrc_channel__is_enabled=True).values_list(
                "pk", flat=True
            ),
        )
        foreign_child = foreign_post.platform_posts.get(social_account=other_account)
        foreign_child.status = PlatformPost.Status.PENDING_REVIEW
        foreign_child.save(update_fields=["status", "updated_at"])
        ApprovalAction.objects.create(
            post=client_changes,
            user=self.client_user,
            action=ApprovalAction.ActionType.CHANGES_REQUESTED,
            comment="Private client text is never rendered here.",
            actor_role=WorkspaceMembership.WorkspaceRole.CLIENT,
            note_visibility="external",
        )

        url = reverse("calendar:calendar", args=[self.workspace.pk])
        self.client.force_login(self.owner)
        owner_response = self.client.get(url, {"mode": "calendar"})
        self.assertContains(owner_response, "Team review item")
        self.assertContains(owner_response, "Client change item")
        self.assertNotContains(owner_response, "Foreign review item must stay hidden")
        self.assertNotContains(owner_response, "Client approval item")
        self.assertNotContains(owner_response, "Private client text")

        self.client.force_login(self.client_user)
        client_response = self.client.get(url, {"mode": "calendar"})
        self.assertContains(client_response, "Client approval item")
        self.assertNotContains(client_response, "Team review item")
        self.assertNotContains(client_response, "Client change item")
        self.assertNotContains(client_response, "Disabled channel approval item")
        self.assertNotContains(client_response, "Foreign review item must stay hidden")

    def test_calendar_stage_queries_eager_load_production_for_list_and_chips(self):
        for index in range(3):
            self._content(f"Draft pipeline item {index}", PlatformPost.Status.DRAFT)
        request = RequestFactory().get("/", {"mode": "calendar"})

        posts = list(_get_filtered_posts(self.workspace, request))
        self.assertEqual(len(posts), 3)
        self.assertTrue(all("jrc_production" in post._state.fields_cache for post in posts))

        platform_posts = list(_get_filtered_platform_posts(self.workspace, request))
        self.assertEqual(len(platform_posts), 3)
        self.assertTrue(all("jrc_production" in pp.post._state.fields_cache for pp in platform_posts))
