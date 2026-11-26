"""Shared ordered items for Content, Approval and Publish."""

from django.urls import reverse

from apps.approvals.comments import get_comments_for_post, section_key
from apps.jrc_production.services import is_client
from apps.members.permissions import can_comment, can_moderate_comments, can_publish_directly

from .carousel import allows_carousel, items, ready
from .downloads import can_download_final, channel_caption
from .models import VideoAccount, VideoProject
from .player import can_mark_final
from .uploads import can_upload


def content_outputs(post, user, membership):
    from apps.jrc_production.views import enabled_outputs

    comments = get_comments_for_post(post, user)
    project = VideoProject.objects.filter(workspace=post.workspace).first()
    player_ready = project and VideoAccount.objects.filter(user=user).exists()
    rows = []
    for output in enabled_outputs(post):
        content = list(items(output, with_image_versions=True))
        download = can_download_final(membership, output, caption=channel_caption(output), video=None, content=content)
        image_download = (
            can_publish_directly(membership)
            and not post.workspace.is_archived
            and not post.trashed_at
            and not output.trashed_at
        )
        entry = {
            "output": output,
            "items": [],
            "allows_images": allows_carousel(output),
            "can_edit": can_upload(post, membership),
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
                            "preview_url": address + "?preview=1",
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
                        preview_url=address + "?preview=1",
                        number=item.final_image.number,
                        download_url=address if download else "",
                        filename=item.final_image.original_name,
                    )
            else:
                row["video_key"] = (
                    str(output.pk)
                    if item == next((i for i in content if i.kind == "video"), None)
                    else "item:" + str(item.pk)
                )
                final = item.video.final_version
                if final:
                    kwargs = {"workspace_id": post.workspace_id, "post_id": post.pk, "version_id": final.pk}
                    row.update(
                        number=final.number,
                        filename=final.original_filename,
                        download_url=reverse("jrc_video:version_download", kwargs=kwargs) if download else "",
                    )
                    if ready(item) and player_ready:
                        row.update(
                            preview_url=reverse("jrc_video:version_poster", kwargs=kwargs),
                            player_path=f"/projects/{project.ff_project_id}/assets/{item.video.ff_asset_id}?embed=1&version={final.ff_version_id}",
                        )
            entry["items"].append(row)
        rows.append(entry)
    return rows
