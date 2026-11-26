"""Privacy of history notes is captured when the action is performed."""

from .access import effective_workspace_membership


def note_audience(workspace, user):
    membership = effective_workspace_membership(user, workspace) if user else None
    if membership is None:
        return {"actor_role": "", "note_visibility": "internal"}
    return {
        "actor_role": "custom" if membership.custom_role_id else membership.workspace_role,
        "note_visibility": "external" if membership.workspace_role in ("client", "viewer") else "internal",
    }
