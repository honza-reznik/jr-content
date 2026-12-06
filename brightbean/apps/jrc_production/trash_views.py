"""The workspace trash, shared by the board and the detail dialog.

New kinds (e.g. text Version) add a loader and a manager to TRASH_TYPES. All kinds
share workspace scope, permission checks, filtering and the same HTMX fragment.
Session clients can request JSON with Accept: application/json, under the same
membership and CSRF checks as the forms.
"""

import json
from functools import partial
from uuid import UUID

from django.contrib.auth.decorators import login_required
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied, ValidationError
from django.db import transaction
from django.db.models import Prefetch
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils.html import format_html
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from apps.composer.managers import is_pending_content, visible_content
from apps.composer.models import PlatformPost, Post
from apps.jrc_thumbnails.services import manage_trash as manage_thumbnail_trash
from apps.jrc_thumbnails.services import trash_items as thumbnail_items
from apps.jrc_ui.undo import read_undo_token, undo_token
from apps.jrc_video.carousel import manage_item_trash, trash_items
from apps.jrc_video.version_actions import manage_media_version, media_version_trash
from apps.members.access import effective_workspace_membership
from apps.members.permissions import can_manage_trash, can_view_trash

from .trash import manage_output_trash, manage_trash


def content_items(membership, post_id=None):
    posts = Post.all_objects.filter(workspace=membership.workspace, trashed_at__isnull=False).select_related(
        "workspace", "trashed_by"
    )
    if post_id:
        posts = posts.filter(pk=post_id)
    for post in posts:
        yield {
            "id": post.pk,
            "post": post,
            "title": post.title,
            "date": post.trashed_at,
            "actor": post.trashed_by,
        }


def output_items(membership, post_id=None):
    outputs = PlatformPost.all_objects.filter(
        post__workspace=membership.workspace,
        post__trashed_at__isnull=True,
        trashed_at__isnull=False,
    ).select_related("post__workspace", "social_account__jrc_channel", "trashed_by")
    if post_id:
        outputs = outputs.filter(post_id=post_id)
    for output in outputs:
        yield {
            "id": output.pk,
            "post": output.post,
            "title": f"{output.post.title} · {output.output_label}",
            "date": output.trashed_at,
            "actor": output.trashed_by,
        }


def version_items(membership, post_id=None):
    from apps.jrc_texts.models import TextVersion, TextVersionEvent

    versions = (
        TextVersion.all_objects.filter(
            document__post__workspace=membership.workspace,
            document__post__trashed_at__isnull=True,
            trashed_at__isnull=False,
        )
        .select_related("document__post__workspace", "document__platform_post", "label")
        .prefetch_related(
            Prefetch(
                "textversionevent_set",
                queryset=TextVersionEvent.objects.filter(action="trash")
                .select_related("user")
                .order_by("-created_at", "-pk")[:1],
                to_attr="trash_events",
            )
        )
    )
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
            "actor": version.trash_events[0].user if version.trash_events else None,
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
    "video_version": (
        "Video version",
        partial(media_version_trash, "video_version"),
        partial(manage_media_version, "video_version"),
    ),
    "image_version": (
        "Image version",
        partial(media_version_trash, "image_version"),
        partial(manage_media_version, "image_version"),
    ),
    "thumbnail": ("Thumbnail version", thumbnail_items, manage_thumbnail_trash),
}


def trash_ticket(kind, post, item, membership, *, clears_date=False):
    if not can_manage_trash(membership, post):
        return None
    return {
        "url": reverse("jrc_production:trash_undo"),
        "token": undo_token(
            "trash",
            membership.user,
            {
                "kind": kind,
                "post": str(post.pk),
                "id": str(item.pk),
                "date": item.trashed_at.isoformat(),
                "clears_date": clears_date,
            },
        ),
    }


def trash_message(text, ticket):
    if ticket is None:
        return text
    return format_html(
        '{} <button type="button" class="jrc-toast-action" data-jrc-trash-undo data-url="{}" data-token="{}">'
        "{}Undo</button>",
        text,
        ticket["url"],
        ticket["token"],
        render_to_string("jrc_ui/partials/undo_icon.html"),
    )


@transaction.atomic
def restore_trashed(user, token, *, expected=None):
    change = read_undo_token("trash", user, token)
    kind = change["kind"]
    if expected is not None and (kind, change["post"], change["id"]) != expected:
        raise ValidationError("This Undo belongs to a different item.")
    post = Post.all_objects.select_for_update(of=("self",)).select_related("workspace").get(pk=change["post"])
    membership = effective_workspace_membership(user, post.workspace)
    if not can_manage_trash(membership, post):
        raise PermissionDenied("You cannot change this item in Trash.")
    label, loader, manager = TRASH_TYPES[kind]
    row = next((row for row in loader(membership, post.pk) if str(row["id"]) == change["id"]), None)
    if row is None or row["date"].isoformat() != change["date"]:
        raise ValidationError("This item has changed since it was moved to Trash. Check its current state.")
    notice = manager(row["id"], user)
    if kind == "content" and change.get("clears_date"):
        return "Content restored from Trash without a publication schedule."
    message = f"{label} restored from Trash."
    return f"{message} {notice}" if kind in {"image_version", "video_version"} and notice else message


@login_required
@never_cache
@require_POST
def undo(request):
    try:
        data = json.loads(request.body)
        if not isinstance(data, dict):
            raise ValueError
    except (ValueError, RecursionError):
        return JsonResponse({"error": "Send a valid Undo request."}, status=400)
    try:
        return JsonResponse({"message": restore_trashed(request.user, data.get("token"))})
    except ObjectDoesNotExist:
        return JsonResponse({"error": "This item is no longer available in Trash."}, status=404)
    except PermissionDenied as exc:
        return JsonResponse({"error": str(exc)}, status=403)
    except ValidationError as exc:
        return JsonResponse({"error": " ".join(exc.messages)}, status=409)


def content_trash_count(post, membership):
    if not can_view_trash(membership):
        return 0
    return sum(1 for _label, loader, _manager in TRASH_TYPES.values() for _row in loader(membership, post.pk))


def context(request, *, write=False, post_required=True):
    from .views import current_membership, open_workspace

    membership = (
        open_workspace(request, request.GET["client"]) if request.GET.get("client") else current_membership(request)
    )
    post_id = request.GET.get("post", "")
    dialog = request.GET.get("dialog") == "1"
    # An unscoped GET can show an empty page for an account with no workspaces.
    if not can_view_trash(membership) and (membership or post_id or dialog or request.method == "POST"):
        raise Http404
    if write and not (can_manage_trash(membership) or can_manage_trash(membership, permanently=True)):
        raise PermissionDenied("You can view Trash but cannot change it.")
    if post_id:
        try:
            post_id = str(UUID(post_id))
        except ValueError as exc:
            raise Http404 from exc
        if post_required:
            get_object_or_404(
                Post.all_objects.filter(visible_content(request.user)), pk=post_id, workspace=membership.workspace
            )
    kind = request.GET.get("type", "")
    cards = []
    if membership:
        for key, (label, loader, _manager) in TRASH_TYPES.items():
            if kind and kind != key:
                continue
            for row in loader(membership, post_id or None):
                if is_pending_content(row["post"]) and row["post"].author_id != request.user.pk:
                    continue
                if post_id and str(row["post"].pk) != post_id:
                    continue
                cards.append(
                    {
                        **row,
                        "type": key,
                        "label": label,
                        "can_manage": can_manage_trash(membership, row["post"]),
                        "can_purge": can_manage_trash(membership, row["post"], permanently=True),
                    }
                )
    cards.sort(key=lambda row: (row["date"], str(row["id"])), reverse=True)
    return {
        "cards": cards,
        "can_manage": can_manage_trash(membership),
        "can_manage_items": any(row["can_manage"] for row in cards),
        "can_purge_items": any(row["can_purge"] for row in cards),
        "has_read_only_items": any(not row["can_manage"] for row in cards),
        "has_non_purgeable_items": any(not row["can_purge"] for row in cards),
        "workspace": membership.workspace if membership else None,
        "trash_post": post_id,
        "trash_type": kind,
        "trash_types": [(key, row[0]) for key, row in TRASH_TYPES.items()],
        "trash_dialog": dialog,
    }


def panel(request, *, message="", error="", post_required=True):
    ctx = context(request, post_required=post_required)
    if request.headers.get("Accept") == "application/json":
        items = [
            {
                "id": row["id"],
                "post_id": row["post"].pk,
                "type": row["type"],
                "title": row["title"],
                "trashed_at": row["date"],
                "trashed_by": row["actor"].display_name if row["actor"] else None,
                "can_manage": row["can_manage"],
                "can_purge": row["can_purge"],
            }
            for row in ctx["cards"]
        ]
        return JsonResponse(
            {
                "items": items,
                "can_manage": ctx["can_manage"],
                "can_manage_items": ctx["can_manage_items"],
                "message": message,
                "error": error,
            }
        )
    ctx.update(trash_message=message, trash_error=error)
    fragment = request.headers.get("HX-Request") == "true" or ctx["trash_dialog"]
    return render(request, "jrc_production/_trash_panel.html" if fragment else "jrc_production/trash.html", ctx)


@login_required
@never_cache
@require_GET
def trash(request):
    return panel(request)


@login_required
@never_cache
@require_POST
def action(request):
    ctx = context(request, write=True)
    data = request.POST
    if request.content_type == "application/json":
        try:
            data = json.loads(request.body)
        except (ValueError, RecursionError):
            return HttpResponseBadRequest("Send a valid JSON object.")
        if not isinstance(data, dict) or not all(
            isinstance(data.get(key, ""), str) for key in ("type", "id", "action")
        ):
            return HttpResponseBadRequest("Send an object with text values for action, type and id.")
    kind, item_id = data.get("type"), data.get("id")
    operation = data.get("action")
    if operation in {"restore_all", "empty"}:
        permanently = operation == "empty"
        grant = "can_purge" if permanently else "can_manage"
        manageable = [row for row in ctx["cards"] if row[grant]]
        if ctx["cards"] and not manageable:
            raise PermissionDenied("You cannot change these items in Trash.")
        failures = 0
        notices = []
        for row in manageable:
            try:
                notice = TRASH_TYPES[row["type"]][2](row["id"], request.user, permanently=permanently)
                if row["type"] in {"image_version", "video_version"} and notice and notice not in notices:
                    notices.append(notice)
            except (ObjectDoesNotExist, PermissionDenied, ValidationError):
                failures += 1
        response = panel(
            request,
            post_required=not permanently,
            message=(
                "Items were permanently deleted."
                if permanently
                else " ".join(["Items restored without starting publication.", *notices])
            )
            if failures < len(manageable)
            else "",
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
    if not row["can_purge" if operation == "purge" else "can_manage"]:
        raise PermissionDenied("You cannot change this item in Trash.")
    try:
        notice = TRASH_TYPES[kind][2](item_id, request.user, permanently=operation == "purge")
    except ObjectDoesNotExist as exc:
        raise Http404 from exc
    except ValidationError as exc:
        return panel(request, error=" ".join(exc.messages))
    restored = "Restored. Publication will not start automatically."
    if kind in {"image_version", "video_version"} and notice:
        restored = f"{restored} {notice}"
    response = panel(
        request,
        post_required=operation != "purge",
        message=restored if operation == "restore" else "Permanently deleted.",
    )
    response["HX-Trigger"] = "jrc:trash-changed"
    return response
