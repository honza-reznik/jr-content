"""Lifecycle of a content draft opened from New content (P2-B51).

A pending draft is recoverable until its author explicitly finishes or cancels
it. Never infer abandonment from a GET, age, or an incomplete inventory of
related objects. Cancellation uses the existing recoverable Trash service.
"""

from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from apps.composer.models import Post
from apps.members.access import effective_workspace_membership

from .models import PipelineStage, PostProduction
from .services import can_create_content, pipeline_stage
from .trash import trash_content
from .trash_views import trash_message, trash_ticket


def remember(post):
    """Call inside the same transaction that creates the post."""
    if PostProduction.objects.filter(post=post).update(pending_creation=True) != 1:
        raise ValidationError("The new content could not be started.")


def is_pending(post):
    production = getattr(post, "jrc_production", None)
    return production is not None and production.pending_creation and post.trashed_at is None


def is_draft(request, post):
    return is_pending(post) and post.author_id == request.user.pk


def resumable(user, workspace):
    """Only the author's drafts in this workspace; never mutate during a read."""
    return Post.objects.filter(
        workspace=workspace, author=user, jrc_production__pending_creation=True, trashed_at__isnull=True
    ).order_by("-updated_at", "pk")


def require_created(post):
    if is_pending(post):
        raise PermissionDenied("Create the content before changing its approval or publication state.")


def _locked_draft(request, workspace_id, post_id):
    """The caller holds an atomic block; all lifecycle transitions lock Post first."""
    post = get_object_or_404(
        Post.objects.select_for_update(of=("self",)).select_related("workspace"),
        pk=post_id, workspace_id=workspace_id, author=request.user, trashed_at__isnull=True,
    )
    production = get_object_or_404(PostProduction.objects.select_for_update(), post_id=post.pk)
    if not production.pending_creation:
        raise Http404
    membership = effective_workspace_membership(request.user, post.workspace)
    if membership is None or post.workspace.is_archived:
        raise Http404
    if not request.user.is_active or not can_create_content(membership):
        raise PermissionDenied("You cannot create content.")
    return post, production, membership


def _board(post):
    return reverse("jrc_production:board") + f"?client={post.workspace_id}"


def _detail(post):
    return reverse("jrc_production:content_detail", kwargs={"workspace_id": post.workspace_id, "post_id": post.pk})


def _leave(request, url):
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({"url": url})
    return redirect(url)


@login_required
@require_POST
@transaction.atomic
def finish(request, workspace_id, post_id):
    post, production, _membership = _locked_draft(request, workspace_id, post_id)
    production.pending_creation = False
    production.save(update_fields=["pending_creation"])
    messages.success(request, f"Content created in {PipelineStage(pipeline_stage(post)).label}.")
    tab = request.POST.get("tab", "")
    params = {"tab": tab} if tab else {}
    params["return"] = _board(post)
    return redirect(_detail(post) + "?" + urlencode(params))


@login_required
@require_POST
@transaction.atomic
def discard(request, workspace_id, post_id):
    post, production, membership = _locked_draft(request, workspace_id, post_id)
    in_place = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    # Even an apparently empty draft may have a caption, an upload in flight,
    # or other work not represented by the current set of models. Never hard-delete it.
    if request.POST.get("trash") != "1":
        confirmation = f"Move “{post.title}” to Trash? Saved work can be restored."
        if in_place:
            return JsonResponse({"confirm": confirmation})
        return render(request, "jrc_production/confirm_discard_new.html", {
            "confirmation": confirmation,
            "discard_url": request.path,
            "detail_url": _detail(post),
        })
    try:
        # Roll back any partial changes made by the trash service on a handled error.
        with transaction.atomic():
            post, clears_date = trash_content(post, request.user)
            production.pending_creation = False
            production.save(update_fields=["pending_creation"])
    except PermissionDenied as exc:
        error = str(exc) or "You cannot move this content to Trash."
        status = 403
    except ValidationError as exc:
        error = " ".join(exc.messages)
        status = 409
    else:
        ticket = trash_ticket("content", post, post, membership, clears_date=clears_date)
        messages.success(
            request, trash_message("Content moved to Trash. You can restore it from the content board.", ticket)
        )
        return _leave(request, _board(post))
    if in_place:
        return JsonResponse({"error": error}, status=status)
    messages.error(request, error)
    return redirect(_detail(post))
