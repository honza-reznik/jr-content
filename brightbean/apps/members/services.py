"""Team member invite and management services."""

import logging
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.db.models import Case, DateTimeField, F, Q, Value, When
from django.db.models.functions import Lower
from django.template.loader import render_to_string
from django.utils import timezone

from apps.common.mail import transactional
from apps.common.outbox import cancel_pending, queue_email
from apps.workspaces.models import Workspace

from .access import accessible_workspaces, effective_workspace_membership
from .models import Invitation, OrgMembership, WorkspaceMembership

logger = logging.getLogger(__name__)

INVITE_EXPIRY_DAYS = 7
WORKSPACE_INVITE_UNAVAILABLE = "This invitation cannot be sent right now. Verify the email address or try again later."


def member_workspaces(user, organization):
    """Workspaces of ``organization`` the user can work in (P1-B29, P2-B30).

    The one rule behind every list that offers a workspace to a person: the
    sidebar switcher, the workspace list, the dashboard fallback, the shared
    calendar and the API-key form. A workspace belongs here if the user may
    open it (``access.accessible_workspaces``: a ``WorkspaceMembership``, or
    owner/admin of the organization, P2-B30) and it is not archived. A regular
    organization member never sees a workspace they are not a member of, nor
    the names of its channels. Returns a queryset ordered by name.
    """
    if user is None or organization is None or not getattr(user, "is_authenticated", False):
        return Workspace.objects.none()
    return accessible_workspaces(user, organization).order_by("name", "id")


def default_workspace_membership(user, organization=None):
    """The workspace a person works in when nothing names one (P2-B13, review R2; P2-B30).

    The one rule for the web (``RBACMiddleware``), the REST API's OAuth callers and MCP: the
    ``last_workspace_id`` of the user while they may still open it (not archived, organization
    not deleted, inside ``organization`` when one is given), otherwise the earliest-joined stored
    membership, otherwise (organization owner/admin, P2-B30) the first workspace by name of the
    earliest organization they administer. Returns the effective membership (``access``) or None.
    Callers that serve a page store the result in ``last_workspace_id`` so the web and MCP keep
    working in the same client.
    """
    if user is None or not getattr(user, "is_authenticated", False):
        return None
    usable = accessible_workspaces(user, organization)
    last_id = getattr(user, "last_workspace_id", None)
    if last_id and usable.filter(pk=last_id).exists():
        return effective_workspace_membership(user, last_id)
    base = WorkspaceMembership.objects.filter(
        user=user,
        workspace__is_archived=False,
        workspace__organization__deleted_at__isnull=True,
    )
    if organization is not None:
        base = base.filter(workspace__organization=organization)
    first = base.order_by("added_at", "workspace_id").values_list("workspace_id", flat=True).first()
    if first is None:
        first = (
            usable.order_by("organization__created_at", "organization_id", "name", "id")
            .values_list("pk", flat=True)
            .first()
        )
    if first is None:
        return None
    return effective_workspace_membership(user, first)


# Role hierarchies (must match decorators.py).
ORG_ROLE_LEVEL = {
    OrgMembership.OrgRole.OWNER: 3,
    OrgMembership.OrgRole.ADMIN: 2,
    OrgMembership.OrgRole.MEMBER: 1,
}
WS_ROLE_LEVEL = {
    WorkspaceMembership.WorkspaceRole.OWNER: 6,
    WorkspaceMembership.WorkspaceRole.MANAGER: 5,
    WorkspaceMembership.WorkspaceRole.EDITOR: 4,
    WorkspaceMembership.WorkspaceRole.CONTRIBUTOR: 3,
    WorkspaceMembership.WorkspaceRole.CLIENT: 2,
    WorkspaceMembership.WorkspaceRole.VIEWER: 1,
}


def _inviter_org_level(inviter, org):
    membership = OrgMembership.objects.filter(user=inviter, organization=org).first()
    if not membership or not inviter.is_active:
        return 0
    return ORG_ROLE_LEVEL.get(membership.org_role, 0)


def _inviter_workspace_level(inviter, org, workspace_id):
    """Return inviter's effective workspace role level in *workspace_id*.

    The workspace role the inviter works with (``access.effective_workspace_membership``):
    organization owners and admins act as workspace owners in every workspace of their
    organization (P2-B30, JRC-55); anyone else is bounded by their actual workspace
    membership and has zero authority where they are not a member.
    """
    membership = effective_workspace_membership(inviter, workspace_id)
    if membership is None or not inviter.is_active or membership.workspace.organization_id != org.pk:
        return 0
    return WS_ROLE_LEVEL.get(membership.workspace_role, 0)


def _ensure_can_accept(email):
    """Refuse an invite that could never be accepted.

    With SIGNUP_MODE=closed an invitation cannot create an account, so only
    someone who already has one — under any of their addresses, as allauth
    logs people in — could ever accept it. ``filter_users_by_email`` matches
    ``User.email`` exactly, so a mixed-case stored address is checked separately.
    """
    if settings.SIGNUP_MODE != "closed":
        return
    from allauth.account.utils import filter_users_by_email
    from django.contrib.auth import get_user_model

    if not filter_users_by_email(email) and not get_user_model().objects.filter(email__iexact=email).exists():
        raise ValueError(
            "Sign-up is closed on this installation, so only people who already have an account can be invited."
        )


@transaction.atomic
def create_invitation(org, email, org_role, workspace_assignments, invited_by, *, inviter=None, workspace=None):
    """Create an invitation and send the invite email.

    Args:
        org: Organization to invite into.
        email: Invitee email address.
        org_role: "member" or "admin".
        workspace_assignments: list of {"workspace_id": "...", "role": "..."}.
        invited_by: User who is sending the invite.

    Returns:
        The created Invitation.

    Raises:
        ValueError: If the email already belongs to a member or has a pending invite,
            or SIGNUP_MODE is closed and the email has no account.
    """
    email = email.strip().lower()
    from .permission_management import (
        ORGANIZATION_ADMIN_ROLE,
        assignable_role,
        audit,
        lock_organization,
        org_admin,
        require_admin_grant,
        workspace_manager,
    )

    org = lock_organization(org.pk)
    effective_inviter = inviter or invited_by
    origin_workspace = None
    if workspace is not None:
        from allauth.account.utils import filter_users_by_email
        from django.core.validators import validate_email

        validate_email(email)
        if workspace.organization_id != org.pk or org_role != OrgMembership.OrgRole.MEMBER:
            raise ValueError("Choose a workspace and role in this organization.")
        manager = workspace_manager(effective_inviter, workspace, "invite_workspace_users")
        role = workspace_assignments[0]["role"]
        if role == ORGANIZATION_ADMIN_ROLE:
            require_admin_grant(org_admin(effective_inviter, org.pk))
            org_role = OrgMembership.OrgRole.ADMIN
            origin_workspace = workspace
        invitees = list(filter_users_by_email(email))
        if email == effective_inviter.email.lower() or effective_inviter in invitees:
            raise ValueError("You cannot invite yourself.")
        if WorkspaceMembership.objects.filter(workspace=workspace, user__in=invitees).exists():
            raise ValueError("This person already belongs to this workspace.")
        if (
            org_role == OrgMembership.OrgRole.ADMIN
            and OrgMembership.objects.filter(organization=org, user__in=invitees).exists()
        ):
            raise ValueError("This person already belongs to this organization. Change their role in Users.")
        workspace_assignments = []
        if origin_workspace is None:
            base, custom = assignable_role(manager, role)
            assignment = {"workspace_id": str(workspace.pk), "role": base, "workspace_invite": True}
            if custom:
                assignment["custom_role_id"] = str(custom.pk)
            workspace_assignments = [assignment]

    # Check if already a member
    if workspace is None and OrgMembership.objects.filter(organization=org, user__email=email).exists():
        raise ValueError("This person is already a member of your organization.")

    _ensure_can_accept(email)

    # Check for pending invite
    pending = _pending_invitations_for_address(org, email)
    if workspace is not None:
        scope = Q(origin_workspace=workspace) | Q(workspace_assignments__contains=[{"workspace_id": str(workspace.pk)}])
        if org_role == OrgMembership.OrgRole.ADMIN:
            scope |= Q(org_role=OrgMembership.OrgRole.ADMIN)
        pending = pending.filter(scope)
    if pending.exists():
        raise ValueError("An invitation is already pending for this email. You can resend it instead.")

    # Don't allow inviting as owner (use ownership transfer instead).
    if org_role == OrgMembership.OrgRole.OWNER:
        raise ValueError("Cannot invite someone as an organization owner.")

    # Enforce org-role hierarchy: inviter cannot grant a role above their own.
    # Default `inviter` to `invited_by` so legacy callers without the kwarg
    # still get an enforced check (no silent bypass).
    inviter_org_level = _inviter_org_level(effective_inviter, org)
    requested_org_level = ORG_ROLE_LEVEL.get(org_role, 0)
    if requested_org_level == 0:
        raise ValueError(f"Unknown org role: {org_role!r}.")
    # Strict inequality on org-role, but ONLY for the admin/owner tier:
    # blocks lateral admin grants (a compromised admin shouldn't be able to
    # clone their privileges) while still permitting member-tier invites —
    # which the workspace-manager → client-invite flow relies on, since
    # those managers are themselves only org-role=member.
    admin_level = ORG_ROLE_LEVEL[OrgMembership.OrgRole.ADMIN]
    if requested_org_level >= admin_level and requested_org_level >= inviter_org_level:
        raise ValueError("Only organization owners can invite someone as an admin.")

    # Validate workspace assignments belong to org AND don't exceed inviter's
    # workspace role in that specific workspace.
    org_workspace_ids = set(Workspace.objects.filter(organization=org, is_archived=False).values_list("id", flat=True))
    for assignment in workspace_assignments:
        import uuid as uuid_mod

        ws_id = uuid_mod.UUID(str(assignment["workspace_id"]))
        if ws_id not in org_workspace_ids:
            raise ValueError(f"Workspace {ws_id} does not belong to this organization.")

        requested_ws_role = assignment.get("role", WorkspaceMembership.WorkspaceRole.VIEWER)
        requested_ws_level = WS_ROLE_LEVEL.get(requested_ws_role, 0)
        if requested_ws_level == 0:
            raise ValueError(f"Unknown workspace role: {requested_ws_role!r}.")
        if workspace is None:
            if assignment.get("custom_role_id") or assignment.get("workspace_invite"):
                raise ValueError("Use the workspace invitation form to assign a custom role.")
            inviter_ws_level = _inviter_workspace_level(effective_inviter, org, ws_id)
            if requested_ws_level > inviter_ws_level:
                raise ValueError("You cannot grant a workspace role higher than your own in that workspace.")

    # Revoking an invitation sets expires_at to now, which clears the "already
    # pending" guard above — so revoke-then-reinvite was a loop that handed out
    # a fresh send budget every time round. Carrying the count forward and
    # refusing at the cap closes it; the window keeps a genuinely stale
    # invitation from blocking the address for good.
    already_sent = _recent_send_count(org, email)
    client_invite = workspace is not None and not manager.is_org_access
    max_sends = getattr(settings, "INVITE_MAX_SENDS", 3)
    if already_sent >= max_sends:
        if client_invite:
            raise ValueError(WORKSPACE_INVITE_UNAVAILABLE)
        raise ValueError(
            f"This address has already been emailed {already_sent} times about joining "
            f"this organization. Check the address with them directly rather than sending it again."
        )

    try:
        _check_org_invite_budget(org)
    except ValueError as exc:
        if client_invite:
            raise ValueError(WORKSPACE_INVITE_UNAVAILABLE) from exc
        raise

    invitation = Invitation.objects.create(
        organization=org,
        email=email,
        org_role=org_role,
        origin_workspace=origin_workspace,
        workspace_assignments=workspace_assignments,
        invited_by=effective_inviter,
        expires_at=timezone.now() + timedelta(days=INVITE_EXPIRY_DAYS),
        send_count=already_sent,
    )
    assignments = _validated_invitation_assignments(invitation)
    if workspace is None or origin_workspace is not None:
        audit(
            org,
            effective_inviter,
            "org_invited",
            {
                "invitation": str(invitation.pk),
                "email": email,
                "org_role": org_role,
                "assignments": workspace_assignments,
            },
        )
    for assigned_workspace, role, custom, _workspace_invite in assignments:
        audit(
            org,
            effective_inviter,
            "workspace_invited",
            {
                "invitation": str(invitation.pk),
                "email": email,
                "role": str(custom.pk) if custom else role,
            },
            workspace=assigned_workspace,
        )

    if not _send_invite_email(invitation):
        # The invitation row is kept on purpose: it is valid, it shows up in the
        # pending list, and Resend is right there. What must not happen is the
        # caller being told the email went out. ``last_sent_at`` stays null,
        # which is the signal the views use.
        logger.warning("Invitation %s created but the email was not sent", invitation.pk)

    return invitation


def _pending_invitations_for_address(organization, email):
    return Invitation.objects.filter(
        organization=organization,
        email__iexact=email,
        accepted_at__isnull=True,
        revoked_at__isnull=True,
        expires_at__gt=timezone.now(),
    )


def _recent_send_count(org, email) -> int:
    """How many times this address has been mailed about this org lately.

    Counters carry the previous total forward. Pick the highest recent total:
    an older invitation may have been resent after a newer one was created,
    and accepting either invitation does not undo the sends.
    """
    since = timezone.now() - timedelta(days=INVITE_EXPIRY_DAYS)
    return (
        Invitation.objects.filter(
            organization=org,
            email=email,
            created_at__gte=since,
        )
        .order_by("-send_count")
        .values_list("send_count", flat=True)
        .first()
        or 0
    )


def _check_org_invite_budget(org) -> None:
    """Stop one organization inviting the world in a day.

    A new signup owns an organization one request after registering, with no
    verified address behind it — which is what the run of "My Organization"
    invitations to unrelated strangers in the Resend log looks like. A daily
    ceiling is the cheapest control that a real team growing quickly will never
    notice.
    """
    from apps.common.mail import reserve_budget

    limit = getattr(settings, "INVITE_MAX_PER_ORG_PER_DAY", 25)
    day_start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
    if not reserve_budget("invite_org_day", str(org.id), day_start, limit, fail_open=False):
        logger.warning("Organization %s hit the daily invitation cap of %d", org.id, limit)
        raise ValueError(
            f"This organization has sent its {limit} invitation emails for today. You can send more tomorrow."
        )


def _validated_invitation_assignments(invitation):
    """Revalidate stored grants under the organization lock on accept and resend."""
    from django.core.exceptions import PermissionDenied, ValidationError

    from .permission_management import assignable_role, workspace_manager
    from .permission_policy import MEMBER_ACTIONS, builtin_overrides, builtin_permissions

    inviter = invitation.invited_by
    org = invitation.organization
    unavailable = "This invitation is no longer available."
    if inviter is None or not inviter.is_active:
        raise ValueError(unavailable)
    level = _inviter_org_level(inviter, org)
    requested = ORG_ROLE_LEVEL.get(invitation.org_role, 0)
    if not level or not requested or invitation.org_role == "owner" or (requested >= 2 and requested >= level):
        raise ValueError(unavailable)
    if not invitation.workspace_assignments and level < ORG_ROLE_LEVEL["admin"]:
        raise ValueError(unavailable)
    assignments = []
    for assignment in invitation.workspace_assignments:
        workspace = Workspace.objects.filter(pk=assignment["workspace_id"], organization=org, is_archived=False).first()
        if workspace is None:
            raise ValueError(unavailable)
        role = assignment.get("role", "viewer")
        custom = None
        if assignment.get("workspace_invite"):
            if invitation.org_role != OrgMembership.OrgRole.MEMBER:
                raise ValueError(unavailable)
            try:
                manager = workspace_manager(inviter, workspace, "invite_workspace_users")
                role, custom = assignable_role(manager, assignment.get("custom_role_id", role))
            except (PermissionDenied, ValidationError) as exc:
                raise ValueError(unavailable) from exc
        else:
            membership = effective_workspace_membership(inviter, workspace)
            if (
                not membership
                or role not in WS_ROLE_LEVEL
                or assignment.get("custom_role_id")
                or WS_ROLE_LEVEL[role] > WS_ROLE_LEVEL.get(membership.workspace_role, 0)
            ):
                raise ValueError(unavailable)
            if not membership.is_org_access:
                if (
                    membership.workspace_role not in {"manager", "owner"}
                    or membership.custom_role_id
                    or role in {"owner", "manager"}
                ):
                    raise ValueError(unavailable)
                # The existing client invite includes the built-in client's workspace user actions.
                client_actions = MEMBER_ACTIONS if role == "client" else set()
                grants = builtin_permissions(role, builtin_overrides(org.pk))
                own = membership.effective_permissions
                if any(granted and not own.get(key) and key not in client_actions for key, granted in grants.items()):
                    raise ValueError(unavailable)
        assignments.append((workspace, role, custom, bool(assignment.get("workspace_invite"))))
    return assignments


@transaction.atomic
def accept_invitation(invitation, user, *, require_email_match=True):
    """Accept an invitation: create org + workspace memberships.

    Args:
        invitation: The Invitation to accept.
        user: The User accepting.
        require_email_match: When True (default), reject if the user's email
            differs from the invitation's. The signup signal path passes
            False because the session-bound token is itself proof of email
            delivery (and social logins return whatever email the provider
            owns, which often differs from the invited address).

    Raises:
        ValueError: If the invitation is no longer available, the user's
            email does not match, or an organization-only Admin invitee is already a member.
    """
    from django.http import Http404

    from .permission_management import audit, lock_organization

    try:
        lock_organization(invitation.organization_id)
    except Http404 as exc:
        raise ValueError("This invitation is no longer available.") from exc
    current = Invitation.objects.select_for_update().filter(pk=invitation.pk).first()
    if current is None or current.token != invitation.token or current.is_expired:
        raise ValueError("This invitation has expired.")
    invitation = current
    if invitation.is_accepted:
        raise ValueError("This invitation has already been accepted.")

    if require_email_match and user.email.lower() != invitation.email.lower():
        raise ValueError("This invitation was sent to a different email address.")

    if invitation.invited_by_id == user.pk:
        raise ValueError("This invitation is no longer available.")
    assignments = _validated_invitation_assignments(invitation)

    # Existing members keep their organization role and can claim explicit workspace assignments.
    org_membership, created = OrgMembership.objects.get_or_create(
        user=user,
        organization=invitation.organization,
        defaults={"org_role": invitation.org_role},
    )
    if not created and invitation.org_role == OrgMembership.OrgRole.ADMIN and not assignments:
        raise ValueError("This person already belongs to this organization. Change their role in Users.")

    if created or not any(a[3] for a in assignments):
        audit(
            invitation.organization,
            user,
            "org_invite_accepted",
            {
                "invitation": str(invitation.pk),
                "role": org_membership.org_role,
                "membership_added": created,
            },
        )

    # Create workspace memberships
    for workspace, role, custom, _workspace_invite in assignments:
        membership, added = WorkspaceMembership.objects.get_or_create(
            user=user,
            workspace=workspace,
            defaults={"workspace_role": role, "custom_role": custom},
        )
        audit(
            invitation.organization,
            user,
            "workspace_invite_accepted",
            {
                "invitation": str(invitation.pk),
                "role": str(membership.custom_role_id or membership.workspace_role),
                "membership_added": added,
            },
            workspace=workspace,
        )

    invitation.accepted_at = timezone.now()
    invitation.accepted_by = user
    invitation.save(update_fields=["accepted_at", "accepted_by"])

    if assignments:
        landing_workspace_id = assignments[0][0].pk
    else:
        landing_workspace_id = (
            invitation.organization.workspaces.filter(pk=invitation.origin_workspace_id, is_archived=False)
            .values_list("pk", flat=True)
            .first()
        )
    if landing_workspace_id is not None:
        user.last_workspace_id = landing_workspace_id
        user.save(update_fields=["last_workspace_id"])

    return org_membership


def _audit_workspace_invitation(invitation, actor, action, before, after):
    from .permission_management import audit

    workspace_ids = {a["workspace_id"] for a in invitation.workspace_assignments}
    if not workspace_ids or not any(a.get("workspace_invite") for a in invitation.workspace_assignments):
        audit(
            invitation.organization,
            actor,
            action.replace("workspace_", "org_", 1),
            {
                "invitation": str(invitation.pk),
                "email": invitation.email,
                "before": before,
                "after": after,
            },
        )
    for workspace in Workspace.objects.filter(organization=invitation.organization, pk__in=workspace_ids):
        audit(
            invitation.organization,
            actor,
            action,
            {"invitation": str(invitation.pk), "email": invitation.email, "before": before, "after": after},
            workspace=workspace,
        )


@transaction.atomic
def resend_invitation(invitation, *, actor=None):
    """Resend an invitation with a fresh token and expiry.

    Throttled two ways, because this had neither and it showed: the Resend log
    has the same address invited four times in thirteen seconds and another
    twelve times in five minutes. A cooldown stops the button being leaned on;
    the total cap stops a genuine "they never got it" turning into a campaign.

    The checks below exist to produce a message worth reading; the cap and the
    cooldown are actually *enforced* atomically in ``_reserve_invite_send``,
    which is the only place that can be sure two requests are not deciding at
    the same moment.

    Raises:
        ValueError: If the invitation is already accepted, is inside its
            cooldown, has been sent as many times as it is allowed, could not
            be accepted because SIGNUP_MODE is closed and the email has no
            account, or the email could not be sent.
    """
    from .permission_management import lock_organization

    lock_organization(invitation.organization_id)
    invitation.refresh_from_db(from_queryset=Invitation.objects.select_for_update())
    if invitation.is_accepted:
        raise ValueError("This invitation has already been accepted.")
    if invitation.revoked_at is not None:
        raise ValueError("This invitation has been revoked.")
    _validated_invitation_assignments(invitation)
    if (
        invitation.org_role == OrgMembership.OrgRole.ADMIN
        and _pending_invitations_for_address(invitation.organization, invitation.email)
        .filter(org_role=OrgMembership.OrgRole.ADMIN)
        .exclude(pk=invitation.pk)
        .exists()
    ):
        raise ValueError("An invitation is already pending for this email. You can resend it instead.")
    _ensure_can_accept(invitation.email)

    max_sends = getattr(settings, "INVITE_MAX_SENDS", 3)
    # Other workspaces can have a pending invite for the same address. The
    # organization lock serializes sends across those rows as well as this one.
    already_sent = max(invitation.send_count, _recent_send_count(invitation.organization, invitation.email))
    if already_sent >= max_sends:
        raise ValueError(
            f"This address has already been sent {already_sent} invitations for this organization. "
            "Check the address with them directly rather than sending it again."
        )

    cooldown = timedelta(seconds=getattr(settings, "INVITE_RESEND_COOLDOWN_SECONDS", 300))
    if invitation.last_sent_at and timezone.now() - invitation.last_sent_at < cooldown:
        wait = cooldown - (timezone.now() - invitation.last_sent_at)
        raise ValueError(
            f"This invitation was just sent. You can send it again in {int(wait.total_seconds() // 60) + 1} minute(s)."
        )

    # A resend is an invitation email like any other, so it comes out of the
    # same daily allowance. Charging only ``create`` would have made the cap a
    # third of what it claims: 25 invitations each resent twice is 75 emails
    # from an organization told it had spent its 25.
    _check_org_invite_budget(invitation.organization)

    import secrets

    before = {"expires_at": invitation.expires_at.isoformat(), "send_count": invitation.send_count}
    invitation.token = secrets.token_urlsafe(32)
    invitation.expires_at = timezone.now() + timedelta(days=INVITE_EXPIRY_DAYS)
    invitation.send_count = already_sent
    invitation.save(update_fields=["token", "expires_at", "send_count"])
    # An older email still waiting in the queue carries the link that has just stopped working.
    cancel_pending(invitation_id=str(invitation.pk))

    if not _send_invite_email(invitation):
        # Either a competing request took the slot between the checks above and
        # the atomic reservation, or the send itself was refused. Reporting
        # success would leave someone waiting for an email that is not coming.
        raise ValueError("We could not send that invitation right now. Please try again shortly.")

    _audit_workspace_invitation(
        invitation,
        actor,
        "workspace_invite_resent",
        before,
        {"expires_at": invitation.expires_at.isoformat(), "send_count": invitation.send_count},
    )
    return invitation


@transaction.atomic
def revoke_invitation(invitation, *, actor=None):
    """Revoke an invitation by expiring it immediately."""
    from .permission_management import lock_organization

    lock_organization(invitation.organization_id)
    invitation.refresh_from_db(from_queryset=Invitation.objects.select_for_update())
    if invitation.is_accepted:
        raise ValueError("Cannot revoke an already accepted invitation.")
    _revoke_invitation(invitation, actor)


def _revoke_invitation(invitation, actor):
    before = {"expires_at": invitation.expires_at.isoformat()}
    invitation.revoked_at = timezone.now()
    invitation.expires_at = min(invitation.expires_at, invitation.revoked_at)
    invitation.save(update_fields=["expires_at", "revoked_at"])
    cancel_pending(invitation_id=str(invitation.pk))
    _audit_workspace_invitation(
        invitation, actor, "workspace_invite_revoked", before, {"expires_at": invitation.expires_at.isoformat()}
    )


def removal_revision(membership, workspaces):
    from django.utils.crypto import salted_hmac

    scopes = ",".join(sorted(str(workspace_id) for workspace_id in workspaces))
    return salted_hmac(
        "members.remove", f"{membership.pk}:{membership.org_role}:{scopes}", algorithm="sha256"
    ).hexdigest()


@transaction.atomic
def remove_member(org, membership, removed_by, *, revision=None):
    """Remove a member from the organization and all its workspaces.

    Args:
        org: Organization.
        membership: The OrgMembership to remove.
        removed_by: User performing the removal.

    Raises:
        ValueError: If trying to remove the last owner or yourself.
    """
    from django.core.exceptions import ValidationError

    from .permission_management import (
        audit,
        ensure_organization_owner_remains,
        ensure_workspace_owner_remains,
        lock_organization,
    )

    org = lock_organization(org.pk)
    membership = OrgMembership.objects.select_related("user").filter(pk=membership.pk, organization=org).first()
    if membership is None:
        raise ValueError("This user is no longer in the organization.")
    if membership.user_id == removed_by.id:
        raise ValueError("You cannot remove yourself from the organization.")
    caller_level = _inviter_org_level(removed_by, org)
    if caller_level < max(ORG_ROLE_LEVEL["admin"], ORG_ROLE_LEVEL.get(membership.org_role, 0)):
        raise PermissionDenied("You cannot remove this user from the organization.")

    assignments = WorkspaceMembership.objects.filter(user_id=membership.user_id, workspace__organization=org)
    if revision is not None:
        from .access import FULL_ACCESS_ORG_ROLES

        workspaces = (
            org.workspaces.values_list("pk", flat=True)
            if membership.org_role in FULL_ACCESS_ORG_ROLES
            else assignments.values_list("workspace_id", flat=True)
        )
        if revision != removal_revision(membership, workspaces):
            raise ValueError("Workspace access changed. Review the current workspaces before deleting this user.")
    try:
        ensure_organization_owner_remains(membership, "Cannot remove the last organization owner.")
        for assignment in assignments.filter(workspace_role=WorkspaceMembership.WorkspaceRole.OWNER):
            ensure_workspace_owner_remains(assignment)
    except ValidationError as exc:
        raise ValueError(exc.messages[0]) from exc
    invitations = Invitation.objects.filter(organization=org)
    verified_emails = membership.user.emailaddress_set.filter(verified=True).values_list("email", flat=True)
    # Signup can claim a link while using a different email address from the identity provider.
    accepted_emails = invitations.filter(accepted_by_id=membership.user_id).values_list("email", flat=True)
    email_addresses = {email.lower() for email in [membership.user.email, *verified_emails, *accepted_emails]}
    outstanding = invitations.filter(accepted_at__isnull=True, revoked_at__isnull=True)
    for invitation in outstanding.alias(normalized_email=Lower("email")).filter(normalized_email__in=email_addresses):
        _revoke_invitation(invitation, removed_by)
    removed = {str(m.workspace_id): role_value(m) for m in assignments}
    assignments.delete()
    membership.delete()
    audit(
        org,
        removed_by,
        "org_member_removed",
        {
            "user": str(membership.user_id),
            "email": membership.user.email,
            "org_role": membership.org_role,
            "workspaces": removed,
        },
    )


def role_value(membership):
    return str(membership.custom_role_id or membership.workspace_role)


@transaction.atomic
def update_member_org_role(org, membership, new_role, *, caller=None, revision=None):
    """Update a member's organization role.

    Raises:
        ValueError: If demoting the last owner, or if `caller` lacks authority
            to either remove the existing role or set the requested one.
    """
    from django.core.exceptions import ValidationError

    from .permission_management import (
        RoleChangeConflictError,
        audit,
        ensure_organization_owner_remains,
        lock_organization,
        member_role_revision,
    )

    org = lock_organization(org.pk)
    membership = OrgMembership.objects.select_related("user").get(pk=membership.pk, organization=org)
    if revision is not None and revision != member_role_revision(membership):
        raise RoleChangeConflictError
    if new_role == OrgMembership.OrgRole.OWNER:
        raise ValueError("Cannot promote to owner. Transfer ownership instead.")

    new_level = ORG_ROLE_LEVEL.get(new_role, 0)
    if new_level == 0:
        raise ValueError(f"Unknown org role: {new_role!r}.")

    # Caller hierarchy: must be at least as senior as both the existing role
    # and the requested role. Blocks an admin demoting an owner (existing
    # role outranks them) or escalating someone above their own tier.
    if caller is not None:
        caller_level = _inviter_org_level(caller, org)
        existing_level = ORG_ROLE_LEVEL.get(membership.org_role, 0)
        if caller_level < existing_level:
            raise ValueError("You cannot change a member whose role is higher than your own.")
        admin_level = ORG_ROLE_LEVEL[OrgMembership.OrgRole.ADMIN]
        if new_level >= admin_level and new_level >= caller_level:
            raise ValueError("Only organization owners can promote someone to admin.")

    try:
        ensure_organization_owner_remains(membership, "Cannot change the role of the last organization owner.")
    except ValidationError as exc:
        raise ValueError(exc.messages[0]) from exc

    before = membership.org_role
    membership.org_role = new_role
    membership.save(update_fields=["org_role"])
    if caller is not None and before != new_role:
        audit(
            org,
            caller,
            "org_role_changed",
            {"user": str(membership.user_id), "email": membership.user.email, "before": before, "after": new_role},
        )
    return membership


@transaction.atomic
def update_workspace_assignments(org, user, assignments, *, inviter=None):
    """Update workspace assignments for a member.

    Args:
        org: Organization.
        user: The user whose assignments to update.
        assignments: list of {"workspace_id": "...", "role": "..."}.
        inviter: The user performing the change (for role-hierarchy enforcement).
            When None, no caller-level check is applied (used only by tests or
            internal admin scripts).
    """
    import uuid as uuid_mod

    from django.core.exceptions import ValidationError

    from .permission_management import audit, ensure_workspace_owner_remains, lock_organization

    org = lock_organization(org.pk)
    org_workspace_ids = set(Workspace.objects.filter(organization=org, is_archived=False).values_list("id", flat=True))

    desired = {}
    for a in assignments:
        ws_id = uuid_mod.UUID(str(a["workspace_id"]))
        if ws_id not in org_workspace_ids:
            raise ValueError(f"Workspace {ws_id} does not belong to this organization.")
        requested_role = a.get("role", WorkspaceMembership.WorkspaceRole.VIEWER)
        requested_level = WS_ROLE_LEVEL.get(requested_role, 0)
        if requested_level == 0:
            raise ValueError(f"Unknown workspace role: {requested_role!r}.")
        if inviter is not None:
            inviter_level = _inviter_workspace_level(inviter, org, ws_id)
            if requested_level > inviter_level:
                raise ValueError("You cannot grant a workspace role higher than your own in that workspace.")
        desired[ws_id] = requested_role

    # Current assignments in this org
    current = WorkspaceMembership.objects.filter(
        user=user,
        workspace_id__in=org_workspace_ids,
    )
    current_map = {m.workspace_id: m for m in current}
    before = {str(ws_id): role_value(m) for ws_id, m in current_map.items()}

    # The inviter must also have authority over the *existing* role. Without
    # this check, a viewer-level admin could silently downgrade an owner by
    # submitting the form with role="viewer" (request_level <= inviter_level
    # passes the earlier check; the actual demotion of the owner row is the
    # privilege violation). Apply to both removal and role-change paths.
    if inviter is not None:
        for ws_id, m in current_map.items():
            existing_level = WS_ROLE_LEVEL.get(m.workspace_role, 0)
            inviter_level = _inviter_workspace_level(inviter, org, ws_id)
            if ws_id not in desired:
                # About to delete this membership entirely.
                if existing_level > inviter_level:
                    raise ValueError(
                        "You cannot remove a workspace membership whose current role is higher than your own."
                    )
            elif desired[ws_id] != m.workspace_role and existing_level > inviter_level:
                # About to change this membership's role.
                raise ValueError("You cannot modify a workspace membership whose current role is higher than your own.")

    # Remove memberships not in desired
    for ws_id, membership in current_map.items():
        try:
            ensure_workspace_owner_remains(membership, desired.get(ws_id))
        except ValidationError as exc:
            raise ValueError(exc.messages[0]) from exc
    for ws_id, m in current_map.items():
        if ws_id not in desired:
            m.delete()

    # Create or update
    for ws_id, role in desired.items():
        if ws_id in current_map:
            m = current_map[ws_id]
            if m.workspace_role != role:
                m.workspace_role = role
                m.custom_role = None
                m.save(update_fields=["workspace_role", "custom_role"])
        else:
            WorkspaceMembership.objects.create(
                user=user,
                workspace_id=ws_id,
                workspace_role=role,
            )
    after = {
        str(m.workspace_id): role_value(m)
        for m in WorkspaceMembership.objects.filter(user=user, workspace_id__in=org_workspace_ids)
    }
    if inviter is not None and before != after:
        audit(
            org,
            inviter,
            "workspace_assignments_changed",
            {"user": str(user.pk), "email": user.email, "before": before, "after": after},
        )


def _reserve_invite_send(invitation):
    """Claim this invitation's next send slot, atomically.

    Both the cap and the cooldown are expressed as conditions on the UPDATE
    rather than as an if-statement over values read a moment earlier. Two
    resend requests arriving together would otherwise both read send_count=2
    against a maximum of 3, both decide they were fine, and both send.

    Returns a receipt to hand to ``_release_invite_send`` if the email does not
    go out, or None when the slot was already taken — by the cap, by the
    cooldown, or by a competing request that got there first.
    """
    max_sends = getattr(settings, "INVITE_MAX_SENDS", 3)
    cooldown = timedelta(seconds=getattr(settings, "INVITE_RESEND_COOLDOWN_SECONDS", 300))
    now = timezone.now()
    previous_last_sent_at = invitation.last_sent_at

    claimed = (
        Invitation.objects.filter(pk=invitation.pk, send_count__lt=max_sends)
        .filter(Q(last_sent_at__isnull=True) | Q(last_sent_at__lte=now - cooldown))
        .update(send_count=F("send_count") + 1, last_sent_at=now)
    )
    if not claimed:
        return None

    invitation.send_count += 1
    invitation.last_sent_at = now
    return {"previous_last_sent_at": previous_last_sent_at, "reserved_at": now}


def _release_invite_send(invitation, receipt) -> None:
    """Give the slot back when the email did not actually go out.

    A misconfigured mail server, or a send the outbound budget declined, must
    not cost the recipient one of the few invitations they are allowed — and it
    must not start the cooldown either, or a failed send would make the person
    trying to help wait five minutes to try again. So ``last_sent_at`` is put
    back to what it was, not merely left where the reservation set it.
    """
    # ``last_sent_at`` goes back only if it is still the value this reservation wrote. If a later
    # send has stamped a newer time since, that time must stay (P1-B35), or the cooldown of the
    # newer email would be lost.
    reserved_at = receipt.get("reserved_at")
    previous = receipt["previous_last_sent_at"]
    if reserved_at is None:
        last_sent = Value(previous, output_field=DateTimeField(null=True))
    else:
        last_sent = Case(
            When(last_sent_at=reserved_at, then=Value(previous, output_field=DateTimeField(null=True))),
            default=F("last_sent_at"),
            output_field=DateTimeField(null=True),
        )
    Invitation.objects.filter(pk=invitation.pk, send_count__gt=0).update(
        send_count=F("send_count") - 1, last_sent_at=last_sent
    )
    invitation.refresh_from_db(fields=["send_count", "last_sent_at"])


def _send_invite_email(invitation) -> bool:
    """Queue the invite email for an invitation. Returns whether it was queued.

    The slot is reserved now and given back by ``release_invite_send_after_failure``
    (run by the worker) if the email in the end does not go out, so the accounting is
    atomic without charging for mail nobody received. The request itself never waits for
    the mail server (P1-B33): queueing is two inserts, in the transaction that reserved
    the slot.
    """
    receipt = _reserve_invite_send(invitation)
    if receipt is None:
        logger.info("Invitation %s has no send slot available", invitation.pk)
        return False

    app_url = getattr(settings, "APP_URL", "http://localhost:8000").rstrip("/")
    from django.urls import reverse

    accept_url = app_url + reverse("members:accept_invite", kwargs={"token": invitation.token})

    context = {
        "invitation": invitation,
        "accept_url": accept_url,
        "org_name": invitation.organization.name,
        "invited_by": invitation.invited_by,
        "app_url": app_url,
    }

    subject = f"You've been invited to join {invitation.organization.name} on JR Content"
    text_content = render_to_string("members/email/invite.txt", context)
    html_content = render_to_string("members/email/invite.html", context)

    msg = EmailMultiAlternatives(
        subject=subject,
        body=text_content,
        from_email=getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@localhost"),
        to=[invitation.email],
        # Someone is waiting on this to get into the product, so it is exempt
        # from the per-recipient cap (never the global one). The invite flood in
        # the Resend log is held back by the resend cooldown and the per-org
        # daily cap, not by the notification cap.
        headers=transactional(),
    )
    msg.attach_alternative(html_content, "text/html")

    try:
        queue_email(
            msg,
            on_failure="apps.members.services:release_invite_send_after_failure",
            callback_args={
                "invitation_id": str(invitation.pk),
                "previous_last_sent_at": receipt["previous_last_sent_at"].isoformat()
                if receipt["previous_last_sent_at"]
                else None,
                "reserved_at": receipt["reserved_at"].isoformat(),
            },
        )
    except Exception:
        logger.exception("Could not queue invite email to %s", invitation.email)
        _release_invite_send(invitation, receipt)
        return False

    return True


def release_invite_send_after_failure(invitation_id, previous_last_sent_at, reserved_at=None) -> None:
    """Outbox callback: the invite email was finally not sent, so give the slot back."""
    from django.utils.dateparse import parse_datetime

    previous = parse_datetime(previous_last_sent_at) if previous_last_sent_at else None
    reserved = parse_datetime(reserved_at) if reserved_at else None
    invitation = Invitation.objects.filter(pk=invitation_id).first()
    if invitation is None:
        return
    logger.warning("Invite email to %s was not sent; slot released", invitation.email)
    _release_invite_send(invitation, {"previous_last_sent_at": previous, "reserved_at": reserved})
