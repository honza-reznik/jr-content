"""Media selection shared by automatic publishing and its approval preview."""

from uuid import UUID

from apps.media_library.models import MediaAsset

ARTWORK_FIELDS = (
    ("thumbnail_asset_id", "thumbnail_file", "Thumbnail"),
    ("cover_image_asset_id", "cover_image_file", "Cover image"),
)


def ordered_attachments(post):
    return list(post.media_attachments.select_related("media_asset").order_by("position", "pk"))


def publishing_attachments(attachments, *, video_only):
    return [
        row
        for row in attachments
        if row.media_asset.file and (not video_only or row.media_asset.media_type == MediaAsset.MediaType.VIDEO)
    ]


def publishing_artwork(post, platform_extra):
    selections = []
    for asset_field, file_field, label in ARTWORK_FIELDS:
        try:
            asset_id = UUID(str(platform_extra.get(asset_field)))
        except ValueError:
            continue
        selections.append((asset_id, file_field, label))
    if not selections:
        return []
    assets = (
        MediaAsset.objects.for_workspace_with_shared(post.workspace_id, post.workspace.organization_id)
        .filter(pk__in=[asset_id for asset_id, _, _ in selections])
        .exclude(file="")
        .in_bulk()
    )
    return [(file_field, label, assets[asset_id]) for asset_id, file_field, label in selections if asset_id in assets]
