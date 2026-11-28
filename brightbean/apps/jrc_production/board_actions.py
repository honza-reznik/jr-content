"""One mutation path for drag, context menu and batch actions."""

import json
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.http import require_POST

from apps.composer.models import Post
from apps.members.permissions import can_decide_at_step

from .approval import approves_on_behalf
from .models import PipelineStage
from .services import (
    available_moves,
    can_create_content,
    can_decide,
    content_membership,
    move_content,
    move_refusal,
    pipeline_stage,
)
from .trash import TrashReadOnly, manage_trash, trash_content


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


@login_required
@require_POST
def batch(request):
    try:
        data = json.loads(request.body)
        action = data["action"]
        items = data["items"]
        if (
            action not in {"move", "approve", "trash", "restore", "purge"}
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
        comment = data.get("comment", "")
        if not isinstance(comment, str) or len(comment) > 5000 or not isinstance(data.get("scheduled_at", ""), str):
            raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError):
        return JsonResponse({"error": "Choose 1–100 distinct items and a valid action."}, status=400)
    results = []
    read_only = 0
    for item, post_id in zip(items, ids, strict=True):
        result = {"id": str(post_id), "ok": False}
        try:
            # Each item has its own transaction: a refusal cannot roll back a successful sibling.
            with transaction.atomic():
                if action in {"restore", "purge"}:
                    manage_trash(post_id, request.user, permanently=action == "purge")
                    message = (
                        "Permanently deleted." if action == "purge" else "Restored without a publication schedule."
                    )
                else:
                    post = Post.objects.select_for_update(of=("self",)).select_related("workspace").get(pk=post_id)
                    content_membership(post.workspace, request.user)
                    if pipeline_stage(post) != item.get("expected_stage"):
                        raise ValidationError("This content changed. Refresh the board and try again.")
                    if action == "trash":
                        trash_content(post, request.user)
                        message = "Moved to Trash."
                    else:
                        from .views import _publish_at

                        scheduled_at = _publish_at(post.workspace, data.get("scheduled_at", ""))
                        post, message = board_move(
                            post,
                            PipelineStage.APPROVED if action == "approve" else stage,
                            request.user,
                            expected_stage=item.get("expected_stage"),
                            scheduled_at=scheduled_at,
                            comment=comment,
                            approval_only=action == "approve",
                        )
                result.update(ok=True, message=message)
        except Post.DoesNotExist:
            result["message"] = "Content not found or no longer available."
        except (PermissionDenied, ValidationError, ValueError) as exc:
            read_only += isinstance(exc, TrashReadOnly)
            # Never disclose titles or bodies for ids outside the user's workspace.
            result["message"] = " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
        results.append(result)
    return JsonResponse({"results": results}, status=403 if read_only == len(ids) else 200)
