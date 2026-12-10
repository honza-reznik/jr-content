"""Who may move a channel copy on the calendar (P1-B34).

One rule for the chip offered as draggable and for the drop endpoint (``reschedule_post``), so the
calendar never offers a drag the server refuses.
"""

from datetime import UTC, datetime

from django.db.models import Case, When
from django.db.models.functions import Coalesce

from apps.composer.managers import is_pending_content
from apps.composer.models import PlatformPost
from apps.composer.output_formats import is_custom_format
from apps.jrc_production.detail_navigation import channel_enabled
from apps.members.permissions import (
    can_change_dates,
    can_schedule,
    can_unschedule,
    content_delete_blocker,
    is_client,
    is_planned,
)

# Statuses a calendar drop promotes to ``scheduled`` (implicit schedule / retry) rather than merely
# re-timing; that promotion also has to pass the approval workflow.
IMPLICIT_SCHEDULE_STATUSES = ("draft", "failed")


def drop_refusal(pp, membership, *, date_only=False):
    """Check date-change rights or validate an authorized legacy schedule/retry.

    The calendar changes dates without releasing an output. An explicit schedule/retry
    action uses the approval gate. Its endpoint checks planning rights and publication requirements.
    """
    if is_pending_content(pp.post):
        return 404, "Output not found."
    changes_existing = pp.publication_timing.at is not None and pp.status != PlatformPost.Status.FAILED
    if (date_only or changes_existing) and not can_change_dates(membership, pp.post, output=True):
        return 403, "You do not have permission to change this output's publication date."
    if not pp.is_reschedulable and not (date_only and manual_publication(pp)):
        return 400, "Post cannot be rescheduled in its current status."
    if date_only:
        if not channel_enabled(pp.social_account, require_profile=True):
            return 400, "Choose an output on an enabled channel."
        if is_client(membership) and not calendar_output_date(pp):
            return 400, "This output does not have a publication date yet."
        return None
    permissions = membership.effective_permissions if membership else {}
    if pp.post.author_id != getattr(membership, "user_id", None) and not permissions.get("edit_others_posts", False):
        return 403, "Permission denied."
    if pp.status in IMPLICIT_SCHEDULE_STATUSES and pp.can_transition_to("scheduled"):
        from apps.composer.services import require_release_allowed

        try:
            require_release_allowed(membership.workspace, pp.status, membership)
        except ValueError as exc:
            return 400, str(exc)
    return None


PUBLISHED_FUTURE_REFUSAL = "A published output's date can only be corrected to a past date or time."


def manual_publication(output):
    """Only an output recorded as manually published can have its actual date corrected.

    Calendar rows include channel-less ideas (a stand-in without workflow fields), which are never published.
    """
    if getattr(output, "status", None) == PlatformPost.Status.PUBLISHED:
        return getattr(output, "jrc_publication", None)
    return None


def calendar_output_date(output):
    publication = manual_publication(output)
    if publication:
        return publication.published_at
    if output.status == PlatformPost.Status.PUBLISHED and output.published_at:
        return output.published_at
    return output.publication_timing.at


def save_publication_date(output, published_at, *, recorded_at):
    publication = manual_publication(output)
    publication.published_at = recorded_at
    publication.save(update_fields=["published_at"])
    output.published_at = published_at
    output.save(update_fields=["published_at", "updated_at"])


def date_target_refusal(outputs, target, now, tz):
    """One time rule for every calendar or detail date change (P2-B45).

    A planned output moves only into the future. A published output's date records when it went out,
    so it can only be corrected to a moment that has already happened. A selection mixing both kinds
    therefore has no valid time and is refused as a whole. A whole-day drop can rule out invalid
    dates before resolving its inherited time.
    """
    local_time = target.astimezone(tz) if isinstance(target, datetime) else None
    target_day = local_time.date() if local_time is not None else target
    today = now.astimezone(tz).date()
    if target_day > today or (local_time is not None and target > now):
        if any(manual_publication(output) for output in outputs):
            return PUBLISHED_FUTURE_REFUSAL
        return None
    if local_time is None and target_day == today:
        return None  # The time within today still has to be resolved.
    if all(manual_publication(output) for output in outputs):
        return None
    if target_day < today:
        return f"Can't move to {target_day:%Y-%m-%d} – the date is in the past."
    return f"Can't move to {local_time:%Y-%m-%d %H:%M} – the time is in the past."


def output_date_expression():
    """The planning date stored on the output."""
    return Coalesce("scheduled_at", "proposed_publish_at")


def calendar_output_date_expression():
    return Coalesce(
        Case(
            When(
                status=PlatformPost.Status.PUBLISHED,
                then=Coalesce("jrc_publication__published_at", "published_at"),
            )
        ),
        output_date_expression(),
    )


def output_trash_refusal(output, membership):
    if output.status in PlatformPost.PROTECTED_STATUSES:
        return "A published or publishing output cannot be moved to Trash."
    return content_delete_blocker(membership, output.post, [output], move_to_trash=True)


def may_edit_bulk_output(output, membership):
    permissions = membership.effective_permissions if membership else {}
    return permissions.get("create_posts", False) and (
        output.post.author_id == membership.user_id or permissions.get("edit_others_posts", False)
    )


def can_bulk_draft(output, membership):
    return (
        output.can_transition_to("draft")
        and may_edit_bulk_output(output, membership)
        and (not is_planned(output) or can_unschedule(membership, output.post))
    )


def promotes_to_scheduled(output):
    """The Publish action either promotes an eligible output or retimes a scheduled one."""
    return (
        output.status not in PlatformPost.PROTECTED_STATUSES
        and output.status != PlatformPost.Status.SCHEDULED
        and output.can_transition_to("scheduled")
    )


def can_bulk_publish(output, membership):
    return (
        not is_custom_format(output.output_format)
        and (output.status == PlatformPost.Status.SCHEDULED or promotes_to_scheduled(output))
        and can_schedule(membership)
        and may_edit_bulk_output(output, membership)
        and (output.publication_timing.at is None or can_change_dates(membership, output.post, output=True))
    )


def date_revision(output):
    """Compare the date and state the user saw when opening the form."""
    at = calendar_output_date(output)
    original = calendar_date_revision(at)
    recorded = output.manual_schedule_recorded_at if output.manually_scheduled else None
    return f"{output.status}|{output.publication_timing.proposed}|{original}|{recorded or ''}"


def calendar_date_revision(at):
    """Serialize an output instant exactly as the calendar drag endpoint compares it."""
    return at.astimezone(UTC).isoformat() if at else ""


def is_clearable_date_proposal(output):
    """Only uncommitted proposals can be removed with the date editor."""
    return (
        output.publication_timing.proposed
        and output.status != PlatformPost.Status.SCHEDULED
        and output.status not in PlatformPost.PROTECTED_STATUSES
    )


def change_output_date(output, membership, new_dt, *, proposal_only=False, undated=False, revision=None):
    """Update an existing date from Publish, with the same rights as a drop."""
    from zoneinfo import ZoneInfo

    from django.core.exceptions import PermissionDenied, ValidationError
    from django.db import transaction
    from django.utils import timezone

    from apps.composer.services import lock_copies

    with transaction.atomic():
        copies = lock_copies([output.post_id])
        locked = next((copy for copy in copies if copy.pk == output.pk), None)
        if locked is None:
            raise ValidationError("This output is no longer available. Refresh and try again.")
        if refusal := drop_refusal(locked, membership, date_only=True):
            status, message = refusal
            raise (PermissionDenied if status == 403 else ValidationError)(message)
        publication = manual_publication(locked)
        if (
            (revision is not None and revision != date_revision(locked))
            or bool(calendar_output_date(locked)) == undated
            or (proposal_only and (publication or not locked.publication_timing.proposed))
        ):
            raise ValidationError("This output's publication date changed. Refresh and try again.")
        if new_dt is None and not is_clearable_date_proposal(locked):
            raise ValidationError("Only a proposed date can be cleared.")
        if new_dt is not None and (
            refusal := date_target_refusal(
                [locked], new_dt, timezone.now(), ZoneInfo(locked.post.workspace.effective_timezone)
            )
        ):
            raise ValidationError(refusal)
        change_output_dates([locked], new_dt)


def change_output_dates(outputs, new_dt):
    change_output_dates_to((output, new_dt) for output in outputs)


def change_output_dates_to(changes):
    """Change locked outputs only. A proposed date does not queue publication.

    P2-B48 (JRC-91, JRC-85): every output keeps its own date, also when all outputs of a content move
    together.
    """
    from apps.composer.services import sync_post_scheduled_at

    from .services import queue_entries_of

    changed_plans = {}
    for output, new_dt in changes:
        if manual_publication(output):
            save_publication_date(output, new_dt, recorded_at=new_dt)
            continue
        committed = output.scheduled_at is not None or output.status == PlatformPost.Status.SCHEDULED
        fields = ["scheduled_at", "proposed_publish_at", "updated_at"]
        if committed:
            if new_dt != output.scheduled_at:
                output.manual_schedule_for = None
                fields.append("manual_schedule_for")
            output.scheduled_at = new_dt
            queue_entries_of(output).update(assigned_slot_datetime=new_dt)
            changed_plans[output.post_id] = output.post
        output.proposed_publish_at = None if committed else new_dt
        if output.status == PlatformPost.Status.FAILED:
            output.next_retry_at = None
            output.retry_count = 0
            fields += ["next_retry_at", "retry_count"]
        output.save(update_fields=fields)
    for post in changed_plans.values():
        sync_post_scheduled_at(post)
