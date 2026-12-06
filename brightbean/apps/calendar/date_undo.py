"""Restore calendar dates without changing the publication workflow or its permissions."""

from datetime import UTC

from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.composer.models import PlatformPost
from apps.composer.services import sync_post_scheduled_at
from apps.jrc_ui.undo import read_undo_token

from .drag import manual_publication, save_publication_date
from .services import queue_entries_of


def _stamp(value):
    # A fresh change can carry the calendar's time zone while a reloaded row uses UTC.
    return value.astimezone(UTC).isoformat() if value is not None else None


def _datetime(value):
    return parse_datetime(value) if value is not None else None


def date_snapshot(outputs):
    """Snapshot the selected outputs' dates and queue entries."""
    state = {"publications": {}, "outputs": {}, "queue": {}}
    for output in outputs:
        key = str(output.pk)
        if publication := manual_publication(output):
            state["publications"][key] = [
                publication.pk,
                _stamp(publication.published_at),
                _stamp(output.published_at),
                _stamp(output.updated_at),
            ]
        else:
            state["outputs"][key] = [
                _stamp(output.scheduled_at),
                _stamp(output.proposed_publish_at),
                output.status,
                _stamp(output.updated_at),
                output.retry_count,
                _stamp(output.next_retry_at),
                _stamp(output.manual_schedule_for),
            ]
            state["queue"][key] = {
                str(pk): _stamp(assigned)
                for pk, assigned in queue_entries_of(output).values_list("pk", "assigned_slot_datetime")
            }
    return state


def restore_dates(workspace, user, outputs, token):
    undo = read_undo_token("calendar", user, token)
    if (
        undo["workspace"] != str(workspace.pk)
        or set(undo["selected"]) != {str(output.pk) for output in outputs}
        or date_snapshot(outputs) != undo["after"]
    ):
        raise ValidationError("The calendar changed since this move. Refresh it and check the publication dates.")

    before, after = undo["before"], undo["after"]
    now = timezone.now()
    changed_plans = {}
    for output in outputs:
        pk = str(output.pk)
        if pk in before["publications"]:
            _, recorded_at, published_at, _ = before["publications"][pk]
            save_publication_date(output, _datetime(published_at), recorded_at=_datetime(recorded_at))
            continue
        scheduled, proposed, status, _, retry_count, next_retry_at, confirmed_for = before["outputs"][pk]
        previous = _datetime(scheduled)
        if previous and previous <= now and status == PlatformPost.Status.SCHEDULED and not output.is_manual_output:
            raise ValidationError("The previous publication time has passed. Choose a future time in the calendar.")
        PlatformPost.objects.filter(pk=pk).update(
            scheduled_at=previous,
            proposed_publish_at=_datetime(proposed),
            manual_schedule_for=_datetime(confirmed_for),
            retry_count=retry_count,
            next_retry_at=_datetime(next_retry_at),
            updated_at=now,
        )
        if scheduled != after["outputs"][pk][0]:
            changed_plans[output.post_id] = output.post
        entries = queue_entries_of(output)
        for entry, assigned in before["queue"][pk].items():
            if assigned != after["queue"][pk].get(entry):
                entries.filter(pk=entry).update(assigned_slot_datetime=_datetime(assigned))
    for post in changed_plans.values():
        sync_post_scheduled_at(post)
