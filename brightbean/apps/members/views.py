"""Views for team member management."""

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.html import format_html
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST
from django_ratelimit.decorators import ratelimit

from apps.workspaces.models import Workspace

from . import permission_management as management
from . import services
from .decorators import require_org_role
from .middleware import activate_organization
from .models import CustomRole, Invitation, OrgMembership, WorkspaceMembership


def _org_role_choices_for(membership):
    """Org-role options the *viewer* is allowed to assign.

    Only owners can grant the Admin role (mirrors the owner-only guard in
    ``services.create_invitation`` / ``services.update_member_org_role``), so
    non-owners only ever see Member — they never get offered a role the
    backend would reject. The backend checks remain as the defense-in-depth
    backstop; this is UX only.
    """
    choices = []
    if membership.org_role == OrgMembership.OrgRole.OWNER:
        choices.append((OrgMembership.OrgRole.ADMIN, "Admin"))
    choices.append((OrgMembership.OrgRole.MEMBER, "Member"))
    return choices


@login_required
@require_org_role("admin")
@never_cache
@require_GET
def member_list(request, legacy=False, legacy_organization=False):
    """Open Users for the selected workspace or the organization."""
    from .permission_views import render_users

    if legacy_organization:
        return redirect("members:organization_users")
    if legacy:
        if request.workspace:
            return redirect("members:workspace_users", workspace_id=request.workspace.pk)
        return redirect("members:organization_users")
    return render_users(request, workspace=request.workspace, manager=request.workspace_membership)


# ---------------------------------------------------------------------------
# Invite Member
# ---------------------------------------------------------------------------


@login_required
@require_org_role("admin")
@require_POST
@ratelimit(key="user", rate="10/m", method="POST", block=True)
def invite_member(request):
    """Create and send a team member invitation."""
    org = request.org
    data = request.POST
    workspace_invite = data.get("action") == "invite" or "workspace_id" in data or "role" in data
    is_htmx = request.headers.get("HX-Request")

    try:
        if workspace_invite:
            workspace = _invite_workspace(org, data.get("workspace_id"))
            org_role = OrgMembership.OrgRole.MEMBER
            assignments = [{"role": data.get("role", "")}]
        else:
            workspace = None
            org_role = data.get("org_role", OrgMembership.OrgRole.MEMBER)
            assignments = _legacy_invite_assignments(org, data)
        invitation = services.create_invitation(
            org=org,
            email=data.get("email", "").strip(),
            org_role=org_role,
            workspace_assignments=assignments,
            invited_by=request.user,
            inviter=request.user,
            workspace=workspace,
        )
    except (ValidationError, ValueError) as exc:
        error = " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
        if workspace_invite and not is_htmx:
            from .permission_views import render_users

            return render_users(request, error=error, invite_error=True)
        return HttpResponse(
            format_html('<div class="text-red-600 text-sm p-3">{}</div>', error),
            status=422,
        )

    if is_htmx:
        return render(
            request,
            "members/partials/invitation_row.html",
            {
                "invite": invitation,
                "is_admin": True,
                "invite_url": _invite_url(invitation),
            },
        )
    activate_organization(request, request.org)  # Non-htmx fallback after a successful change.
    return redirect("members:organization_users" if workspace_invite else "members:list")


def _invite_workspace(organization, workspace_id):
    workspaces = Workspace.objects.filter(organization=organization, is_archived=False)
    try:
        return workspaces.get(pk=workspace_id)
    except (Workspace.DoesNotExist, ValidationError) as exc:
        raise ValueError("Choose an active workspace in this organization.") from exc


def _legacy_invite_assignments(organization, data):
    workspace_ids = [str(pk) for pk in organization.workspaces.filter(is_archived=False).values_list("pk", flat=True)]
    selected_ids = {key[3:] for key in data if key.startswith("ws_") and not key.startswith("ws_role_")}
    if not selected_ids.issubset(workspace_ids):
        raise ValueError("Workspace does not belong to this organization.")
    return [
        {
            "workspace_id": workspace_id,
            "role": data.get(f"ws_role_{workspace_id}", WorkspaceMembership.WorkspaceRole.VIEWER),
        }
        for workspace_id in workspace_ids
        if data.get(f"ws_{workspace_id}")
    ]


# ---------------------------------------------------------------------------
# Resend / Revoke Invite
# ---------------------------------------------------------------------------


@login_required
@require_org_role("admin")
@require_POST
@ratelimit(key="user", rate="10/m", method="POST", block=True)
def resend_invite(request, invitation_id):
    """Resend an invitation email with a fresh token."""
    invitation = get_object_or_404(Invitation, id=invitation_id, organization=request.org)
    try:
        services.resend_invitation(invitation, actor=request.user)
    except ValueError as e:
        return HttpResponse(str(e), status=400)

    if request.headers.get("HX-Request"):
        return render(
            request,
            "members/partials/invitation_row.html",
            {
                "invite": invitation,
                "is_admin": True,
                "invite_url": _invite_url(invitation),
            },
        )
    activate_organization(request, request.org)  # Non-htmx fallback after a successful change.
    return redirect("members:list")


def _invite_url(invitation):
    """Build the public invitation URL using the configured public origin."""
    path = reverse("members:accept_invite", kwargs={"token": invitation.token})
    base_path = getattr(settings, "JRC_BASE_PATH", "").rstrip("/")
    if base_path and not path.startswith(f"{base_path}/"):
        path = f"{base_path}{path}"
    return settings.APP_URL.rstrip("/") + path


@login_required
@require_org_role("admin")
@require_POST
def revoke_invite(request, invitation_id):
    """Revoke a pending invitation."""
    invitation = get_object_or_404(Invitation, id=invitation_id, organization=request.org)
    try:
        services.revoke_invitation(invitation, actor=request.user)
    except ValueError as e:
        return HttpResponse(str(e), status=400)

    if request.headers.get("HX-Request"):
        return HttpResponse(status=200, headers={"HX-Trigger": "inviteRevoked"})
    activate_organization(request, request.org)  # Non-htmx fallback after a successful change.
    return redirect("members:list")


# ---------------------------------------------------------------------------
# Accept Invite
# ---------------------------------------------------------------------------


def accept_invite(request, token):
    """Accept an invitation (public - no login required for GET)."""
    try:
        invitation = Invitation.objects.select_related("organization", "invited_by", "origin_workspace").get(
            token=token
        )
    except Invitation.DoesNotExist:
        return render(request, "members/invite_expired.html", status=404)

    # Signup already claims the invitation before allauth follows its `next`
    # URL back here. Only its actual recipient may revisit that completed link;
    # never grant memberships a second time or reveal it to another visitor.
    if invitation.is_accepted:
        if (
            request.user.is_authenticated
            and invitation.accepted_by_id == request.user.pk
            and OrgMembership.objects.filter(user=request.user, organization=invitation.organization).exists()
        ):
            return redirect("dashboard")
        return render(request, "members/invite_expired.html")

    if invitation.is_expired:
        return render(request, "members/invite_expired.html")

    # Resolve workspace names for display
    ws_display = []
    origin = invitation.origin_workspace
    if origin is not None and origin.organization_id == invitation.organization_id:
        ws_display.append({"name": origin.name, "role": ""})
    for a in invitation.workspace_assignments:
        try:
            ws = Workspace.objects.get(id=a["workspace_id"], organization=invitation.organization)
            role = a.get("role", "viewer")
            if a.get("custom_role_id"):
                role = (
                    CustomRole.objects.filter(organization=invitation.organization, pk=a["custom_role_id"])
                    .values_list("name", flat=True)
                    .first()
                    or role
                )
            ws_display.append({"name": ws.name, "role": role})
        except Workspace.DoesNotExist:
            pass

    if request.method == "POST":
        if not request.user.is_authenticated:
            from django.contrib.auth.views import redirect_to_login

            return redirect_to_login(reverse("members:accept_invite", kwargs={"token": token}))

        try:
            services.accept_invitation(invitation, request.user)
        except ValueError as e:
            return render(
                request,
                "members/accept_invite.html",
                {
                    "invitation": invitation,
                    "ws_display": ws_display,
                    "error": str(e),
                    "accept_url": reverse("members:accept_invite", kwargs={"token": token}),
                },
            )

        # Redirect to the landing workspace or dashboard.
        if request.user.last_workspace_id:
            return redirect("calendar:calendar", workspace_id=request.user.last_workspace_id)
        return redirect("dashboard")

    # GET - store token in session for signup flow
    request.session["pending_invite_token"] = token

    return render(
        request,
        "members/accept_invite.html",
        {
            "invitation": invitation,
            "ws_display": ws_display,
            "accept_url": reverse("members:accept_invite", kwargs={"token": token}),
        },
    )


# ---------------------------------------------------------------------------
# Update Member Role
# ---------------------------------------------------------------------------


@login_required
@require_org_role("admin")
@require_POST
def update_member_role(request, membership_id):
    """Update a member's organization role."""
    membership = get_object_or_404(OrgMembership, id=membership_id, organization=request.org)
    new_role = request.POST.get("org_role")

    try:
        membership = services.update_member_org_role(
            request.org, membership, new_role, caller=request.user, revision=request.POST.get("revision", "")
        )
    except management.RoleChangeConflictError as exc:
        return HttpResponse(format_html('<div class="text-red-600 text-sm">{}</div>', exc.messages[0]), status=409)
    except ValueError as e:
        return HttpResponse(
            format_html('<div class="text-red-600 text-sm">{}</div>', e),
            status=422,
        )

    if request.headers.get("HX-Request"):
        # Refetch workspace memberships for this member
        org_workspace_ids = Workspace.objects.filter(organization=request.org, is_archived=False).values_list(
            "id", flat=True
        )
        ws_memberships = WorkspaceMembership.objects.filter(
            user=membership.user,
            workspace_id__in=org_workspace_ids,
        ).select_related("workspace")

        return render(
            request,
            "members/partials/member_row.html",
            {
                "member": {
                    "membership": membership,
                    "user": membership.user,
                    "workspace_memberships": list(ws_memberships),
                    "role_revision": management.member_role_revision(membership),
                },
                "is_admin": True,
                "current_user": request.user,
                "workspace_role_choices": WorkspaceMembership.WorkspaceRole.choices,
                "org_role_choices": _org_role_choices_for(request.org_membership),
            },
        )
    activate_organization(request, request.org)  # Non-htmx fallback after a successful change.
    return redirect("members:list")


# ---------------------------------------------------------------------------
# Remove Member
# ---------------------------------------------------------------------------


@login_required
@require_org_role("admin")
@require_POST
def remove_member(request, membership_id):
    """Remove a member from the organization."""
    membership = get_object_or_404(OrgMembership, id=membership_id, organization=request.org)

    try:
        services.remove_member(request.org, membership, request.user)
    except ValueError as e:
        return HttpResponse(
            f'<div class="text-red-600 text-sm">{e}</div>',
            status=422,
        )

    if request.headers.get("HX-Request"):
        return HttpResponse(status=200, headers={"HX-Trigger": "memberRemoved"})
    activate_organization(request, request.org)  # Non-htmx fallback after a successful change.
    return redirect("members:list")


# ---------------------------------------------------------------------------
# Reset Two-Factor Authentication (JR Content P2-B17)
# ---------------------------------------------------------------------------


@login_required
@require_org_role("owner")
@require_POST
def reset_member_two_factor(request, membership_id):
    """Owner turns off a member's two-factor authentication (lost phone and codes); audited."""
    from django.contrib import messages

    from apps.accounts import security_notices, twofactor

    membership = get_object_or_404(OrgMembership, id=membership_id, organization=request.org)
    if membership.user_id == request.user.id:
        return HttpResponse(
            '<div class="text-red-600 text-sm">Change your own two-factor authentication in Settings → Security.</div>',
            status=422,
        )
    with transaction.atomic():
        was_on = twofactor.reset_by_admin(
            membership.user, actor=request.user, organization=request.org, request=request
        )
        if was_on:
            security_notices.send_two_factor_notice(membership.user, enabled=False, request=request, by_owner=True)

    if request.headers.get("HX-Request"):
        org_workspace_ids = Workspace.objects.filter(organization=request.org, is_archived=False).values_list(
            "id", flat=True
        )
        ws_memberships = WorkspaceMembership.objects.filter(
            user=membership.user,
            workspace_id__in=org_workspace_ids,
        ).select_related("workspace")
        return render(
            request,
            "members/partials/member_row.html",
            {
                "member": {
                    "membership": membership,
                    "user": membership.user,
                    "workspace_memberships": list(ws_memberships),
                    "role_revision": management.member_role_revision(membership),
                },
                "is_admin": True,
                "current_user": request.user,
                "workspace_role_choices": WorkspaceMembership.WorkspaceRole.choices,
                "org_role_choices": _org_role_choices_for(request.org_membership),
            },
        )
    if was_on:
        messages.success(request, f"Two-factor authentication was reset for {membership.user.email}.")
    activate_organization(request, request.org)  # Non-htmx fallback after a successful change.
    return redirect("members:list")


# ---------------------------------------------------------------------------
# Manage Workspace Assignments
# ---------------------------------------------------------------------------


@login_required
@require_org_role("admin")
def manage_workspaces(request, membership_id):
    """GET: show workspace assignment form. POST: update assignments."""
    membership = get_object_or_404(OrgMembership, id=membership_id, organization=request.org)
    org = request.org
    org_workspaces = Workspace.objects.filter(organization=org, is_archived=False).order_by("name")

    if request.method == "POST":
        assignments = []
        for ws in org_workspaces:
            ws_key = f"ws_{ws.id}"
            if request.POST.get(ws_key):
                role = request.POST.get(
                    f"ws_role_{ws.id}",
                    WorkspaceMembership.WorkspaceRole.VIEWER,
                )
                assignments.append(
                    {
                        "workspace_id": str(ws.id),
                        "role": role,
                    }
                )

        try:
            services.update_workspace_assignments(org, membership.user, assignments, inviter=request.user)
        except ValueError as e:
            return HttpResponse(str(e), status=422)

        if request.headers.get("HX-Request"):
            # Return updated member row
            ws_memberships = WorkspaceMembership.objects.filter(
                user=membership.user,
                workspace_id__in=[ws.id for ws in org_workspaces],
            ).select_related("workspace")
            return render(
                request,
                "members/partials/member_row.html",
                {
                    "member": {
                        "membership": membership,
                        "user": membership.user,
                        "workspace_memberships": list(ws_memberships),
                        "role_revision": management.member_role_revision(membership),
                    },
                    "is_admin": True,
                    "current_user": request.user,
                    "workspace_role_choices": WorkspaceMembership.WorkspaceRole.choices,
                    "org_role_choices": _org_role_choices_for(request.org_membership),
                },
            )
        activate_organization(request, request.org)  # Non-htmx fallback after a successful change.
        return redirect("members:list")

    # GET - render assignment form
    current_ws_memberships = WorkspaceMembership.objects.filter(
        user=membership.user,
        workspace_id__in=[ws.id for ws in org_workspaces],
    ).select_related("workspace")
    current_map = {wm.workspace_id: wm for wm in current_ws_memberships}

    workspace_data = []
    for ws in org_workspaces:
        wm = current_map.get(ws.id)
        workspace_data.append(
            {
                "workspace": ws,
                "assigned": wm is not None,
                "current_role": wm.workspace_role if wm else WorkspaceMembership.WorkspaceRole.VIEWER,
            }
        )

    return render(
        request,
        "members/partials/workspace_assignments.html",
        {
            "membership": membership,
            "workspace_data": workspace_data,
            "workspace_role_choices": WorkspaceMembership.WorkspaceRole.choices,
        },
    )
