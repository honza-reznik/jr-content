"""Upload of a new channel video version through FreeFrame, on behalf of the user (F5-B05).

The browser sends the file in parts straight to the object storage (Garage) using short-lived
signed addresses. This server only brokers the three FreeFrame calls (initiate, presign a part,
complete) with the *requesting user's* own short token (``FreeFrameUserClient``), so FreeFrame
records the real author and enforces that user's project role. No FreeFrame token ever reaches
a browser from here.
"""

import logging
import os
import uuid
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone

from apps.composer.managers import is_pending_content
from apps.composer.models import PlatformPost
from apps.jrc_production.notifications import notify_video_version
from apps.jrc_texts import services as text_services
from apps.members.access import effective_workspace_membership

from .client import FreeFrameClient, FreeFrameError, FreeFrameUserClient
from .models import VideoAccount, VideoAsset, VideoProject, VideoVersion
from .services import video_role

logger = logging.getLogger(__name__)

# Extension decides the type sent to FreeFrame; the type the browser reports is not trusted.
ALLOWED_EXTENSIONS = {
    ".mp4": "video/mp4",
    ".m4v": "video/x-m4v",
    ".mov": "video/quicktime",
    ".webm": "video/webm",
    ".mkv": "video/x-matroska",
}
DEFAULT_MAX_BYTES = 4 * 1024**3
# A signed part address must not live longer than this (FreeFrame signs for 900 s).
MAX_PART_URL_SECONDS = 900
MAX_FILENAME_LENGTH = 200
MAX_PART_NUMBER = 10000
UNFINISHED = (VideoVersion.Status.UPLOADING, VideoVersion.Status.PROCESSING)
UNPLAYABLE_MESSAGE = (
    "This file is not a playable video, so it was not added. "
    "Check that it is a complete video file (MP4, MOV, WebM or MKV) and upload it again."
)
# P1-B26: latest conversion percent from FreeFrame, kept only in the cache (it changes
# every few seconds and has no value once the version is ready).
PROGRESS_CACHE_KEY = "jrc_video:progress:{}"
PROGRESS_CACHE_SECONDS = 15 * 60


class UploadError(Exception):
    """A problem shown to the person uploading. ``status`` is the HTTP status for the view."""

    def __init__(self, message, status=400, *, code=None):
        super().__init__(message)
        self.status = status
        self.code = code


def max_upload_bytes():
    return int(getattr(settings, "JRC_VIDEO_MAX_UPLOAD_BYTES", DEFAULT_MAX_BYTES))


def allowed_extensions_attr():
    return ",".join(sorted(ALLOWED_EXTENSIONS))


def can_upload(post, membership):
    """Server-side rule for "Upload version": a FreeFrame editor who may edit this content."""
    return bool(
        membership is not None
        and not post.workspace.is_archived
        and video_role(membership) == "editor"
        and text_services.can_edit_text(post, membership)
    )


def clean_filename(name):
    name = os.path.basename(str(name or "").replace("\\", "/"))
    name = "".join(c for c in name if c.isprintable() and c not in '<>:"|?*').strip(" .")
    if not name or len(name) > MAX_FILENAME_LENGTH:
        raise UploadError("Choose a video file with a valid name.")
    extension = os.path.splitext(name)[1].lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise UploadError("Unsupported file type. Use " + ", ".join(sorted(ALLOWED_EXTENSIONS)) + ".")
    return name, ALLOWED_EXTENSIONS[extension]


def _user_message(exc):
    code = getattr(exc, "status_code", None)
    if code in (401, 403):
        return "You are not allowed to upload video for this client.", 403
    if code == 404:
        return "This video no longer exists in the video service.", 404
    if code == 409:
        return "This upload cannot be continued.", 409
    if code == 400:
        return "The video service refused this file.", 400
    if code == 422:
        # P1-B26: FreeFrame checked the uploaded content and it is not playable media.
        return UNPLAYABLE_MESSAGE, 422
    return "The video service is unavailable. Try again in a minute.", 503


def _call(user, method, path, payload=None):
    try:
        return FreeFrameUserClient(user).request(method, path, payload)
    except FreeFrameError as exc:
        logger.warning("FreeFrame %s %s for user %s failed: %s", method, path.split("?")[0], user.pk, exc)
        message, status = _user_message(exc)
        raise UploadError(message, status, code=exc.upload_conflict) from None


def _uuid(value):
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise UploadError("The video service returned an unexpected answer.", 502) from None


def _int(value, minimum=0):
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise UploadError("The video service returned an unexpected answer.", 502)
    return value


def _label(version, percent=None):
    if version.status == VideoVersion.Status.FAILED:
        return "Conversion failed. Please upload the video again."
    if version.status == VideoVersion.Status.PROCESSING:
        # Percent comes from the running conversion; without it (queued, or not known) plain "Converting".
        return f"Converting · {percent} %" if percent is not None else VideoVersion.Status(version.status).label
    return VideoVersion.Status(version.status).label


def _progress(versions):
    """Conversion percents of the given versions that are converting, from the cache."""
    keys = {PROGRESS_CACHE_KEY.format(v.pk): v.pk for v in versions if v.status == VideoVersion.Status.PROCESSING}
    if not keys:
        return {}
    try:
        found = cache.get_many(list(keys))
    except Exception:  # noqa: BLE001 - the list shows without progress
        logger.warning("Could not read video conversion progress", exc_info=True)
        return {}
    return {keys[key]: value for key, value in found.items() if isinstance(value, int)}


def _accounts_ready(user, workspace):
    project = VideoProject.objects.filter(workspace=workspace).first()
    if project is None or not VideoAccount.objects.filter(user=user).exists():
        raise UploadError("Video is not ready for this client yet. An administrator can run the synchronization.", 503)
    return project


def _resolve_platform_post(post, key):
    """The channel copy for ``key`` (an existing copy or ``new:<account id>``), created like captions."""
    from django.core.exceptions import ValidationError
    from django.http import Http404

    from apps.composer.models import Post
    from apps.jrc_production.views import _create_missing_copy

    key = str(key or "")
    if key.startswith("new:"):
        try:
            with transaction.atomic():
                # Same lock order as saving a caption: the post row first.
                get_object_or_404(Post.objects.select_for_update(), pk=post.pk)
                return _create_missing_copy(post, key.removeprefix("new:"))
        except Http404:
            raise UploadError("This channel is not enabled for this client.", 404) from None
        except ValidationError as exc:
            raise UploadError(" ".join(exc.messages), 409) from None
    try:
        variant = PlatformPost.objects.select_related("social_account").get(pk=uuid.UUID(key), post=post)
    except (ValueError, PlatformPost.DoesNotExist):
        raise UploadError("Choose a channel of this content.", 404) from None
    if not _channel_enabled(post, variant):
        raise UploadError("This channel is not enabled for this client.", 404)
    return variant


def _channel_enabled(post, variant):
    from apps.jrc_production.detail_navigation import enabled_outputs

    return any(output.pk == variant.pk for output in enabled_outputs(post))


def start_upload(
    user, workspace, post, membership, *, channel, filename, size, browser_type="", background_job_id=None
):
    """Step 1: create (or reuse) the channel video in FreeFrame and a new unfinished version."""
    if not can_upload(post, membership):
        raise UploadError("You cannot upload video for this content.", 403)
    name, mime = clean_filename(filename)
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        raise UploadError("The file is empty.")
    if size > max_upload_bytes():
        raise UploadError(f"The file is larger than the {max_upload_bytes() // 1024**3} GB limit.")
    if browser_type and not str(browser_type).lower().startswith("video/"):
        raise UploadError("Choose a video file.")
    project = _accounts_ready(user, workspace)
    from apps.approvals.edits import return_edited_to_review, reviewed_content
    from apps.composer.models import Post

    from .carousel import allows_carousel
    from .models import ContentItem

    channel = str(channel or "")
    append = channel.startswith("append:")
    selected = None
    if channel.startswith("item:"):
        try:
            selected = ContentItem.objects.get(
                pk=channel[5:],
                platform_post__post=post,
                platform_post__trashed_at__isnull=True,
                kind="video",
                trashed_at__isnull=True,
            )
        except (ContentItem.DoesNotExist, ValueError):
            raise UploadError("Item not found.", 404) from None
        channel = str(selected.platform_post_id)
    variant = _resolve_platform_post(post, channel[7:] if append else channel)
    # P2-B14: each output has its own FreeFrame asset; the name tells two outputs of one channel apart.
    asset_name = f"{post.title or 'Content'} · {variant.output_title}"[:200]

    with transaction.atomic():
        post = get_object_or_404(Post.objects.select_for_update(), pk=post.pk)
        draft = is_pending_content(post)
        before = reviewed_content(post)
        # One upload start per channel at a time; held across the FreeFrame calls on purpose.
        locked = PlatformPost.objects.select_for_update(of=("self",)).get(pk=variant.pk)
        if append and not allows_carousel(variant):
            raise UploadError("This format allows only one video.", 409)
        if VideoVersion.objects.filter(
            video__platform_post=locked, uploaded_by=user, status=VideoVersion.Status.UPLOADING
        ).exists():
            raise UploadError(
                "You already have an unfinished upload for this channel. Continue or discard it.",
                409,
                code="channel_busy",
            )
        video = None
        if selected:
            video = VideoAsset.objects.filter(platform_post=locked, content_item=selected).first()
            if video is None:
                raise UploadError("Item not found.", 404)
        elif not append:
            video = (
                VideoAsset.objects.filter(platform_post=locked).order_by("content_item__position", "created_at").first()
            )
        body = {
            "project_id": str(project.ff_project_id),
            "asset_name": asset_name,
            "original_filename": name,
            "mime_type": mime,
            "file_size_bytes": size,
        }
        if background_job_id is not None:
            body["background_job_id"] = str(background_job_id)
        remote_asset = video.ff_asset_id if video else None
        empty_item = video is not None and not VideoVersion.all_objects.filter(video=video).exists()
        if remote_asset:
            try:
                started = _call(user, "POST", f"/assets/{remote_asset}/versions", body)
            except UploadError as exc:
                if exc.status != 404 or not empty_item:
                    raise
                remote_asset = None
        if remote_asset is None:
            if draft:
                body["jrc_pending_creation"] = True
            started = _call(user, "POST", "/upload/initiate", body)
        if not isinstance(started, dict):
            raise UploadError("The video service returned an unexpected answer.", 502)
        ff_asset = _uuid(started.get("asset_id"))
        ff_version = _uuid(started.get("version_id"))
        upload_id = started.get("upload_id")
        s3_key = started.get("s3_key")
        chunk = _int(started.get("chunk_size_bytes"), 1)
        if not isinstance(upload_id, str) or not upload_id or not isinstance(s3_key, str):
            raise UploadError("The video service returned an unexpected answer.", 502)
        if remote_asset is not None and str(remote_asset) != ff_asset:
            raise UploadError("The video service returned an unexpected answer.", 502)
        if background_job_id is not None:
            # This number comes from the same commit as the FreeFrame receipt.
            number = _int(started.get("version_number"), 1)
        else:
            number = _read_new_version_number(user, video, ff_asset, ff_version, s3_key, upload_id)
        try:
            if video is None:
                video = VideoAsset.objects.create(
                    platform_post=locked, ff_asset_id=ff_asset, draft_release_pending=draft
                )
            elif empty_item:
                video.keep_when_empty = True
                fields = ["keep_when_empty"]
                if remote_asset is None:
                    video.ff_asset_id, video.draft_release_pending = ff_asset, draft
                    fields.extend(["ff_asset_id", "draft_release_pending"])
                video.save(update_fields=fields)
            version = VideoVersion.objects.create(
                video=video,
                number=number,
                ff_version_id=ff_version,
                uploaded_by=user,
                original_filename=name,
                size_bytes=size,
            )
        except Exception:
            if background_job_id is None:
                # Legacy starts cannot replay to recover a missing local mirror.
                try:
                    _call(
                        user,
                        "POST",
                        "/upload/abort",
                        {"s3_key": s3_key, "upload_id": upload_id, "version_id": ff_version, "discard": True},
                    )
                except Exception as exc:
                    logger.error(
                        "Could not compensate FreeFrame upload %s after local write failed: %s", ff_version, exc
                    )
            raise
        return_edited_to_review(post, before)
    return {
        "version": str(version.pk),
        "number": version.number,
        "item": str(video.content_item.pk),
        "state": "resumable",
        "upload_id": upload_id,
        "s3_key": s3_key,
        "chunk_size": chunk,
        "held_parts": [],
        "filename": name,
        "size": size,
    }


def _read_new_version_number(user, video, ff_asset, ff_version, s3_key, upload_id):
    try:
        return _remote_number(user, ff_asset, ff_version)
    except Exception:
        # If FreeFrame created the version but its listing could not be read,
        # discard it. If discard is also unavailable, create a local mirror
        # with the next number so the remote upload remains resumable instead
        # of becoming invisible. A later status refresh copies its real state.
        try:
            _call(
                user,
                "POST",
                "/upload/abort",
                {"s3_key": s3_key, "upload_id": upload_id, "version_id": ff_version, "discard": True},
            )
        except Exception as exc:
            logger.error(
                "Could not discard FreeFrame upload %s after number lookup failed; mirroring it: %s",
                ff_version,
                exc,
            )
            last_number = (
                VideoVersion.all_objects.filter(video=video)
                .order_by("-number")
                .values_list("number", flat=True)
                .first()
                if video
                else None
            )
            return (last_number or 0) + 1
        else:
            raise


def _remote_number(user, ff_asset, ff_version):
    """FreeFrame numbers its versions (v1, v2 ...); the player shows these, so we copy them."""
    versions = _call(user, "GET", f"/assets/{ff_asset}/versions")
    if isinstance(versions, list):
        for item in versions:
            if isinstance(item, dict) and item.get("id") == ff_version:
                return _int(item.get("version_number"), 1)
    raise UploadError("The video service returned an unexpected answer.", 502)


def _own_version(user, workspace, post, version_id, *, uploading=True, include_trash=False):
    versions = VideoVersion.all_objects if include_trash else VideoVersion.objects
    versions = versions.select_related("video__platform_post").filter(
        pk=version_id,
        video__platform_post__post=post,
        video__platform_post__post__workspace=workspace,
    )
    if not include_trash:
        versions = versions.filter(
            video__content_item__trashed_at__isnull=True, video__platform_post__trashed_at__isnull=True
        )
    version = versions.first()
    # 404 for strangers' versions as well: nothing tells whether the id exists.
    if version is None or version.uploaded_by_id != user.pk:
        raise UploadError("Upload not found.", 404)
    if uploading and version.status != VideoVersion.Status.UPLOADING:
        raise UploadError("This upload is already finished.", 409)
    return version


def _require_current_editor(user, post):
    membership = effective_workspace_membership(user, post.workspace)
    if not can_upload(post, membership):
        raise UploadError("You cannot upload video for this content.", 403)


def resume_info(user, workspace, post, version_id):
    """Which parts are already in the storage, so only the missing ones are sent again."""
    version = _own_version(user, workspace, post, version_id)
    _require_current_editor(user, post)
    info = _call(user, "GET", f"/upload/{version.ff_version_id}/parts")
    if not isinstance(info, dict) or info.get("state") not in {"resumable", "assembled"}:
        raise UploadError("The video service returned an unexpected answer.", 502)
    held = info.get("held_part_numbers")
    if not isinstance(held, list) or not all(isinstance(n, int) and not isinstance(n, bool) for n in held):
        raise UploadError("The video service returned an unexpected answer.", 502)
    if _uuid(info.get("version_id")) != str(version.ff_version_id):
        raise UploadError("The video service returned an unexpected answer.", 502)
    return {
        "version": str(version.pk),
        "number": version.number,
        "state": info["state"],
        "upload_id": str(info.get("upload_id") or ""),
        "s3_key": str(info.get("s3_key") or ""),
        "chunk_size": _int(info.get("chunk_size_bytes"), 1),
        "held_parts": sorted(set(held)),
        "filename": version.original_filename,
        "size": _int(info.get("file_size_bytes"), 1),
    }


def _key_matches(version, s3_key):
    parts = str(s3_key).split("/")
    return (
        len(parts) == 5
        and parts[0] == "raw"
        and parts[2] == str(version.video.ff_asset_id)
        and parts[3] == str(version.ff_version_id)
        and parts[4].startswith("original")
    )


def part_url(user, workspace, post, version_id, *, part, s3_key, upload_id):
    """Step 2: a short-lived signed address for one part, only for the uploader's own version."""
    version = _own_version(user, workspace, post, version_id)
    _require_current_editor(user, post)
    if isinstance(part, bool) or not isinstance(part, int) or not 1 <= part <= MAX_PART_NUMBER:
        raise UploadError("Invalid part number.")
    if not isinstance(upload_id, str) or not upload_id or len(upload_id) > 1024 or not _key_matches(version, s3_key):
        raise UploadError("Invalid upload.", 403)
    signed = _call(
        user, "POST", "/upload/presign-part", {"s3_key": s3_key, "upload_id": upload_id, "part_number": part}
    )
    url = signed.get("presigned_url") if isinstance(signed, dict) else None
    _check_signed_url(url)
    return url


def _check_signed_url(url):
    """The address must lead to our storage and be short-lived; anything else is refused."""
    parsed = urlsplit(url) if isinstance(url, str) else None
    origin = getattr(settings, "JRC_S3_PUBLIC_ORIGIN", "")
    if parsed is None or f"{parsed.scheme}://{parsed.netloc}" != origin:
        raise UploadError("The video service returned an unexpected address.", 502)
    expires = parse_qs(parsed.query).get("X-Amz-Expires", [""])[0]
    if not expires.isdigit() or not 0 < int(expires) <= MAX_PART_URL_SECONDS:
        raise UploadError("The video service returned an address with an unsafe lifetime.", 502)


def complete_upload(user, workspace, post, version_id, *, s3_key, upload_id):
    """Step 3: FreeFrame checks that every part is in the storage and starts the conversion."""
    # FreeFrame can discard a refused file. Commit the matching local cleanup
    # before returning its 422 to the caller.
    from apps.composer.models import Post

    refused = None
    with transaction.atomic():
        post = get_object_or_404(Post.objects.select_for_update(), pk=post.pk)
        try:
            return _complete_locked(user, workspace, post, version_id, s3_key=s3_key, upload_id=upload_id)
        except UploadError as exc:
            if exc.status != 422:
                raise
            refused = exc
    raise refused


def _complete_locked(user, workspace, post, version_id, *, s3_key, upload_id):
    version = _own_version(user, workspace, post, version_id)
    _require_current_editor(user, post)
    if not isinstance(upload_id, str) or not upload_id or not _key_matches(version, s3_key):
        raise UploadError("Invalid upload.", 403)
    try:
        _call(
            user,
            "POST",
            "/upload/complete",
            {
                "s3_key": s3_key,
                "upload_id": upload_id,
                "asset_id": str(version.video.ff_asset_id),
                "version_id": str(version.ff_version_id),
            },
        )
    except UploadError as exc:
        if exc.status == 422:
            # FreeFrame refused the content and discarded the version; the mirror goes too,
            # so no "Converting" row is left behind for a file that will never play.
            try:
                _forget_if_removed(user, version)
            except UploadError:
                logger.warning("Could not confirm removal of refused upload %s; the status refresh will", version.pk)
        raise
    VideoVersion.objects.filter(pk=version.pk, status=VideoVersion.Status.UPLOADING).update(
        status=VideoVersion.Status.PROCESSING
    )
    return {"version": str(version.pk), "status": VideoVersion.Status.PROCESSING}


@transaction.atomic
def abort_upload(user, workspace, post, version_id, *, s3_key, upload_id, include_trash=False):
    """Discard an unfinished upload of one's own."""
    from apps.composer.models import Post

    posts = Post.all_objects if include_trash else Post.objects
    post = get_object_or_404(posts.select_for_update(), pk=post.pk)
    version = _own_version(user, workspace, post, version_id, uploading=not include_trash, include_trash=include_trash)
    if not isinstance(upload_id, str) or not upload_id or not _key_matches(version, s3_key):
        raise UploadError("Invalid upload.", 403)
    try:
        _call(
            user,
            "POST",
            "/upload/abort",
            {
                "s3_key": s3_key,
                "upload_id": upload_id,
                "version_id": str(version.ff_version_id),
                "discard": True,
            },
        )
    except UploadError as exc:
        # Already removed in FreeFrame (cleaned up as stale): drop our row too.
        if exc.status != 404:
            raise

    # A 204 from /abort means the request was handled, not necessarily that the
    # version was discarded: FreeFrame can discover that completion won a race
    # with this request and leave the assembled version in place. Only remove our
    # mirror after the authoritative version list confirms it is gone.
    return _forget_if_removed(user, version)


def _remote_version_entry(user, asset_id, version_id):
    """Check FreeFrame's version list, including when discarding removed the entire asset."""
    remote_asset_missing = False
    try:
        remote_versions = _call(user, "GET", f"/assets/{asset_id}/versions")
    except UploadError as exc:
        if exc.status != 404:
            raise UploadError(
                "Could not confirm whether the upload was discarded. Refresh and try again.", 503
            ) from None
        # FreeFrame removes an empty asset when its first upload is discarded.
        remote_asset_missing = True
        remote_versions = []
    if not isinstance(remote_versions, list):
        raise UploadError("The video service returned an unexpected answer.", 502)
    remote = next(
        (item for item in remote_versions if isinstance(item, dict) and item.get("id") == str(version_id)),
        None,
    )
    return remote, remote_asset_missing


def confirm_discarded_upload(user, s3_key):
    """Confirm a previously prepared upload was removed even if its local mirror is gone."""
    parts = s3_key.split("/")
    if len(parts) != 5 or parts[0] != "raw":
        raise UploadError("The video service returned an unexpected answer.", 502)
    remote, _ = _remote_version_entry(user, _uuid(parts[2]), _uuid(parts[3]))
    if remote is not None:
        raise UploadError("The upload could not be discarded. Try again.", 503)


def _forget_if_removed(user, version):
    """Drop the local mirror once FreeFrame's version list confirms the version is gone."""
    remote, remote_asset_missing = _remote_version_entry(user, version.video.ff_asset_id, version.ff_version_id)
    if remote is None:
        video = version.video
        version.delete()
        if remote_asset_missing and not VideoVersion.all_objects.filter(video=video).exists():
            if not video.keep_when_empty:
                video.delete()
            elif video.draft_release_pending:
                video.draft_release_pending = False
                video.save(update_fields=["draft_release_pending"])
        return {"discarded": True}

    _apply_remote(version, remote)
    version.refresh_from_db()
    return {"discarded": False, "status": version.status}


def _apply_remote(version, remote):
    status = remote.get("processing_status")
    if status not in VideoVersion.Status.values:
        return
    files = remote.get("files") if isinstance(remote.get("files"), list) else []
    media = files[0] if files and isinstance(files[0], dict) else {}

    def number(key, kind):
        value = media.get(key)
        return kind(value) if isinstance(value, int | float) and not isinstance(value, bool) else None

    percent = remote.get("processing_percent")
    if status == VideoVersion.Status.PROCESSING and isinstance(percent, int) and not isinstance(percent, bool):
        _remember_progress(version, max(0, min(100, percent)))
    else:
        _remember_progress(version, None)

    changes = {
        "status": status,
        "duration_s": number("duration_seconds", float),
        "fps": number("fps", float),
        "width": number("width", int),
        "height": number("height", int),
    }
    remote_number = remote.get("version_number")
    if isinstance(remote_number, int) and not isinstance(remote_number, bool) and remote_number > 0:
        changes["number"] = remote_number
    if status == VideoVersion.Status.READY and version.status != VideoVersion.Status.READY:
        # Only the refresh that really flips the version to ready announces it (F7-B03);
        # a second worker or an open tab updating at the same moment finds it ready already.
        from apps.composer.models import Post

        with transaction.atomic():
            if not Post.objects.select_for_update().filter(pk=version.video.platform_post.post_id).exists():
                return
            flipped = (
                VideoVersion.objects.filter(pk=version.pk).exclude(status=VideoVersion.Status.READY).update(**changes)
            )
            if flipped:
                version = VideoVersion.objects.get(pk=version.pk)
                notify_video_version(version)
        return
    if any(getattr(version, key) != value for key, value in changes.items()):
        VideoVersion.objects.filter(pk=version.pk).update(**changes)


def _remember_progress(version, percent):
    key = PROGRESS_CACHE_KEY.format(version.pk)
    try:
        if percent is None:
            cache.delete(key)
        else:
            cache.set(key, percent, PROGRESS_CACHE_SECONDS)
    except Exception:  # noqa: BLE001 - progress is information only
        logger.warning("Could not store video conversion progress", exc_info=True)


def _refresh_videos(videos, client_for):
    """Copy the conversion state of unfinished versions from FreeFrame. False when it was unreachable."""
    fresh = True
    for video in videos:
        try:
            remote = client_for(video).request("GET", f"/assets/{video.ff_asset_id}/versions")
        except FreeFrameError as exc:
            logger.info("Status refresh of video %s failed: %s", video.pk, exc)
            fresh = False
            continue
        if not isinstance(remote, list):
            fresh = False
            continue
        by_id = {item.get("id"): item for item in remote if isinstance(item, dict)}
        for version in video.versions.filter(status__in=UNFINISHED):
            item = by_id.get(str(version.ff_version_id))
            if item is None:
                # Removed in FreeFrame (for example a stale upload cleaned up there).
                VideoVersion.objects.filter(pk=version.pk).update(status=VideoVersion.Status.FAILED)
            else:
                _apply_remote(version, item)
    return fresh


def refresh_statuses(user, post):
    """Update unfinished versions of one content from FreeFrame as ``user``. False when unreachable."""
    videos = VideoAsset.objects.filter(
        platform_post__post=post, versions__status__in=UNFINISHED, versions__trashed_at__isnull=True
    ).distinct()
    client = FreeFrameUserClient(user)
    return _refresh_videos(videos, lambda _video: client)


def refresh_on_open(user, post):
    """Opening the Video tab brings unfinished versions up to date; a failure never blocks the page."""
    try:
        return refresh_statuses(user, post)
    except Exception:  # noqa: BLE001 - the tab still shows the last known state
        logger.exception("Status refresh on opening the Video tab failed for content %s", post.pk)
        return False


def refresh_all_unfinished():
    """Worker job (F5-B08): keep conversion states current even when nobody has the Video tab open."""
    videos = list(
        VideoAsset.objects.filter(versions__status__in=UNFINISHED, versions__trashed_at__isnull=True).distinct()
    )
    if not videos:
        return 0
    client = FreeFrameClient()
    _refresh_videos(videos, lambda _video: client)
    return len(videos)


def _version_row(version, user, percent=None):
    resolution = f"{version.width}×{version.height}" if version.width and version.height else ""
    return {
        "id": str(version.pk),
        "ff_version_id": str(version.ff_version_id),
        "is_final": version.video.final_version_id == version.pk,
        "number": version.number,
        "status": version.status,
        "status_label": _label(version, percent),
        "progress": percent if version.status == VideoVersion.Status.PROCESSING else None,
        "filename": version.original_filename,
        "name": version.name,
        "transcript_filename": version.transcript_filename if version.transcript else "",
        "size_bytes": version.size_bytes,
        "uploaded_at": timezone.localtime(version.uploaded_at).strftime("%b %-d, %Y · %H:%M"),
        "uploaded_by": (
            (version.uploaded_by.display_name or version.uploaded_by.email) if version.uploaded_by else "Former member"
        ),
        "mine": version.uploaded_by_id == user.pk,
        "duration": f"{int(version.duration_s // 60)}:{int(version.duration_s % 60):02d}" if version.duration_s else "",
        "resolution": resolution,
        # P2-B15: the same stored file as a version of another output (no upload, no conversion).
        "copied_from": version.copied_from_label,
        "comments_copied": version.comments_copied,
    }


def channel_cards(user, post, membership):
    """Channels of this content with their video versions, for the Video tab and the status feed."""
    from apps.jrc_production.detail_navigation import enabled_outputs
    from apps.members.permissions import can_move_to_trash

    from .downloads import can_download_version
    from .player import can_mark_final
    from .version_actions import latest_first

    editor = can_upload(post, membership)
    marker = can_mark_final(post, membership)
    project = VideoProject.objects.filter(workspace=post.workspace).first()
    from .carousel import allows_carousel, items

    outputs = enabled_outputs(post)
    cards = []
    targets = []
    for variant in outputs:
        active = [i for i in items(variant) if i.kind == "video"]
        for index, item in enumerate(active, 1):
            targets.append(
                (
                    variant,
                    item.video,
                    "item:" + str(item.pk),
                    variant.output_title + (f" · Video {index}" if len(active) > 1 else ""),
                )
            )
        if not active or (editor and allows_carousel(variant)):
            targets.append(
                (
                    variant,
                    None,
                    ("append:" if active or items(variant).exists() else "") + str(variant.pk),
                    variant.output_title,
                )
            )
    for variant, video, key, label in targets:
        rows = list(latest_first(video.versions.all(), "uploaded_at")) if video else []
        can_trash = can_move_to_trash(post, membership)
        percents = _progress(rows)
        versions = [_version_row(v, user, percents.get(v.pk)) for v in rows]
        for row, version in zip(rows, versions, strict=True):
            version["action_url"] = reverse(
                "jrc_video:version_action",
                kwargs={"workspace_id": post.workspace_id, "post_id": post.pk, "version_id": row.pk},
            )
            version["poster_url"] = (
                reverse(
                    "jrc_video:version_poster",
                    kwargs={"workspace_id": post.workspace_id, "post_id": post.pk, "version_id": row.pk},
                )
                if row.status == VideoVersion.Status.READY
                else ""
            )
            # P2-B15: "Use for another output…" needs the upload right and a second output.
            version["can_trash"] = can_trash and row.status != VideoVersion.Status.UPLOADING
            version["can_reuse"] = editor and len(outputs) > 1 and row.status == VideoVersion.Status.READY
            # The same rule as the endpoint: the link is shown only where the download is allowed.
            version["download_url"] = (
                reverse(
                    "jrc_video:version_download",
                    kwargs={
                        "workspace_id": post.workspace_id,
                        "post_id": post.pk,
                        "version_id": version["id"],
                    },
                )
                if can_download_version(membership, variant, row)
                else ""
            )
        final = video.final_version if video and video.final_version_id else None
        cards.append(
            {
                "key": key,
                "output_key": str(variant.pk),
                "upload_key": ("item:" + str(video.content_item.pk)) if video else key,
                "label": label,
                "can_upload": editor,
                "can_mark_final": marker,
                # The viewer address inside FreeFrame; the version is added by the page (?version=).
                "player_path": f"/projects/{project.ff_project_id}/assets/{video.ff_asset_id}"
                if project and video
                else "",
                "final": (
                    {
                        "version": str(final.pk),
                        "number": final.number,
                        "by": (video.final_by.display_name or video.final_by.email) if video.final_by else "",
                        "at": timezone.localtime(video.final_at).strftime("%b %-d, %Y · %H:%M")
                        if video.final_at
                        else "",
                    }
                    if final
                    else None
                ),
                "versions": versions,
                "unfinished": next((v for v in versions if v["mine"] and v["status"] == "uploading"), None),
            }
        )
    return cards
