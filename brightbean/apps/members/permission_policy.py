"""Organization grants for workspace actions and the defaults for existing assignments."""

from contextvars import ContextVar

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
            ("publish_directly", "Schedule or publish directly (team workflow)"),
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
_GROUP_KEYS = {group: frozenset(key for key, _ in actions) for group, actions in PERMISSION_GROUPS}
# The built-in viewer is refused these actions
# by the workflow itself, whatever the grant says, so the matrix shows them as fixed.
READ_ONLY_REFUSED = _GROUP_KEYS["Content"] | _GROUP_KEYS["Approval and publication"] | _GROUP_KEYS["Calendar"]

# Extra checks on existing API scopes. Existing credentials keep their scopes.
ACTION_SCOPES = {
    "create_content": "create_posts",
    "move_stage": "create_posts",
    "request_changes": "approve_posts",
    "mark_published": "publish_directly",
    "change_dates": "publish_directly",
}
# Legacy client credentials were issued with approve_posts rather than create_posts.
# Only the historically available content actions may use that explicit write scope;
# publishing/date changes require a dedicated action grant or the normal publication scope.
LEGACY_CLIENT_ACTION_SCOPES = {"create_content": "approve_posts", "move_stage": "approve_posts"}

_request_overrides = ContextVar("request_role_policy_overrides", default=None)


class ReadPermissionPolicyMiddleware:
    """Reuse each organization's policy throughout a page render."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.method not in {"GET", "HEAD"}:
            return self.get_response(request)
        token = _request_overrides.set({})
        try:
            return self.get_response(request)
        finally:
            _request_overrides.reset(token)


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
        "change_dates": not viewer and ((client and not custom) or can_plan or can_create),
        "manage_formats": grants.get("manage_social_accounts", False),
        "share_board_views": not viewer,
        **{key: client and not custom for key in MEMBER_ACTIONS},
        **grants,
    }


def fixed_permission(role, key, *, custom=False):
    """The value an action always has for a role, or None when the matrix may change it.

    The built-in owner always may do everything and the viewer audience never changes content
    (the workflow refuses it whatever the grant says). Workspace users are managed only by
    organization owners/admins and the built-in client role, so the user actions of every other
    role are off. A custom role with an explicit audience inherits that audience's fixed actions.
    """
    if key in MEMBER_ACTIONS and (custom or role not in {"client", "owner"}):
        return False
    if role == "owner" and not custom:
        return True
    if role == "viewer" and key in READ_ONLY_REFUSED:
        return False
    if role == "client" and key == "publish_directly":
        return False  # Clients mark manual publication; they do not schedule publisher jobs.
    return None


def apply_fixed(role, grants, *, custom=False):
    for key in MATRIX_KEYS:
        value = fixed_permission(role, key, custom=custom)
        if value is not None:
            grants[key] = value
    return grants


def default_permissions(role):
    if role == "owner":
        return dict.fromkeys(MATRIX_KEYS, True)
    return complete_permissions(role, BUILTIN_ROLE_PERMISSIONS.get(role, {}))


def builtin_overrides(organization_id):
    snapshot = _request_overrides.get()
    if snapshot is None:
        return _read_builtin_overrides(organization_id)
    if organization_id not in snapshot:
        snapshot[organization_id] = _read_builtin_overrides(organization_id)
    return snapshot[organization_id]


def _read_builtin_overrides(organization_id):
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
    return apply_fixed(role, defaults)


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


def custom_audience(custom: CustomRole, role=None):
    """The workflow audience of a custom role: the assignment's stored role, else the role's own."""
    return role or custom.base_role or "contributor"


def custom_permissions(custom: CustomRole, role=None):
    audience = custom_audience(custom, role)
    grants = complete_permissions(audience, custom.permissions, custom=True)
    # Older assignments use their stored audience for workflow checks while retaining their explicit grants.
    return apply_fixed(custom_audience(custom), grants, custom=True)
