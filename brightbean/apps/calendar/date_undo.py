"""Restore calendar dates without changing the publication workflow or its permissions."""

from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.composer.models import PlatformPost, Post
from apps.jrc_ui.undo import read_undo_token

from .services import queue_entries_of


def _stamp(value):
    return value.isoformat() if value is not None else None


def _datetime(value):
    return parse_datetime(value) if value is not None else None


def date_snapshot(outputs):
    """A move can update the inherited date for siblings, and the queue entry of a selected output."""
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
                _stamp(output.published_at),
                _stamp(output.updated_at),
            ]
            for output in PlatformPost.objects.filter(post_id__in=parents)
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
    now = timezone.now()
    for output in outputs:
        previous = before["outputs"][str(output.pk)][0]
        if not previous and output.status == PlatformPost.Status.SCHEDULED:
            previous = before["posts"][str(output.post_id)][0]
        if previous and _datetime(previous) <= now and output.status != PlatformPost.Status.PUBLISHED:
            raise ValidationError("The previous publication time has passed. Choose a future time in the calendar.")

    for pk, dates in before["outputs"].items():
        if dates[:2] != after["outputs"][pk][:2] or dates[3] != after["outputs"][pk][3]:
            fields = {
                "scheduled_at": _datetime(dates[0]),
                "proposed_publish_at": _datetime(dates[1]),
                "updated_at": now,
            }
            if dates[2] == PlatformPost.Status.PUBLISHED:
                fields["published_at"] = _datetime(dates[3])
            PlatformPost.objects.filter(pk=pk).update(**fields)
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
