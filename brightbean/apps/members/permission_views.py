"""Browser entry points for the organization matrix and workspace members."""

from collections import defaultdict

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from django_ratelimit.decorators import ratelimit

from . import permission_management as management
from . import services
from .access import FULL_ACCESS_ORG_ROLES
from .decorators import require_org_role
from .middleware import activate_organization
from .models import CustomRole, Invitation, OrgMembership, PermissionChange, RolePermissionPolicy, WorkspaceMembership
from .permission_policy import (
    PERMISSION_GROUPS,
    builtin_permissions,
    custom_audience,
    custom_permissions,
    fixed_permission,
)
from .views import _invite_url, _org_role_choices_for


@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def permission_matrix(request, org_id):
    membership = management.org_admin(request.user, org_id)
    if membership is None:
        raise PermissionDenied("Only organization owners and admins can manage permissions.")
    organization = membership.organization
    if request.workspace and request.workspace.organization_id != org_id:
        request.workspace = request.workspace_membership = None
    request.org, request.org_membership = organization, membership
    error = ""
    if request.method == "POST":
        try:
            message = management.change_permissions(org_id, request.user, request.POST)
        except ValidationError as exc:
            error = " ".join(exc.messages)
        else:
            messages.success(request, message)
            return redirect("members:permissions", org_id=org_id)

    policy = RolePermissionPolicy.objects.filter(organization=organization).first()
    overrides = policy.overrides if policy else {}
    roles = [
        {
            "key": key,
            "name": name,
            "audience": key,
            "grants": builtin_permissions(key, overrides),
            "reset": key in overrides,
        }
        for key, name in management.BUILTIN_ROLES.items()
    ]
    custom_roles = list(CustomRole.objects.filter(organization=organization).order_by("name"))
    pending_assignments = [
        assignment.get("custom_role_id")
        for invite in Invitation.objects.filter(
            organization=organization, accepted_at__isnull=True, revoked_at__isnull=True
        )
        for assignment in invite.workspace_assignments
    ]
    assigned_ids = {
        str(role_id)
        for role_id in WorkspaceMembership.objects.filter(
            workspace__organization=organization, custom_role__isnull=False
        ).values_list("custom_role_id", flat=True)
    } | set(pending_assignments)
    choices = [(role["key"], role["name"]) for role in roles] + [(str(r.pk), r.name) for r in custom_roles]
    for role in custom_roles:
        key = str(role.pk)
        roles.append(
            {
                "key": key,
                "name": role.name,
                "audience": custom_audience(role),
                "grants": custom_permissions(role),
                "custom": True,
                "in_use": key in assigned_ids,
                "replacements": [(value, name) for value, name in choices if value not in {key, "owner"}],
            }
        )
    groups = [
        (
            group,
            [
                (
                    label,
                    [
                        (
                            role,
                            key,
                            bool(role["grants"].get(key)),
                            fixed_permission(role["audience"], key, custom=role.get("custom", False)) is not None,
                        )
                        for role in roles
                    ],
                )
                for key, label in actions
            ],
        )
        for group, actions in PERMISSION_GROUPS
    ]
    return render(
        request,
        "members/permissions.html",
        {
            "organization": organization,
            "roles": roles,
            "custom_roles": custom_roles,
            "role_choices": choices,
            "groups": groups,
            "revision": str(policy.revision) if policy else "",
            "error": error,
            "settings_active": "permissions",
            "changes": [
                {"change": change, "label": management.AUDIT_LABELS.get(change.action, change.action)}
                for change in PermissionChange.objects.filter(organization=organization)
                .select_related("workspace")
                .order_by("-created_at")[:20]
            ],
            "workspaces": organization.workspaces.order_by("name"),
        },
        status=422 if error else 200,
    )


@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
@ratelimit(key="user", rate="20/m", method="POST", block=True)
def workspace_users(request, workspace_id, legacy=False):
    manager = request.workspace_membership
    if not management.workspace_membership_manager(manager):
        raise PermissionDenied("You cannot manage users in this workspace.")
    workspace = manager.workspace
    if str(workspace.pk) != str(workspace_id):
        raise Http404
    if legacy and request.method != "POST":
        return redirect("members:workspace_users", workspace_id=workspace_id)
    error = ""
    status = None
    if request.method == "POST":
        action = request.POST.get("action")
        if action == "save_roles":
            return _save_roles(request, workspace=workspace, manager=manager)
        try:
            if action == "invite":
                invitation = services.create_invitation(
                    workspace.organization,
                    request.POST.get("email", ""),
                    OrgMembership.OrgRole.MEMBER,
                    [{"role": request.POST.get("role", "")}],
                    request.user,
                    workspace=workspace,
                )
                if invitation.last_sent_at:
                    message = "Invitation sent."
                else:
                    message = "Invitation created. Check the pending invitations for delivery status."
            elif action in {"change", "remove"}:
                management.change_workspace_member(
                    workspace,
                    request.user,
                    request.POST.get("member", ""),
                    remove=action == "remove",
                    new_role=request.POST.get("role", ""),
                    org_only=request.POST.get("org_only") == "1",
                    revision=request.POST.get("revision", ""),
                )
                message = "User removed from workspace." if action == "remove" else "Role updated."
            elif action in {"resend", "revoke"}:
                message = _update_workspace_invitation(workspace, request.user, request.POST.get("invitation"), action)
            else:
                raise ValidationError("Choose a valid workspace user action.")
        except (ValidationError, ValueError) as exc:
            error = " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
            if isinstance(exc, management.RoleChangeConflictError):
                status = 409
        else:
            messages.success(request, message)
            return redirect("members:workspace_users", workspace_id=workspace_id)

    return render_users(request, workspace=workspace, manager=manager, error=error, status=status)


@login_required
@require_org_role("admin")
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
@ratelimit(key="user", rate="20/m", method="POST", block=True)
def organization_users(request):
    if request.method != "POST":
        return render_users(request)
    action = request.POST.get("action")
    if action == "save_roles":
        return _save_roles(request)
    try:
        if action == "remove_workspace":
            management.remove_workspace_assignment(request.org, request.user, request.POST.get("assignment", ""))
            message = "User removed from workspace."
        elif action == "delete":
            membership = get_object_or_404(OrgMembership, organization=request.org, pk=request.POST.get("member", ""))
            services.remove_member(request.org, membership, request.user, revision=request.POST.get("revision", ""))
            message = "User deleted from the organization."
        else:
            raise ValidationError("Choose a valid user action.")
    except (ValidationError, ValueError) as exc:
        return render_users(request, error=" ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc))
    messages.success(request, message)
    activate_organization(request, request.org)
    return redirect("members:organization_users")


def _save_roles(request, *, workspace=None, manager=None):
    wants_json = request.headers.get("Accept") == "application/json"
    try:
        management.save_user_roles(request.org, request.user, request.POST.get("changes", ""), workspace=workspace)
    except (ValidationError, ValueError) as exc:
        error = " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
        status = 409 if isinstance(exc, management.RoleChangeConflictError) else 422
        if wants_json:
            return JsonResponse({"error": error}, status=status)
        return render_users(request, workspace=workspace, manager=manager, error=error, status=status)
    messages.success(request, "User roles saved.")
    if workspace is None:
        activate_organization(request, request.org)
    if wants_json:
        return JsonResponse({"saved": True})
    if workspace:
        return redirect("members:workspace_users", workspace_id=workspace.pk)
    return redirect("members:organization_users")


@transaction.atomic
def _update_workspace_invitation(workspace, actor, invitation_id, action):
    organization = management.lock_organization(workspace.organization_id)
    if not management.org_admin(actor, organization.pk):
        raise PermissionDenied
    invitation = get_object_or_404(Invitation, pk=invitation_id, organization=organization)
    orphaned = _invitation_has_no_live_workspace(invitation, organization)
    if not invitation.is_visible_in_workspace(workspace.pk) and not (action == "revoke" and orphaned):
        raise Http404
    if action == "resend":
        services.resend_invitation(invitation, actor=actor)
        return "Invitation resent."
    services.revoke_invitation(invitation, actor=actor)
    return "Invitation revoked."


def _invitation_has_no_live_workspace(invitation, organization):
    """Whether every explicit workspace target has since been removed or archived."""
    workspace_ids = {
        str(item.get("workspace_id")) for item in invitation.workspace_assignments if item.get("workspace_id")
    }
    if invitation.origin_workspace_id:
        workspace_ids.add(str(invitation.origin_workspace_id))
    if not workspace_ids:
        return False
    return not organization.workspaces.filter(pk__in=workspace_ids, is_archived=False).exists()


def render_users(request, *, workspace=None, manager=None, error="", invite_error=False, status=None):
    organization = workspace.organization if workspace else request.org
    org_manager = request.org_membership if manager is None or manager.is_org_access else None
    is_owner = org_manager and org_manager.org_role == OrgMembership.OrgRole.OWNER
    members = WorkspaceMembership.objects.none()
    if workspace:
        members = (
            WorkspaceMembership.objects.filter(workspace=workspace)
            .select_related("user", "custom_role")
            .order_by("user__name", "user__email")
        )
    org_members = OrgMembership.objects.filter(organization=organization).select_related("user")
    if not org_manager:
        org_members = org_members.filter(user_id__in=members.values("user_id"))
    org_by_user = {member.user_id: member for member in org_members}
    admins = {member.user_id for member in org_by_user.values() if member.org_role in FULL_ACCESS_ORG_ROLES}
    org_workspaces = list(organization.workspaces.order_by("is_archived", "name", "pk")) if org_manager else []
    workspaces_by_id = {item.pk: item for item in org_workspaces}
    assignments = defaultdict(list)
    if org_manager:
        workspace_order = {item.pk: index for index, item in enumerate(org_workspaces)}
        for assignment in WorkspaceMembership.objects.filter(
            user_id__in=org_by_user, workspace_id__in=workspaces_by_id
        ):
            assignments[assignment.user_id].append(assignment)
        for items in assignments.values():
            items.sort(key=lambda item: workspace_order[item.workspace_id])
    permissions = manager.effective_permissions if manager and not workspace.is_archived else {}
    if manager is None:
        permissions = {"invite_workspace_users": True, "change_workspace_roles": True}
    invite_workspaces = ()
    if not workspace and org_manager:
        invite_workspaces = organization.workspaces.filter(is_archived=False).order_by("name", "pk")
    can_invite = permissions.get("invite_workspace_users") and bool(workspace or invite_workspaces)
    choices = management.user_role_choices(organization, manager, org_manager)
    choice_labels = dict(choices)
    invite_role = request.POST.get("role")
    if invite_role not in choice_labels:
        invite_role = WorkspaceMembership.WorkspaceRole.VIEWER
    rows = []
    unassigned = []
    for member in members:
        org_member = org_by_user.get(member.user_id)
        rows.append(
            _user_row(
                member,
                org_member,
                org_manager,
                protected=management.protected_target(member, manager, admins),
                workspace=workspace,
            )
        )
    if org_manager:
        additional = org_members.exclude(user_id__in=members.values("user_id"))
        for member in additional.order_by("user__name", "user__email"):
            row = _user_row(
                member,
                member,
                org_manager,
                protected=member.user_id == request.user.pk,
                org_only=True,
                workspace=workspace,
            )
            if workspace and not row["org_access"]:
                row["role"] = ""
                row["role_name"] = "Unassigned"
                unassigned.append(row)
            else:
                rows.append(row)
    for row in rows + unassigned:
        user_assignments = assignments[row["member"].user_id]
        row["workspaces"] = (
            org_workspaces if row["org_access"] else [workspaces_by_id[item.workspace_id] for item in user_assignments]
        )
        if row["can_manage_org_user"]:
            row["removal_revision"] = services.removal_revision(
                row["org_member"], [item.pk for item in row["workspaces"]]
            )
            if not row["org_access"]:
                row["removable_assignments"] = [
                    (item.pk, workspaces_by_id[item.workspace_id])
                    for item in user_assignments
                    if not workspaces_by_id[item.workspace_id].is_archived
                ]
    pending = []
    if permissions.get("invite_workspace_users") or org_manager:
        for invite in Invitation.objects.filter(
            organization=organization, accepted_at__isnull=True, expires_at__gt=timezone.now()
        ).order_by("-created_at"):
            if workspace:
                entry = next(
                    (a for a in invite.workspace_assignments if a.get("workspace_id") == str(workspace.pk)), None
                )
                if not org_manager and (
                    not entry or not entry.get("workspace_invite") or invite.org_role != OrgMembership.OrgRole.MEMBER
                ):
                    continue
            else:
                entry = next((a for a in invite.workspace_assignments if a.get("workspace_invite")), None)
            visible = not workspace or invite.is_visible_in_workspace(workspace.pk)
            if org_manager and (not workspace or workspace.is_archived or not visible):
                if _invitation_has_no_live_workspace(invite, organization):
                    pending.append(
                        {
                            "invite": invite,
                            "role": f"{invite.get_org_role_display()} · Workspace removed",
                            "url": "",
                            "orphaned": True,
                        }
                    )
                    continue
                if not visible:
                    continue
            label = invite.get_org_role_display()
            if entry and invite.org_role != OrgMembership.OrgRole.ADMIN:
                role = entry.get("role", WorkspaceMembership.WorkspaceRole.VIEWER)
                label = choice_labels.get(entry.get("custom_role_id", role), management.BUILTIN_ROLES.get(role, ""))
            pending.append({"invite": invite, "role": label, "url": _invite_url(invite) if org_manager else ""})
    return render(
        request,
        "members/workspace_users.html",
        {
            "organization": organization,
            "workspace": workspace,
            "org_workspaces": org_workspaces,
            "invite_workspaces": invite_workspaces,
            "can_invite": can_invite,
            "rows": rows,
            "unassigned": unassigned,
            "role_choices": choices if workspace else _org_role_choices_for(org_manager),
            "invite_role_choices": choices,
            "invite_role": invite_role,
            "permissions": permissions,
            "pending": pending,
            "error": error,
            "invite_error": error and (invite_error or request.POST.get("action") == "invite"),
            "is_org_manager": bool(org_manager),
            "is_owner": is_owner,
            "settings_active": "members",
            "matrix_url": reverse("members:permissions", args=[organization.pk]) if org_manager else "",
            "settings_layout": "layouts/workspace_settings.html" if workspace else "layouts/settings.html",
        },
        status=status or (422 if error else 200),
    )


def _user_row(member, org_member, org_manager, *, protected, org_only=False, workspace=None):
    org_role = org_member.org_role if org_member else None
    org_access = org_role in FULL_ACCESS_ORG_ROLES
    if org_role == OrgMembership.OrgRole.OWNER:
        role, role_name = "", "Organization owner"
    elif org_access or org_only:
        role, role_name = org_role, org_member.get_org_role_display()
    else:
        role = management.role_id(member)
        role_name = member.custom_role.name if member.custom_role else member.get_workspace_role_display()
    can_manage_org_user = bool(
        org_manager
        and org_member
        and org_manager.user_id != member.user_id
        and (org_role != OrgMembership.OrgRole.OWNER or org_manager.org_role == OrgMembership.OrgRole.OWNER)
    )
    return {
        "member": member,
        "org_member": org_member if org_manager else None,
        "role": role,
        "role_name": role_name,
        "revision": management.member_role_revision(org_member, workspace, None if org_only else member),
        "protected": protected or (org_access and not can_manage_org_user),
        "org_access": org_access,
        "org_only": org_only,
        "can_manage_org_user": can_manage_org_user,
    }
