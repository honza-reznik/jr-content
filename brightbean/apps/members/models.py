import secrets
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

from apps.common.managers import OrgScopedManager


class OrgMembership(models.Model):
    class OrgRole(models.TextChoices):
        OWNER = "owner", "Owner"
        ADMIN = "admin", "Admin"
        MEMBER = "member", "Member"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="org_memberships",
    )
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    org_role = models.CharField(max_length=20, choices=OrgRole.choices, default=OrgRole.MEMBER)
    invited_at = models.DateTimeField(auto_now_add=True)
    accepted_at = models.DateTimeField(blank=True, null=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "members_org_membership"
        unique_together = [("user", "organization")]

    def __str__(self):
        return f"{self.user.email} - {self.organization.name} ({self.org_role})"


class WorkspaceMembership(models.Model):
    class WorkspaceRole(models.TextChoices):
        OWNER = "owner", "Owner"
        MANAGER = "manager", "Manager"
        EDITOR = "editor", "Editor"
        CONTRIBUTOR = "contributor", "Contributor"
        CLIENT = "client", "Client"
        VIEWER = "viewer", "Viewer"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="workspace_memberships",
    )
    workspace = models.ForeignKey(
        "workspaces.Workspace",
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    workspace_role = models.CharField(
        max_length=20,
        choices=WorkspaceRole.choices,
        default=WorkspaceRole.VIEWER,
    )
    custom_role = models.ForeignKey(
        "CustomRole",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="memberships",
    )
    added_at = models.DateTimeField(auto_now_add=True)
    last_active_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "members_workspace_membership"
        unique_together = [("user", "workspace")]

    def __str__(self):
        role = self.custom_role.name if self.custom_role else self.workspace_role
        return f"{self.user.email} - {self.workspace.name} ({role})"

    # P2-B30: a stored membership; ``OrgAccessMembership`` (access of an organization owner/admin) says True.
    is_org_access = False

    @property
    def effective_permissions(self):
        """Return the effective permission dict for this membership."""
        from .permission_policy import membership_permissions

        return membership_permissions(self)


class OrgAccessMembership(WorkspaceMembership):
    """The access an organization owner or admin has to a workspace of their organization (P2-B30, JRC-55).

    Built in memory only by ``apps.members.access.effective_workspace_membership``: the person works in
    the workspace with the rights of its owner, whether or not they also have a ``WorkspaceMembership``
    there (``real_membership``, possibly with a lower role). It is never a member row: it cannot be
    saved or deleted, member lists never show it and nothing can "remove" it. Losing the organization
    role (or the organization) ends the access.
    """

    is_org_access = True

    class Meta:
        proxy = True

    @classmethod
    def build(cls, user, workspace, org_role, real_membership=None):
        access = cls(
            id=real_membership.pk if real_membership is not None else None,
            user=user,
            workspace=workspace,
            workspace_role=WorkspaceMembership.WorkspaceRole.OWNER,
            custom_role=None,
        )
        access.added_at = real_membership.added_at if real_membership is not None else None
        access.real_membership = real_membership
        access.org_role = org_role
        return access

    def __hash__(self):
        # Equal to the stored row it raises (same pk); without one, by person and workspace.
        return hash(self.pk) if self.pk is not None else hash((self.user_id, self.workspace_id))

    def save(self, *args, **kwargs):
        raise TypeError("Organization access is not a workspace membership and cannot be saved.")

    def delete(self, *args, **kwargs):
        raise TypeError("Organization access is not a workspace membership and cannot be deleted.")


class CustomRole(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="custom_roles",
    )
    name = models.CharField(max_length=100)
    # Existing roles retain each assignment's workspace role. New roles have
    # an explicit workflow audience, independent of their action grants.
    base_role = models.CharField(max_length=20, choices=WorkspaceMembership.WorkspaceRole.choices, blank=True)
    permissions = models.JSONField(
        default=dict,
        help_text="Permission keys mapped to booleans",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "members_custom_role"
        unique_together = [("organization", "name")]

    def __str__(self):
        return f"{self.name} ({self.organization.name})"


class RolePermissionPolicy(models.Model):
    organization = models.OneToOneField("organizations.Organization", on_delete=models.CASCADE)
    overrides = models.JSONField(default=dict)
    revision = models.UUIDField(default=uuid.uuid4, editable=False)


class PermissionChange(models.Model):
    organization = models.ForeignKey("organizations.Organization", on_delete=models.CASCADE)
    workspace = models.ForeignKey("workspaces.Workspace", on_delete=models.SET_NULL, null=True, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    actor_email = models.EmailField()
    action = models.CharField(max_length=40)
    details = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)


class Sandbox(models.Model):
    """Records the workspace and accounts provisioned by create_sandbox_accounts."""

    organization = models.OneToOneField("organizations.Organization", on_delete=models.CASCADE)
    workspace = models.OneToOneField("workspaces.Workspace", on_delete=models.SET_NULL, null=True)
    users = models.ManyToManyField(settings.AUTH_USER_MODEL, related_name="+")


def _generate_invitation_token():
    return secrets.token_urlsafe(32)


class Invitation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "organizations.Organization",
        on_delete=models.CASCADE,
        related_name="invitations",
    )
    email = models.EmailField()
    org_role = models.CharField(
        max_length=20,
        choices=OrgMembership.OrgRole.choices,
        default=OrgMembership.OrgRole.MEMBER,
    )
    workspace_assignments = models.JSONField(
        default=list,
        help_text='List of {"workspace_id": "...", "role": "..."}',
    )
    origin_workspace = models.ForeignKey(
        "workspaces.Workspace",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    invited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="sent_invitations",
    )
    token = models.CharField(max_length=255, unique=True, default=_generate_invitation_token)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(blank=True, null=True)
    accepted_at = models.DateTimeField(blank=True, null=True)
    accepted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="accepted_invitations",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    # How many times this address has been mailed about this invitation, and
    # when it last was. On the row rather than in the cache on purpose: the
    # cache is LocMemCache whenever REDIS_URL is unset, so a deploy would hand
    # back a fresh allowance. The same reasoning as ApprovalReminder's
    # reminder_count/last_reminder_at, which this mirrors.
    send_count = models.PositiveIntegerField(default=0)
    last_sent_at = models.DateTimeField(blank=True, null=True)

    objects = OrgScopedManager()

    class Meta:
        db_table = "members_invitation"

    def __str__(self):
        return f"Invitation to {self.email} for {self.organization.name}"

    @property
    def is_expired(self):
        return self.revoked_at is not None or timezone.now() > self.expires_at

    @property
    def is_accepted(self):
        return self.accepted_at is not None

    def is_visible_in_workspace(self, workspace_id):
        if self.origin_workspace_id is not None:
            return self.origin_workspace_id == workspace_id
        return not self.workspace_assignments or any(
            assignment.get("workspace_id") == str(workspace_id) for assignment in self.workspace_assignments
        )


# Built-in workspace role permission mappings
PERMISSION_KEYS = [
    "create_posts",
    "edit_others_posts",
    "move_to_trash",
    "approve_posts",
    "publish_directly",
    "manage_social_accounts",
    "view_analytics",
    "use_inbox",
    "reply_from_inbox",
    "manage_workspace_settings",
    "upload_media",
    "edit_media",
    "delete_media",
    "manage_media",
]

BUILTIN_ROLE_PERMISSIONS = {
    "owner": {k: True for k in PERMISSION_KEYS},
    "manager": {
        "create_posts": True,
        "edit_others_posts": True,
        "move_to_trash": True,
        "approve_posts": True,
        "publish_directly": True,
        "manage_social_accounts": True,
        "view_analytics": True,
        "use_inbox": True,
        "reply_from_inbox": True,
        "manage_workspace_settings": True,
        "upload_media": True,
        "edit_media": True,
        "delete_media": True,
        "manage_media": True,
    },
    "editor": {
        "create_posts": True,
        "edit_others_posts": True,
        "move_to_trash": True,
        "approve_posts": False,
        "publish_directly": False,
        "manage_social_accounts": False,
        "view_analytics": True,
        "use_inbox": True,
        "reply_from_inbox": True,
        "manage_workspace_settings": False,
        "upload_media": True,
        "edit_media": True,
        "delete_media": True,
        "manage_media": False,
    },
    "contributor": {
        "create_posts": True,
        "edit_others_posts": False,
        "move_to_trash": True,
        "approve_posts": False,
        "publish_directly": False,
        "manage_social_accounts": False,
        "view_analytics": False,
        "use_inbox": False,
        "reply_from_inbox": False,
        "manage_workspace_settings": False,
        "upload_media": True,
        "edit_media": True,
        "delete_media": False,
        "manage_media": False,
    },
    "client": {
        "create_posts": False,
        "edit_others_posts": False,
        "move_to_trash": True,
        "approve_posts": True,
        # P2-B49 (JRC-78): the client may publish directly (plan, mark as published, download the
        # final files) and bypass the approval the workflow mode asks for, like the owner and manager.
        "publish_directly": True,
        "manage_social_accounts": False,
        "view_analytics": True,
        "use_inbox": False,
        "reply_from_inbox": False,
        "manage_workspace_settings": False,
        "upload_media": False,
        "edit_media": False,
        "delete_media": False,
        "manage_media": False,
    },
    "viewer": {
        "create_posts": False,
        "edit_others_posts": False,
        "approve_posts": False,
        "publish_directly": False,
        "manage_social_accounts": False,
        "view_analytics": True,
        "use_inbox": False,
        "reply_from_inbox": False,
        "manage_workspace_settings": False,
        "upload_media": False,
        "edit_media": False,
        "delete_media": False,
        "manage_media": False,
    },
}


# ---------------------------------------------------------------------------
# Org-level permission model
# ---------------------------------------------------------------------------
# The workspace permission system above is workspace-scoped via
# ``WorkspaceMembership.effective_permissions``. The Intelligence integration
# needs ORG-scoped permission checks (subscriptions and Stripe billing are
# tied to the Organization, not any one workspace). Rather than expand the
# workspace system to do double duty, we introduce a parallel, narrower
# org-permission table keyed on ``OrgMembership.org_role``.
#
# Add new keys here as future features need org-scoped gating.

ORG_PERMISSION_KEYS = (
    ("manage_intelligence_billing", "Manage Intelligence subscription + billing"),
    ("use_intelligence", "Use Intelligence tools"),
    ("manage_api_keys", "Issue and revoke Agent API keys for any workspace in the org"),
)


BUILTIN_ORG_PERMISSIONS = {
    OrgMembership.OrgRole.OWNER: {
        "manage_intelligence_billing",
        "use_intelligence",
        "manage_api_keys",
    },
    OrgMembership.OrgRole.ADMIN: {
        "manage_intelligence_billing",
        "use_intelligence",
        "manage_api_keys",
    },
    OrgMembership.OrgRole.MEMBER: {
        "use_intelligence",
    },
}


def has_org_permission(membership, key):
    """Return True if ``membership`` grants the given org-permission key.

    ``membership`` is an ``OrgMembership`` or None (e.g., the user has no
    membership in the org being checked). None always returns False.
    """
    if membership is None:
        return False
    return key in BUILTIN_ORG_PERMISSIONS.get(membership.org_role, set())
