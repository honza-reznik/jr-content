"""Template affordances use the same policy as comment services."""

from django import template

from apps.members.permission_management import workspace_membership_manager
from apps.members.permissions import can_comment

register = template.Library()
register.filter("may_comment", can_comment)
register.filter("may_manage_workspace_users", workspace_membership_manager)
