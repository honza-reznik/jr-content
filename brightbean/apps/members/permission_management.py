"""Permission management for the organization and its individual workspaces."""

import json
from uuid import UUID, uuid4

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils.crypto import salted_hmac

from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

from .access import FULL_ACCESS_ORG_ROLES, effective_workspace_membership
from .models import CustomRole, Invitation, OrgMembership, PermissionChange, RolePermissionPolicy, WorkspaceMembership
from .permission_policy import (
    MATRIX_KEYS,
    builtin_overrides,
    builtin_permissions,
    custom_audience,
    custom_permissions,
    default_permissions,
    fixed_permission,
)

BUILTIN_ROLES = dict(WorkspaceMembership.WorkspaceRole.choices)
ORGANIZATION_ADMIN_ROLE = OrgMembership.OrgRole.ADMIN
# The agency calls the workspace manager "admin" (KB aplikace/architektura.md, section 7). Only
# organization owners and admins hand out these roles or change people who have them (JRC-88).
ADMIN_ROLES = frozenset({"owner", "manager"})
CLIENT_ASSIGNABLE_ROLES = frozenset({"editor", "contributor", "viewer", "client"})
# Only the original content workflow grants may be delegated beyond the client's own grants.
# A matrix edit must never turn this exception into a new administrative capability.
CLIENT_CONTENT_DELEGATION = frozenset(
    {
        "create_content",
        "create_posts",
        "edit_others_posts",
        "move_stage",
        "move_to_trash",
        "restore_from_trash",
        "purge_trash",
        "approve_posts",
        "request_changes",
        "publish_directly",
        "mark_published",
        "change_dates",
        "upload_media",
        "edit_media",
        "delete_media",
        "manage_media",
        "use_inbox",
        "reply_from_inbox",
    }
)


AUDIT_LABELS = {
    "permissions_saved": "Permissions saved",
    "role_created": "Role created",
    "role_renamed": "Role renamed",
    "role_deleted": "Role deleted",
    "role_reset": "Role reset to default",
    "workspace_role_changed": "Workspace role changed",
    "workspace_member_removed": "User removed from workspace",
    "workspace_invited": "User invited",
    "org_invited": "Organization invitation created",
    "org_invite_accepted": "Organization invitation accepted",
    "org_invite_resent": "Organization invitation resent",
    "org_invite_revoked": "Organization invitation revoked",
    "workspace_invite_accepted": "Invitation accepted",
    "workspace_invite_resent": "Invitation resent",
    "workspace_invite_revoked": "Invitation revoked",
    "org_role_changed": "Organization role changed",
    "org_member_removed": "User removed from organization",
    "workspace_assignments_changed": "Workspace assignments changed",
}


def audit(organization, actor, action, details, *, workspace=None):
    PermissionChange.objects.create(
        organization=organization,
        workspace=workspace,
        actor=actor,
        actor_email=actor.email if actor is not None else "",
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


def may_assign(manager, role, custom=None):
    """Whether ``manager`` may give somebody this role, or change somebody who has it.

    The workspace client may delegate only their own grants plus baseline content
    grants of the editor/contributor built-ins. Admin and owner audiences are reserved.
    """
    if manager.is_org_access:
        return True
    if custom is None:
        if role not in CLIENT_ASSIGNABLE_ROLES:
            return False
        grants = builtin_permissions(role, builtin_overrides(manager.workspace.organization_id))
        baseline = builtin_permissions(role, {}) if role in {"editor", "contributor"} else {}
        exceptions = {key for key in CLIENT_CONTENT_DELEGATION if baseline.get(key)}
    else:
        if custom.organization_id != manager.workspace.organization_id or custom_audience(custom, role) in ADMIN_ROLES:
            return False
        grants = custom_permissions(custom, role)
        exceptions = set()
    own = manager.effective_permissions
    return all(own.get(key, False) or key in exceptions for key, granted in grants.items() if granted)


def role_choices(organization, manager=None, *, exclude=None):
    builtin = [(key, name, key, None) for key, name in BUILTIN_ROLES.items()]
    custom = [
        (str(role.pk), role.name, role.base_role or "contributor", role)
        for role in CustomRole.objects.filter(organization=organization).exclude(pk=exclude).order_by("name")
    ]
    return [
        (value, name)
        for value, name, base, role in builtin + custom
        if manager is None or may_assign(manager, base, role)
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


def assignable_role(manager, value):
    """Resolve a role chosen in a workspace form and refuse one ``manager`` may not assign."""
    base, custom = resolve_role(manager.workspace.organization, value)
    if not may_assign(manager, base, custom):
        raise PermissionDenied("You cannot assign this role.")
    return base, custom


def user_role_choices(organization, manager, org_membership):
    choices = role_choices(organization, manager)
    if org_membership and org_membership.org_role == OrgMembership.OrgRole.OWNER:
        choices.insert(0, (ORGANIZATION_ADMIN_ROLE, "Admin"))
    return choices


def require_admin_grant(org_membership):
    if not org_membership or org_membership.org_role != OrgMembership.OrgRole.OWNER:
        raise PermissionDenied("Only organization owners can assign the Admin role.")


def protected_target(membership, manager, admins):
    """Keep clients from changing privileged memberships and prevent self-edits."""
    return membership.user_id == manager.user_id or (
        not manager.is_org_access
        and (membership.user_id in admins or not may_assign(manager, membership.workspace_role, membership.custom_role))
    )


def active_workspace_owners():
    # Historical custom assignments with an owner audience do not guarantee owner rights.
    return WorkspaceMembership.objects.filter(workspace_role="owner", custom_role__isnull=True, user__is_active=True)


def ensure_workspace_owner_remains(membership, new_role=None):
    if (
        membership.workspace_role == "owner"
        and new_role != "owner"
        and not active_workspace_owners()
        .filter(workspace_id=membership.workspace_id)
        .exclude(pk=membership.pk)
        .exists()
    ):
        raise ValidationError("The last workspace owner must keep their role.")


def ensure_organization_owner_remains(membership, message):
    if (
        membership.org_role == OrgMembership.OrgRole.OWNER
        and not OrgMembership.objects.filter(
            organization_id=membership.organization_id, org_role="owner", user__is_active=True
        )
        .exclude(pk=membership.pk)
        .exists()
    ):
        raise ValidationError(message)


@transaction.atomic
def delete_user_account(user):
    """Check both levels under the organization locks used by membership changes."""
    org_memberships = OrgMembership.objects.filter(user=user)
    workspace_memberships = WorkspaceMembership.objects.filter(user=user)
    organizations = Organization.objects.filter(pk__in=org_memberships.values("organization_id")) | (
        Organization.objects.filter(pk__in=workspace_memberships.values("workspace__organization_id"))
    )
    list(organizations.order_by("pk").select_for_update().values_list("pk", flat=True))
    for membership in org_memberships.filter(org_role=OrgMembership.OrgRole.OWNER).select_related("organization"):
        ensure_organization_owner_remains(
            membership,
            f"You are the sole owner of: {membership.organization.name}. "
            "Transfer ownership or delete the organization before deleting your account.",
        )
    for membership in workspace_memberships.filter(workspace_role=WorkspaceMembership.WorkspaceRole.OWNER):
        ensure_workspace_owner_remains(membership)
    user.delete()


@transaction.atomic
def change_workspace_member(workspace, actor, membership_id, *, remove=False, new_role="", org_only=False, revision=""):
    organization = lock_organization(workspace.organization_id)
    workspace = get_object_or_404(Workspace, pk=workspace.pk, organization=organization)
    manager = workspace_manager(actor, workspace, "remove_workspace_users" if remove else "change_workspace_roles")
    _change_workspace_member(
        workspace,
        manager,
        membership_id,
        remove=remove,
        new_role=new_role,
        org_only=org_only,
        revision=None if remove else revision,
    )


class RoleChangeConflictError(ValidationError):
    def __init__(self):
        super().__init__(
            "User roles changed in another window or this form is outdated. "
            "Refresh the page and review the current roles before trying again."
        )


@transaction.atomic
def remove_workspace_assignment(organization, actor, assignment_id):
    organization = lock_organization(organization.pk)
    if not org_admin(actor, organization.pk):
        raise PermissionDenied
    assignment = get_object_or_404(
        WorkspaceMembership.objects.select_related("workspace"), pk=assignment_id, workspace__organization=organization
    )
    if OrgMembership.objects.filter(
        organization=organization, user_id=assignment.user_id, org_role__in=FULL_ACCESS_ORG_ROLES
    ).exists():
        raise ValidationError("This user has access through their organization role.")
    manager = workspace_manager(actor, assignment.workspace, "remove_workspace_users")
    _change_workspace_member(assignment.workspace, manager, assignment.pk, remove=True)


def member_role_revision(org_member, workspace=None, target=None):
    state = (
        str(org_member.pk) if org_member else "",
        org_member.org_role if org_member else "",
        str(workspace.pk) if workspace else "",
        str(target.pk) if target else "",
        target.workspace_role if target else "",
        str(target.custom_role_id) if target else "",
    )
    return salted_hmac("members.user-role", json.dumps(state), algorithm="sha256").hexdigest()


def _read_role_changes(payload):
    try:
        changes = json.loads(payload)
        if not isinstance(changes, list):
            raise ValueError
        seen = set()
        result = []
        for item in changes:
            member_id = UUID(item["member"])
            role, revision, org_only = item["role"], item["revision"], item["org_only"]
            if (
                member_id in seen
                or not isinstance(role, str)
                or not 1 <= len(role) <= 36
                or not isinstance(revision, str)
                or not isinstance(org_only, bool)
            ):
                raise ValueError
            seen.add(member_id)
            result.append((member_id, role, revision, org_only))
        return result
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValidationError("Choose valid user roles.") from exc


@transaction.atomic
def save_user_roles(organization, actor, payload, *, workspace=None):
    """Apply the submitted changes under the same lock as the single-member actions."""
    from .services import update_member_org_role

    changes = _read_role_changes(payload)
    organization = lock_organization(organization.pk)
    if workspace is None:
        if not org_admin(actor, organization.pk):
            raise PermissionDenied
        memberships = OrgMembership.objects.filter(organization=organization).in_bulk(
            [member_id for member_id, _, _, _ in changes]
        )
        for member_id, role, revision, _ in changes:
            target = memberships.get(member_id)
            if target is None:
                raise RoleChangeConflictError
            if target.user_id == actor.pk:
                raise PermissionDenied("You cannot change your own role.")
            update_member_org_role(organization, target, role, caller=actor, revision=revision)
        return

    workspace = get_object_or_404(Workspace, pk=workspace.pk, organization=organization)
    manager = workspace_manager(actor, workspace, "change_workspace_roles")
    # Assign new owners first so an ownership handoff can be saved on a single page.
    for member_id, role, revision, org_only in sorted(changes, key=lambda change: change[1] != "owner"):
        try:
            _change_workspace_member(workspace, manager, member_id, new_role=role, org_only=org_only, revision=revision)
        except Http404 as exc:
            raise RoleChangeConflictError from exc


def _change_workspace_member(
    workspace, manager, membership_id, *, remove=False, new_role="", org_only=False, revision=None
):
    from .services import update_member_org_role

    organization, actor = workspace.organization, manager.user
    org_members = OrgMembership.objects.filter(organization=organization).select_related("user")
    if org_only:
        if not manager.is_org_access or remove:
            raise PermissionDenied
        org_target = get_object_or_404(org_members, pk=membership_id)
        if WorkspaceMembership.objects.filter(workspace=workspace, user=org_target.user).exists():
            if revision is not None:
                raise RoleChangeConflictError
            raise ValidationError("This user already has a role in this workspace.")
        target = WorkspaceMembership(workspace=workspace, user=org_target.user)
    else:
        target = get_object_or_404(
            WorkspaceMembership.objects.select_related("user", "custom_role"), pk=membership_id, workspace=workspace
        )
        org_target = org_members.filter(user_id=target.user_id).first()
    if revision is not None and revision != member_role_revision(org_target, workspace, None if org_only else target):
        raise RoleChangeConflictError
    has_org_access = org_target and org_target.org_role in FULL_ACCESS_ORG_ROLES
    admins = {target.user_id} if has_org_access else set()
    if protected_target(target, manager, admins):
        raise PermissionDenied("You cannot change this user's workspace membership.")
    before = None if org_only else role_id(target)
    if remove:
        ensure_workspace_owner_remains(target)
        target.delete()
        action, after = "workspace_member_removed", None
    else:
        if new_role == ORGANIZATION_ADMIN_ROLE:
            require_admin_grant(org_admin(actor, organization.pk))
            if org_target is None:
                org_target = OrgMembership.objects.create(organization=organization, user=target.user)
            update_member_org_role(organization, org_target, new_role, caller=actor)
            return
        base, custom = assignable_role(manager, new_role)
        if has_org_access:
            update_member_org_role(organization, org_target, OrgMembership.OrgRole.MEMBER, caller=actor)
        if before == new_role:
            return
        if not org_only:
            ensure_workspace_owner_remains(target, base)
        target.workspace_role, target.custom_role = base, custom
        if org_only:
            target.save(force_insert=True)
        else:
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
            organization=organization, accepted_at__isnull=True, revoked_at__isnull=True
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
        audience = custom_audience(custom) if custom else key
        after = {}
        for permission in MATRIX_KEYS:
            fixed = fixed_permission(audience, permission, custom=custom is not None)
            after[permission] = fixed if fixed is not None else data.get(f"{key}.{permission}") == "on"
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
        other_owners = active_workspace_owners().exclude(custom_role=custom)
        if owner_workspaces.exclude(workspace_id__in=other_owners.values("workspace_id")).exists():
            raise ValidationError("The last workspace owner must keep their role.")
        workspace_ids = list(assignments.order_by("workspace_id").values_list("workspace_id", flat=True).distinct())
        assignments.update(workspace_role=base, custom_role=role)
        if getattr(settings, "JRC_FF_SYNC_ENABLED", False):
            from apps.jrc_video.services import queue_workspace

            for workspace_id in workspace_ids:
                queue_workspace(workspace_id)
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
