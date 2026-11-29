"""Organization grants for workspace actions and the defaults for existing assignments."""

from django.core.cache import cache
from django.db import connections

from .models import BUILTIN_ROLE_PERMISSIONS, CustomRole, RolePermissionPolicy

PERMISSION_GROUPS = (
    (
        "Content",
        (
            ("create_content", "Create content on the board"),
            ("create_posts", "Create posts and edit own content"),
            ("edit_others_posts", "Edit other people's content"),
            ("move_stage", "Move content between stages"),
            ("move_to_trash", "Move to Trash"),
            ("restore_from_trash", "Restore from Trash"),
            ("purge_trash", "Permanently delete from Trash"),
        ),
    ),
    (
        "Approval and publication",
        (
            ("approve_posts", "Approve or reject content"),
            ("request_changes", "Request changes"),
            ("publish_directly", "Schedule or publish directly"),
            ("mark_published", "Mark as published and download final files"),
        ),
    ),
    ("Calendar", (("change_dates", "Change publication dates"),)),
    (
        "Settings",
        (
            ("manage_workspace_settings", "Manage workspace settings"),
            ("manage_social_accounts", "Manage channels"),
            ("manage_formats", "Manage channel formats"),
            ("share_board_views", "Save board views for everyone"),
        ),
    ),
    (
        "Users",
        (
            ("invite_workspace_users", "Invite users"),
            ("change_workspace_roles", "Change user roles"),
            ("remove_workspace_users", "Remove users"),
        ),
    ),
    (
        "Media",
        (
            ("upload_media", "Upload media"),
            ("edit_media", "Edit media"),
            ("delete_media", "Delete media"),
            ("manage_media", "Manage media folders"),
        ),
    ),
    (
        "Analytics and inbox",
        (
            ("view_analytics", "View analytics"),
            ("use_inbox", "Use the inbox"),
            ("reply_from_inbox", "Reply from the inbox"),
        ),
    ),
)
MATRIX_KEYS = tuple(key for _, actions in PERMISSION_GROUPS for key, _ in actions)
MEMBER_ACTIONS = frozenset({"invite_workspace_users", "change_workspace_roles", "remove_workspace_users"})

# Extra checks on existing API scopes. Existing credentials keep their scopes.
ACTION_SCOPES = {
    "create_content": "create_posts",
    "move_stage": "create_posts",
    "request_changes": "approve_posts",
    "mark_published": "publish_directly",
    "change_dates": "publish_directly",
}


def complete_permissions(role, grants, *, custom=False):
    """Read older custom-role JSON using the action rules in force when it was written."""
    client = role == "client"
    viewer = role == "viewer"
    can_create = grants.get("create_posts", False)
    can_plan = grants.get("publish_directly", False)
    can_restore = not viewer and (grants.get("move_to_trash", False) if client else can_create)
    return {
        "create_content": can_create or (client and not custom),
        "move_stage": can_create or (client and not custom),
        "move_to_trash": not viewer and (can_restore or grants.get("move_to_trash", False)),
        "restore_from_trash": can_restore,
        "purge_trash": can_restore,
        "request_changes": grants.get("approve_posts", False),
        "mark_published": not viewer and (client or can_plan),
        "change_dates": not viewer and ((client and not custom) or can_plan),
        "manage_formats": grants.get("manage_social_accounts", False),
        "share_board_views": not viewer,
        **{key: client and not custom for key in MEMBER_ACTIONS},
        **grants,
    }


def default_permissions(role):
    if role == "owner":
        return dict.fromkeys(MATRIX_KEYS, True)
    return complete_permissions(role, BUILTIN_ROLE_PERMISSIONS.get(role, {}))


def builtin_overrides(organization_id):
    # Read the committed revision before consulting the cache. A reader
    # filling an old key after a concurrent save cannot republish old grants.
    policies = RolePermissionPolicy.objects.filter(organization_id=organization_id)
    revision = policies.values_list("revision", flat=True).first()
    if revision is None:
        return {}
    key = f"workspace-role-policy:{organization_id}:{revision}"
    # Never cache a state that could be rolled back. If a writer won between
    # the revision query and the payload query, read that newer payload.
    if connections[policies.db].in_atomic_block:
        return policies.values_list("overrides", flat=True).first() or {}
    overrides = cache.get_or_set(
        key, lambda: policies.filter(revision=revision).values_list("overrides", flat=True).first(), 300
    )
    if overrides is None:
        return policies.values_list("overrides", flat=True).first() or {}
    return overrides


def builtin_permissions(role, overrides):
    defaults = default_permissions(role)
    if role != "owner":
        defaults.update(overrides.get(role, {}))
    return defaults


def membership_permissions(membership):
    role = membership.workspace_role
    organization_id = membership.workspace.organization_id
    if membership.custom_role_id:
        custom = membership.custom_role
        if custom.organization_id != organization_id:
            return {}
        return custom_permissions(custom, role)
    if role == "owner":
        return default_permissions(role)
    return builtin_permissions(role, builtin_overrides(organization_id))


def custom_permissions(custom: CustomRole, role=None):
    return complete_permissions(role or custom.base_role or "contributor", custom.permissions, custom=True)
