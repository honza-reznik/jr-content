"""The workspace trash, shared by the board and the detail dialog.

New kinds (e.g. text Version) add a loader and a manager to TRASH_TYPES. All kinds
share workspace scope, permission checks, filtering and the same HTMX fragment.
"""

from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, render
from django.views.decorators.http import require_GET, require_POST

from apps.composer.models import PlatformPost, Post
from apps.jrc_thumbnails.services import manage_trash as manage_thumbnail_trash
from apps.jrc_thumbnails.services import trash_items as thumbnail_items
from apps.jrc_video.carousel import manage_item_trash, trash_items
from apps.members.permissions import can_delete_content

from .trash import can_view_trash, manage_output_trash, manage_trash


def content_items(membership, post_id=None):
    posts = Post.all_objects.filter(workspace=membership.workspace, trashed_at__isnull=False).select_related(
        "workspace"
    )
    if post_id:
        posts = posts.filter(pk=post_id)
    for post in posts:
        copies = list(PlatformPost.all_objects.filter(post=post))
        yield {
            "id": post.pk,
            "post": post,
            "title": post.title,
            "date": post.trashed_at,
            "can_manage": can_delete_content(membership, post, copies),
        }


def output_items(membership, post_id=None):
    outputs = PlatformPost.all_objects.filter(
        post__workspace=membership.workspace,
        post__trashed_at__isnull=True,
        trashed_at__isnull=False,
    ).select_related("post__workspace", "social_account__jrc_channel")
    if post_id:
        outputs = outputs.filter(post_id=post_id)
    for output in outputs:
        yield {
            "id": output.pk,
            "post": output.post,
            "title": f"{output.post.title} · {output.output_label}",
            "date": output.trashed_at,
            "can_manage": can_delete_content(membership, output.post, [output]),
        }


def version_items(membership, post_id=None):
    from apps.jrc_texts.models import TextVersion
    from apps.jrc_texts.services import can_edit_text

    versions = TextVersion.all_objects.filter(
        document__post__workspace=membership.workspace,
        document__post__trashed_at__isnull=True,
        trashed_at__isnull=False,
    ).select_related("document__post__workspace", "document__platform_post", "label")
    if post_id:
        versions = versions.filter(document__post_id=post_id)
    for version in versions:
        document = version.document
        if document.platform_post_id and document.platform_post.trashed_at:
            continue
        output = f" · {document.platform_post.output_title}" if document.platform_post_id else ""
        yield {
            "id": version.pk,
            "post": document.post,
            "date": version.trashed_at,
            "title": f"{document.post.title} · {document.get_kind_display()}{output} · V{version.number}"
            + (f" – {version.name}" if version.name else ""),
            "can_manage": can_edit_text(document.post, membership),
        }


def manage_version_trash(*args, **kwargs):
    from apps.jrc_texts.services import ConflictError
    from apps.jrc_texts.services import manage_version_trash as manage

    try:
        return manage(*args, **kwargs)
    except ConflictError as exc:
        raise ValidationError(str(exc)) from exc


TRASH_TYPES = {
    "version": ("Version", version_items, manage_version_trash),
    "content": ("Content", content_items, manage_trash),
    "output": ("Output", output_items, manage_output_trash),
    "item": ("Item", trash_items, manage_item_trash),
    "thumbnail": ("Thumbnail version", thumbnail_items, manage_thumbnail_trash),
}


def content_trash_count(post, membership):
    if not can_view_trash(membership):
        return 0
    return sum(1 for _label, loader, _manager in TRASH_TYPES.values() for _row in loader(membership, post.pk))


def context(request):
    from .views import current_membership, open_workspace

    membership = (
        open_workspace(request, request.GET["client"]) if request.GET.get("client") else current_membership(request)
    )
    post_id = request.GET.get("post", "")
    dialog = request.GET.get("dialog") == "1"
    # An unscoped GET can show an empty page for an account with no workspaces.
    if not can_view_trash(membership) and (membership or post_id or dialog or request.method == "POST"):
        raise Http404
    if post_id:
        try:
            post_id = str(UUID(post_id))
        except ValueError as exc:
            raise Http404 from exc
        get_object_or_404(Post.all_objects, pk=post_id, workspace=membership.workspace)
    kind = request.GET.get("type", "")
    cards = []
    if membership:
        for key, (label, loader, _manager) in TRASH_TYPES.items():
            if kind and kind != key:
                continue
            for row in loader(membership, post_id or None):
                if post_id and str(row["post"].pk) != post_id:
                    continue
                cards.append({**row, "type": key, "label": label})
    cards.sort(key=lambda row: (row["date"], str(row["id"])), reverse=True)
    return {
        "cards": cards,
        "can_empty": any(row["can_manage"] for row in cards),
        "workspace": membership.workspace if membership else None,
        "trash_post": post_id,
        "trash_type": kind,
        "trash_types": [(key, row[0]) for key, row in TRASH_TYPES.items()],
        "trash_dialog": dialog,
    }


def panel(request, *, message="", error=""):
    ctx = context(request)
    ctx.update(trash_message=message, trash_error=error)
    fragment = request.headers.get("HX-Request") == "true" or ctx["trash_dialog"]
    return render(request, "jrc_production/_trash_panel.html" if fragment else "jrc_production/trash.html", ctx)


@login_required
@require_GET
def trash(request):
    return panel(request)


@login_required
@require_POST
def action(request):
    ctx = context(request)
    kind, item_id = request.POST.get("type"), request.POST.get("id")
    operation = request.POST.get("action")
    if operation == "empty":
        failures = 0
        for row in ctx["cards"]:
            if row["can_manage"]:
                try:
                    TRASH_TYPES[row["type"]][2](row["id"], request.user, permanently=True)
                except (ObjectDoesNotExist, PermissionDenied, ValidationError):
                    failures += 1
        response = panel(
            request,
            message="Items you may delete were permanently deleted.",
            error="Some items changed; check the remaining items before trying again." if failures else "",
        )
        response["HX-Trigger"] = "jrc:trash-changed"
        return response
    if kind not in TRASH_TYPES or operation not in {"restore", "purge"}:
        return HttpResponseBadRequest("Choose an item type and action.")
    # Scope the submitted identity against exactly the visible workspace, before mutation.
    row = next((row for row in ctx["cards"] if row["type"] == kind and str(row["id"]) == item_id), None)
    if row is None:
        raise Http404
    try:
        TRASH_TYPES[kind][2](item_id, request.user, permanently=operation == "purge")
    except ObjectDoesNotExist as exc:
        raise Http404 from exc
    except (PermissionDenied, ValidationError) as exc:
        return panel(request, error=" ".join(exc.messages) if isinstance(exc, ValidationError) else str(exc))
    response = panel(
        request,
        message="Restored. Publication will not start automatically."
        if operation == "restore"
        else "Permanently deleted.",
    )
    response["HX-Trigger"] = "jrc:trash-changed"
    return response
