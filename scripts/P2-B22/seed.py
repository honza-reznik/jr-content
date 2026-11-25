"""Synthetic browser fixtures, exclusively in jrc-p2b22."""
import json
import os
import secrets
from pathlib import Path

from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import User
from apps.jrc_channels.services import create_manual_channel
from apps.jrc_production.services import create_content
from apps.members.models import OrgMembership, WorkspaceMembership
from apps.organizations.models import Organization
from apps.workspaces.models import Workspace

assert os.environ['JRC_PROJECT'] == 'jrc-p2b22'
assert not os.environ.get('JRC_SMTP_HOST')
organization = Organization.objects.create(name='P2-B22 synthetic organization')
password = secrets.token_urlsafe(24)
user = User.objects.create_user(email='p2b22@example.invalid', password=password, name='UI test', tos_accepted_at=timezone.now())
OrgMembership.objects.create(user=user, organization=organization, org_role='owner')
data = {'email': user.email, 'password': password, 'clients': []}
for color in ['#FFE600', '#6D28D9']:
    workspace = Workspace.objects.create(organization=organization, name='Synthetic client ' + color, primary_color=color, approval_workflow_mode='optional')
    WorkspaceMembership.objects.create(user=user, workspace=workspace, workspace_role='owner')
    channel = create_manual_channel(workspace, 'custom', 'Long channel name to check wrapping on a narrow phone screen', profile_url='https://example.invalid')
    post = create_content(workspace, 'UI component browser test', user, social_account_ids=[channel.pk])
    data['clients'].append({'color': color, 'board': '/jrc/board/?client=' + str(workspace.pk), 'detail': reverse('jrc_production:content_detail', kwargs={'workspace_id':workspace.pk, 'post_id':post.pk}), 'profile': reverse('jrc_channels:profile', kwargs={'workspace_id':workspace.pk}), 'calendar': reverse('calendar:calendar', kwargs={'workspace_id':workspace.pk})})
output = Path('output/p2b22-browser.env.local')
output.parent.mkdir(exist_ok=True)
output.write_text(json.dumps(data))
output.chmod(0o600)
print('Synthetic P2-B22 fixtures ready.')
