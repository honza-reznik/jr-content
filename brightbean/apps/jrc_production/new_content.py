"""P2-B51 (JRC-66): content started on the New content page before "Create content".

Opening a section of the New content page creates the content with the same ``create_content`` as
"Create content", so the section is the detail's own component (upload, versions, comments) and not
a simplified copy. The browser session remembers such content until "Create content" confirms it;
the detail then shows it as new content (``is_draft``). "Cancel" removes it again: it is deleted when
nothing was saved in it yet, otherwise moved to Trash where it can be restored. New content left
without either is deleted later when it is still empty (``discard_abandoned``).
"""

from datetime import timedelta
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import ProtectedError, RestrictedError
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.composer.models import Post
from apps.members.access import effective_workspace_membership

from .models import PipelineStage, ShotlistItem
from .services import can_create_content, pipeline_stage
from .shotlist import THUMBNAIL_TEXT
from .trash import trash_content
from .trash_views import trash_message, trash_ticket

SESSION_KEY = "jrc_new_content_drafts"
MAX_DRAFTS = 20
# Leaving the page any other way than Create or Cancel: the board cleans up only after this time,
# so a board opened in another tab does not remove content someone is still filling in.
ABANDONED_AFTER = timedelta(minutes=30)


def _ids(request):
    return [value for value in request.session.get(SESSION_KEY, []) if isinstance(value, str)]


def remember(request, post):
    ids = [value for value in _ids(request) if value != str(post.pk)] + [str(post.pk)]
    request.session[SESSION_KEY] = ids[-MAX_DRAFTS:]


def forget(request, post_id):
    ids = _ids(request)
    if str(post_id) in ids:
        request.session[SESSION_KEY] = [value for value in ids if value != str(post_id)]


def is_draft(request, post):
    """New content this browser started on the New content page and has not created yet."""
    return str(post.pk) in _ids(request) and post.author_id == request.user.pk and post.trashed_at is None


def has_saved_work(post):
    """Whether anything beyond the empty start was saved: texts, shotlist, media, comments or decisions.

    The automatic thumbnail shotlist item (P1-B09) and empty text documents belong to every new content.
    """
    from apps.approvals.models import ApprovalAction, PostComment
    from apps.jrc_texts.models import TextVersion
    from apps.jrc_thumbnails.models import ChannelThumbnail
    from apps.jrc_video.models import ContentItem, VideoAsset

    from .models import ManualPublication

    checks = (
        TextVersion._base_manager.filter(document__post=post).exclude(text__regex=r"^\s*$"),
        ShotlistItem._base_manager.filter(post=post).exclude(
            kind=ShotlistItem.Kind.THUMBNAIL, is_done=False, text=THUMBNAIL_TEXT
        ),
        VideoAsset._base_manager.filter(platform_post__post=post),
        ContentItem._base_manager.filter(platform_post__post=post),
        ChannelThumbnail._base_manager.filter(post=post),
        PostComment._base_manager.filter(post=post),
        ApprovalAction._base_manager.filter(post=post),
        ManualPublication._base_manager.filter(platform_post__post=post),
    )
    return any(query.exists() for query in checks)


def _delete_empty(post):
    """Delete new content with nothing saved in it; False when it has work or something keeps it."""
    try:
        with transaction.atomic():
            post = Post.objects.select_for_update(of=("self",)).get(pk=post.pk)
            if has_saved_work(post):
                return False
            post.delete()
    except (ProtectedError, RestrictedError):
        return False
    return True


def discard_abandoned(request, *, keep=None, min_age=None):
    """Delete this browser's unfinished new content that is still empty; keep ``keep`` and newer ones.

    Content with saved work stays as ordinary content and is no longer treated as new.
    """
    ids = _ids(request)
    if not ids:
        return
    posts = {str(post.pk): post for post in Post.objects.filter(pk__in=ids, author=request.user, trashed_at=None)}
    remaining = []
    for value in ids:
        post = posts.get(value)
        if post is None:
            continue
        if value == str(keep) or (min_age and post.created_at > timezone.now() - min_age):
            remaining.append(value)
            continue
        _delete_empty(post)
    if remaining != ids:
        request.session[SESSION_KEY] = remaining


def _draft(request, workspace_id, post_id):
    post = get_object_or_404(Post.objects.select_related("workspace"), pk=post_id, workspace_id=workspace_id)
    membership = effective_workspace_membership(request.user, post.workspace)
    if membership is None or not is_draft(request, post):
        raise Http404
    return post, membership


def _board(post):
    return reverse("jrc_production:board") + f"?client={post.workspace_id}"


def _leave(request, url):
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({"url": url})
    return redirect(url)


@login_required
@require_POST
def finish(request, workspace_id, post_id):
    """"Create content": the content stays as it is and opens as ordinary content."""
    post, _membership = _draft(request, workspace_id, post_id)
    forget(request, post.pk)
    messages.success(request, f"Content created in {PipelineStage(pipeline_stage(post)).label}.")
    detail = reverse("jrc_production:content_detail", kwargs={"workspace_id": post.workspace_id, "post_id": post.pk})
    tab = request.POST.get("tab", "")
    params = {"tab": tab} if tab else {}
    params["return"] = _board(post)
    return redirect(detail + "?" + urlencode(params))


@login_required
@require_POST
def discard(request, workspace_id, post_id):
    """"Cancel": delete the new content when empty; with saved work move it to Trash (asked first)."""
    post, membership = _draft(request, workspace_id, post_id)
    if not can_create_content(membership):
        raise PermissionDenied("You cannot create content.")
    if _delete_empty(post):
        forget(request, post.pk)
        return _leave(request, _board(post))
    in_place = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    if in_place and request.POST.get("trash") != "1":
        return JsonResponse(
            {"confirm": f"“{post.title}” already has saved work. Move it to Trash? You can restore it from there."}
        )
    try:
        post, clears_date = trash_content(post, request.user)
    except PermissionDenied as exc:
        error = str(exc) or "You cannot move this content to Trash."
    except ValidationError as exc:
        error = " ".join(exc.messages)
    else:
        forget(request, post.pk)
        ticket = trash_ticket("content", post, post, membership, clears_date=clears_date)
        messages.success(
            request, trash_message("Content moved to Trash. You can restore it from the content board.", ticket)
        )
        return _leave(request, _board(post))
    if in_place:
        return JsonResponse({"error": error}, status=409)
    messages.error(request, error)
    return redirect(reverse("jrc_production:content_detail", kwargs={"workspace_id": workspace_id, "post_id": post_id}))
