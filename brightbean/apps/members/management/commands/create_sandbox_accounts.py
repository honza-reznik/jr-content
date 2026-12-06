import secrets

from allauth.account.utils import filter_users_by_email
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from django.utils.text import slugify

from apps.client_portal.models import MagicLinkToken
from apps.composer.models import Post
from apps.intelligence.models import PendingActivation
from apps.jrc_production.models import BoardPreset, BoardPropertyPreference
from apps.jrc_texts.models import TextVersion
from apps.members.models import OrgMembership, Sandbox, WorkspaceMembership
from apps.onboarding.models import OnboardingChecklist
from apps.organizations.models import Organization

WORKSPACE_NAME = "Sandbox"
ROLES = (
    WorkspaceMembership.WorkspaceRole.MANAGER,
    WorkspaceMembership.WorkspaceRole.EDITOR,
    WorkspaceMembership.WorkspaceRole.CONTRIBUTOR,
    WorkspaceMembership.WorkspaceRole.CLIENT,
    WorkspaceMembership.WorkspaceRole.VIEWER,
)


class Command(BaseCommand):
    help = "Create or remove the Sandbox workspace and five test accounts for an organization."

    def add_arguments(self, parser):
        parser.add_argument("--org", required=True, help="Organization name as a slug (for example, 'my-agency').")
        parser.add_argument("--remove", action="store_true", help="Remove this organization's provisioned sandbox.")

    def handle(self, *args, **options):
        with transaction.atomic():
            active = Organization.objects.filter(deleted_at__isnull=True)
            matches = [pk for pk, name in active.values_list("pk", "name") if slugify(name) == options["org"]]
            if len(matches) != 1:
                raise CommandError("The slug must identify exactly one active organization.")
            organization = active.select_for_update().get(pk=matches[0])
            if options["remove"]:
                removed = self.remove_sandbox(organization)
            else:
                accounts = self.create_sandbox(organization)

        if options["remove"]:
            self.stdout.write("Sandbox removed." if removed else "No provisioned Sandbox found.")
        elif accounts:
            for email, password in accounts:
                self.stdout.write(f"{email}\t{password}")
        else:
            self.stdout.write("Sandbox accounts already exist. Passwords are shown only when accounts are created.")

    def create_sandbox(self, organization):
        sandbox, _ = Sandbox.objects.get_or_create(organization=organization)
        if sandbox.workspace is None:
            if organization.workspaces.filter(name__iexact=WORKSPACE_NAME).exists():
                raise CommandError("A workspace named Sandbox already exists in this organization.")
            sandbox.workspace = organization.workspaces.create(name=WORKSPACE_NAME)
            sandbox.save(update_fields=["workspace"])
        if sandbox.workspace.organization_id != organization.pk:
            raise CommandError("The provisioned Sandbox belongs to a different organization.")

        addresses = {role: f"sandbox-{organization.pk.hex}-{role}@test.invalid" for role in ROLES}
        existing = {user.email: user for user in sandbox.users.all()}
        if existing.keys() - addresses.values():
            raise CommandError("A Sandbox account's address has changed.")
        credentials = []
        for role, email in addresses.items():
            user = existing.get(email)
            if user is None:
                if filter_users_by_email(email):
                    raise CommandError(f"The address {email} already belongs to an account.")
                password = secrets.token_urlsafe(24)
                user = get_user_model().objects.create_user(
                    email=email,
                    password=password,
                    name=f"Sandbox {role.label}",
                    last_workspace_id=sandbox.workspace_id,
                    tos_accepted_at=timezone.now(),
                )
                sandbox.users.add(user)
                credentials.append((email, password))
            OrgMembership.objects.get_or_create(organization=organization, user=user)
            WorkspaceMembership.objects.get_or_create(
                workspace=sandbox.workspace, user=user, defaults={"workspace_role": role}
            )
        return credentials

    def remove_sandbox(self, organization):
        sandbox = Sandbox.objects.filter(organization=organization).first()
        if sandbox is None:
            return False
        if sandbox.workspace and sandbox.workspace.organization_id != organization.pk:
            raise CommandError("The provisioned Sandbox belongs to a different organization.")
        users = sandbox.users.all()
        # Lock the accounts before checking for records that would be deleted with them.
        list(users.select_for_update().order_by("pk").values_list("pk", flat=True))
        if (
            users.filter(is_staff=True).exists()
            or users.filter(is_superuser=True).exists()
            or OrgMembership.objects.filter(user__in=users)
            .exclude(organization=organization, org_role=OrgMembership.OrgRole.MEMBER)
            .exists()
            or WorkspaceMembership.objects.filter(user__in=users).exclude(workspace_id=sandbox.workspace_id).exists()
        ):
            raise CommandError("A Sandbox account has access beyond the sandbox. Revoke that access first.")
        if (
            BoardPreset.objects.filter(owner__in=users).exclude(workspace_id=sandbox.workspace_id).exists()
            or BoardPropertyPreference.objects.filter(owner__in=users)
            .exclude(workspace_id=sandbox.workspace_id)
            .exists()
            or Post.all_objects.filter(author__in=users).exclude(workspace_id=sandbox.workspace_id).exists()
            or TextVersion.all_objects.filter(draft_owner__in=users, state=TextVersion.State.DRAFT)
            .exclude(document__workspace_id=sandbox.workspace_id)
            .exists()
            or MagicLinkToken.objects.filter(user__in=users).exclude(workspace_id=sandbox.workspace_id).exists()
            or OnboardingChecklist.objects.filter(user__in=users).exclude(workspace_id=sandbox.workspace_id).exists()
            or PendingActivation.objects.filter(user__in=users, resolved_organization__isnull=False).exists()
        ):
            raise CommandError("A Sandbox account has data outside the sandbox. Resolve that data before removal.")
        if sandbox.workspace:
            sandbox.workspace.delete()
        users.delete()
        sandbox.delete()
        return True
