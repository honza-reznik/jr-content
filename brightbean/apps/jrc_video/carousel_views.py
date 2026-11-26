"""Session and CSRF protected carousel actions and bounded file downloads."""

import zipfile
from copy import copy

from django.contrib import messages
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.http import FileResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from apps.approvals import comments
from apps.members.permissions import can_publish_directly

from . import carousel
from .downloads import can_download_final, channel_caption
from .models import ImageVersion
from .upload_views import _context, _secure, _video_download


def detail(post):
    return (
        reverse("jrc_production:content_detail", kwargs={"workspace_id": post.workspace_id, "post_id": post.pk})
        + "?tab=content"
    )


@_secure
@require_POST
def action(request, workspace_id, post_id, platform_post_id):
    _, membership, post = _context(request, workspace_id, post_id)
    output = get_object_or_404(post.platform_posts, pk=platform_post_id)
    try:
        operation = request.POST.get("action")
        if operation == "image":
            carousel.upload_image(
                post, output, request.user, request.FILES.get("image"), item_id=request.POST.get("item") or None
            )
        elif operation == "reorder":
            carousel.change_items(post, output, request.user, order=request.POST.getlist("order"))
        elif operation == "trash":
            carousel.change_items(post, output, request.user, trash_id=request.POST.get("item"))
        elif operation == "final":
            carousel.change_items(post, output, request.user, final_image_id=request.POST.get("version"))
        else:
            raise ValidationError("Choose an item action.")
    except (ValidationError, ObjectDoesNotExist, ValueError) as exc:
        messages.error(
            request,
            " ".join(exc.messages) if isinstance(exc, ValidationError) else "Item not found. Reload and try again.",
        )
    else:
        messages.success(
            request, "Content items updated. Changed content returns to review where approval is required."
        )
    return redirect(detail(post))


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
                comments.PostComment, pk=request.POST.get("comment"), image_version__item=version.item, post=post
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
        messages.error(request, str(exc))
    return redirect(detail(post) + f"&item={version.item_id}#image-{version.pk}")


def can_download_image(membership, version):
    from apps.jrc_production.services import is_client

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


class ZipSink:
    """Non-seekable ZIP writer. Only the current network chunk stays in memory."""

    def __init__(self):
        self.offset, self.chunks = 0, []

    def write(self, data):
        self.chunks.append(data)
        self.offset += len(data)
        return len(data)

    def tell(self):
        return self.offset

    def flush(self):
        pass

    def drain(self):
        chunks, self.chunks = self.chunks, []
        return chunks


@_secure
@require_GET
def download_zip(request, workspace_id, post_id, platform_post_id):
    _, membership, post = _context(request, workspace_id, post_id)
    output = get_object_or_404(post.platform_posts, pk=platform_post_id)
    selected = list(carousel.items(output))
    if not selected or not can_download_final(membership, output, caption=channel_caption(output), video=None):
        raise PermissionDenied("Every item must be final and this output available for download.")
    # Authorize the complete ordered manifest before returning even the first ZIP byte.
    download_request = copy(request)
    download_request.GET = request.GET.copy()
    download_request.GET["converted"] = "1"

    def stream():
        sink = ZipSink()
        with zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
            for position, item in enumerate(selected, 1):
                if item.kind == "image":
                    source = item.final_image.image.open("rb")
                    name = item.final_image.original_name
                    chunks = iter(lambda source=source: source.read(65536), b"")
                    close = source.close
                else:
                    version = item.video.final_version
                    response = _video_download(download_request, item.video.ff_asset_id, version.ff_version_id)
                    if response.status_code != 200 or not response.streaming:
                        response.close()
                        raise RuntimeError("Video download unavailable; ZIP incomplete.")
                    name, chunks, close = version.original_filename, response.streaming_content, response.close
                name = (name or "content").replace("\\", "/").rsplit("/", 1)[-1]
                try:
                    with archive.open(f"{position:03d}-{name}", "w", force_zip64=True) as target:
                        for chunk in chunks:
                            target.write(chunk)
                            yield from sink.drain()
                    yield from sink.drain()
                finally:
                    close()
        yield from sink.drain()

    return StreamingHttpResponse(
        stream(),
        content_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="content.zip"', "Cache-Control": "private, no-store"},
    )
