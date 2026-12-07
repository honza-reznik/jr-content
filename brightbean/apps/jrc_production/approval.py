"""Approval tab of the content detail (F7-B02; per output since P2-B49): what goes out and who decides.

Read-only helpers. Each decision goes through ``services.decide_output`` or
``services.approve_all_outputs``, which authorize on the server.
"""

from django.db import transaction

from apps.approvals.models import ApprovalAction
from apps.composer.managers import is_pending_content
from apps.members.permissions import client_approval_required, decides_for_client, review_available

from .detail_navigation import channel_enabled, selected_output, tab_query
from .output_dates import NO_DATE, PROPOSED, SCHEDULED_MANUALLY, output_date
from .services import (
    approval_revisions,
    approval_thumbnails,
    can_decide,
    lock_review_outputs,
    may_decide_output,
    may_resubmit_output,
)

_WAITING = {"pending_review", "pending_client"}

_STATUS_TEXT = {
    "draft": "Waiting for the editor to submit this format.",
    "pending_review": "The team is reviewing this content.",
    "pending_client": "Waiting for the client's approval.",
    "changes_requested": "Changes were requested. The team is working on them and will send a new version.",
    "rejected": "This content was rejected. The team will rework it.",
    "approved": "Approved.",
    "on_hold": "On hold at the client's request.",
    "scheduled": "Planned for publication.",
    "publishing": "Being published.",
    "failed": "Publishing failed. The team is looking into it.",
    "published": "Published.",
    "partially_published": "Published on some channels.",
}

# Order in which a mixed set of channel statuses is described (the earliest step wins).
_STATUS_ORDER = list(_STATUS_TEXT)

_SCHEDULED_TEXT = {
    NO_DATE: "Choose a publication date.",
    PROPOSED: "Publication date proposed. Schedule this format on its channel and confirm in Publish.",
    SCHEDULED_MANUALLY: "Scheduled manually.",
    "scheduled": _STATUS_TEXT["scheduled"],
}


def post_statuses(post):
    return {pp.status for pp in post.platform_posts.all()}


def is_waiting_for(post, membership):
    """Content that only this client can decide on now (the "Waiting for you" list)."""
    return membership.workspace_role == "client" and any(
        may_decide_output(output, membership, approving=True)
        or may_decide_output(output, membership, requesting_changes=True)
        for output in post.platform_posts.all()
    )


def approves_on_behalf(post, membership, statuses=None):
    """Would this member's approval now be given on behalf of the client (P2-B30, JRC-52)?"""
    statuses = post_statuses(post) if statuses is None else statuses
    return (
        "pending_client" in statuses
        and decides_for_client(membership, "pending_client")
        and can_decide(post, membership, statuses, approving=True)
    )


def status_text(post, membership, statuses, *, scheduled_states):
    """The state of the content (or, with ``statuses`` of one output, of that output) for this member."""
    if approves_on_behalf(post, membership, statuses):
        return "Waiting for the client's approval. You can approve it on behalf of the client."
    if can_decide(post, membership, statuses) or can_decide(post, membership, statuses, requesting_changes=True):
        return "Waiting for your decision."
    if (
        membership.workspace_role == "client"
        and "pending_review" in statuses
        and client_approval_required(post.workspace)
    ):
        return "The team is checking this first. You will be asked to approve after that."
    if statuses == {"draft"} and not review_available(post.workspace):
        return "This workspace does not require approval."
    for status in _STATUS_ORDER:
        if status in statuses:
            if status == "scheduled":
                if len(scheduled_states) == 1:
                    return _SCHEDULED_TEXT[next(iter(scheduled_states))]
                return "Check the publication date and scheduling status of each format."
            return _STATUS_TEXT[status]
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
    "draft": "Draft",
    "pending_review": "Waiting",
    "pending_client": "Waiting",
    "changes_requested": "Changes",
    "rejected": "Rejected",
    "on_hold": "On hold",
    "approved": "Approved",
    "publishing": "Publishing",
    "failed": "Failed",
}


def output_marks(outputs):
    """``{output id: short state}`` for the output tabs of Approval (P2-B49)."""
    return {
        output.pk: output_date(output).label
        if output.status in {"scheduled", "published"}
        else _OUTPUT_MARKS.get(output.status, "")
        for output in outputs
    }


def opening_approval_output(outputs, membership, key):
    """The output Approval opens: the chosen one, else the first waiting for this member, else for anybody."""
    if any(str(output.pk) == key for output in outputs):
        return key
    for test in (
        lambda output: may_decide_output(output, membership, approving=True),
        lambda output: may_decide_output(output, membership, requesting_changes=True),
        lambda output: output.status in _WAITING,
    ):
        found = next((output for output in outputs if test(output)), None)
        if found is not None:
            return str(found.pk)
    return str(outputs[0].pk) if outputs else ""


def _output_panel(post, user, membership, output, return_to, thumbnail, revision, *, pending):
    """Show the media and caption this output uses for publication."""
    from apps.jrc_video.presentation import content_outputs
    from apps.publisher.media import ordered_attachments, publishing_artwork, publishing_attachments
    from providers import is_video_only

    group = None
    attachments, artwork = [], []
    if output.is_manual_output:
        group = content_outputs(post, user, membership, outputs=[output])[0]
        caption = group["caption"]
    else:
        attachments = publishing_attachments(ordered_attachments(post), video_only=is_video_only(output.platform))
        artwork = publishing_artwork(post, output.platform_extra or {})
        caption = output.effective_caption
    statuses = {output.status}
    date = output_date(output)
    can_submit = not pending and may_resubmit_output(output, membership)
    return {
        "output": output,
        "media": group,
        "attachments": attachments,
        "artwork": artwork,
        "caption": caption,
        "caption_url": tab_query("caption", output=output.pk, return_to=return_to),
        "content_url": tab_query("content", output=output.pk, return_to=return_to),
        "channel_disabled": not channel_enabled(output.social_account),
        "thumbnail": thumbnail if output.is_manual_output else None,
        "revision": revision,
        "status_text": status_text(post, membership, statuses, scheduled_states={date.state}),
        "date": date,
        "can_approve": not pending and may_decide_output(output, membership, approving=True),
        "can_request_changes": not pending and may_decide_output(output, membership, requesting_changes=True),
        "can_submit": can_submit,
        "on_behalf": not pending and approves_on_behalf(post, membership, statuses),
    }


@transaction.atomic
def approval_context(post, user, membership, output_key, *, can_view_internal_notes, return_to=""):
    """Everything the Approval tab shows (P2-B49, JRC-89): per output what goes out and its decision, and
    "Approve all" for the outputs waiting for this member's approval."""
    post, outputs = lock_review_outputs(post)
    pending = is_pending_content(post)
    outputs.sort(key=lambda output: output.output_sort_key)
    selected = selected_output(outputs, opening_approval_output(outputs, membership, output_key))
    statuses = {output.status for output in outputs}
    waiting = [output for output in outputs if not pending and may_decide_output(output, membership, approving=True)]
    changes_only = [
        output
        for output in outputs
        if not pending and output not in waiting and may_decide_output(output, membership, requesting_changes=True)
    ]
    thumbnails = approval_thumbnails(outputs)
    revision_targets = [*waiting, selected] if selected in changes_only else waiting
    revisions = approval_revisions(post, revision_targets, thumbnails) if revision_targets else {}
    decision_count = len(waiting) + len(changes_only)
    if decision_count:
        # Per output: a mix (one output sent back, another waiting) still asks this member to decide.
        count = "1 output" if decision_count == 1 else f"{decision_count} outputs"
        if not changes_only and all(approves_on_behalf(post, membership, {output.status}) for output in waiting):
            overall = f"Waiting for the client's approval of {count}. You can approve on behalf of the client."
        else:
            overall = f"Waiting for your decision on {count}."
    else:
        scheduled_states = {output_date(output).state for output in outputs if output.status == "scheduled"}
        overall = status_text(post, membership, statuses, scheduled_states=scheduled_states)
    panel = (
        _output_panel(
            post,
            user,
            membership,
            selected,
            return_to,
            thumbnails.get(selected.pk),
            revisions.get(selected.pk),
            pending=pending,
        )
        if selected
        else None
    )
    return (
        outputs,
        selected,
        {
            "approval_status": overall,
            "approval_panel": panel,
            "approval_waiting": [{"output": output, "revision": revisions[output.pk]} for output in waiting],
            "approval_all_on_behalf": any(approves_on_behalf(post, membership, {output.status}) for output in waiting),
            "approval_latest": _latest_decision(post, can_view_internal_notes),
            "approval_two_stage": client_approval_required(post.workspace),
        },
    )
