"""Confirmed board drops and Undo for publication changes."""

import hashlib
import json

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.calendar.models import Queue, QueueEntry
from apps.calendar.services import _lock_channel, _occupied_datetimes, queue_entries_of
from apps.composer.models import PlatformPost
from apps.composer.services import sync_post_scheduled_at
from apps.jrc_ui.undo import read_undo_token, undo_token
from apps.members.permissions import can_change_dates, can_publish_directly, can_unschedule, is_client

from .models import ManualPublication, PipelineStage, PostProduction
from .services import (
    _WAITING_FOR_APPROVAL,
    _record_stage,
    approval_revisions,
    approval_thumbnails,
    approve_all_outputs,
    manual_publication_refusal,
    mark_published_manually,
    may_decide_output,
    move_content,
    pipeline_stage,
    script_drop_refusal,
)

DROP_STAGES = {PipelineStage.SCRIPT, PipelineStage.PUBLISHED, PipelineStage.READY}


def _stamp(value):
    return value.isoformat() if value is not None else None


def _datetime(value):
    return parse_datetime(value) if value is not None else None


def _publication_state(post, outputs):
    return {
        "stage": pipeline_stage(post),
        "last_move": str(post.jrc_stage_changes.order_by("-created_at", "-pk").values_list("pk", flat=True).first()),
        "updated_at": _stamp(post.updated_at),
        "production_stage": PostProduction.objects.filter(post=post).values_list("stage", flat=True).first(),
        "outputs": {
            str(output.pk): {
                "status": output.status,
                "scheduled_at": _stamp(output.scheduled_at),
                "proposed_publish_at": _stamp(output.proposed_publish_at),
                "manual_schedule_for": _stamp(output.manual_schedule_for),
                "published_at": _stamp(output.published_at),
                "updated_at": _stamp(output.updated_at),
                "publication": [
                    publication.pk,
                    _stamp(publication.published_at),
                    publication.post_url,
                ]
                if (publication := getattr(output, "jrc_publication", None))
                else None,
                "queue": [
                    [str(pk), str(queue), str(copy) if copy else None, position, _stamp(assigned), _stamp(created)]
                    for pk, queue, copy, position, assigned, created in queue_entries_of(output)
                    .order_by("pk")
                    .values_list(
                        "pk", "queue_id", "platform_post_id", "position", "assigned_slot_datetime", "created_at"
                    )
                ],
            }
            for output in outputs
        },
    }


def _signature(post, stage, state):
    revision = json.dumps(state, sort_keys=True, cls=DjangoJSONEncoder)
    return [str(post.pk), stage, hashlib.sha256(revision.encode()).hexdigest()]


def _targets(post, outputs, membership, stage):
    if stage == PipelineStage.SCRIPT:
        if reason := script_drop_refusal(post, membership):
            raise PermissionDenied(reason)
        return [output for output in outputs if output.publication_timing.at or output.status == "scheduled"]
    if stage == PipelineStage.READY:
        waiting = [output for output in outputs if output.status in _WAITING_FOR_APPROVAL]
        if not waiting:
            raise ValidationError("No outputs are waiting for approval.")
        if any(not may_decide_output(output, membership, approving=True) for output in waiting):
            raise PermissionDenied("You do not have permission to approve every output at its current review step.")
        return waiting
    if not can_publish_directly(membership):
        raise PermissionDenied("You do not have permission to mark content as published.")
    unpublished = [output for output in outputs if output.status != PlatformPost.Status.PUBLISHED]
    if not unpublished:
        raise ValidationError("Add a channel first." if not outputs else "All outputs are already published.")
    for output in unpublished:
        if reason := manual_publication_refusal(output, membership):
            raise ValidationError(f"{output.output_title}: {reason}")
    return unpublished


def drop_content(post, outputs, membership, user, stage, *, preview, token):
    targets = _targets(post, outputs, membership, stage)
    approval = stage == PipelineStage.READY
    state = (
        approval_revisions(post, targets, approval_thumbnails(targets))
        if approval
        else _publication_state(post, outputs)
    )
    if approval:
        state = {str(key): value for key, value in state.items()}
    signature = _signature(post, stage, state)
    if preview:
        return {"drop_token": undo_token("board.confirm", user, signature), "count": len(targets)}
    if read_undo_token("board.confirm", user, token) != signature:
        raise ValidationError("This content changed. Refresh the board and try the drop again.")

    previous = pipeline_stage(post)
    if approval:
        approved = approve_all_outputs(post, user, expected=state)
        message = (
            "Approved by the team. Some outputs are now waiting for client approval."
            if approved.filter(status="pending_client").exists()
            else "Approved all outputs waiting for approval."
        )
        return {"message": message}

    if stage == PipelineStage.SCRIPT:
        move_content(post, stage, user, expected_stage=previous, script_drop=True)
        message = "Content moved to Script."
    else:
        for output in targets:
            mark_published_manually(post, output.pk, user)
        message = "Marked as published."
    post.refresh_from_db()
    after = _publication_state(post, post.platform_posts.order_by("pk"))
    return {
        "message": message,
        "drop_undo": undo_token(
            "board.drop", user, {"stage": stage, "before": state, "after": _signature(post, stage, after)}
        ),
    }


def prepare_undo_drop(post_id, user, token):
    change = read_undo_token("board.drop", user, token)
    if str(post_id) != change["after"][0]:
        raise ValidationError("This Undo belongs to a different content item.")
    queue_ids = {row[1] for output in change["before"]["outputs"].values() for row in output["queue"]}
    if not queue_ids:
        return change, {}

    # Queue scheduling locks channels before content and outputs. Take the same locks in that order.
    queues = Queue.objects.filter(pk__in=queue_ids)
    _lock_channel(*queues)
    return change, {
        str(queue.pk): queue
        for queue in queues.select_related("social_account").order_by("pk").select_for_update(of=("self",))
    }


def _restore_queue_entries(rows, slots, outputs, queues):
    if slots.keys() - queues.keys():
        raise ValidationError("A previous publication queue is no longer available.")
    output_ids = [output.pk for output in outputs]
    for queue_id, dates in slots.items():
        queue = queues[queue_id]
        if dates and dates & _occupied_datetimes(queue.social_account, exclude_pp_ids=output_ids):
            raise ValidationError(f"A previous publication time on {queue.display_name} is now occupied.")
    created_at = {row.pk: row.created_at for row in rows}
    QueueEntry.objects.bulk_create(rows)
    for pk, stamp in created_at.items():
        QueueEntry.objects.filter(pk=pk).update(created_at=stamp)


def undo_drop(post, outputs, membership, user, change, queues):
    stage, before = change["stage"], change["before"]
    after = _publication_state(post, outputs)
    if _signature(post, stage, after) != change["after"]:
        raise ValidationError("This content changed since the move. Refresh the board and check its stage.")
    if stage == PipelineStage.PUBLISHED and not can_publish_directly(membership):
        raise PermissionDenied("You do not have permission to undo marking content as published.")
    if stage == PipelineStage.SCRIPT:
        permissions = membership.effective_permissions
        if (
            not permissions.get("move_stage", False)
            or not (permissions.get("create_posts", False) or is_client(membership))
            or (post.author_id != user.pk and not permissions.get("edit_others_posts", False))
        ):
            raise PermissionDenied("You do not have permission to move this content.")
        original_outputs = before["outputs"].values()
        if any(row["scheduled_at"] or row["status"] == "scheduled" for row in original_outputs) and not can_unschedule(
            membership, post
        ):
            raise PermissionDenied("You do not have permission to restore this publication plan.")
        if any(row["scheduled_at"] or row["proposed_publish_at"] for row in original_outputs) and not can_change_dates(
            membership, post, output=True
        ):
            raise PermissionDenied("You do not have permission to restore these publication dates.")

    queue_rows = []
    queue_slots = {}
    changes = []
    now = timezone.now()
    for output in outputs:
        key = str(output.pk)
        original, current = before["outputs"][key], after["outputs"][key]
        if original == current:
            continue
        scheduled_at = _datetime(original["scheduled_at"])
        if original["status"] == "scheduled" and not output.is_manual_output and scheduled_at and scheduled_at <= now:
            raise ValidationError("The previous automatic publication time has passed.")
        changes.append((output, original, current, scheduled_at))
        active_entries = {row[0] for row in current["queue"]}
        for pk, queue, copy, position, assigned, created in original["queue"]:
            if pk not in active_entries:
                assigned_at = _datetime(assigned)
                slots = queue_slots.setdefault(queue, set())
                if slot := scheduled_at or assigned_at:
                    slots.add(slot)
                queue_rows.append(
                    QueueEntry(
                        pk=pk,
                        post=post,
                        queue_id=queue,
                        platform_post_id=copy,
                        position=position,
                        assigned_slot_datetime=assigned_at,
                        created_at=_datetime(created),
                    )
                )

    if queue_rows:
        _restore_queue_entries(queue_rows, queue_slots, outputs, queues)
    for output, original, current, scheduled_at in changes:
        if original["publication"] is None and current["publication"]:
            ManualPublication.objects.filter(pk=current["publication"][0], platform_post=output).delete()
        PlatformPost.objects.filter(pk=output.pk).update(
            status=original["status"],
            scheduled_at=scheduled_at,
            published_at=_datetime(original["published_at"]),
            proposed_publish_at=_datetime(original["proposed_publish_at"]),
            manual_schedule_for=_datetime(original["manual_schedule_for"]),
            updated_at=now,
        )

    if stage == PipelineStage.SCRIPT:
        if before["production_stage"] is None:
            PostProduction.objects.filter(post=post).delete()
        else:
            PostProduction.objects.filter(post=post).update(
                stage=before["production_stage"],
                stage_changed_at=now,
                stage_changed_by=user,
            )
    sync_post_scheduled_at(post)
    _record_stage(post, after["stage"], user)
    return f"Content moved back to {PipelineStage(pipeline_stage(post)).label}."
