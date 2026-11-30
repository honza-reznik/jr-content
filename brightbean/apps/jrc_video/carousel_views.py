"""Session and CSRF protected carousel actions and bounded file downloads."""

import zipfile
from contextlib import suppress
from copy import copy
from tempfile import TemporaryFile

from botocore.exceptions import BotoCoreError, ClientError
from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import transaction
from django.http import FileResponse, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST
from requests.exceptions import RequestException

from apps.approvals import comments
from apps.approvals.edits import review_return_notice
from apps.jrc_production.detail_navigation import detail_return_to, tab_query
from apps.members.permissions import can_publish_directly, is_client

from . import carousel
from .client import FreeFrameClient, FreeFrameError
from .downloads import can_download_final, channel_caption
from .models import ContentItem, ImageVersion
from .upload_views import _context, _secure, _video_download, _video_download_info
from .version_actions import media_error


def detail(request, post, *, output_id=None, item_id=None, version_id=None):
    path = reverse("jrc_production:content_detail", kwargs={"workspace_id": post.workspace_id, "post_id": post.pk})
    return path + tab_query(
        "content", output=output_id, return_to=detail_return_to(request, path), item=item_id, version=version_id
    )


@_secure
@require_POST
def action(request, workspace_id, post_id, platform_post_id):
    _, membership, post = _context(request, workspace_id, post_id)
    output = get_object_or_404(post.platform_posts, pk=platform_post_id)
    notice = ""
    item_id = request.POST.get("item") or None
    version_id = request.POST.get("version") or None
    operation = request.POST.get("action")
    async_reorder = operation == "reorder" and request.headers.get("Accept") == "application/json"
    async_trash = operation == "trash" and request.headers.get("Accept") == "application/json"
    async_edit = request.headers.get("Accept") == "application/json"
    try:
        if operation == "rename_item":
            carousel.rename_item(post, output, request.user, item_id, request.POST.get("name"))
            if async_edit:
                return HttpResponse(status=204)
        elif operation == "copy_image":
            version = carousel.copy_image(post, output, request.user, version_id, request.POST.get("target"))
            messages.success(request, "Image added to the selected format.")
            return redirect(detail(request, post, output_id=version.item.platform_post_id, item_id=version.item_id))
        elif operation == "image":
            version = carousel.upload_image(post, output, request.user, request.FILES.get("image"), item_id=item_id)
            item_id = version.item_id
            if async_edit:
                return JsonResponse({"item": str(item_id), "version": str(version.pk)}, status=201)
        elif operation == "reorder":
            returned = carousel.change_items(post, output, request.user, order=request.POST.getlist("order"))
            notice = review_return_notice(returned, "carousel order")
        elif operation == "trash":
            from apps.jrc_production.trash_views import trash_message, trash_ticket

            if not item_id:
                raise ValidationError("Choose an item to move to Trash.")
            with transaction.atomic():
                carousel.change_items(post, output, request.user, trash_id=item_id)
                item = ContentItem.objects.get(pk=item_id, platform_post=output, trashed_at__isnull=False)
                ticket = trash_ticket("item", post, item, membership)
            if async_trash:
                return JsonResponse({"message": "Item moved to Trash.", "undo": ticket})
            messages.success(request, trash_message("Item moved to Trash.", ticket))
            return redirect(detail(request, post, output_id=output.pk, item_id=item_id))
        elif operation == "final":
            carousel.change_items(post, output, request.user, final_image_id=version_id)
        elif operation in {"latest", "trash_version", "rename_version"}:
            from apps.jrc_production.trash_views import trash_message, trash_ticket

            from .version_actions import change_version

            version = change_version(
                post,
                request.user,
                "image_version",
                version_id,
                {"trash_version": "trash", "rename_version": "rename"}.get(operation, operation),
                output_id=output.pk,
                name=request.POST.get("name"),
            )
            if operation == "rename_version":
                if async_edit:
                    return HttpResponse(status=204)
                messages.success(request, "Image version renamed.")
                return redirect(
                    detail(request, post, output_id=output.pk, item_id=version.item_id, version_id=version.pk)
                )
            text = (
                trash_message("Image version moved to Trash.", trash_ticket("image_version", post, version, membership))
                if operation == "trash_version"
                else "Image version made latest."
            )
            messages.success(request, text)
            return redirect(detail(request, post, output_id=output.pk, item_id=version.item_id))
        else:
            raise ValidationError("Choose an item action.")
    except PermissionDenied as exc:
        if async_edit:
            return JsonResponse({"error": media_error(str(exc))}, status=403)
        if operation == "image":
            raise
        messages.error(request, media_error(str(exc)))
        return redirect(detail(request, post, output_id=output.pk, item_id=item_id, version_id=version_id))
    except (ValidationError, ObjectDoesNotExist, ValueError) as exc:
        error = " ".join(exc.messages) if isinstance(exc, ValidationError) else "Item not found. Reload and try again."
        if async_edit:
            return JsonResponse({"error": media_error(error)}, status=400)
        messages.error(request, media_error(error))
        return redirect(detail(request, post, output_id=output.pk, item_id=item_id, version_id=version_id))
    else:
        messages.success(
            request,
            "Carousel order saved."
            if operation == "reorder"
            else "Content items updated. Changed content returns to review where approval is required.",
        )
        if notice:
            messages.warning(request, notice)
        if async_reorder:
            # The reload displays these messages. Following a redirect in fetch would consume them.
            return HttpResponse(status=204)
    return redirect(detail(request, post, output_id=output.pk, item_id=item_id))


@_secure
@require_POST
def image_comment(request, workspace_id, post_id, version_id):
    _, membership, post = _context(request, workspace_id, post_id)
    version = get_object_or_404(
        ImageVersion,
        pk=version_id,
        item__platform_post__post=post,
        item__trashed_at__isnull=True,
        item__platform_post__trashed_at__isnull=True,
    )
    try:
        if request.POST.get("action") == "resolve":
            root = get_object_or_404(
                comments.PostComment, pk=request.POST.get("comment"), image_version=version, post=post
            )
            comments.resolve_comment(
                root.pk, request.user, post.workspace, resolved=request.POST.get("resolved") == "true"
            )
        else:
            comments.create_comment(
                post,
                request.user,
                request.POST.get("body", ""),
                visibility=request.POST.get("visibility"),
                parent_id=request.POST.get("parent") or None,
                image_version_id=version.pk,
            )
    except PermissionError as exc:
        raise PermissionDenied(str(exc)) from exc
    except (ValueError, ValidationError) as exc:
        messages.error(request, media_error(str(exc)))
    return redirect(
        detail(request, post, output_id=version.item.platform_post_id, item_id=version.item_id, version_id=version.pk)
        + f"#image-{version.pk}"
    )


def can_download_image(membership, version):
    output = version.item.platform_post
    if version.item.trashed_at or output.trashed_at or output.post.trashed_at or output.post.workspace.is_archived:
        return False
    if not membership or not can_publish_directly(membership):
        return False
    if not is_client(membership):
        return True
    return version.item.final_image_id == version.pk and can_download_final(
        membership, output, caption=channel_caption(output), video=None
    )


@_secure
@require_GET
def image_file(request, workspace_id, post_id, version_id):
    _, membership, post = _context(request, workspace_id, post_id)
    version = get_object_or_404(
        ImageVersion.objects.select_related("item__platform_post__post__workspace"),
        pk=version_id,
        item__platform_post__post=post,
        item__trashed_at__isnull=True,
        item__platform_post__trashed_at__isnull=True,
    )
    if request.GET.get("preview") == "1":
        from apps.jrc_storage.views import stored_file

        return stored_file(request, version.small_image.name, workspace=post.workspace)
    if not can_download_image(membership, version):
        raise PermissionDenied("You cannot download this image version.")
    # The original has a separate route; knowing its storage key never grants access.
    response = FileResponse(
        version.image.open("rb"),
        content_type=version.content_type,
        as_attachment=True,
        filename=version.original_name.replace("\\", "/").rsplit("/", 1)[-1],
    )
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


def _close_video_source(response):
    # This response is an internal source, not a completed Django request. HttpResponse.close()
    # emits request_finished and would close the DB before session middleware saves this request.
    for closer in response._resource_closers:
        with suppress(Exception):
            closer()
    response._resource_closers.clear()
    response.closed = True


@_secure
@require_GET
def download_zip(request, workspace_id, post_id, platform_post_id):
    _, membership, post = _context(request, workspace_id, post_id)
    output = get_object_or_404(post.platform_posts, pk=platform_post_id)
    selected = list(carousel.items(output))
    if not selected or not can_download_final(
        membership, output, caption=channel_caption(output), video=None, content=selected
    ):
        raise PermissionDenied("Every item must be final and this output available for download.")
    # Check every video before offering converted-file consent or reading any file.
    information = {}
    api = FreeFrameClient()
    try:
        for item in selected:
            if item.kind == "video":
                information[item.pk] = _video_download_info(
                    api, item.video.ff_asset_id, item.video.final_version.ff_version_id
                )
    except FreeFrameError:
        return HttpResponse("Content download is unavailable. Try again.", status=503, content_type="text/plain")
    if any(info.get("download_note") for info in information.values()) and request.GET.get("converted") != "1":
        return render(
            request,
            "jrc_video/download_fallback.html",
            {"download_url": request.path + "?converted=1", "is_zip": True},
        )
    download_request = copy(request)
    download_request.META = request.META.copy()
    download_request.META.pop("HTTP_RANGE", None)
    download_request.__dict__.pop("headers", None)
    # A failed or truncated source must produce HTTP 503 before the first ZIP byte.
    # TemporaryFile keeps large videos on disk and is closed by FileResponse (also on disconnect).
    target_file = TemporaryFile()  # noqa: SIM115 - FileResponse owns the open file after success.
    try:
        with zipfile.ZipFile(target_file, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
            for position, item in enumerate(selected, 1):
                expected = None
                if item.kind == "image":
                    source = item.final_image.image.open("rb")
                    name, expected = item.final_image.original_name, item.final_image.size
                    chunks = iter(lambda source=source: source.read(65536), b"")
                    close = source.close
                else:
                    version = item.video.final_version
                    response = _video_download(
                        download_request,
                        item.video.ff_asset_id,
                        version.ff_version_id,
                        download_info=information[item.pk],
                    )
                    if response.status_code != 200 or not response.streaming:
                        _close_video_source(response)
                        raise OSError("Video download unavailable.")
                    name, chunks = information[item.pk]["filename"], response.streaming_content

                    def close(response=response):
                        _close_video_source(response)

                name = (name or "content").replace("\\", "/").rsplit("/", 1)[-1]
                try:
                    if item.kind == "video" and response.has_header("Content-Length"):
                        expected = int(response["Content-Length"])
                    written = 0
                    with archive.open(f"{position:03d}-{name}", "w", force_zip64=True) as target:
                        for chunk in chunks:
                            target.write(chunk)
                            written += len(chunk)
                    if expected is not None and written != expected:
                        raise OSError("Incomplete content file.")
                finally:
                    close()
        target_file.seek(0)
        return FileResponse(
            target_file,
            content_type="application/zip",
            as_attachment=True,
            filename="content.zip",
            headers={"Cache-Control": "private, no-store"},
        )
    except (OSError, RuntimeError, ValueError, RequestException, BotoCoreError, ClientError, FreeFrameError):
        target_file.close()
        return HttpResponse("Content download is unavailable. Try again.", status=503, content_type="text/plain")
    except BaseException:
        target_file.close()
        raise
