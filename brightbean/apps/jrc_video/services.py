import logging

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from apps.members.access import workspace_access_memberships
from apps.workspaces.models import Workspace

from .client import FreeFrameClient, FreeFrameError
from .models import (
    VideoAccount,
    VideoAccountRevocation,
    VideoAccountSyncRequest,
    VideoProject,
    VideoSessionRevocation,
    VideoSyncRequest,
)

logger = logging.getLogger(__name__)
ROLE_MAP = {
    "owner": "editor",
    "manager": "editor",
    "editor": "editor",
    "contributor": "editor",
    "client": "reviewer",
    "viewer": "viewer",
}


def video_role(membership):
    """FreeFrame project role of a workspace member (unknown or custom roles never upload)."""
    return "viewer" if membership.custom_role_id else ROLE_MAP.get(membership.workspace_role, "viewer")


def error_text(exc):
    # VideoSyncRequest.last_error / VideoAccountSyncRequest.last_error are 255 chars.
    return str(exc)[:255]


def revoke_account(user_id, api):
    # The user row lock in sync_account / pre_delete ensures no successful
    # account synchronization can reactivate the identity after deletion commits.
    api.request("POST", f"/jrc-sync/accounts/{user_id}/deactivate")
    VideoAccountRevocation.objects.filter(source_user_id=user_id).delete()


def end_video_sessions(user, client):
    """Revoke the FreeFrame tokens of a person who signs out; never raises, never blocks the sign-out.

    * FreeFrame refuses the person (401/403: no usable FreeFrame account, nothing to revoke):
      skipped, there are no tokens that could be used.
    * FreeFrame or Redis is down, or a ticket cannot be issued: the revocation is queued and
      the worker repeats it through the service account (``revoke_pending_sessions``).
      Until then the only credential left is the HLS cookie, which expires by itself.
    """
    try:
        client.request("POST", "/auth/jrc-logout")
    except FreeFrameError as exc:
        if exc.status_code in (401, 403):
            logger.info(
                "Sign-out of %s: FreeFrame has no usable session to revoke (HTTP %s).", user.pk, exc.status_code
            )
        else:
            VideoSessionRevocation.objects.update_or_create(
                source_user_id=user.pk, defaults={"last_error": error_text(exc)}
            )
            logger.warning("Sign-out of %s: FreeFrame revocation queued for retry.", user.pk)
    except Exception:  # noqa: BLE001 - the application sign-out must complete whatever happens here
        VideoSessionRevocation.objects.update_or_create(
            source_user_id=user.pk, defaults={"last_error": "Unexpected error while revoking video sessions."}
        )
        logger.exception("Sign-out of %s: FreeFrame revocation failed unexpectedly; queued for retry.", user.pk)
    finally:
        client.forget()


def revoke_session_request(request, api):
    """Revoke once even if the web process and the worker picked up the same marker."""
    pending = VideoSessionRevocation.objects.filter(
        source_user_id=request.source_user_id, requested_at=request.requested_at
    )
    with transaction.atomic():
        if pending.select_for_update(skip_locked=True).exists():
            api.request("POST", f"/jrc-sync/accounts/{request.source_user_id}/revoke-sessions")
            pending.delete()


def try_revoke_account(user_id):
    try:
        revoke_account(user_id, FreeFrameClient())
    except FreeFrameError as exc:
        VideoAccountRevocation.objects.filter(source_user_id=user_id).update(last_error=error_text(exc))
        logger.warning("FreeFrame deactivation of deleted user %s failed; queued for retry.", user_id)


def sync_account(user_id, api):
    """PUT one account; the mapping is stored in its own short transaction right away."""
    # The row lock serializes requests for a user who belongs to several workspaces
    # and with user deletion (which must not be undone by an in-flight sync).
    with transaction.atomic():
        user = get_user_model().objects.select_for_update(no_key=True).get(pk=user_id)
        requested_at = VideoAccountSyncRequest.objects.filter(user=user).values_list("requested_at", flat=True).first()
        remote = api.request(
            "PUT",
            f"/jrc-sync/accounts/{user.pk}",
            {"email": user.email, "name": user.display_name, "is_active": user.is_active},
        )
        account, _ = VideoAccount.objects.update_or_create(
            user=user, defaults={"ff_user_id": remote["id"], "synced_at": timezone.now()}
        )
        VideoAccountSyncRequest.objects.filter(user=user, requested_at=requested_at).delete()
        return account


def _apply(api, errors, method, path, payload=None):
    try:
        api.request(method, path, payload)
    except FreeFrameError as exc:
        errors.append(str(exc))


def sync_workspace(workspace_id, *, api=None):
    """Synchronize one workspace. A failure of one account or member never stops the others.

    Revocations run first. Collected errors keep VideoSyncRequest for a retry and are
    raised as one FreeFrameError at the end (after the successful parts are committed).
    """
    api = api or FreeFrameClient()
    errors = []
    failed_users = set()
    # P2-B30: everyone with access, members and the organization's owners/admins (``access``).
    target = Workspace.objects.select_related("organization").filter(pk=workspace_id).first()
    user_ids = [m.user_id for m in workspace_access_memberships(target)] if target is not None else []
    for user_id in user_ids:
        try:
            sync_account(user_id, api)
        except get_user_model().DoesNotExist:
            # A concurrent user deletion already revoked the remote account.
            continue
        except FreeFrameError as exc:
            # Keep going: other members' revocations must not depend on this account.
            failed_users.add(user_id)
            errors.append(str(exc))
    with transaction.atomic():
        workspace = Workspace.objects.select_for_update(no_key=True).get(pk=workspace_id)
        requested_at = (
            VideoSyncRequest.objects.filter(workspace=workspace).values_list("requested_at", flat=True).first()
        )
        remote = api.request("PUT", f"/jrc-sync/projects/{workspace.pk}", {"name": workspace.name})
        project_id = remote["id"]
        service_id = remote["service_user_id"]
        members = api.request("GET", f"/projects/{project_id}/members")
        existing = {member["user_id"]: member["role"] for member in members}
        memberships = workspace_access_memberships(workspace)
        accounts = {
            account.user_id: account
            for account in VideoAccount.objects.filter(user_id__in=[m.user_id for m in memberships])
        }
        desired = {}
        for membership in memberships:
            account = accounts.get(membership.user_id)
            if account is None:
                # Never synchronized (failed now or added concurrently): no access yet, retry later.
                if membership.user_id not in failed_users:
                    errors.append(f"Account {membership.user_id} is not synchronized yet.")
                continue
            # A failed account PUT with an existing mapping keeps its remote identity, so its
            # membership is still revoked or adjusted below; it is never granted more.
            if membership.user.is_active and not workspace.is_archived:
                # Unknown/custom roles must not accidentally grant upload permission.
                desired[str(account.ff_user_id)] = video_role(membership)
        if desired.pop(service_id, None):
            errors.append("The service account cannot be a workspace member.")
        # Revocations first, each independent of the others.
        for user_id in sorted(existing.keys() - desired.keys() - {service_id}):
            _apply(api, errors, "DELETE", f"/projects/{project_id}/members/{user_id}")
        for user_id, role in sorted(desired.items()):
            if user_id in existing and existing[user_id] != role:
                _apply(api, errors, "PATCH", f"/projects/{project_id}/members/{user_id}", {"role": role})
        for user_id, role in sorted(desired.items()):
            if user_id not in existing:
                _apply(api, errors, "POST", f"/projects/{project_id}/members", {"user_id": user_id, "role": role})
        project, _ = VideoProject.objects.update_or_create(
            workspace=workspace, defaults={"ff_project_id": project_id, "synced_at": timezone.now()}
        )
        if errors:
            summary = f"{len(errors)} FreeFrame error(s); first: {errors[0]}"
            VideoSyncRequest.objects.update_or_create(workspace=workspace, defaults={"last_error": error_text(summary)})
        else:
            # Preserve a newer change queued while the remote API was in flight.
            VideoSyncRequest.objects.filter(workspace=workspace, requested_at=requested_at).delete()
    if errors:
        for error in errors:
            logger.error("FreeFrame synchronization error for workspace %s: %s", workspace_id, error)
        raise FreeFrameError(summary)
    return project


def try_sync_workspace(workspace_id):
    try:
        sync_workspace(workspace_id)
    except Workspace.DoesNotExist:
        return
    except FreeFrameError as exc:
        VideoSyncRequest.objects.filter(workspace_id=workspace_id).update(last_error=error_text(exc))
        logger.error("FreeFrame synchronization failed for workspace %s: %s", workspace_id, exc)


def mark_account_failed(user_id, exc):
    if get_user_model().objects.filter(pk=user_id).exists():
        VideoAccountSyncRequest.objects.update_or_create(user_id=user_id, defaults={"last_error": error_text(exc)})


def try_sync_account(user_id):
    """Account without memberships (e.g. blocked); `jrc_sync_freeframe --pending` retries it."""
    try:
        sync_account(user_id, FreeFrameClient())
    except get_user_model().DoesNotExist:
        return
    except FreeFrameError as exc:
        mark_account_failed(user_id, exc)
        logger.error("FreeFrame account synchronization failed for user %s: %s; run jrc_sync_freeframe.", user_id, exc)


def queue_workspace(workspace_id, *, using="default"):
    VideoSyncRequest.objects.using(using).update_or_create(workspace_id=workspace_id, defaults={"last_error": ""})
    transaction.on_commit(lambda: try_sync_workspace(workspace_id), using=using)


def queue_account(user_id, *, using="default"):
    VideoAccountSyncRequest.objects.using(using).update_or_create(user_id=user_id, defaults={"last_error": ""})
    transaction.on_commit(lambda: try_sync_account(user_id), using=using)


def release_draft_videos(post_id=None):
    """Retry a release until FreeFrame confirms it. Only committed, active content is eligible."""
    from apps.composer.managers import pending_content

    from .models import VideoAsset

    assets = VideoAsset.objects.filter(
        draft_release_pending=True,
        platform_post__post__trashed_at__isnull=True,
    ).exclude(pending_content(prefix="platform_post__post__"))
    if post_id is not None:
        assets = assets.filter(platform_post__post_id=post_id)
    api = FreeFrameClient(timeout=(2, 3))
    for asset in assets.order_by("pk")[:50]:
        try:
            api.request("PUT", f"/jrc-sync/assets/{asset.ff_asset_id}/release-draft")
        except FreeFrameError as exc:
            logger.warning("FreeFrame draft video release pending for %s (HTTP %s)", asset.pk, exc.status_code)
            if exc.status_code != 404:
                return
            continue
        assets.filter(pk=asset.pk).update(draft_release_pending=False)
