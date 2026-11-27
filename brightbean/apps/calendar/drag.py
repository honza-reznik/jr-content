"""Who may move a channel copy on the calendar (P1-B34).

One rule for the chip offered as draggable and for the drop endpoint (``reschedule_post``), so the
calendar never offers a drag the server refuses.
"""

from django.db.models import Case, F, When
from django.db.models.functions import Coalesce

from apps.composer.models import PlatformPost
from apps.members.permissions import can_schedule, content_delete_blocker

# Statuses a calendar drop promotes to ``scheduled`` (implicit schedule / retry) rather than merely
# re-timing; that promotion also has to pass the approval workflow.
IMPLICIT_SCHEDULE_STATUSES = ("draft", "failed")


def drop_refusal(pp, membership, *, date_only=False):
    """Check editing and planning rights for a drag or the older schedule/retry action.

    The calendar changes dates without releasing an output. An explicit schedule/retry
    action uses the approval gate and the endpoint also checks publication requirements.
    """
    if not pp.is_reschedulable:
        return 400, "Post cannot be rescheduled in its current status."
    if date_only and not getattr(getattr(pp.social_account, "jrc_channel", None), "is_enabled", False):
        return 400, "Choose an output on an enabled channel."
    permissions = membership.effective_permissions if membership else {}
    if pp.post.author_id != getattr(membership, "user_id", None) and not permissions.get("edit_others_posts", False):
        return 403, "Permission denied."
    if not can_schedule(membership):
        if date_only:
            return 403, "You do not have permission to change this output's publication date."
        return 403, "You do not have permission to schedule this post."
    if not date_only and pp.status in IMPLICIT_SCHEDULE_STATUSES and pp.can_transition_to("scheduled"):
        from apps.composer.services import require_release_allowed

        try:
            require_release_allowed(membership.workspace, pp.status)
        except ValueError as exc:
            return 400, str(exc)
    return None


def output_date_expression():
    """A chip shows its own date first, with the inherited dates as a fallback."""
    return Coalesce(
        "scheduled_at",
        "proposed_publish_at",
        "post__scheduled_at",
        Case(When(status=PlatformPost.Status.DRAFT, then=F("post__proposed_publish_at"))),
    )


def output_trash_refusal(output, membership):
    if output.status in PlatformPost.PROTECTED_STATUSES:
        return "A published or publishing output cannot be moved to Trash."
    return content_delete_blocker(membership, output.post, [output])


def change_output_proposal(output, membership, new_dt):
    """Update an existing proposal from Publish, with the same rights as a drop."""
    from django.core.exceptions import PermissionDenied, ValidationError
    from django.db import transaction

    from apps.composer.services import lock_copies

    with transaction.atomic():
        copies = lock_copies([output.post_id], [output.pk])
        if not copies or copies[0].scheduled_at or not copies[0].proposed_publish_at:
            raise ValidationError("This output's proposed date changed. Refresh and try again.")
        locked = copies[0]
        if refusal := drop_refusal(locked, membership, date_only=True):
            status, message = refusal
            raise (PermissionDenied if status == 403 else ValidationError)(message)
        change_output_dates([locked], new_dt)


def change_output_dates(outputs, new_dt):
    """Change locked outputs only. A proposed date does not queue publication."""
    from apps.composer.services import sync_post_scheduled_at

    from .services import queue_entries_of

    by_parent = {}
    for output in outputs:
        by_parent.setdefault(output.post_id, []).append(output)
    for siblings in by_parent.values():
        post = siblings[0].post
        committed = [pp for pp in siblings if pp.scheduled_at or pp.status == PlatformPost.Status.SCHEDULED]
        if committed:
            # The parent date is also a cache of its earliest scheduled output. Before it changes,
            # preserve an inherited date for outputs the user is leaving in place.
            inherited = (
                post.platform_posts.exclude(pk__in=[pp.pk for pp in siblings])
                .filter(scheduled_at__isnull=True, proposed_publish_at__isnull=True)
                .annotate(calendar_date=output_date_expression())
                .exclude(calendar_date__isnull=True)
            )
            for sibling in inherited:
                if sibling.status == PlatformPost.Status.SCHEDULED:
                    sibling.scheduled_at = sibling.calendar_date
                    sibling.save(update_fields=["scheduled_at"])
                else:
                    sibling.proposed_publish_at = sibling.calendar_date
                    sibling.save(update_fields=["proposed_publish_at"])
        for output in siblings:
            if output in committed:
                output.scheduled_at = new_dt
                output.save(update_fields=["scheduled_at", "updated_at"])
                queue_entries_of(output).update(assigned_slot_datetime=new_dt)
            else:
                output.proposed_publish_at = new_dt
                output.save(update_fields=["proposed_publish_at", "updated_at"])
        if committed:
            sync_post_scheduled_at(post)
