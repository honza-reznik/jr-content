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
from django.utils import timezone
from django.views.decorators.http import require_POST

from apps.composer.managers import is_pending_content, pending_content
from apps.composer.models import Post
from apps.members.access import effective_workspace_membership

from .models import PipelineStage, PostProduction, ProductionStage
from .services import can_create_content, initial_stages, move_content, pipeline_stage, validate_content_title
from .trash import discard_content_draft
from .trash_views import trash_message, trash_ticket


def is_draft(request, post):
    return is_pending_content(post) and post.trashed_at is None and post.author_id == request.user.pk


def resumable(user, workspace):
    """Only the author's drafts in this workspace; never mutate during a read."""
    return Post.objects.filter(pending_content(), workspace=workspace, author=user).order_by("-updated_at", "pk")


def _locked_draft(request, workspace_id, post_id):
    """The caller holds an atomic block; all lifecycle transitions lock Post first."""
    post = get_object_or_404(
        Post.objects.select_for_update(of=("self",)).select_related("workspace"),
        pk=post_id,
        workspace_id=workspace_id,
        author=request.user,
        trashed_at__isnull=True,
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


@transaction.atomic
def change_stage(request, workspace_id, post_id):
    from .views import _publish_at

    post, production, membership = _locked_draft(request, workspace_id, post_id)
    stage = request.POST.get("stage")
    if stage not in initial_stages(membership):
        raise ValidationError("Choose a stage this content can start in.")
    if stage == PipelineStage.READY:
        planned_at = _publish_at(post.workspace, request.POST.get("publish_at", ""))
        if planned_at is None or planned_at <= timezone.now():
            raise ValidationError("Choose a future publication date and time.")
        if not post.platform_posts.update(proposed_publish_at=planned_at, updated_at=timezone.now()):
            raise ValidationError("Add a format before planning publication.")
    if stage in ProductionStage.values:
        production.stage = stage
        production.pending_stage = ""
    else:
        production.pending_stage = stage
    production.save(update_fields=["stage", "pending_stage"])


@login_required
@require_POST
@transaction.atomic
def finish(request, workspace_id, post_id):
    post, production, _membership = _locked_draft(request, workspace_id, post_id)
    tab = request.POST.get("tab", "")
    try:
        with transaction.atomic():
            if "title" in request.POST:
                post.title = validate_content_title(post.workspace, request.POST["title"], request.user)
                post.save(update_fields=["title", "updated_at"])
            stage = production.pending_stage
            production.pending_creation = False
            production.pending_stage = ""
            production.save(update_fields=["pending_creation", "pending_stage"])
            post.jrc_production = production
            if stage:
                planned_at = post.publication_timing.at if stage == PipelineStage.READY else None
                post = move_content(
                    post, stage, request.user, expected_stage=pipeline_stage(post), scheduled_at=planned_at
                )
    except (PermissionDenied, ValidationError, ValueError) as exc:
        messages.error(request, " ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc))
        return redirect(_detail(post) + ("?" + urlencode({"tab": tab}) if tab else ""))

    from apps.jrc_video.services import release_draft_videos

    from .notifications import notify_created_draft

    notify_created_draft(post)
    transaction.on_commit(lambda: release_draft_videos(post.pk), robust=True)
    messages.success(request, f"Content created in {PipelineStage(pipeline_stage(post)).label}.")
    params = {"tab": tab} if tab else {}
    params["return"] = _board(post)
    return redirect(_detail(post) + "?" + urlencode(params))


@login_required
@require_POST
@transaction.atomic
def discard(request, workspace_id, post_id):
    post, _production, membership = _locked_draft(request, workspace_id, post_id)
    in_place = request.headers.get("X-Requested-With") == "XMLHttpRequest"
    # Even an apparently empty draft may have a caption, an upload in flight,
    # or other work not represented by the current set of models. Never hard-delete it.
    if request.POST.get("trash") != "1":
        confirmation = f"Move “{post.title}” to Trash? Saved work can be restored."
        if in_place:
            return JsonResponse({"confirm": confirmation})
        return render(
            request,
            "jrc_production/confirm_discard_new.html",
            {
                "confirmation": confirmation,
                "discard_url": request.path,
                "detail_url": _detail(post),
            },
        )
    try:
        # Roll back any partial changes made by the trash service on a handled error.
        with transaction.atomic():
            post, clears_date = discard_content_draft(post, request.user, membership)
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
