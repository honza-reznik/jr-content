# JR Content: přidáno 2026-11-04 (blok P1-B10), AGPL-3.0.
"""Upload and download of channel thumbnails; bytes are read only via the P1-B03 file gateway."""

from uuid import UUID

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST
from PIL import Image

from apps.approvals.edits import review_return_notice
from apps.composer.models import PlatformPost, Post
from apps.jrc_video.version_actions import media_error
from apps.members.permissions import can_publish_directly
from apps.workspaces.models import Workspace

from . import services
from .models import ChannelThumbnail

RETURN_TABS = {"thumbnails", "publish"}


def _tab(workspace_id, post_id, output_id):
    detail = reverse("jrc_production:content_detail", kwargs={"workspace_id": workspace_id, "post_id": post_id})
    return redirect(f"{detail}?tab=thumbnails&output={output_id}")


def _refused(request, exc):
    """A refused action returns to the tab with "Cannot be done: <reason>" instead of a bare 403 (JRC-72)."""
    reason = " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc)
    messages.error(request, media_error(reason or "You cannot change thumbnails for this content."))


def _context(request, workspace_id, post_id, platform_post_id):
    workspace = get_object_or_404(Workspace, pk=workspace_id)
    membership = services.member(workspace, request.user)
    if membership is None:
        raise Http404
    post = get_object_or_404(Post, pk=post_id, workspace=workspace)
    variant = get_object_or_404(PlatformPost.objects.select_related("social_account"), pk=platform_post_id, post=post)
    return workspace, membership, post, variant


@login_required
@require_POST
def upload(request, workspace_id, post_id, platform_post_id):
    workspace, membership, post, variant = _context(request, workspace_id, post_id, platform_post_id)
    as_json = request.headers.get("Accept") == "application/json"
    if not services.can_upload(post, membership):
        error = media_error("You cannot upload thumbnails for this content.")
        if as_json:
            return JsonResponse({"error": error}, status=403)
        raise PermissionDenied(error)
    try:
        thumbnail = services.upload_thumbnail(post, variant, request.user, request.FILES.get("image"), membership)
    except ValidationError as exc:
        error = media_error(" ".join(exc.messages))
        if as_json:
            return JsonResponse({"error": error}, status=400)
        request.session[f"thumbnail_error:{variant.pk}"] = error
    else:
        notice = review_return_notice(thumbnail.returned, "thumbnail")
        messages.success(request, f"Thumbnail uploaded as version {thumbnail.number}. {notice}".strip())
        if as_json:
            return JsonResponse({"version": str(thumbnail.pk)}, status=201)
    tab = request.POST.get("tab")
    tab = tab if tab in RETURN_TABS else "thumbnails"
    detail = reverse("jrc_production:content_detail", kwargs={"workspace_id": workspace.id, "post_id": post.id})
    return redirect(f"{detail}?tab={tab}&output={variant.id}#thumbnail-{variant.id}")


@login_required
@require_POST
def copy(request, workspace_id, post_id, platform_post_id, thumbnail_id):
    _workspace, _membership, post, variant = _context(request, workspace_id, post_id, platform_post_id)
    thumbnail = get_object_or_404(ChannelThumbnail, pk=thumbnail_id, post=post, platform_post=variant)
    try:
        target_id = UUID(request.POST.get("target", ""))
    except (ValueError, TypeError, AttributeError) as exc:
        raise Http404 from exc
    target = get_object_or_404(post.platform_posts, pk=target_id)
    try:
        saved = services.copy_thumbnail(thumbnail, target, request.user)
    except ChannelThumbnail.DoesNotExist as exc:
        raise Http404 from exc
    except (PermissionDenied, ValidationError) as exc:
        _refused(request, exc)
        return _tab(workspace_id, post_id, variant.pk)
    messages.success(request, f"Thumbnail copied as version {saved.number} for {target.output_title}.")
    return _tab(workspace_id, post_id, target.pk)


@login_required
@require_POST
def trash(request, workspace_id, post_id, platform_post_id, thumbnail_id):
    from apps.jrc_production.trash_views import trash_message, trash_ticket

    _workspace, membership, post, variant = _context(request, workspace_id, post_id, platform_post_id)
    thumbnail = get_object_or_404(ChannelThumbnail, pk=thumbnail_id, post=post, platform_post=variant)
    try:
        thumbnail = services.trash_thumbnail(thumbnail, request.user)
    except ChannelThumbnail.DoesNotExist as exc:
        raise Http404 from exc
    except (PermissionDenied, ValidationError) as exc:
        _refused(request, exc)
    else:
        ticket = trash_ticket("thumbnail", post, thumbnail, membership)
        messages.success(request, trash_message(f"Thumbnail version {thumbnail.number} moved to Trash.", ticket))
    return _tab(workspace_id, post_id, variant.pk)


@login_required
@require_POST
def latest(request, workspace_id, post_id, platform_post_id, thumbnail_id):
    _workspace, _membership, post, variant = _context(request, workspace_id, post_id, platform_post_id)
    thumbnail = get_object_or_404(ChannelThumbnail, pk=thumbnail_id, post=post, platform_post=variant)
    try:
        thumbnail = services.make_latest(thumbnail, request.user)
    except ChannelThumbnail.DoesNotExist as exc:
        raise Http404 from exc
    except (PermissionDenied, ValidationError) as exc:
        _refused(request, exc)
    else:
        notice = review_return_notice(thumbnail.returned, "thumbnail")
        messages.success(request, f"Thumbnail version {thumbnail.number} made latest. {notice}".strip())
    return _tab(workspace_id, post_id, variant.pk)


@login_required
@require_GET
def preview(request, workspace_id, post_id, platform_post_id, thumbnail_id):
    from apps.jrc_storage import views as files

    workspace, _, post, variant = _context(request, workspace_id, post_id, platform_post_id)
    # Same visibility as the file gateway, checked before any original is read.
    if post.trashed_at or variant.trashed_at:
        raise Http404
    thumbnail = get_object_or_404(ChannelThumbnail, pk=thumbnail_id, post=post, platform_post=variant)
    large = request.GET.get("size") == "large"
    field = services.derivative_field(large=large)
    if not getattr(thumbnail, field):
        # Rows from before the preview existed (until ``backfill_thumbnail_previews`` runs) or whose preview
        # failed at upload: decode the original once, under the same transfer budget as a file read.
        try:
            release = files.acquire(request.user, preview=True)
        except files.TransferUnavailableError as exc:
            return files._headers(HttpResponse(status=exc.status, headers={"Retry-After": "60"}))
        try:
            thumbnail, unstored = services.ensure_preview(thumbnail, large=large)
            if unstored is not None:
                # Only when the storage refused the new file: send the rendered JPEG this once.
                return files._headers(HttpResponse(unstored.read(), content_type="image/jpeg"))
        except ChannelThumbnail.DoesNotExist as exc:
            raise Http404 from exc
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            raise Http404 from exc
        finally:
            release()
    return files.stored_file(request, getattr(thumbnail, field).name, workspace=workspace)


@login_required
@require_GET
def download(request, workspace_id, post_id, platform_post_id, thumbnail_id):
    _workspace, membership, post, variant = _context(request, workspace_id, post_id, platform_post_id)
    if not can_publish_directly(membership):
        raise PermissionDenied("You cannot download this thumbnail.")
    if not services.can_download(membership, variant):
        raise Http404
    thumbnail = get_object_or_404(
        ChannelThumbnail.objects.select_related("post", "platform_post__social_account"),
        pk=thumbnail_id,
        platform_post=variant,
        post=post,
    )
    from apps.jrc_storage.views import stored_file

    response = stored_file(request, thumbnail.image.name, workspace=post.workspace, allow_thumbnail_original=True)
    if response.status_code in (200, 206):
        response["Content-Disposition"] = f'attachment; filename="{services.download_filename(thumbnail)}"'
    return response
