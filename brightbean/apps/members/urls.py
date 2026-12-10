from django.urls import path

from . import permission_views, views

app_name = "members"

urlpatterns = [
    path("settings/users/", views.member_list, name="list"),
    path("settings/users/organization/", permission_views.organization_users, name="organization_users"),
    path("workspaces/<uuid:workspace_id>/settings/users/", permission_views.workspace_users, name="workspace_users"),
    path("members/", views.member_list, {"legacy": True}, name="legacy_list"),
    path("members/organization/", views.member_list, {"legacy_organization": True}, name="legacy_organization_users"),
    path(
        "members/workspaces/<uuid:workspace_id>/users/",
        permission_views.workspace_users,
        {"legacy": True},
        name="legacy_workspace_users",
    ),
    path("members/permissions/<uuid:org_id>/", permission_views.permission_matrix, name="permissions"),
    path("members/invite/", views.invite_member, name="invite"),
    path("members/invite/<uuid:invitation_id>/resend/", views.resend_invite, name="resend_invite"),
    path("members/invite/<uuid:invitation_id>/revoke/", views.revoke_invite, name="revoke_invite"),
    path("members/invite/<str:token>/accept/", views.accept_invite, name="accept_invite"),
    path("members/<uuid:membership_id>/role/", views.update_member_role, name="update_role"),
    path("members/<uuid:membership_id>/remove/", views.remove_member, name="remove"),
    path("members/<uuid:membership_id>/workspaces/", views.manage_workspaces, name="manage_workspaces"),
    # JR Content P2-B17: owner resets a member's 2FA.
    path("members/<uuid:membership_id>/two-factor/reset/", views.reset_member_two_factor, name="reset_two_factor"),
]
