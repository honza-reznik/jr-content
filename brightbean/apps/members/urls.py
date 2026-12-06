from django.urls import path

from . import permission_views, views

app_name = "members"

urlpatterns = [
    path("permissions/<uuid:org_id>/", permission_views.permission_matrix, name="permissions"),
    path("workspaces/<uuid:workspace_id>/users/", permission_views.workspace_users, name="workspace_users"),
    path("organization/", views.member_list, {"organization_scope": True}, name="organization_users"),
    path("", views.member_list, name="list"),
    path("invite/", views.invite_member, name="invite"),
    path("invite/<uuid:invitation_id>/resend/", views.resend_invite, name="resend_invite"),
    path("invite/<uuid:invitation_id>/revoke/", views.revoke_invite, name="revoke_invite"),
    path("invite/<str:token>/accept/", views.accept_invite, name="accept_invite"),
    path("<uuid:membership_id>/role/", views.update_member_role, name="update_role"),
    path("<uuid:membership_id>/remove/", views.remove_member, name="remove"),
    path("<uuid:membership_id>/workspaces/", views.manage_workspaces, name="manage_workspaces"),
    # JR Content P2-B17: owner resets a member's 2FA.
    path("<uuid:membership_id>/two-factor/reset/", views.reset_member_two_factor, name="reset_two_factor"),
]
