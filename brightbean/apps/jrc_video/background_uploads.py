"""Resume a browser upload across page loads without creating extra media versions."""

from urllib.parse import urlencode
from uuid import NAMESPACE_URL, UUID, uuid5

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.composer.managers import is_pending_content
from apps.composer.models import Post
from apps.jrc_thumbnails import services as thumbnails
from apps.members.access import effective_workspace_membership
from apps.notifications.audience import content_label, content_path
from apps.notifications.engine import notify
from apps.notifications.models import EventType

from . import carousel, uploads
from .models import ContentItem, ContentUpload, VideoProject, VideoVersion
from .upload_views import _body, _context, _json, _secure
from .uploads import UploadError


def _identifier(value):
    try:
        return UUID(str(value))
    except (ValueError, TypeError):
        raise Http404 from None


def _remote_job_id(job):
    return uuid5(NAMESPACE_URL, f"jrc-content/{job.post_id}/upload/{job.job_id}")


def _completed(job, output, filename, *, item=None, version, thumbnail=False):
    params = {"output": output.pk}
    if thumbnail:
        params["thumbnail_version"] = version
    else:
        params.update(item=item, version=version)
    url = f"{content_path(job.post, 'thumbnails' if thumbnail else 'content')}&{urlencode(params)}"
    job.result = {"url": url}
    # The receipt and the notification commit together, even when the response is lost.
    notify(
        user=job.user,
        event_type=EventType.CONTENT_UPLOAD_FINISHED,
        title="Upload finished",
        body=f"{filename} · {content_label(job.post)} · {output.output_title}",
        data={"post_id": str(job.post_id), "workspace_id": str(job.post.workspace_id), "action_url": url},
    )
    job.video = {}
    job.save(update_fields=["result", "video", "updated_at"])
    return job.result


def _prepare_video(request, job, membership):
    user, post = job.user, job.post
    if job.video:
        info = uploads.resume_info(user, post.workspace, post, job.video["version"])
        return {**job.video, **info, "upload_id": info["upload_id"] or job.video["upload_id"]}
    data = _body(request)
    if data.get("version"):
        version_id = _identifier(data["version"])
        info = uploads.resume_info(user, post.workspace, post, version_id)
        filename, _ = uploads.clean_filename(data.get("filename"))
        if info["size"] != data.get("size") or info["filename"] != filename:
            raise UploadError("Choose the same file as before.")
    else:
        info = uploads.start_upload(
            user,
            post.workspace,
            post,
            membership,
            channel=data.get("channel"),
            filename=data.get("filename"),
            size=data.get("size"),
            browser_type=data.get("type") or "",
            background_job_id=_remote_job_id(job),
        )
    info["part_url"] = reverse(
        "jrc_video:upload_part",
        kwargs={"workspace_id": post.workspace_id, "post_id": post.pk, "version_id": info["version"]},
    )
    job.video = info
    job.save(update_fields=["video", "updated_at"])
    return info


def _finish_video(job):
    if not job.video:
        raise Http404
    user, post, info = job.user, job.post, job.video
    version = uploads._own_version(user, post.workspace, post, info["version"], uploading=False)
    if version.status not in (VideoVersion.Status.PROCESSING, VideoVersion.Status.READY):
        try:
            uploads.complete_upload(
                user, post.workspace, post, version.pk, s3_key=info["s3_key"], upload_id=info["upload_id"]
            )
        except UploadError as exc:
            if exc.status != 422:
                raise
            # Keep the mirror cleanup performed by complete_upload when FreeFrame refused the video.
            job.result = {"error": str(exc)}
            job.video = {}
            job.save(update_fields=["result", "video", "updated_at"])
            return JsonResponse(job.result, status=422)
    return _completed_video(job, version)


def _completed_video(job, version):
    return _completed(
        job,
        version.video.platform_post,
        version.original_filename,
        item=version.video.content_item.pk,
        version=version.pk,
    )


def _cancel_prepared_video(job):
    user, post = job.user, job.post
    info = job.video
    try:
        version = uploads._own_version(user, post.workspace, post, info["version"], uploading=False, include_trash=True)
    except UploadError as exc:
        if exc.status != 404:
            raise
        # Another session may have discarded the version. The saved key still
        # identifies the exact FreeFrame upload, including a resumed legacy upload.
        uploads.confirm_discarded_upload(user, info["s3_key"])
        return None
    if version.status in (VideoVersion.Status.PROCESSING, VideoVersion.Status.READY):
        return _completed_video(job, version)
    outcome = uploads.abort_upload(
        user,
        post.workspace,
        post,
        version.pk,
        s3_key=info["s3_key"],
        upload_id=info["upload_id"],
        include_trash=True,
    )
    if outcome["discarded"]:
        return None
    if outcome.get("status") in (VideoVersion.Status.PROCESSING, VideoVersion.Status.READY):
        return _completed_video(job, version)
    if outcome.get("status") == VideoVersion.Status.FAILED:
        return {"error": "Conversion failed. Please upload the video again."}
    raise UploadError("The upload could not be discarded. Try again.", 503)


def _cancel(job, *, video_job):
    if job.result:
        return job.result if "url" in job.result or "error" in job.result else {"discarded": True}
    if job.cancelled:
        return {"discarded": True}
    user, post = job.user, job.post
    if job.video:
        result = _cancel_prepared_video(job)
        if result is not None:
            if "error" in result:
                job.result = result
                job.video = {}
                job.save(update_fields=["result", "video", "updated_at"])
            return result
    elif video_job:
        # A timed-out prepare may have committed in FreeFrame without a local mirror.
        project = VideoProject.objects.filter(workspace_id=post.workspace_id).first()
        if project is not None:
            outcome = uploads._call(
                user, "POST", f"/upload/background/{project.ff_project_id}/{_remote_job_id(job)}/cancel"
            )
            if not isinstance(outcome, dict) or outcome.get("discarded") is not True:
                raise UploadError("The upload could not be discarded. Try again.", 503)
    job.video = {}
    job.cancelled = True
    job.save(update_fields=["video", "cancelled", "updated_at"])
    return {"discarded": True}


def _upload_image(request, job, membership, *, thumbnail):
    post = job.post
    output = get_object_or_404(post.platform_posts, pk=_identifier(request.POST.get("output")))
    upload = request.FILES.get("image")
    try:
        if thumbnail:
            version = thumbnails.upload_thumbnail(post, output, job.user, upload, membership)
            return _completed(job, output, version.original_name, version=version.pk, thumbnail=True)
        item_id = request.POST.get("item")
        version = carousel.upload_image(
            post, output, job.user, upload, item_id=_identifier(item_id) if item_id else None
        )
        return _completed(job, output, version.original_name, item=version.item_id, version=version.pk)
    except ValidationError as exc:
        raise UploadError(" ".join(exc.messages)) from exc
    except PermissionDenied as exc:
        raise UploadError(str(exc), 403) from exc
    except ContentItem.DoesNotExist as exc:
        raise Http404 from exc


@_secure
@require_POST
@_json
@transaction.atomic
def background_upload(request, workspace_id, post_id, job_id, operation):
    # A page left open through sign-out must never submit a local file under a new session.
    if request.headers.get("X-JRC-Upload-User") != str(request.user.pk):
        raise Http404
    if operation not in {"prepare", "complete", "cancel", "image", "thumbnail"}:
        raise Http404
    cancelling = operation == "cancel"
    workspace, _, post = _context(request, workspace_id, post_id, include_trash=cancelling)
    posts = Post.all_objects if cancelling else Post.objects
    post = get_object_or_404(posts.select_for_update(), pk=post.pk, workspace=workspace)
    membership = effective_workspace_membership(request.user, workspace)
    if (
        membership is None
        or workspace.is_archived
        or (is_pending_content(post) and post.author_id != request.user.pk)
        or (post.trashed_at is not None and operation != "cancel")
    ):
        raise Http404
    if operation != "cancel":
        permitted = thumbnails.can_upload if operation == "thumbnail" else uploads.can_upload
        if not permitted(post, membership):
            raise UploadError("You cannot upload for this content.", 403)

    job, _ = ContentUpload.objects.get_or_create(job_id=job_id, user=request.user, post=post)
    if cancelling:
        return _cancel(job, video_job=_body(request).get("kind") == "video")
    if job.cancelled:
        raise UploadError("This upload was cancelled.", 409)
    if job.result:
        return JsonResponse(job.result, status=422 if "error" in job.result else 200)
    if operation == "prepare":
        return _prepare_video(request, job, membership)
    if operation == "complete":
        return _finish_video(job)
    if job.video:
        raise UploadError("This upload already contains a video.", 409)
    return _upload_image(request, job, membership, thumbnail=operation == "thumbnail")
