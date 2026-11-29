"""Permission management for the organization and its individual workspaces."""

from uuid import uuid4

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone

from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

from .access import FULL_ACCESS_ORG_ROLES, effective_workspace_membership
from .models import CustomRole, Invitation, OrgMembership, PermissionChange, RolePermissionPolicy, WorkspaceMembership
from .permission_policy import MATRIX_KEYS, builtin_permissions, custom_permissions, default_permissions

BUILTIN_ROLES = dict(WorkspaceMembership.WorkspaceRole.choices)


def audit(organization, actor, action, details, *, workspace=None):
    PermissionChange.objects.create(
        organization=organization,
        workspace=workspace,
        actor=actor,
        actor_email=actor.email,
        action=action,
        details=details,
    )


def lock_organization(organization_id):
    return get_object_or_404(Organization.objects.select_for_update(), pk=organization_id, deleted_at__isnull=True)


def org_admin(actor, organization_id):
    if not actor.is_active:
        return None
    return (
        OrgMembership.objects.filter(
            organization_id=organization_id,
            organization__deleted_at__isnull=True,
            user=actor,
            org_role__in=FULL_ACCESS_ORG_ROLES,
        )
        .select_related("organization")
        .first()
    )


def workspace_membership_manager(membership):
    return bool(
        membership
        and membership.user.is_active
        and (
            membership.is_org_access
            or (
                not membership.workspace.is_archived
                and membership.workspace_role == "client"
                and membership.custom_role_id is None
            )
        )
    )


def workspace_manager(actor, workspace, action):
    membership = effective_workspace_membership(actor, workspace)
    if not workspace_membership_manager(membership) or not membership.effective_permissions.get(action):
        raise PermissionDenied("You cannot manage users in this workspace.")
    if workspace.is_archived:
        raise PermissionDenied("This workspace is archived.")
    return membership


def role_choices(organization, *, allow_owner=True, exclude=None):
    return [(key, name) for key, name in BUILTIN_ROLES.items() if allow_owner or key != "owner"] + [
        (str(role.pk), role.name)
        for role in CustomRole.objects.filter(organization=organization).exclude(pk=exclude).order_by("name")
    ]


def resolve_role(organization, value, *, allow_owner=True):
    if value in BUILTIN_ROLES:
        if value == "owner" and not allow_owner:
            raise PermissionDenied("You cannot assign the workspace owner role.")
        return value, None
    try:
        custom = CustomRole.objects.get(organization=organization, pk=value)
    except (CustomRole.DoesNotExist, ValidationError) as exc:
        raise ValidationError("Choose a role from this organization.") from exc
    base_role = custom.base_role or "contributor"
    if base_role == "owner":
        raise ValidationError("Choose a role with a valid workspace audience.")
    return base_role, custom


def role_id(membership):
    return str(membership.custom_role_id or membership.workspace_role)


def protected_target(membership, manager, admins):
    """Organization roles are changed only on the existing organization members page."""
    return membership.user_id == manager.user_id or (
        not manager.is_org_access and (membership.user_id in admins or membership.workspace_role == "owner")
    )


def ensure_workspace_owner_remains(membership, new_role=None):
    if (
        membership.workspace_role == "owner"
        and new_role != "owner"
        and not WorkspaceMembership.objects.filter(workspace_id=membership.workspace_id, workspace_role="owner")
        .exclude(pk=membership.pk)
        .exists()
    ):
        raise ValidationError("The last workspace owner must keep their role.")


@transaction.atomic
def change_workspace_member(workspace, actor, membership_id, *, remove=False, new_role=""):
    organization = lock_organization(workspace.organization_id)
    workspace = get_object_or_404(Workspace, pk=workspace.pk, organization=organization)
    manager = workspace_manager(actor, workspace, "remove_workspace_users" if remove else "change_workspace_roles")
    target = get_object_or_404(
        WorkspaceMembership.objects.select_related("user"), pk=membership_id, workspace=workspace
    )
    admins = set(
        OrgMembership.objects.filter(
            organization=organization, user_id=target.user_id, org_role__in=FULL_ACCESS_ORG_ROLES
        ).values_list("user_id", flat=True)
    )
    if protected_target(target, manager, admins):
        raise PermissionDenied("You cannot change this user's workspace membership.")
    before = role_id(target)
    if remove:
        ensure_workspace_owner_remains(target)
        target.delete()
        action, after = "workspace_member_removed", None
    else:
        base, custom = resolve_role(organization, new_role, allow_owner=manager.is_org_access)
        if before == new_role:
            return
        ensure_workspace_owner_remains(target, base)
        target.workspace_role, target.custom_role = base, custom
        target.save(update_fields=["workspace_role", "custom_role"])
        action, after = "workspace_role_changed", new_role
    audit(
        organization,
        actor,
        action,
        {"user": str(target.user_id), "email": target.user.email, "before": before, "after": after},
        workspace=workspace,
    )


def _role_name(organization, name, *, exclude=None):
    name = name.strip()
    if not name or len(name) > 100:
        raise ValidationError("Enter a role name of 1 to 100 characters.")
    if name.casefold() in {label.casefold() for label in BUILTIN_ROLES.values()} or name.casefold() == "admin":
        raise ValidationError("Choose a name different from the built-in roles.")
    if CustomRole.objects.filter(organization=organization, name__iexact=name).exclude(pk=exclude).exists():
        raise ValidationError("A role with that name already exists.")
    return name


def pending_role_invitations(organization, custom_id):
    return [
        invite
        for invite in Invitation.objects.filter(
            organization=organization, accepted_at__isnull=True, expires_at__gt=timezone.now()
        )
        if any(a.get("custom_role_id") == str(custom_id) for a in invite.workspace_assignments)
    ]


@transaction.atomic
def change_permissions(organization_id, actor, data):
    organization = lock_organization(organization_id)
    if not org_admin(actor, organization.pk):
        raise PermissionDenied
    policy = RolePermissionPolicy.objects.filter(organization=organization).first()
    overrides = policy.overrides.copy() if policy else {}
    action = data.get("action")
    role = data.get("role", "")
    if action == "create":
        base, source = resolve_role(organization, data.get("source", ""))
        grants = custom_permissions(source) if source else builtin_permissions(base, overrides)
        created = CustomRole.objects.create(
            organization=organization,
            name=_role_name(organization, data.get("name", "")),
            base_role="manager" if base == "owner" else base,
            permissions={key: bool(grants.get(key)) for key in MATRIX_KEYS},
        )
        audit(
            organization,
            actor,
            "role_created",
            {"role": str(created.pk), "name": created.name, "source": data.get("source")},
        )
        return "Role created."
    if action == "save":
        return _save_matrix(organization, actor, policy, overrides, data)
    base, custom = resolve_role(organization, role)
    if action == "reset" and custom is None and base != "owner":
        if role in overrides:
            before = overrides.pop(role)
            _save_policy(policy, overrides)
            audit(organization, actor, "role_reset", {"role": role, "before": before})
        return "Default permissions restored."
    if custom is not None and action == "rename":
        name = _role_name(organization, data.get("name", ""), exclude=custom.pk)
        if name != custom.name:
            audit(organization, actor, "role_renamed", {"role": role, "before": custom.name, "after": name})
            custom.name = name
            custom.save(update_fields=["name", "updated_at"])
        return "Role renamed."
    if custom is not None and action == "delete":
        _delete_role(organization, actor, custom, data.get("replacement", ""))
        return "Role deleted."
    raise ValidationError("Choose a valid permissions action.")


def _save_policy(policy, overrides):
    policy.overrides = overrides
    policy.revision = uuid4()
    policy.save(update_fields=["overrides", "revision"])


def _save_matrix(organization, actor, policy, overrides, data):
    roles = {
        **{key: None for key in BUILTIN_ROLES if key != "owner"},
        **{str(role.pk): role for role in CustomRole.objects.filter(organization=organization)},
    }
    # A page left open while roles are created/deleted or permissions change
    # must not silently clear newly added columns or undo another admin's save.
    revision = str(policy.revision) if policy else ""
    if data.get("revision") != revision or set(data.getlist("columns")) != set(roles):
        raise ValidationError("Permissions changed since you opened this page. Review the latest values and try again.")
    changes = {}
    for key, custom in roles.items():
        before = custom_permissions(custom) if custom else builtin_permissions(key, overrides)
        after = {permission: data.get(f"{key}.{permission}") == "on" for permission in MATRIX_KEYS}
        delta = {
            permission: [bool(before.get(permission)), after[permission]]
            for permission in MATRIX_KEYS
            if bool(before.get(permission)) != after[permission]
        }
        if not delta:
            continue
        changes[key] = delta
        if custom:
            # Leave untouched legacy action fallbacks for assignments with different audiences.
            custom.permissions = {
                **custom.permissions,
                **{permission: values[1] for permission, values in delta.items()},
            }
            custom.save(update_fields=["permissions", "updated_at"])
        else:
            defaults = default_permissions(key)
            differences = {
                permission: value for permission, value in after.items() if value != bool(defaults.get(permission))
            }
            if differences:
                overrides[key] = differences
            else:
                overrides.pop(key, None)
    if changes:
        if policy is None:
            RolePermissionPolicy.objects.create(organization=organization, overrides=overrides)
        else:
            _save_policy(policy, overrides)
        audit(organization, actor, "permissions_saved", changes)
    return "Permissions saved."


def _delete_role(organization, actor, custom, replacement):
    assignments = WorkspaceMembership.objects.filter(workspace__organization=organization, custom_role=custom)
    invites = pending_role_invitations(organization, custom.pk)
    count = assignments.count()
    if count or invites:
        if not replacement or replacement == str(custom.pk):
            raise ValidationError("Choose a replacement role for users and pending invitations.")
        base, role = resolve_role(organization, replacement, allow_owner=False)
        owner_workspaces = assignments.filter(workspace_role="owner").values("workspace_id")
        other_owners = WorkspaceMembership.objects.filter(workspace_role="owner").exclude(custom_role=custom)
        if owner_workspaces.exclude(workspace_id__in=other_owners.values("workspace_id")).exists():
            raise ValidationError("The last workspace owner must keep their role.")
        assignments.update(workspace_role=base, custom_role=role)
        for invite in invites:
            for assignment in invite.workspace_assignments:
                if assignment.get("custom_role_id") == str(custom.pk):
                    assignment["role"] = base
                    if role is None:
                        assignment.pop("custom_role_id")
                    else:
                        assignment["custom_role_id"] = str(role.pk)
            invite.save(update_fields=["workspace_assignments"])
    audit(
        organization,
        actor,
        "role_deleted",
        {
            "role": str(custom.pk),
            "name": custom.name,
            "replacement": replacement,
            "members": count,
            "invitations": len(invites),
        },
    )
    custom.delete()
