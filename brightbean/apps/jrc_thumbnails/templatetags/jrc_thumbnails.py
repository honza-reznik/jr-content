# JR Content: přidáno 2026-11-04 (blok P1-B10), AGPL-3.0.
from django import template
from django.urls import reverse

from apps.members.permissions import can_move_to_trash

from .. import services
from ..models import ChannelThumbnail

register = template.Library()


def _upload_error(request, variant):
    return request.session.pop(f"thumbnail_error:{variant.pk}", "")


def _membership(context):
    """One lookup per page even when several channels render a thumbnail."""
    cache = context.render_context
    if "jrc_thumbnail_membership" not in cache:
        request = context.get("request")
        workspace = context.get("workspace")
        cache["jrc_thumbnail_membership"] = (
            services.member(workspace, request.user) if request is not None and workspace is not None else None
        )
    return cache["jrc_thumbnail_membership"]


def _preview_url(thumbnail, workspace_id, *, large=False):
    derivative = thumbnail.preview_image if large else thumbnail.small_image
    if derivative:
        return derivative.url
    path = reverse(
        "jrc_thumbnails:preview",
        kwargs={
            "workspace_id": workspace_id,
            "post_id": thumbnail.post_id,
            "platform_post_id": thumbnail.platform_post_id,
            "thumbnail_id": thumbnail.pk,
        },
    )
    return f"{path}?size=large" if large else path


@register.inclusion_tag("jrc_thumbnails/_channel.html", takes_context=True)
def channel_thumbnail(context, variant, mode="caption", label=""):
    """mode: "caption" and "publish" may upload, "approval" only shows the current image."""
    if variant is None:
        return {"show": False}
    post = context.get("post")
    membership = _membership(context)
    versions = list(
        services.latest_versions(ChannelThumbnail.objects.filter(platform_post=variant).select_related("uploaded_by"))
    )
    current = versions[0] if versions else None
    may_download = mode != "approval" and current is not None and services.can_download(membership, variant)
    kwargs = {"workspace_id": variant.post.workspace_id, "post_id": variant.post_id, "platform_post_id": variant.pk}

    def download_url(thumbnail):
        if not may_download:
            return ""
        return reverse("jrc_thumbnails:download", kwargs={**kwargs, "thumbnail_id": thumbnail.pk})

    return {
        "show": True,
        "mode": mode,
        "label": label or variant.output_title,  # P2-B14: the output, e.g. "YouTube · Shorts · Ella"
        "variant": variant,
        "current": current,
        "current_url": _preview_url(current, kwargs["workspace_id"]) if current else "",
        "download_url": download_url(current) if current else "",
        "download_blocked": mode == "publish" and current is not None and not may_download,
        # P1-B27: the reason comes from the same rule as the download itself.
        "download_reason": services.download_blocker(membership, variant)
        if mode == "publish" and current is not None and not may_download
        else "",
        "history": [
            {
                "thumbnail": item,
                "url": _preview_url(item, kwargs["workspace_id"]),
                "download_url": download_url(item),
            }
            for item in versions[1:]
        ],
        "can_upload": mode != "approval" and post is not None and services.can_upload(post, membership),
        "upload_url": reverse("jrc_thumbnails:upload", kwargs=kwargs),
        "max_bytes": services.MAX_BYTES,
        "upload_error": _upload_error(context["request"], variant),
        "csrf_token": context.get("csrf_token"),
    }


@register.inclusion_tag("jrc_thumbnails/_tab.html", takes_context=True)
def thumbnail_tab(context):
    request, post = context["request"], context["post"]
    outputs = context["tab_outputs"]
    selected = context["selected_output"]
    membership = _membership(context)
    versions = list(services.latest_versions(selected.jrc_thumbnails.select_related("uploaded_by"))) if selected else []
    base = {"workspace_id": post.workspace_id, "post_id": post.pk, "platform_post_id": selected.pk} if selected else {}
    history = []
    may_download = selected is not None and services.can_download(membership, selected)
    for version in versions:
        kwargs = {**base, "thumbnail_id": version.pk}
        history.append(
            {
                "thumbnail": version,
                "version_url": f"{context['detail_tab_query']}&thumbnail_version={version.pk}",
                "url": _preview_url(version, post.workspace_id),
                "preview_url": _preview_url(version, post.workspace_id, large=True),
                "download_url": reverse("jrc_thumbnails:download", kwargs=kwargs) if may_download else "",
                "latest_url": reverse("jrc_thumbnails:latest", kwargs=kwargs),
                "copy_url": reverse("jrc_thumbnails:copy", kwargs=kwargs),
                "trash_url": reverse("jrc_thumbnails:trash", kwargs=kwargs),
            }
        )
    version_key = request.GET.get("thumbnail_version")
    active = next(
        (item for item in history if str(item["thumbnail"].pk) == version_key), history[0] if history else None
    )
    return {
        "request": request,
        "post": post,
        "workspace": post.workspace,
        "csrf_token": context.get("csrf_token"),
        "outputs": outputs,
        "selected": selected,
        "targets": [output for output in outputs if output != selected],
        "versions": history,
        "active": active,
        "can_upload": services.can_upload(post, membership),
        "can_trash": can_move_to_trash(post, membership),
        "upload_url": reverse("jrc_thumbnails:upload", kwargs=base) if selected else "",
        "upload_error": _upload_error(request, selected) if selected else "",
        "max_bytes": services.MAX_BYTES,
    }


@register.simple_tag
def thumbnail_preview(post, output=None):
    """Current active thumbnail for an output, or the newest of a content's enabled outputs."""
    rows = getattr(post, "thumbnail_previews", None)
    if rows is None:
        rows = list(
            ChannelThumbnail.objects.filter(
                post=post,
                platform_post__trashed_at__isnull=True,
            ).select_related("platform_post__social_account__jrc_channel")
        )
    rows = [
        row
        for row in rows
        if (
            row.platform_post.trashed_at is None
            and row.platform_post.social_account.workspace_id == post.workspace_id
            and getattr(getattr(row.platform_post.social_account, "jrc_channel", None), "is_enabled", True)
            and (output is None or row.platform_post_id == output.pk)
        )
    ]
    current = max(
        rows,
        key=lambda row: (row.made_latest_at or row.created_at, row.number, str(row.pk)),
        default=None,
    )
    return _preview_url(current, post.workspace_id) if current else ""
