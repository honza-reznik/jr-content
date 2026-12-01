"""Browser entry points for the organization matrix and workspace members."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from django_ratelimit.decorators import ratelimit

from . import permission_management as management
from . import services
from .access import FULL_ACCESS_ORG_ROLES
from .models import CustomRole, Invitation, OrgMembership, PermissionChange, RolePermissionPolicy, WorkspaceMembership
from .permission_policy import (
    PERMISSION_GROUPS,
    builtin_permissions,
    custom_audience,
    custom_permissions,
    fixed_permission,
)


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
        for invite in Invitation.objects.filter(organization=organization, accepted_at__isnull=True)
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
def workspace_users(request, workspace_id):
    manager = request.workspace_membership
    if not management.workspace_membership_manager(manager):
        raise PermissionDenied("You cannot manage users in this workspace.")
    workspace = manager.workspace
    if str(workspace.pk) != str(workspace_id):
        from django.http import Http404

        raise Http404
    error = ""
    if request.method == "POST":
        action = request.POST.get("action")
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
                )
                message = "User removed." if action == "remove" else "Role updated."
            else:
                raise ValidationError("Choose a valid workspace user action.")
        except (ValidationError, ValueError) as exc:
            error = " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
        else:
            messages.success(request, message)
            return redirect("members:workspace_users", workspace_id=workspace_id)

    members = (
        WorkspaceMembership.objects.filter(workspace=workspace)
        .select_related("user", "custom_role")
        .order_by("user__name", "user__email")
    )
    admins = {
        m.user_id: m.get_org_role_display()
        for m in OrgMembership.objects.filter(
            organization=workspace.organization,
            org_role__in=FULL_ACCESS_ORG_ROLES,
            user_id__in=members.values("user_id"),
        )
    }
    rows = [
        {
            "member": member,
            "role": management.role_id(member),
            "role_name": admins.get(
                member.user_id, member.custom_role.name if member.custom_role else member.get_workspace_role_display()
            ),
            "protected": management.protected_target(member, manager, admins),
            "org_access": member.user_id in admins,
        }
        for member in members
    ]
    if manager.is_org_access:
        implicit = (
            OrgMembership.objects.filter(organization=workspace.organization, org_role__in=FULL_ACCESS_ORG_ROLES)
            .exclude(user_id__in=members.values("user_id"))
            .select_related("user")
            .order_by("user__name", "user__email")
        )
        rows.extend(
            {
                "member": member,
                "role_name": member.get_org_role_display(),
                "protected": True,
                "org_access": True,
            }
            for member in implicit
        )
    permissions = manager.effective_permissions if not workspace.is_archived else {}
    choices = management.role_choices(workspace.organization, manager)
    choice_labels = dict(choices)
    pending = []
    if permissions.get("invite_workspace_users"):
        for invite in Invitation.objects.filter(
            organization=workspace.organization, accepted_at__isnull=True, expires_at__gt=timezone.now()
        ).order_by("-created_at"):
            for entry in invite.workspace_assignments:
                if entry.get("workspace_id") == str(workspace.pk) and (
                    manager.is_org_access or entry.get("workspace_invite")
                ):
                    pending.append(
                        {
                            "invite": invite,
                            "role": choice_labels.get(
                                entry.get("custom_role_id", entry["role"]),
                                management.BUILTIN_ROLES.get(entry["role"], ""),
                            ),
                        }
                    )
    return render(
        request,
        "members/workspace_users.html",
        {
            "workspace": workspace,
            "rows": rows,
            "role_choices": choices,
            "permissions": permissions,
            "pending": pending,
            "error": error,
            "matrix_url": reverse("members:permissions", args=[workspace.organization_id])
            if manager.is_org_access
            else "",
        },
        status=422 if error else 200,
    )
