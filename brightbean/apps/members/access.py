# JR Content: přidáno 2026-11-25 (blok P2-B30, JRC-55), AGPL-3.0.
"""Who may work in a workspace, and with which role: the one place that decides it (P2-B30, JRC-55).

Two kinds of access exist:

* a ``WorkspaceMembership`` row (the person was added to the client with a role), and
* the organization role: the **owner and the admins of an organization have full team access to every
  workspace of their organization**, as if they were its owner, without any row (Honza's decision of
  25 November 2026). A regular organization member (``member``) gets nothing from the organization role.

``effective_workspace_membership`` returns the membership a request, a service, an API key or MCP
works with: the stored row for a regular member, an ``OrgAccessMembership`` (in memory, role owner,
cannot be saved or deleted) for an organization owner/admin, otherwise None (the caller answers 404 or
refuses). Another organization's workspace is never reachable: the organization role counts only in its
own organization, and workspaces of a deleted organization count for nobody.

Lists of members (settings, invitations, the last-owner rule, notification audiences) keep reading the
stored rows: the organization access is not a membership and is never offered for removal.
"""

from django.db.models import OuterRef, Q, Subquery

from apps.workspaces.models import Workspace

from .models import OrgAccessMembership, OrgMembership, WorkspaceMembership

FULL_ACCESS_ORG_ROLES = (OrgMembership.OrgRole.OWNER, OrgMembership.OrgRole.ADMIN)


def _signed_in(user):
    return user is not None and getattr(user, "is_authenticated", False)


def has_full_org_access(org_membership):
    """Does this organization membership give full access to all workspaces of its organization?"""
    return bool(
        org_membership is not None
        and org_membership.org_role in FULL_ACCESS_ORG_ROLES
        and org_membership.organization.deleted_at is None
    )


def full_access_org_memberships(user):
    """The owner/admin memberships of ``user`` in organizations that are not deleted."""
    if not _signed_in(user):
        return OrgMembership.objects.none()
    return OrgMembership.objects.filter(
        user=user, org_role__in=FULL_ACCESS_ORG_ROLES, organization__deleted_at__isnull=True
    ).select_related("organization")


def _real_memberships(user):
    return WorkspaceMembership.objects.filter(user=user, workspace__organization__deleted_at__isnull=True)


def _org_role_of(user, organization_ref):
    """Subquery: the user's owner/admin role in the organization ``organization_ref`` points at, or NULL."""
    return Subquery(
        OrgMembership.objects.filter(
            user=user,
            organization=organization_ref,
            org_role__in=FULL_ACCESS_ORG_ROLES,
            organization__deleted_at__isnull=True,
        ).values("org_role")[:1]
    )


def effective_workspace_membership(user, workspace):
    """The membership ``user`` works in ``workspace`` with, or None when they have no access.

    ``workspace`` is a ``Workspace`` or its id. An organization owner/admin gets an
    ``OrgAccessMembership`` (owner rights) also where a stored row with a lower role exists; that row
    stays available as ``real_membership``. Archived workspaces are returned too, as for stored
    members: callers decide what an archived client still allows. One query (two without a row).
    """
    if not _signed_in(user) or workspace is None:
        return None
    workspace_id = getattr(workspace, "pk", workspace)
    real = (
        _real_memberships(user)
        .filter(workspace_id=workspace_id)
        .select_related("workspace__organization", "custom_role", "user")
        .annotate(jrc_org_role=_org_role_of(user, OuterRef("workspace__organization")))
        .first()
    )
    if real is not None:
        target, org_role = real.workspace, real.jrc_org_role
    else:
        target = (
            Workspace.objects.select_related("organization")
            .filter(pk=workspace_id, organization__deleted_at__isnull=True)
            .annotate(jrc_org_role=_org_role_of(user, OuterRef("organization")))
            .first()
        )
        if target is None or target.jrc_org_role is None:
            return None
        org_role = target.jrc_org_role
    if org_role is not None:
        return OrgAccessMembership.build(user, target, org_role, real)
    return real


def effective_memberships(user, workspace_ids):
    """``{workspace_id: membership}`` for the given workspaces ``user`` has access to (batch form)."""
    workspace_ids = list(workspace_ids)
    if not _signed_in(user) or not workspace_ids:
        return {}
    result = {
        membership.workspace_id: membership
        for membership in _real_memberships(user)
        .filter(workspace_id__in=workspace_ids)
        .select_related("workspace__organization", "custom_role", "user")
    }
    org_memberships = {m.organization_id: m for m in full_access_org_memberships(user)}
    if org_memberships:
        for workspace in Workspace.objects.select_related("organization").filter(
            pk__in=workspace_ids, organization_id__in=list(org_memberships)
        ):
            result[workspace.pk] = OrgAccessMembership.build(
                user, workspace, org_memberships[workspace.organization_id].org_role, result.get(workspace.pk)
            )
    return result


def accessible_workspaces(user, organization=None, *, include_archived=False):
    """Workspaces ``user`` may open (stored membership or organization owner/admin), as a queryset.

    Archived workspaces only with ``include_archived``; workspaces of deleted organizations never.
    """
    if not _signed_in(user):
        return Workspace.objects.none()
    queryset = Workspace.objects.filter(organization__deleted_at__isnull=True).filter(
        Q(pk__in=WorkspaceMembership.objects.filter(user=user).values("workspace_id"))
        | Q(organization_id__in=full_access_org_memberships(user).values("organization_id"))
    )
    if organization is not None:
        queryset = queryset.filter(organization=organization)
    if not include_archived:
        queryset = queryset.filter(is_archived=False)
    return queryset


def workspace_access_memberships(workspace):
    """Everyone with access to ``workspace``, each with the membership they work with.

    Stored members (raised to ``OrgAccessMembership`` when they are an owner/admin of the
    organization) plus the organization owners/admins without a row. For the places that must give
    access to exactly these people outside the application, the FreeFrame video project.
    """
    memberships = {
        membership.user_id: membership
        for membership in WorkspaceMembership.objects.filter(workspace=workspace).select_related("user", "custom_role")
    }
    for org_membership in OrgMembership.objects.filter(
        organization_id=workspace.organization_id,
        org_role__in=FULL_ACCESS_ORG_ROLES,
        organization__deleted_at__isnull=True,
    ).select_related("user", "organization"):
        memberships[org_membership.user_id] = OrgAccessMembership.build(
            org_membership.user, workspace, org_membership.org_role, memberships.get(org_membership.user_id)
        )
    return [memberships[user_id] for user_id in sorted(memberships, key=str)]
