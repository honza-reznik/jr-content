"""Shared ordered items for Content, Approval and Publish."""

from uuid import UUID

from django.db.models import Prefetch, prefetch_related_objects
from django.urls import reverse

from apps.approvals.comments import get_comments_for_post, section_key
from apps.members.permissions import (
    can_comment,
    can_moderate_comments,
    can_move_to_trash,
    can_publish_directly,
    is_client,
)

from . import uploads
from .carousel import active_items, allows_carousel, ready
from .downloads import can_download_final, channel_captions
from .models import ContentItem, VideoAccount, VideoProject, VideoVersion
from .player import can_mark_final
from .uploads import can_upload
from .version_actions import latest_first


def content_outputs(post, user, membership, *, outputs=None, for_content=False):
    from apps.jrc_production.detail_navigation import enabled_outputs

    if outputs is None:
        outputs = enabled_outputs(post)
    captions = channel_captions(outputs)
    # Finished video versions, newest choice first, for every item at once (poster and "Video · vN").
    ready_versions = Prefetch(
        "video__versions",
        queryset=latest_first(VideoVersion.objects.filter(status=VideoVersion.Status.READY), "uploaded_at"),
        to_attr="ready_versions",
    )
    prefetch_related_objects(
        outputs,
        Prefetch(
            "content_items",
            queryset=active_items(with_image_versions=True).prefetch_related(ready_versions),
            to_attr="active_content_items",
        ),
    )
    comments = get_comments_for_post(post, user)
    project = VideoProject.objects.filter(workspace=post.workspace).first()
    player_ready = project and VideoAccount.objects.filter(user=user).exists()
    rows = []
    for output in outputs:
        content = output.active_content_items
        caption = captions[output.pk]
        download = can_download_final(membership, output, caption=caption, video=None, content=content)
        image_download = (
            can_publish_directly(membership)
            and not post.workspace.is_archived
            and not post.trashed_at
            and not output.trashed_at
        )
        entry = {
            "output": output,
            "player_ready": bool(player_ready),
            "caption": caption,
            "items": [],
            "allows_images": allows_carousel(output),
            "can_edit": can_upload(post, membership),
            "can_trash": can_move_to_trash(post, membership),
            "can_final": can_mark_final(post, membership),
            "can_comment": can_comment(membership),
            "can_resolve": can_moderate_comments(membership),
            "external_only": membership.workspace_role in {"client", "viewer"},
            "zip_url": reverse(
                "jrc_video:items_zip",
                kwargs={"workspace_id": post.workspace_id, "post_id": post.pk, "platform_post_id": output.pk},
            )
            if download and content
            else "",
        }
        for index, item in enumerate(content, 1):
            row = {"item": item, "position": index, "ready": ready(item), "versions": [], "download_url": ""}
            if item.kind == "image":
                for version in item.image_versions.all():
                    address = reverse(
                        "jrc_video:image_file",
                        kwargs={"workspace_id": post.workspace_id, "post_id": post.pk, "version_id": version.pk},
                    )
                    row["versions"].append(
                        {
                            "version": version,
                            "preview_url": address + ("?preview=1" if for_content else "?preview=small"),
                            "small_preview_url": address + "?preview=small",
                            "download_url": address
                            if image_download
                            and (not is_client(membership) or (download and item.final_image_id == version.pk))
                            else "",
                            "comments": [
                                c
                                for c in comments
                                if section_key(c) == ("content", str(item.pk)) and c.image_version_id == version.pk
                            ],
                        }
                    )
                if item.final_image_id:
                    address = reverse(
                        "jrc_video:image_file",
                        kwargs={
                            "workspace_id": post.workspace_id,
                            "post_id": post.pk,
                            "version_id": item.final_image_id,
                        },
                    )
                    row.update(
                        preview_url=address + "?preview=small",
                        number=item.final_image.number,
                        download_url=address if download else "",
                        filename=item.final_image.original_name,
                    )
                if row["versions"]:
                    latest = row["versions"][0]
                    if for_content or not row.get("preview_url"):
                        row["preview_url"] = latest["preview_url"]
                    if for_content:
                        row["number"] = latest["version"].number
                        row["small_preview_url"] = latest["small_preview_url"]
                    if item.final_image_id != latest["version"].pk:
                        row.update(latest_number=latest["version"].number, latest_preview_url=latest["preview_url"])
            else:
                row["video_key"] = "item:" + str(item.pk)
                final = item.video.final_version
                latest_ready = item.video.ready_versions[0] if item.video.ready_versions else None
                thumbnail = final if not for_content and row["ready"] else latest_ready
                if thumbnail and player_ready:
                    row["preview_url"] = reverse(
                        "jrc_video:version_poster",
                        kwargs={"workspace_id": post.workspace_id, "post_id": post.pk, "version_id": thumbnail.pk},
                    )
                if final and not for_content:
                    kwargs = {"workspace_id": post.workspace_id, "post_id": post.pk, "version_id": final.pk}
                    row.update(
                        number=final.number,
                        filename=final.original_filename,
                        download_url=reverse("jrc_video:version_download", kwargs=kwargs) if download else "",
                    )
                    if ready(item) and player_ready:
                        row.update(
                            player_path=f"/projects/{project.ff_project_id}/assets/{item.video.ff_asset_id}?embed=1&version={final.ff_version_id}",
                        )
                if latest_ready:
                    # An upload still running or converting is not the version the item shows yet.
                    if for_content:
                        row["number"] = latest_ready.number
                    if player_ready and latest_ready != final:
                        row["latest_number"] = latest_ready.number
                        row["latest_player_path"] = (
                            f"/projects/{project.ff_project_id}/assets/{item.video.ff_asset_id}"
                            f"?embed=1&version={latest_ready.ff_version_id}"
                        )
            entry["items"].append(row)
        rows.append(entry)
    return rows


def opening_content_output(outputs, output_key, item_key):
    output_ids = {str(output.pk) for output in outputs}
    if output_key in output_ids:
        return output_key
    order = {output.pk: index for index, output in enumerate(outputs)}
    if not order:
        return ""
    content = ContentItem.objects.filter(platform_post_id__in=order, trashed_at__isnull=True)
    try:
        item_id = UUID(item_key)
    except ValueError:
        item_id = None
    if item_id:
        found = content.filter(pk=item_id).values_list("platform_post_id", flat=True).first()
        if found:
            return str(found)
    # Old Content and Video links opened the first output with a usable video.
    with_video = (
        content.filter(
            video__versions__status__in=(VideoVersion.Status.PROCESSING, VideoVersion.Status.READY),
            video__versions__trashed_at__isnull=True,
        )
        .order_by()
        .values_list("platform_post_id", flat=True)
        .distinct()
    )
    return str(min(with_video, key=order.__getitem__, default=outputs[0].pk))


def content_panel(post, user, membership, output, query, return_to):
    from apps.jrc_production.detail_navigation import tab_query

    uploads.refresh_on_open(user, post)
    cards = uploads.channel_cards(user, post, membership)
    group = content_outputs(post, user, membership, outputs=[output], for_content=True)[0]
    content = group["items"]
    item_key = query.get("item", "")
    current = next((row for row in content if str(row["item"].pk) == item_key), content[0] if content else None)
    for row in content:
        row["url"] = tab_query("content", output=output.pk, return_to=return_to, item=row["item"].pk)
    output_cards = [card for card in cards if card["output_key"] == str(output.pk)]
    add_card = next((card for card in output_cards if not card["key"].startswith("item:")), None)
    active_card = next((card for card in output_cards if current and card["key"] == current.get("video_key")), None)
    if current is None:
        active_card = add_card

    image = None
    if current and current["item"].kind == "image":
        versions = current["versions"]
        for index, entry in enumerate(versions):
            entry["can_latest"] = group["can_edit"] and index > 0
            entry["can_final"] = (
                group["can_edit"] and group["can_final"] and current["item"].final_image_id != entry["version"].pk
            )
            entry["can_trash"] = group["can_trash"]
            entry["url"] = tab_query(
                "content", output=output.pk, return_to=return_to, item=current["item"].pk, version=entry["version"].pk
            )
        image = next(
            (entry for entry in versions if str(entry["version"].pk) == query.get("version")),
            versions[0] if versions else None,
        )

    image_targets = []
    if image and group["can_edit"]:
        from apps.jrc_production.detail_navigation import enabled_outputs

        image_targets = [other for other in enabled_outputs(post) if other.pk != output.pk and allows_carousel(other)]
    return {
        "media_group": group,
        "image_targets": image_targets,
        "media_item": current,
        "image_version": image,
        "media_action": reverse(
            "jrc_video:items_action",
            kwargs={"workspace_id": post.workspace_id, "post_id": post.pk, "platform_post_id": output.pk},
        ),
        "media_strip": group["allows_images"] or len(content) > 1 or (current and current["item"].kind == "image"),
        "video_cards": cards,
        "video_panels": [card for card in output_cards if card is active_card or card is add_card],
        "video_add": add_card if add_card and add_card["can_upload"] else None,
        "video_open": active_card["key"] if active_card else "",
        "video_version": query.get("version", ""),
        "video_accept": uploads.allowed_extensions_attr(),
        "video_max_bytes": uploads.max_upload_bytes(),
        "video_player_ready": group["player_ready"],
    }
