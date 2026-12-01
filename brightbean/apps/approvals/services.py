"""Approval workflow business logic.

Editorial status now lives on ``PlatformPost`` so every social account flows
through the workflow independently. The functions in this module accept either
a ``Post`` (apply the action to *all* eligible children — the historical
"bundled" behaviour) or a single ``PlatformPost`` (per-account decision).

For the bundled case the resulting :class:`ApprovalAction` row stores
``platform_post=None``; for per-account decisions ``platform_post`` is set so
the audit trail remembers exactly which target was acted on.
"""

import logging

from django.core.exceptions import PermissionDenied
from django.db import transaction

from apps.composer.models import PlatformPost, Post
from apps.members.access import effective_workspace_membership
from apps.members.models import WorkspaceMembership
from apps.members.permissions import (
    can_decide_at_step,
    client_approval_required,
    decides_for_client,
    review_available,
)
from apps.notifications.audience import (
    active_memberships,
    content_label,
    content_path,
    decides_at_step,
    team_members,
)
from apps.notifications.engine import notify
from apps.notifications.models import EventType

from .models import ApprovalAction, ApprovalReminder

logger = logging.getLogger(__name__)

# States a decision may start from; who may decide in which state is ``can_decide_at_step``.
_APPROVE_FROM = {"pending_review", "pending_client", "draft", "rejected", "changes_requested"}
_DECIDE_FROM = {"pending_review", "pending_client"}


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _resolve_targets(target, *, eligible_from_states=None):
    """Normalise *target* into ``(post, [platform_posts], is_bundled)``.

    ``target`` may be a :class:`Post` (returns every child whose current state
    is in ``eligible_from_states``, or all children if not specified), a
    :class:`PlatformPost` (returns just that one) or a non-empty list of
    platform posts of one post (returns those, P2-B49). Eligibility filtering keeps
    bundled actions from blowing up on already-published or already-approved
    siblings.
    """
    bundled = isinstance(target, Post)
    if bundled:
        post_id = target.pk
    elif isinstance(target, PlatformPost):
        post_id = target.post_id
        targets = [target]
    elif isinstance(target, (list, tuple)) and target and all(isinstance(pp, PlatformPost) for pp in target):
        # Approve all records decisions per output and sends one notification.
        if len({pp.post_id for pp in target}) != 1:
            raise TypeError("All platform posts of one decision must belong to the same post.")
        post_id = target[0].post_id
        targets = list(target)
    else:
        raise TypeError(f"Expected Post, PlatformPost or a list of platform posts, got {type(target).__name__}")

    from apps.jrc_production.services import require_created

    post = Post.objects.select_for_update(of=("self",)).get(pk=post_id)
    require_created(post)
    if not bundled:
        return post, targets, False
    children = list(post.platform_posts.select_related("social_account"))
    if eligible_from_states is not None:
        children = [pp for pp in children if pp.status in eligible_from_states]
    return post, children, True


def _decision_targets(target, user, workspace, *, eligible_from_states, approving=False, requesting_changes=False):
    """Authorize every selected object before the first transition (also bulk).

    Returns ``(post, targets, bundled, membership)``; ``membership`` is the effective one
    (``apps.members.access``), so an organization owner/admin decides with owner rights and, when
    ``approving``, also at the client step on behalf of the client (P2-B30).
    """
    post, targets, bundled = _resolve_targets(target, eligible_from_states=eligible_from_states)
    membership = effective_workspace_membership(user, workspace)
    if post.workspace_id != workspace.pk or not membership:
        raise PermissionDenied("You cannot decide on this content.")
    if not membership.user.is_active or workspace.is_archived or membership.workspace_role == "viewer":
        raise PermissionDenied("You cannot decide on this content.")
    permission = "request_changes" if requesting_changes else "approve_posts"
    if not membership.effective_permissions.get(permission, False):
        raise PermissionDenied("Approval permission required.")
    # Re-read under the row lock: the decision is authorized against the state it will change.
    # By primary key, the order every copy-state writer and the publisher lock copies in (P1-B37).
    locked = (
        PlatformPost.objects.select_for_update(of=("self",)).filter(pk__in=[pp.pk for pp in targets]).order_by("pk")
    )
    targets = [pp for pp in locked if pp.status in eligible_from_states]
    if (not targets and membership.workspace_role == "client") or any(
        not can_decide_at_step(membership, pp.status, approving=approving, requesting_changes=requesting_changes)
        for pp in targets
    ):
        raise PermissionDenied("You cannot decide at this review stage.")
    return post, targets, bundled, membership


def _transition_or_skip(pp, target_status):
    """Transition *pp* to *target_status*, returning True on success."""
    if pp.status == target_status:
        return True
    if not pp.can_transition_to(target_status):
        return False
    pp.transition_to(target_status)
    # TRANSITION_FIELDS, not a hand-written list: transition_to writes the retry
    # budget and publish handle too, and omitting them drops the reset silently.
    pp.save(update_fields=[*PlatformPost.TRANSITION_FIELDS, "updated_at"])
    return True


def _record_action(post, platform_post, user, action, comment="", *, on_behalf_of_client=False):
    """Create an ApprovalAction row for either a bundled or per-PP action."""
    from apps.members.note_visibility import note_audience

    return ApprovalAction.objects.create(
        post=post,
        platform_post=platform_post,
        user=user,
        action=action,
        comment=comment,
        on_behalf_of_client=on_behalf_of_client,
        **note_audience(post.workspace, user),
    )


def _data(post, workspace, tab="approval", **extra):
    """Data of a content notification: ids plus the link to the content detail (F7-B03)."""
    return {
        "post_id": str(post.id),
        "workspace_id": str(workspace.id),
        "action_url": content_path(post, tab),
        **extra,
    }


def _notify_reviewers(workspace, actor, *, post, event_type, title, body, step=None):
    """Tell the members who are up next (F7-B03).

    With ``step`` (``pending_review`` / ``pending_client``) only the members who decide at that
    step are told, by the same rule as ``jrc_production.services.can_decide``: in the two-stage
    mode the client is not asked while the team has not approved yet. A client who decides gets
    the client wording. Without ``step`` the message goes to the team members with ``approve_posts``
    (for example a hold requested by a client, which other clients do not need to see).
    """
    for membership in active_memberships(workspace):
        if membership.user_id == actor.pk:
            continue
        if step is not None:
            if not decides_at_step(workspace, membership, step):
                continue
        elif membership.workspace_role in ("client", "viewer") or not membership.effective_permissions.get(
            "approve_posts", False
        ):
            continue
        if step is not None and membership.workspace_role == "client":
            notify(
                user=membership.user,
                event_type=EventType.CLIENT_APPROVAL_REQUESTED,
                title="Posts ready for your review",
                body=f"A post in {workspace.name} is waiting for your approval.",
                data=_data(post, workspace),
            )
            continue
        notify(
            user=membership.user,
            event_type=event_type,
            title=title,
            body=body,
            data=_data(post, workspace),
        )


def _is_client(workspace, user):
    membership = effective_workspace_membership(user, workspace)
    return membership is not None and membership.workspace_role == WorkspaceMembership.WorkspaceRole.CLIENT


def _still_has_access(workspace, user):
    """May ``user`` still open this client (an active account with a membership or organization access)?"""
    from django.contrib.auth import get_user_model

    if workspace.is_archived:
        return False
    # Fresh from the database: the post's author object may predate a deactivation.
    current = get_user_model().objects.filter(pk=user.pk, is_active=True).first()
    return current is not None and effective_workspace_membership(current, workspace) is not None


def _decision_recipients(post, workspace, actor, *, for_client=False):
    """Who hears about a decision: the author, and the whole team when the client decided (F7-B03).

    ``for_client``: an organization owner/admin decided the client's step in the client's place
    (P2-B30); the team hears about it as about the client's own decision.
    """
    users = {}
    # The author is told only while still an active member of this client (a removed member
    # must not read a caption snippet or a decision about content they can no longer open).
    if post.author and post.author != actor and _still_has_access(workspace, post.author):
        users[post.author.pk] = (post.author, True)
    if for_client or _is_client(workspace, actor):
        for user in team_members(workspace, actor):
            users.setdefault(user.pk, (user, False))
    return list(users.values())


# ---------------------------------------------------------------------------
# Public service functions
# ---------------------------------------------------------------------------


REVIEW_UNAVAILABLE = "Approvals are turned off for this client (No approvals), so there is no review step."


def _require_review_available(workspace):
    """Every submission to review passes here: none in "No approvals" (P1-B32, ``review_available``)."""
    if not review_available(workspace):
        raise ValueError(REVIEW_UNAVAILABLE)


@transaction.atomic
def submit_for_review(target, user, workspace):
    """Submit a post (or single platform post) for internal review."""
    _require_review_available(workspace)
    post, targets, is_bundled = _resolve_targets(
        target, eligible_from_states={"draft", "changes_requested", "rejected"}
    )

    moved = []
    with transaction.atomic():
        for pp in targets:
            if _transition_or_skip(pp, "pending_review"):
                moved.append(pp)
        if not moved:
            return moved

        if is_bundled:
            _record_action(post, None, user, ApprovalAction.ActionType.SUBMITTED)
        else:
            for pp in moved:
                _record_action(post, pp, user, ApprovalAction.ActionType.SUBMITTED)

        ApprovalReminder.objects.update_or_create(
            post=post,
            stage="pending_review",
            defaults={"reminder_count": 0, "last_reminder_at": None, "escalated": False},
        )

    # Notify all reviewers (members with approve_posts permission)
    _notify_reviewers(
        workspace,
        user,
        post=post,
        event_type=EventType.POST_SUBMITTED,
        title="Post submitted for review",
        body=f'{user.display_name} submitted a post for your review: "{content_label(post)}"',
        step="pending_review",
    )

    return post


@transaction.atomic
def approve_post(target, user, workspace, comment=""):
    """Approve a post or single platform post.

    If the workspace runs the two-stage internal+client flow and we're moving
    out of ``pending_review``, the target hops to ``approved`` and then to
    ``pending_client`` (the same behaviour as before, just per-target).
    """
    post, targets, is_bundled, membership = _decision_targets(
        target,
        user,
        workspace,
        eligible_from_states=_APPROVE_FROM,
        approving=True,
    )

    two_stage = client_approval_required(workspace)
    moved = []
    for_client = {}
    advanced = set()
    with transaction.atomic():
        for pp in targets:
            from_pending_review = pp.status == "pending_review"
            # P2-B30: the client's step approved by an organization owner/admin in the client's place.
            behalf = decides_for_client(membership, pp.status)
            if not _transition_or_skip(pp, "approved"):
                continue
            moved.append(pp)
            for_client[pp.pk] = behalf
            if two_stage and from_pending_review and _transition_or_skip(pp, "pending_client"):
                advanced.add(pp.pk)

        if not moved:
            return moved

        flags = set(for_client.values())
        if is_bundled and len(flags) == 1:
            _record_action(
                post, None, user, ApprovalAction.ActionType.APPROVED, comment, on_behalf_of_client=flags.pop()
            )
        else:
            # Per copy also when one bundle mixes the team's step and the client's step, so the
            # history says exactly which approval was given on behalf of the client.
            for pp in moved:
                _record_action(
                    post, pp, user, ApprovalAction.ActionType.APPROVED, comment, on_behalf_of_client=for_client[pp.pk]
                )

        if advanced:
            ApprovalReminder.objects.update_or_create(
                post=post,
                stage="pending_client",
                defaults={"reminder_count": 0, "last_reminder_at": None, "escalated": False},
            )
            _notify_clients(post, workspace)

    # Tell the author "approved" for the copies that actually reached approved. In two-stage mode an
    # internal approval that advances a copy to pending_client is not done yet (the client was asked
    # above and signs off later, which re-enters this function). One decision may do both (P2-B30: an
    # owner/admin approves one copy for the client and passes another to the client): each part is
    # announced on its own, so the approval on behalf of the client is never swallowed.
    final = [pp for pp in moved if pp.pk not in advanced]
    if final:
        behalf = any(for_client[pp.pk] for pp in final)
        by = f"{user.display_name} on behalf of the client" if behalf else user.display_name
        for recipient, is_author in _decision_recipients(post, workspace, user, for_client=behalf):
            if is_author:
                title = "Post approved"
                body = f'Your post "{content_label(post)}" was approved by {by}.'
            elif behalf:
                title = "Approved on behalf of the client"
                body = f'{by} approved "{content_label(post)}".'
            else:
                title = "Client approved a post"
                body = f'{user.display_name} approved "{content_label(post)}".'
            notify(
                user=recipient,
                event_type=EventType.POST_APPROVED,
                title=title,
                body=body,
                data=_data(post, workspace),
            )

    return post


@transaction.atomic
def request_changes(target, user, workspace, comment):
    """Request changes on a post or single platform post. Comment is required."""
    if not comment.strip():
        raise ValueError("A comment is required when requesting changes.")

    post, targets, is_bundled, _membership = _decision_targets(
        target, user, workspace, eligible_from_states=_DECIDE_FROM, requesting_changes=True
    )

    moved = []
    with transaction.atomic():
        for pp in targets:
            if _transition_or_skip(pp, "changes_requested"):
                moved.append(pp)
        if not moved:
            return moved

        if is_bundled:
            action = _record_action(post, None, user, ApprovalAction.ActionType.CHANGES_REQUESTED, comment)
        else:
            for pp in moved:
                action = _record_action(post, pp, user, ApprovalAction.ActionType.CHANGES_REQUESTED, comment)

    for recipient, is_author in _decision_recipients(post, workspace, user):
        notify(
            user=recipient,
            event_type=EventType.POST_CHANGES_REQUESTED,
            title="Changes requested on your post" if is_author else "Client requested changes",
            body=f'{user.display_name} requested changes: "{comment[:100]}"',
            data=_data(post, workspace, note_visibility=action.note_visibility),
        )

    return post


@transaction.atomic
def reject_post(target, user, workspace, comment):
    """Reject a post or single platform post. Comment is required."""
    if not comment.strip():
        raise ValueError("A comment is required when rejecting a post.")

    post, targets, is_bundled, _membership = _decision_targets(
        target, user, workspace, eligible_from_states=_DECIDE_FROM
    )

    moved = []
    with transaction.atomic():
        for pp in targets:
            if _transition_or_skip(pp, "rejected"):
                moved.append(pp)
        if not moved:
            return moved

        if is_bundled:
            action = _record_action(post, None, user, ApprovalAction.ActionType.REJECTED, comment)
        else:
            for pp in moved:
                action = _record_action(post, pp, user, ApprovalAction.ActionType.REJECTED, comment)

    if post.author and post.author != user:
        notify(
            user=post.author,
            event_type=EventType.POST_REJECTED,
            title="Post rejected",
            body=f'{user.display_name} rejected your post: "{comment[:100]}"',
            data=_data(post, workspace, note_visibility=action.note_visibility),
        )

    return post


@transaction.atomic
def request_hold(target, user, workspace, comment):
    """Client requests a hold on an already-approved post. Comment is required.

    Parks the post in ``on_hold`` — out of the publish path (the publisher only
    picks up ``scheduled`` rows, and there is no ``on_hold → scheduled`` edge) —
    and notifies the team so they can resume, rework, or drop it.
    """
    if not comment.strip():
        raise ValueError("A comment is required when requesting a hold.")

    post, targets, is_bundled = _resolve_targets(target, eligible_from_states={"approved"})

    moved = []
    with transaction.atomic():
        for pp in targets:
            if _transition_or_skip(pp, "on_hold"):
                moved.append(pp)
        if not moved:
            return moved

        if is_bundled:
            _record_action(post, None, user, ApprovalAction.ActionType.HELD, comment)
        else:
            for pp in moved:
                _record_action(post, pp, user, ApprovalAction.ActionType.HELD, comment)

    _notify_reviewers_of_hold(post, workspace, user, comment)
    return post


@transaction.atomic
def resume_hold(target, user, workspace):
    """Lift a client-requested hold — move an ``on_hold`` post back to ``approved``.

    Reviewer-side counterpart to :func:`request_hold`, so a held post is never a
    dead end for the team.
    """
    post, targets, is_bundled = _resolve_targets(target, eligible_from_states={"on_hold"})

    moved = []
    with transaction.atomic():
        for pp in targets:
            if _transition_or_skip(pp, "approved"):
                moved.append(pp)
        if not moved:
            return moved

        if is_bundled:
            _record_action(post, None, user, ApprovalAction.ActionType.APPROVED, "Hold lifted.")
        else:
            for pp in moved:
                _record_action(post, pp, user, ApprovalAction.ActionType.APPROVED, "Hold lifted.")

    return moved


@transaction.atomic
def resubmit_post(target, user, workspace):
    """Resubmit a post after changes/rejection — or re-review an edited approved post."""
    _require_review_available(workspace)
    post, targets, is_bundled = _resolve_targets(
        target, eligible_from_states={"changes_requested", "rejected", "approved"}
    )

    moved = []
    with transaction.atomic():
        for pp in targets:
            if _transition_or_skip(pp, "pending_review"):
                moved.append(pp)
        if not moved:
            return moved

        if is_bundled:
            _record_action(post, None, user, ApprovalAction.ActionType.RESUBMITTED)
        else:
            for pp in moved:
                _record_action(post, pp, user, ApprovalAction.ActionType.RESUBMITTED)

        ApprovalReminder.objects.update_or_create(
            post=post,
            stage="pending_review",
            defaults={"reminder_count": 0, "last_reminder_at": None, "escalated": False},
        )

    _notify_reviewers(
        workspace,
        user,
        post=post,
        event_type=EventType.POST_SUBMITTED,
        title="Post resubmitted for review",
        body=f'{user.display_name} resubmitted a post: "{content_label(post)}"',
        step="pending_review",
    )

    return post


def _authorize_bulk(posts, user, workspace, eligible_from_states, *, approving=False):
    """Authorize every selected post before the first transition or notification.

    A single post the member may not decide on refuses the whole batch, so nothing is
    half-applied and no notification about an undone change can leave the system.
    """
    for post in posts:
        _decision_targets(post, user, workspace, eligible_from_states=eligible_from_states, approving=approving)


@transaction.atomic
def bulk_approve(post_ids, user, workspace):
    """Approve all eligible PlatformPosts under each post (bundled per post)."""
    results = []
    posts = list(
        Post.objects.filter(
            id__in=post_ids,
            workspace=workspace,
            platform_posts__status__in=["pending_review", "pending_client"],
            platform_posts__trashed_at__isnull=True,
        )
        .distinct()
        .order_by("pk")
    )
    _authorize_bulk(posts, user, workspace, _APPROVE_FROM, approving=True)

    for post in posts:
        try:
            moved = approve_post(post, user, workspace)
            results.append((str(post.id), bool(moved), None))
        except ValueError as e:
            results.append((str(post.id), False, str(e)))

    return results


@transaction.atomic
def bulk_reject(post_ids, user, workspace, comment):
    """Reject all eligible PlatformPosts under each post (bundled per post)."""
    if not comment.strip():
        raise ValueError("A comment is required for bulk rejection.")

    results = []
    posts = list(
        Post.objects.filter(
            id__in=post_ids,
            workspace=workspace,
            platform_posts__status__in=["pending_review", "pending_client"],
            platform_posts__trashed_at__isnull=True,
        )
        .distinct()
        .order_by("pk")
    )
    _authorize_bulk(posts, user, workspace, _DECIDE_FROM)

    for post in posts:
        try:
            moved = reject_post(post, user, workspace, comment)
            results.append((str(post.id), bool(moved), None))
        except ValueError as e:
            results.append((str(post.id), False, str(e)))

    return results


def _notify_reviewers_of_hold(post, workspace, user, comment):
    """Notify reviewers (approve_posts holders) that a client put a post on hold."""
    _notify_reviewers(
        workspace,
        user,
        post=post,
        event_type=EventType.APPROVAL_HOLD_REQUESTED,
        title="Client requested a hold",
        body=f'{user.display_name} put a post on hold: "{comment[:100]}"',
    )


def _notify_clients(post, workspace):
    """Send CLIENT_APPROVAL_REQUESTED to the active clients who decide at the client step (F7-B03)."""
    client_memberships = active_memberships(workspace).filter(workspace_role=WorkspaceMembership.WorkspaceRole.CLIENT)

    for membership in client_memberships:
        if not decides_at_step(workspace, membership, "pending_client"):
            continue
        notify(
            user=membership.user,
            event_type=EventType.CLIENT_APPROVAL_REQUESTED,
            title="Posts ready for your review",
            body=f"A post in {workspace.name} is waiting for your approval.",
            data=_data(post, workspace),
        )
