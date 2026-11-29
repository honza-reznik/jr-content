"""Approval tab of the content detail (F7-B02; per output since P2-B49): what goes out and who decides.

Read-only helpers. Every decision goes through ``services.decide_output``, ``services.approve_all_outputs``
or, for the whole content, ``services.move_content`` / ``services.request_content_changes``; all of them
authorize on the server.
"""

from apps.approvals.models import ApprovalAction
from apps.members.permissions import approval_required, client_approval_required, decides_for_client

from .detail_navigation import tab_query
from .services import can_decide, may_decide_output

_WAITING = {"pending_review", "pending_client"}

_STATUS_TEXT = {
    "draft": "This content is not in review yet.",
    "pending_review": "The team is reviewing this content.",
    "pending_client": "Waiting for the client's approval.",
    "changes_requested": "Changes were requested. The team is working on them and will send a new version.",
    "rejected": "This content was rejected. The team will rework it.",
    "approved": "Approved.",
    "on_hold": "On hold at the client's request.",
    "scheduled": "Approved and planned for publication.",
    "publishing": "Approved and being published.",
    "failed": "Approved. Publishing failed; the team is looking into it.",
    "published": "Published.",
    "partially_published": "Published on some channels.",
}

# Order in which a mixed set of channel statuses is described (the earliest step wins).
_STATUS_ORDER = list(_STATUS_TEXT)

# P1-B27: where the mode does not require approval, planned or published content may never have been
# reviewed, so these states must not claim an approval.
_STATUS_TEXT_WITHOUT_REQUIRED_APPROVAL = {
    "scheduled": "Planned for publication.",
    "publishing": "Being published.",
    "failed": "Publishing failed; the team is looking into it.",
}


def post_statuses(post):
    return {pp.status for pp in post.platform_posts.all()}


def is_waiting_for(post, membership):
    """Content that only this client can decide on now (the "Waiting for you" list)."""
    return membership.workspace_role == "client" and can_decide(post, membership)


def approves_on_behalf(post, membership, statuses=None):
    """Would this member's approval now be given on behalf of the client (P2-B30, JRC-52)?"""
    statuses = post_statuses(post) if statuses is None else statuses
    return (
        "pending_client" in statuses
        and decides_for_client(membership, "pending_client")
        and can_decide(post, membership, statuses, approving=True)
    )


def status_text(post, membership, statuses=None):
    """The state of the content (or, with ``statuses`` of one output, of that output) for this member."""
    statuses = post_statuses(post) if statuses is None else statuses
    if approves_on_behalf(post, membership, statuses):
        return "Waiting for the client's approval. You can approve it on behalf of the client."
    if can_decide(post, membership, statuses):
        return "Waiting for your decision."
    if (
        membership.workspace_role == "client"
        and "pending_review" in statuses
        and client_approval_required(post.workspace)
    ):
        return "The team is checking this first. You will be asked to approve after that."
    texts = _STATUS_TEXT
    if not approval_required(post.workspace):
        texts = {**_STATUS_TEXT, **_STATUS_TEXT_WITHOUT_REQUIRED_APPROVAL}
    for status in _STATUS_ORDER:
        if status in statuses:
            return texts[status]
    return ""


def _latest_decision(post, can_view_internal_notes):
    action = (
        ApprovalAction.objects.filter(post=post)
        .exclude(action__in=[ApprovalAction.ActionType.SUBMITTED, ApprovalAction.ActionType.RESUBMITTED])
        .select_related("user", "platform_post__social_account__jrc_channel")
        .order_by("-created_at")
        .first()
    )
    if action is None:
        return None
    return {
        "label": action.get_action_display(),
        # P2-B49: a decision about one output names it.
        "output": action.platform_post.output_title if action.platform_post_id else "",
        "on_behalf": action.on_behalf_of_client,
        "kind": action.action,
        "actor": (action.user.display_name or action.user.email) if action.user else "System",
        "at": action.created_at,
        "note": action.comment if (can_view_internal_notes or action.note_visibility == "external") else "",
    }


# P2-B49: the short state of an output in the Approval output tabs.
_OUTPUT_MARKS = {
    "pending_review": "Waiting",
    "pending_client": "Waiting",
    "changes_requested": "Changes",
    "rejected": "Rejected",
    "on_hold": "On hold",
    "approved": "Approved",
    "scheduled": "Planned",
    "publishing": "Approved",
    "failed": "Approved",
    "published": "Published",
}


def output_marks(outputs):
    """``{output id: short state}`` for the output tabs of Approval (P2-B49)."""
    return {output.pk: _OUTPUT_MARKS.get(output.status, "") for output in outputs}


def opening_approval_output(outputs, membership, key):
    """The output Approval opens: the chosen one, else the first waiting for this member, else for anybody."""
    if any(str(output.pk) == key for output in outputs):
        return key
    for test in (
        lambda output: may_decide_output(output, membership, approving=True),
        lambda output: output.status in _WAITING,
    ):
        found = next((output for output in outputs if test(output)), None)
        if found is not None:
            return str(found.pk)
    return str(outputs[0].pk) if outputs else ""


def _output_panel(post, user, membership, output, return_to):
    """What goes out with this output: the latest video and images in order, thumbnail and caption (JRC-89)."""
    from apps.jrc_thumbnails.services import video_outputs
    from apps.jrc_video.presentation import content_outputs

    group = content_outputs(post, user, membership, outputs=[output], for_content=True)[0]
    for row in group["items"]:
        row["url"] = tab_query("content", output=output.pk, return_to=return_to, item=row["item"].pk)
    statuses = {output.status}
    return {
        "output": output,
        "media": group,
        "caption": group["caption"],
        "caption_url": tab_query("caption", output=output.pk, return_to=return_to),
        "content_url": tab_query("content", output=output.pk, return_to=return_to),
        "has_thumbnail": output in video_outputs(post),
        "status_text": status_text(post, membership, statuses),
        "can_approve": may_decide_output(output, membership, approving=True),
        "can_request_changes": may_decide_output(output, membership),
        "on_behalf": approves_on_behalf(post, membership, statuses),
    }


def approval_context(post, user, membership, outputs, selected, *, can_view_internal_notes, return_to=""):
    """Everything the Approval tab shows (P2-B49, JRC-89): per output what goes out and its decision, and
    "Approve all" for the outputs waiting for this member's approval."""
    statuses = post_statuses(post)
    waiting = [output for output in outputs if may_decide_output(output, membership, approving=True)]
    if waiting:
        # Per output: a mix (one output sent back, another waiting) still asks this member to decide.
        count = f"{len(waiting)} output" if len(waiting) == 1 else f"{len(waiting)} outputs"
        if all(approves_on_behalf(post, membership, {output.status}) for output in waiting):
            overall = f"Waiting for the client's approval of {count}. You can approve on behalf of the client."
        else:
            overall = f"Waiting for your decision on {count}."
    else:
        overall = status_text(post, membership, statuses)
    return {
        "approval_status": overall,
        "approval_panel": _output_panel(post, user, membership, selected, return_to) if selected else None,
        "approval_waiting": waiting,
        "approval_all_on_behalf": any(approves_on_behalf(post, membership, {output.status}) for output in waiting),
        "approval_latest": _latest_decision(post, can_view_internal_notes),
        "approval_two_stage": client_approval_required(post.workspace),
    }
