"""Shared workspace permission checks."""

from django.core.exceptions import PermissionDenied


def require_authored_content(permissions, user_id, author_id):
    """Editing/deleting requires create rights and ownership or edit-others rights."""
    if not permissions.get("create_posts", False) or (
        author_id != user_id and not permissions.get("edit_others_posts", False)
    ):
        raise PermissionDenied("You cannot change this content.")


def _active_workspace_member(membership):
    user = getattr(membership, "user", None)
    workspace = getattr(membership, "workspace", None)
    return user is not None and user.is_active and workspace is not None and not workspace.is_archived


def is_client(membership):
    """Whether the member uses the built-in client role."""
    return membership.custom_role_id is None and membership.workspace_role == "client"


def can_schedule(membership):
    """Allow scheduling or immediate publication on every path, including REST and MCP.

    The one planning right is the ``publish_directly`` permission of the member's role; a viewer never
    plans. P2-B49 (JRC-78): the built-in client role holds it as well, so the client plans like the
    team (before, the client role was refused here by name). The approval workflow decides whether the
    output itself may go out (``release_blocker``). A date-only calendar or detail edit uses
    ``can_change_dates``.
    """
    if not _active_workspace_member(membership) or getattr(membership, "workspace_role", None) == "viewer":
        return False
    return bool(membership.effective_permissions.get("publish_directly", False))


def can_manage_queues(membership):
    """Publishing queues configure a whole channel's schedule."""
    return can_schedule(membership) and membership.effective_permissions.get("manage_social_accounts", False)


def can_change_dates(membership, post, *, output=False):
    """Check the date grant and authorship. Team output edits also need planning rights."""
    if not _active_workspace_member(membership) or membership.workspace.pk != post.workspace_id:
        return False
    if membership.workspace_role == "viewer":
        return False
    permissions = membership.effective_permissions
    if output and membership.workspace_role != "client" and not can_schedule(membership):
        return False
    return permissions.get("change_dates", False) and (
        is_client(membership) or membership.user_id == post.author_id or permissions.get("edit_others_posts", False)
    )


def require_output_date_change(membership, output, new_date):
    """A scheduling action may set the first date. Re-timing an output also needs the date grant."""
    current = output.publication_timing.at
    if current is not None and current != new_date and not can_change_dates(membership, output.post, output=True):
        raise PermissionDenied("You cannot change this output's publication date.")


def is_planned(platform_post):
    """Is this channel copy in the plan: scheduled to go out, or carrying a planned time (P1-B36)?

    A failed copy is not: its time is the past attempt and it goes nowhere until somebody retries it
    (which is planning again). Published and publishing copies never go back to a draft.
    """
    if platform_post.status in ("failed", "published", "publishing"):
        return False
    return platform_post.status == "scheduled" or platform_post.scheduled_at is not None


def can_unschedule(membership, post):
    """Who may take planned content (``is_planned``) out of the plan: back to a draft, its planned time dropped (P1-B36).

    Taking content out of the plan changes the plan just as planning it does, so it needs the one
    planning right ``can_schedule``; and it changes that content, so also the right to edit it (own
    content with ``create_posts``, anybody else's with ``edit_others_posts``,
    ``require_authored_content``). The one rule for every such path: calendar bulk Draft, the
    composer chip back to Draft, removing a post from a queue, the JR board moving planned content
    back to a production stage, REST ``/cancel`` and MCP ``cancel_post``. ``membership`` may be an API
    key's membership (its ``user`` is the key's issuer).
    """
    if not can_schedule(membership):
        return False
    user = getattr(membership, "user", None)
    try:
        require_authored_content(membership.effective_permissions, getattr(user, "pk", None), post.author_id)
    except PermissionDenied:
        return False
    return True


def can_view_trash(membership):
    return bool(membership and membership.user.is_active and not membership.workspace.is_archived)


def _can_change_trash(membership, post, permission):
    if not can_view_trash(membership) or membership.workspace_role == "viewer":
        return False
    if post is not None and membership.workspace.pk != post.workspace_id:
        return False
    permissions = membership.effective_permissions
    return bool(permissions.get(permission, False)) and (
        membership.workspace_role == "client"
        or post is None
        or post.author_id == membership.user_id
        or permissions.get("edit_others_posts", False)
    )


def can_manage_trash(membership, post=None, *, permanently=False):
    """Whether a member can restore or purge this post or items belonging to it."""
    return _can_change_trash(membership, post, "purge_trash" if permanently else "restore_from_trash")


def can_move_to_trash(post, membership):
    """With no post, check if the workspace offers the action before an item is selected."""
    return _can_change_trash(membership, post, "move_to_trash")


def content_delete_blocker(membership, post, copies, *, move_to_trash=False, require_edit=False):
    """Why this member may not delete ``copies`` (channel copies of ``post``, or all of them with the content), or "".

    A reversible move uses the Trash permission. Legacy composer channel removal
    still requires the right to edit the content. Both take a planned copy out of
    the plan, which requires ``can_unschedule``, just like moving it back to Draft.
    """
    if not membership:
        return "You cannot delete this content."
    if move_to_trash and not can_move_to_trash(post, membership):
        return "You cannot delete this content."
    if require_edit or not move_to_trash:
        if membership.workspace_role in {"client", "viewer"}:
            return "You cannot delete this content."
        user = getattr(membership, "user", None)
        try:
            require_authored_content(membership.effective_permissions, getattr(user, "pk", None), post.author_id)
        except PermissionDenied:
            return "You cannot delete this content."
    if any(is_planned(pp) for pp in copies) and not can_unschedule(membership, post):
        return (
            "This content is planned. Only someone who can schedule content may delete it, because deleting "
            "takes it out of the plan."
        )
    return ""


# REST ``/cancel`` and MCP ``cancel_post`` refusal (P1-B37): name both rights ``can_unschedule`` needs.
UNSCHEDULE_REFUSAL = (
    "Permission denied: taking content out of the plan needs publish_directly and the right to edit this post "
    "(create_posts, plus edit_others_posts for another author's post)."
)


def can_publish_directly(membership):
    """Whether this workspace member may mark content as published and download the final files.

    This uses the effective ``mark_published`` grant. Scheduling and bypassing approval use
    the separate ``publish_directly`` grant.
    """
    return bool(
        _active_workspace_member(membership)
        and membership.workspace_role != "viewer"
        and membership.effective_permissions.get("mark_published", False)
    )


# P1-B27: the approval workflow mode of a workspace (``Workspace.ApprovalWorkflowMode``) is read only here.
# ``can_decide_at_step`` says who decides a review step; ``release_blocker`` says what must happen before
# a channel copy may go out: be scheduled or published (any path: JR detail/board, composer, calendar,
# CSV import, REST, MCP) or have its final files downloaded. The texts explaining a disabled action come
# from the same rule, so the page never promises something the server refuses.
APPROVAL_REQUIRED_MODES = frozenset({"required_internal", "required_internal_and_client"})
TWO_STAGE_MODE = "required_internal_and_client"

_RELEASE_BLOCKED_BY_STATUS = {
    "pending_review": "It is waiting for a review decision.",
    "pending_client": "It is waiting for the client's approval.",
    "changes_requested": "Changes were requested. Move the content back to Editing and finish them first.",
    "rejected": "It was rejected. Move the content back to Editing and rework it first.",
    "on_hold": "It is on hold at the client's request.",
}


def approval_required(workspace):
    """Must every channel copy be approved before it goes out ("Internal review required" and the two-stage mode)?

    "No approvals" and "Optional approvals" let anyone with publishing rights schedule or publish a
    draft directly; in "Optional" a review is offered but not required.
    """
    return workspace.approval_workflow_mode in APPROVAL_REQUIRED_MODES


def review_available(workspace):
    """Is there a review step at all? Not in "No approvals" (PM decision 6. 11., P1-B32).

    The one source for offering and accepting a submission to review: the board and JR detail
    (``available_moves``, also behind REST/MCP stage), the composer buttons and the approval
    services every submission goes through. "Optional approvals" keeps the voluntary review.
    """
    return workspace.approval_workflow_mode != "none"


def edit_returns_to_review(workspace):
    """Does editing approved content send it back to review (upstream "Option A")? (P1-B34)

    Only where the mode requires approval: there an edit would otherwise go out unreviewed. In
    "No approvals" there is no review step at all and in "Optional approvals" a draft may go out
    without one, so an edit keeps the content approved instead of making it wait for a decision
    nobody has to take. The single rule for every place that reverts on an edit (composer save,
    autosave, media add/upload/remove).
    """
    return approval_required(workspace)


def client_approval_required(workspace):
    """Two-stage mode: the team approves first, then the client signs off."""
    return workspace.approval_workflow_mode == TWO_STAGE_MODE


def approval_requirement_text(workspace):
    """What approval this workspace needs before content goes out, for hints; empty when none is needed."""
    if client_approval_required(workspace):
        return "approval by the team and then the client"
    if approval_required(workspace):
        return "approval by the team"
    return ""


def release_blocker(workspace, status, membership=None):
    """Why a channel copy in ``status`` may not go out yet because of the approval workflow, or "".

    "Go out" means being scheduled, published (also marked as published manually) or having its
    final video and thumbnail downloaded. Copies that already went out (scheduled, publishing,
    published, failed) and approved copies are never blocked by the workflow; a draft only when the
    mode requires approval and the acting ``membership`` may not publish directly. P2-B49 (JRC-78):
    the member's effective ``publish_directly`` grant lets a draft go out without approval. Copies
    in review, sent back, rejected or on hold stay where they are for everybody: the
    review decides them (or the team takes them back to Editing). Other conditions (publishing rights,
    caption, final video, channel kind) are checked by the caller.
    """
    if status == "draft":
        if approval_required(workspace) and not can_schedule(membership):
            return f"It needs {approval_requirement_text(workspace)} first."
        return ""
    return _RELEASE_BLOCKED_BY_STATUS.get(status, "")


def can_release(workspace, status, membership=None):
    return not release_blocker(workspace, status, membership)


def approves_for_client(membership):
    """May this person approve the client's step in the client's place (P2-B30, JRC-52, P-024)?

    Only the owner and the admins of the organization (their workspace access is an
    ``OrgAccessMembership``); their approval is recorded "on behalf of the client". Nobody else,
    whatever their workspace role or custom permissions.
    """
    return bool(getattr(membership, "is_org_access", False))


def can_decide_at_step(membership, step, *, approving=False, requesting_changes=False):
    """Who may decide (approve / request changes / reject) on a copy waiting in ``step`` (P1-B25).

    The single rule behind every decision path: upstream approvals (single, bundled, bulk, chip),
    the JR board/detail, REST and MCP. The workflow side is determined by the built-in role, never
    by custom permission grants: a viewer never decides, a client only at the client step of the
    two-stage workflow (team first, then client); the team decides every other review step. Copies
    left in ``pending_client`` after a switch to a single-stage mode stay decidable by the team.
    ``approving``: the decision is an approval; at the client step an organization owner/admin may
    then approve on behalf of the client (``approves_for_client``, P2-B30). Requesting changes and
    rejecting there stay the client's.
    """
    if not membership or not membership.user.is_active or membership.workspace.is_archived:
        return False
    permission = "request_changes" if requesting_changes else "approve_posts"
    if membership.workspace_role == "viewer" or not membership.effective_permissions.get(permission, False):
        return False
    two_stage = client_approval_required(membership.workspace)
    if membership.workspace_role == "client":
        return two_stage and step == "pending_client"
    if two_stage:
        if step == "pending_client":
            return approving and approves_for_client(membership)
        return step == "pending_review"
    return step in {"draft", "pending_review", "pending_client", "rejected", "changes_requested"}


def decides_for_client(membership, step):
    """Is a decision of ``membership`` at ``step`` taken on behalf of the client (recorded so, P2-B30)?"""
    return (
        step == "pending_client"
        and membership is not None
        and membership.workspace_role != "client"
        and client_approval_required(membership.workspace)
    )


def can_comment(membership):
    """Active clients and content collaborators may comment; viewers only read."""
    return bool(
        membership
        and membership.user.is_active
        and not membership.workspace.is_archived
        and membership.workspace_role != "viewer"
        and (
            membership.workspace_role == "client"
            or membership.effective_permissions.get("create_posts", False)
            or membership.effective_permissions.get("approve_posts", False)
        )
    )


def can_moderate_comments(membership):
    """Only team approvers may resolve threads or delete someone else's comment."""
    return bool(
        can_comment(membership)
        and membership.workspace_role != "client"
        and membership.effective_permissions.get("approve_posts", False)
    )
