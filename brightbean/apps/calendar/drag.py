"""Who may move a channel copy on the calendar (P1-B34).

One rule for the chip offered as draggable and for the drop endpoint (``reschedule_post``), so the
calendar never offers a drag the server refuses.
"""

from django.db.models import Case, F, Q, When
from django.db.models.functions import Coalesce

from apps.composer.models import PlatformPost
from apps.members.permissions import can_schedule, can_unschedule, content_delete_blocker, is_planned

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
        Case(When(~Q(status__in=PlatformPost.PROTECTED_STATUSES), then=F("post__proposed_publish_at"))),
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
        (output.status == PlatformPost.Status.SCHEDULED or promotes_to_scheduled(output))
        and can_schedule(membership)
        and may_edit_bulk_output(output, membership)
    )


def change_output_proposal(output, membership, new_dt):
    """Update an existing proposal from Publish, with the same rights as a drop."""
    from django.core.exceptions import PermissionDenied, ValidationError
    from django.db import transaction

    from apps.composer.services import lock_copies

    with transaction.atomic():
        copies = lock_copies([output.post_id], [output.pk])
        if not copies or not copies[0].publication_timing.proposed:
            raise ValidationError("This output's proposed date changed. Refresh and try again.")
        locked = copies[0]
        if refusal := drop_refusal(locked, membership, date_only=True):
            status, message = refusal
            raise (PermissionDenied if status == 403 else ValidationError)(message)
        change_output_dates([locked], new_dt)


def change_output_dates(outputs, new_dt):
    """Change locked outputs only. A proposed date does not queue publication."""
    from apps.composer.services import clear_output_proposals, set_post_proposal, sync_post_scheduled_at

    from .services import queue_entries_of

    by_parent = {}
    for output in outputs:
        by_parent.setdefault(output.post_id, []).append(output)
    for siblings in by_parent.values():
        post = siblings[0].post
        committed = {pp.pk for pp in siblings if pp.scheduled_at or pp.status == PlatformPost.Status.SCHEDULED}
        others = post.platform_posts.exclude(pk__in=[pp.pk for pp in siblings])
        all_selected = not others.exists()
        if committed:
            # The parent date is also a cache of its earliest scheduled output. Before it changes,
            # preserve an inherited date for outputs the user is leaving in place.
            inherited = (
                others.filter(scheduled_at__isnull=True)
                .filter(Q(proposed_publish_at__isnull=True) | Q(status=PlatformPost.Status.SCHEDULED))
                .annotate(calendar_date=output_date_expression())
                .exclude(calendar_date__isnull=True)
            )
            for sibling in inherited:
                if sibling.status == PlatformPost.Status.SCHEDULED:
                    sibling.scheduled_at = post.scheduled_at or sibling.calendar_date
                    sibling.proposed_publish_at = None
                    sibling.save(update_fields=["scheduled_at", "proposed_publish_at"])
                else:
                    sibling.proposed_publish_at = sibling.calendar_date
                    sibling.save(update_fields=["proposed_publish_at"])
        for output in siblings:
            if output.pk in committed:
                output.scheduled_at = new_dt
                queue_entries_of(output).update(assigned_slot_datetime=new_dt)
            output.proposed_publish_at = None if all_selected or output.pk in committed else new_dt
            fields = ["scheduled_at", "proposed_publish_at", "updated_at"]
            if output.status == PlatformPost.Status.FAILED:
                output.next_retry_at = None
                output.retry_count = 0
                fields += ["next_retry_at", "retry_count"]
            output.save(update_fields=fields)
        if committed:
            # Syncing the parent to its earliest scheduled output also clears the content's proposal.
            sync_post_scheduled_at(post)
            if all_selected:
                # Outputs in Trash may still carry their own dates; once restored they follow the content.
                clear_output_proposals(post)
        elif all_selected:
            post.scheduled_at = None
            set_post_proposal(post, new_dt)
            post.save(update_fields=["scheduled_at", "proposed_publish_at", "updated_at"])
