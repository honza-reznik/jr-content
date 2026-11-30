"""Restore calendar dates without changing the publication workflow or its permissions."""

from datetime import UTC

from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.composer.models import PlatformPost, Post
from apps.jrc_ui.undo import read_undo_token

from .drag import manual_publication, save_publication_date
from .services import queue_entries_of


def _stamp(value):
    # A fresh change can carry the calendar's time zone while a reloaded row uses UTC.
    return value.astimezone(UTC).isoformat() if value is not None else None


def _datetime(value):
    return parse_datetime(value) if value is not None else None


def date_snapshot(outputs):
    """Snapshot either actual publications or the plan, including inherited dates and queue entries."""
    if all(manual_publication(output) for output in outputs):
        return {
            "publications": {
                str(output.pk): [
                    output.jrc_publication.pk,
                    _stamp(output.jrc_publication.published_at),
                    _stamp(output.published_at),
                    _stamp(output.updated_at),
                ]
                for output in outputs
            },
        }

    parents = {output.post_id for output in outputs}
    return {
        "posts": {
            str(post.pk): [_stamp(post.scheduled_at), _stamp(post.proposed_publish_at)]
            for post in Post.objects.filter(pk__in=parents)
        },
        "outputs": {
            str(output.pk): [
                _stamp(output.scheduled_at),
                _stamp(output.proposed_publish_at),
                output.status,
                _stamp(output.updated_at),
            ]
            # Outputs in Trash too: moving every active output also clears their proposals.
            for output in PlatformPost.all_objects.filter(post_id__in=parents)
        },
        "queue": {
            str(output.pk): {
                str(pk): _stamp(assigned)
                for pk, assigned in queue_entries_of(output).values_list("pk", "assigned_slot_datetime")
            }
            for output in outputs
        },
    }


def restore_dates(workspace, user, outputs, token):
    undo = read_undo_token("calendar", user, token)
    if (
        undo["workspace"] != str(workspace.pk)
        or set(undo["selected"]) != {str(output.pk) for output in outputs}
        or date_snapshot(outputs) != undo["after"]
    ):
        raise ValidationError("The calendar changed since this move. Refresh it and check the publication dates.")

    before, after = undo["before"], undo["after"]
    if "publications" in before:
        for output in outputs:
            pk = str(output.pk)
            _, recorded_at, published_at, _ = before["publications"][pk]
            if before["publications"][pk][1:3] != after["publications"][pk][1:3]:
                save_publication_date(output, _datetime(published_at), recorded_at=_datetime(recorded_at))
        return

    now = timezone.now()
    for output in outputs:
        previous = before["outputs"][str(output.pk)][0]
        if not previous and output.status == PlatformPost.Status.SCHEDULED:
            previous = before["posts"][str(output.post_id)][0]
        if previous and _datetime(previous) <= now:
            raise ValidationError("The previous publication time has passed. Choose a future time in the calendar.")

    for pk, dates in before["outputs"].items():
        if dates[:2] != after["outputs"][pk][:2]:
            PlatformPost.all_objects.filter(pk=pk).update(
                scheduled_at=_datetime(dates[0]), proposed_publish_at=_datetime(dates[1]), updated_at=now
            )
    for pk, dates in before["posts"].items():
        if dates != after["posts"][pk]:
            Post.objects.filter(pk=pk).update(
                scheduled_at=_datetime(dates[0]), proposed_publish_at=_datetime(dates[1]), updated_at=now
            )
    for output in outputs:
        pk = str(output.pk)
        entries = queue_entries_of(output)
        for entry, assigned in before["queue"][pk].items():
            if assigned != after["queue"][pk].get(entry):
                entries.filter(pk=entry).update(assigned_slot_datetime=_datetime(assigned))
