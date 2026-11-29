"""Approval card of the content detail (F7-B02): what is being approved and who decides.

Read-only helpers. Every decision goes through ``services.move_content`` (approve) and
``services.request_content_changes``, which authorize on the server.
"""

from apps.approvals.models import ApprovalAction
from apps.jrc_texts.services import latest_saved_captions
from apps.members.permissions import approval_required, client_approval_required, decides_for_client

from .detail_navigation import tab_query
from .services import can_decide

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


def status_text(post, membership):
    statuses = post_statuses(post)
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


def _caption_summaries(post, outputs, return_to):
    saved = latest_saved_captions([v.pk for v in outputs])
    rows = []
    for variant in outputs:
        version = saved.get(variant.pk)
        text = version.text if version else variant.effective_caption
        rows.append(
            {
                "label": variant.output_title,
                "text": text,
                "number": version.number if version else None,
                "url": tab_query("caption", output=variant.pk, return_to=return_to),
            }
        )
    return rows


def _video_summaries(post, outputs):
    from apps.jrc_video.carousel import items
    from apps.jrc_video.models import VideoVersion
    from apps.jrc_video.version_actions import latest_first

    rows = []
    for output in outputs:
        content = list(items(output))
        if not content:
            rows.append({"label": output.output_title, "kind": "none"})
        for position, item in enumerate(content, 1):
            label = f"{output.output_title} · {position} · {item.get_kind_display()}"
            if item.kind == "image":
                final = item.final_image
                rows.append(
                    {"label": label, "kind": "final" if final else "none", "number": final.number if final else None}
                )
                continue
            video = item.video
            final = video.final_version
            latest = (
                final or latest_first(video.versions.filter(status=VideoVersion.Status.READY), "uploaded_at").first()
            )
            rows.append(
                {
                    "label": label,
                    "kind": "final" if final else ("latest" if latest else "none"),
                    "number": latest.number if latest else None,
                    "duration": _duration(latest) if latest else "",
                    "by": (video.final_by.display_name or video.final_by.email) if video.final_by else "",
                    "at": video.final_at,
                }
            )
    return rows


def _duration(version):
    if not version.duration_s:
        return ""
    return f"{int(version.duration_s // 60)}:{int(version.duration_s % 60):02d}"


def _latest_decision(post, can_view_internal_notes):
    action = (
        ApprovalAction.objects.filter(post=post)
        .exclude(action__in=[ApprovalAction.ActionType.SUBMITTED, ApprovalAction.ActionType.RESUBMITTED])
        .select_related("user")
        .order_by("-created_at")
        .first()
    )
    if action is None:
        return None
    return {
        "label": action.get_action_display(),
        "on_behalf": action.on_behalf_of_client,
        "kind": action.action,
        "actor": (action.user.display_name or action.user.email) if action.user else "System",
        "at": action.created_at,
        "note": action.comment if (can_view_internal_notes or action.note_visibility == "external") else "",
    }


def approval_context(post, membership, outputs, *, can_view_internal_notes, return_to=""):
    """Everything the Approval tab shows: summary of what is approved and the allowed decisions."""
    statuses = post_statuses(post)
    decide = can_decide(post, membership, statuses)
    request_changes = can_decide(post, membership, statuses, requesting_changes=True)
    on_behalf = approves_on_behalf(post, membership, statuses)
    return {
        "approval_captions": _caption_summaries(post, outputs, return_to),
        "approval_videos": _video_summaries(post, outputs),
        "approval_status": status_text(post, membership),
        # P2-B30: an organization owner/admin may approve the client's step for the client, nothing else there.
        "approval_can_decide": decide or on_behalf or request_changes,
        "approval_can_approve": decide or on_behalf,
        "approval_can_request_changes": request_changes,
        "approval_on_behalf": on_behalf,
        "approval_latest": _latest_decision(post, can_view_internal_notes),
        "approval_two_stage": client_approval_required(post.workspace),
    }
