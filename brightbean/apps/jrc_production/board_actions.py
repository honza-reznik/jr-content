"""One mutation path for drag, context menu and batch actions."""

import json
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_POST

from apps.composer.managers import pending_content
from apps.composer.models import Post
from apps.composer.services import lock_copies
from apps.jrc_ui.undo import read_undo_token, undo_token
from apps.members.permissions import can_decide_at_step

from .approval import approves_on_behalf
from .board_drop import DROP_STAGES, drop_content, prepare_undo_drop, undo_drop
from .models import PipelineStage
from .services import (
    available_moves,
    can_create_content,
    can_decide,
    content_membership,
    move_alternative,
    move_content,
    move_refusal,
    pipeline_stage,
    require_created,
)
from .trash import TrashReadOnly, manage_trash, trash_content
from .trash_views import restore_trashed, trash_ticket


def can_request_approval(post, membership):
    return (
        can_create_content(membership)
        and (post.author_id == membership.user_id or membership.effective_permissions.get("edit_others_posts", False))
        and (
            PipelineStage.REVIEW in available_moves(post, membership)
            or bool(post.platform_posts.all())
            and {copy.status for copy in post.platform_posts.all()} <= {"pending_review", "pending_client", "approved"}
            and pipeline_stage(post) == PipelineStage.REVIEW
        )
    )


def approval_refusal(post, membership):
    """Why this member can neither approve nor request approval (P2-B23): the first missing step."""
    if pipeline_stage(post) != PipelineStage.REVIEW:
        reason = move_refusal(post, membership, PipelineStage.REVIEW)
        if reason:
            return reason
    return move_refusal(post, membership, PipelineStage.APPROVED) or "You cannot approve this content at this stage."


def _approve_only_refusal(membership, post):
    """ "Approve" (not "request approval") from the board for a member who cannot decide this step."""
    reason = move_refusal(post, membership, PipelineStage.APPROVED)
    if reason:
        return reason
    return (
        "You cannot approve at this step. Use Move to send it for approval instead; "
        "the person who approves this step will decide."
    )


def stage_moves(post, membership):
    """Stages this member may move the content to: the board (drag, menu) and the detail's Stage (P2-B25).

    The moves the service authorizes, plus Approved where the member may only ask for approval (the
    move then sends the content to review). ``board_move`` still checks every move again.
    """
    moves = available_moves(post, membership)
    if PipelineStage.APPROVED not in moves and can_request_approval(post, membership):
        moves.append(PipelineStage.APPROVED)
    return moves


def can_approve_now(post, membership, moves):
    """Moving to Approved approves (rather than asks for approval): the approval comment is offered."""
    return can_decide(post, membership, approving=True) or (
        PipelineStage.REVIEW in moves and can_decide_at_step(membership, "pending_review")
    )


@transaction.atomic
def board_move(post, stage, user, *, expected_stage, scheduled_at=None, comment="", approval_only=False):
    # Refresh and lock before checking the decision step; another approver may have advanced it.
    post = Post.objects.select_for_update(of=("self",)).select_related("workspace").get(pk=post.pk)
    require_created(post)
    membership = content_membership(post.workspace, user)
    if pipeline_stage(post) != expected_stage:
        raise ValidationError("This content changed. Refresh the board and try again.")
    if stage == PipelineStage.APPROVED and not can_decide(post, membership, approving=True):
        if not can_request_approval(post, membership):
            raise PermissionDenied(approval_refusal(post, membership))
        already_waiting = pipeline_stage(post) == PipelineStage.REVIEW
        if PipelineStage.REVIEW in available_moves(post, membership):
            if approval_only and not can_decide_at_step(membership, "pending_review"):
                raise PermissionDenied(_approve_only_refusal(membership, post))
            post = move_content(post, PipelineStage.REVIEW, user, expected_stage=expected_stage)
        if not can_decide(post, membership, approving=True):
            if approval_only:
                raise PermissionDenied(_approve_only_refusal(membership, post))
            if already_waiting:
                return post, "Nothing changed. This content is already waiting for approval."
            return post, "Approval requested. It is waiting for the person who approves this step."
        expected_stage = pipeline_stage(post)
    on_behalf = stage == PipelineStage.APPROVED and approves_on_behalf(post, membership)
    moved = move_content(post, stage, user, expected_stage=expected_stage, scheduled_at=scheduled_at, comment=comment)
    if stage == PipelineStage.APPROVED and pipeline_stage(moved) == PipelineStage.REVIEW:
        return moved, "Approved by the team. It now waits for the client's approval."
    if on_behalf and pipeline_stage(moved) == PipelineStage.APPROVED:
        return moved, "Approved on behalf of the client."
    return moved, f"Content moved to {PipelineStage(pipeline_stage(moved)).label}."


def stage_revision(post):
    last_move = post.jrc_stage_changes.order_by("-created_at", "-id").values_list("pk", flat=True).first()
    return [
        pipeline_stage(post),
        str(last_move) if last_move else None,
        [
            [str(pk), status, updated_at.isoformat()]
            for pk, status, updated_at in post.platform_posts.order_by("pk").values_list("pk", "status", "updated_at")
        ],
    ]


def undo_stage(post, user, token):
    change = read_undo_token("stage", user, token)
    lock_copies([post.pk])
    if change["id"] != str(post.pk) or stage_revision(post) != change["revision"]:
        raise ValidationError("This content has changed since the move. Refresh the page and check its stage.")
    stage = change["from"]
    dates = change["dates"]
    scheduled_at = None
    if stage == PipelineStage.READY:
        if len(dates) != 1 or dates[0] is None:
            raise ValidationError("The outputs had different publication times. Plan them on the Publish tab.")
        scheduled_at = parse_datetime(dates[0])
    moved = move_content(post, stage, user, expected_stage=change["revision"][0], scheduled_at=scheduled_at)
    if scheduled_at and (confirmed := change.get("confirmed_outputs")):
        moved.platform_posts.filter(pk__in=confirmed, scheduled_at=scheduled_at).update(
            manual_schedule_for=scheduled_at
        )
    return f"Content moved back to {PipelineStage(pipeline_stage(moved)).label}."


@login_required
@require_POST
def batch(request):
    try:
        data = json.loads(request.body)
        action = data["action"]
        items = data["items"]
        if (
            action
            not in {"move", "approve", "trash", "restore", "purge", "undo_move", "preview_drop", "drop", "undo_drop"}
            or not isinstance(items, list)
            or not 1 <= len(items) <= 100
        ):
            raise ValueError
        ids = [UUID(item["id"]) for item in items]
        if len(set(ids)) != len(ids):
            raise ValueError
        stage = data.get("stage", "")
        if action == "move" and stage not in PipelineStage.values:
            raise ValueError
        if action in {"preview_drop", "drop"} and stage not in DROP_STAGES:
            raise ValueError
        comment = data.get("comment", "")
        if not isinstance(comment, str) or len(comment) > 5000 or not isinstance(data.get("scheduled_at", ""), str):
            raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError):
        return JsonResponse({"error": "Choose 1–100 distinct items and a valid action."}, status=400)
    results = []
    read_only = 0
    for item, post_id in zip(items, ids, strict=True):
        result = {"id": str(post_id), "ok": False}
        can_offer = False
        try:
            # Each item has its own transaction: a refusal cannot roll back a successful sibling.
            with transaction.atomic():
                if action == "restore" and "token" in item:
                    message = restore_trashed(
                        request.user, item["token"], expected=("content", str(post_id), str(post_id))
                    )
                elif action in {"restore", "purge"}:
                    manage_trash(post_id, request.user, permanently=action == "purge")
                    message = "Permanently deleted." if action == "purge" else "Content restored from Trash."
                else:
                    if action == "undo_drop":
                        change, queues = prepare_undo_drop(post_id, request.user, item.get("token"))
                    post = (
                        Post.objects.exclude(pending_content())
                        .select_for_update(of=("self",))
                        .select_related("workspace")
                        .get(pk=post_id)
                    )
                    membership = content_membership(post.workspace, request.user)
                    previous = pipeline_stage(post)
                    if action == "undo_move":
                        message = undo_stage(post, request.user, item.get("token"))
                    elif action == "undo_drop":
                        message = undo_drop(post, lock_copies([post.pk]), membership, request.user, change, queues)
                    elif previous != item.get("expected_stage"):
                        raise ValidationError("This content changed. Refresh the board and try again.")
                    elif action in {"preview_drop", "drop"}:
                        drop = drop_content(
                            post,
                            lock_copies([post.pk]),
                            membership,
                            request.user,
                            stage,
                            preview=action == "preview_drop",
                            token=item.get("token"),
                        )
                        message = drop.pop("message", "")
                        result.update(drop, changed=action == "drop")
                    elif action == "trash":
                        trashed, clears_date = trash_content(post, request.user)
                        if ticket := trash_ticket("content", trashed, trashed, membership, clears_date=clears_date):
                            result["trash_undo"] = ticket["token"]
                            if clears_date:
                                result["clears_publication_date"] = True
                        message = "Moved to Trash."
                    else:
                        from .views import _publish_at

                        copies = lock_copies([post.pk])
                        previous_revision = stage_revision(post)
                        dates = {copy.scheduled_at for copy in copies} if previous == PipelineStage.READY else set()
                        confirmed_outputs = (
                            [str(copy.pk) for copy in copies if copy.manually_scheduled] if dates else []
                        )
                        scheduled_at = _publish_at(post.workspace, data.get("scheduled_at", ""))
                        target = PipelineStage.APPROVED if action == "approve" else stage
                        try:
                            post, message = board_move(
                                post,
                                target,
                                request.user,
                                expected_stage=previous,
                                scheduled_at=scheduled_at,
                                comment=comment,
                                approval_only=action == "approve",
                            )
                        except PermissionDenied:
                            can_offer = True
                            raise
                        revision = stage_revision(post)
                        result["changed"] = previous_revision != revision
                        if (
                            previous != revision[0]
                            and not move_refusal(post, membership, previous)
                            and (
                                previous != PipelineStage.READY
                                or (len(dates) == 1 and None not in dates and min(dates) > timezone.now())
                            )
                        ):
                            result["undo"] = undo_token(
                                "stage",
                                request.user,
                                {
                                    "id": str(post.pk),
                                    "from": previous,
                                    "revision": revision,
                                    "dates": [value.isoformat() for value in dates],
                                    "confirmed_outputs": confirmed_outputs,
                                },
                            )
                result.update(ok=True, message=message)
        except Post.DoesNotExist:
            result["message"] = "Content not found or no longer available."
        except (PermissionDenied, ValidationError, ValueError) as exc:
            read_only += isinstance(exc, TrashReadOnly)
            # Never disclose titles or bodies for ids outside the user's workspace.
            result["message"] = " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
            if can_offer:
                fresh = Post.objects.filter(pk=post_id).first()
                if (
                    fresh
                    and pipeline_stage(fresh) == previous
                    and (alternative := move_alternative(fresh, membership, target))
                ):
                    result["alternative"] = alternative
        results.append(result)
    return JsonResponse({"results": results}, status=403 if read_only == len(ids) else 200)
