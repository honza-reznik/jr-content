"""Shared eligibility for downloading a channel's final video and thumbnail."""

from django.db.models import OuterRef, Subquery

from apps.composer.models import PlatformPost
from apps.jrc_texts.models import TextDocument, TextVersion
from apps.members.permissions import can_publish_directly, is_client, release_blocker

from .models import VideoAsset, VideoVersion


def _final_ready(video):
    return bool(video and video.final_version_id and video.final_version.status == VideoVersion.Status.READY)


def missing_for_publication(variant, *, caption, video, download=False, content=None, membership=None):
    """What this channel copy still needs before it may be marked as published or its final files downloaded.

    One list for the server rule and for the texts of disabled buttons (P1-B27): the approval
    workflow of the workspace (``release_blocker``: a draft goes out directly only where the mode
    does not require approval or ``membership`` may publish directly, P2-B49), a saved caption and,
    when there is a video (always for a download), a ready version marked final. Publishing rights
    are checked separately.
    """
    missing = []
    from .carousel import items, ready

    if content is None:
        content = list(items(variant))
    if variant.status != PlatformPost.Status.PUBLISHED:
        reason = release_blocker(variant.post.workspace, variant.status, membership)
        if reason:
            missing.append(reason)
    if not caption.strip():
        missing.append("Save a caption.")
    if content:
        if any(not ready(item) for item in content):
            missing.append("Mark a ready version of every content item as “Final for publishing”.")
    elif (video or download) and not _final_ready(video):
        missing.append("Mark a ready video as “Final for publishing”.")
    return missing


def can_download_final(membership, variant, *, caption, video, content=None):
    """Use the same rule in download endpoints and when displaying their links."""
    return bool(
        can_publish_directly(membership)
        and not variant.post.workspace.is_archived
        and variant.status
        in {
            PlatformPost.Status.DRAFT,
            PlatformPost.Status.APPROVED,
            PlatformPost.Status.SCHEDULED,
            PlatformPost.Status.PUBLISHED,
        }
        and not missing_for_publication(
            variant, caption=caption, video=video, download=True, content=content, membership=membership
        )
    )


def channel_captions(outputs):
    """Load the latest active final caption per output, falling back to its effective caption."""
    final_text = (
        TextVersion.objects.filter(document=OuterRef("pk"), state=TextVersion.State.FINAL)
        .order_by("-number")
        .values("text")[:1]
    )
    texts = dict(
        TextDocument.objects.filter(platform_post__in=outputs, kind=TextDocument.Kind.CAPTION).values_list(
            "platform_post_id", Subquery(final_text)
        )
    )
    return {
        output.pk: texts[output.pk] if texts.get(output.pk) is not None else (output.effective_caption or "")
        for output in outputs
    }


def channel_caption(variant):
    return channel_captions([variant])[variant.pk]


def downloadable_final(membership, variant):
    """Legacy single-video URL and thumbnails use the first video in carousel order."""
    video = (
        VideoAsset.objects.filter(platform_post=variant)
        .select_related("final_version")
        .order_by("content_item__position", "content_item__created_at", "content_item__pk")
        .first()
    )
    return video if can_download_final(membership, variant, caption=channel_caption(variant), video=video) else None


def can_download_version(membership, variant, version):
    """Who may download one converted video version: the Download version link and its endpoint (P2-B05).

    Downloads keep the rule they had before a single version could be fetched (``can_publish_directly``,
    F5-B07). A team member with that right (owner and manager by default, or a role granted
    ``publish_directly``) may take any ready version of an active workspace. Everyone else gets only
    what ``final_download`` already allowed: a client the ready final of a channel that meets every
    download condition, never a draft or an older version; an editor without the right and a viewer
    nothing. FreeFrame itself lets every project member download, so this rule is the gate.
    """
    if membership is None or variant is None or version.status != VideoVersion.Status.READY:
        return False
    if version.video.content_item.trashed_at or variant.trashed_at or variant.post.trashed_at:
        return False
    if can_publish_directly(membership) and not is_client(membership):
        return not variant.post.workspace.is_archived
    if version.video.final_version_id != version.pk:
        return False
    return can_download_final(membership, variant, caption=channel_caption(variant), video=version.video)
