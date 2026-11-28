"""Notifications about new texts and videos of a content (F7-B03).

Audience: the team (everyone except client and viewer) without the person who made the version.
The client side (client, viewer) only once the content is in Review or later, i.e. at the point
where it is shown to them. The text never quotes the script, caption or any note: only who, what
and which content, so nothing internal can leak through a notification.

A failure here must never undo the save or the video status copy, so every call is isolated.
"""

import logging

from django.db import transaction

from apps.notifications.audience import content_label, content_path, external_members, team_members
from apps.notifications.engine import notify
from apps.notifications.models import EventType

from .models import ProductionStage
from .services import pipeline_stage

logger = logging.getLogger(__name__)


def client_sees_content(post):
    """Clients see a content from the Review stage on (Idea to Editing are production only)."""
    return pipeline_stage(post) not in ProductionStage.values


def version_audience(post, exclude_user=None):
    users = team_members(post.workspace, exclude_user)
    if client_sees_content(post):
        users += external_members(post.workspace, exclude_user)
    return users


def _send(post, users, *, event_type, title, body, tab, action_url=""):
    data = {
        "post_id": str(post.id),
        "workspace_id": str(post.workspace_id),
        "action_url": action_url or content_path(post, tab),
    }
    for user in users:
        notify(user=user, event_type=event_type, title=title, body=body, data=data)


def notify_text_version(version, actor):
    """A new saved version of a script, a concept (P1-B08) or a channel caption."""
    try:
        with transaction.atomic():
            document = version.document
            post = document.post
            label = content_label(post)
            who = actor.display_name if actor else "Someone"
            action_url = ""
            if document.kind in ("script", "concept"):
                # P1-B08: a concept version uses the script's event type (and its preference).
                event, tab = EventType.CONTENT_SCRIPT_VERSION, document.kind
                title = f"New {document.kind} version"
                body = f'{who} saved version {version.number} of the {document.kind} for "{label}".'
            else:
                output = document.platform_post
                event, tab = EventType.CONTENT_CAPTION_VERSION, "caption"
                title = "New caption version"
                body = f'{who} saved version {version.number} of the {output.output_title} caption for "{label}".'
                action_url = f"{content_path(post, tab)}&output={output.pk}"
            _send(
                post,
                version_audience(post, actor),
                event_type=event,
                title=title,
                body=body,
                tab=tab,
                action_url=action_url,
            )
    except Exception:  # noqa: BLE001 - a notification problem must not block saving
        logger.exception("Could not send the new-version notification for text version %s", version.pk)


def notify_video_version(version):
    """A video version whose conversion has just finished."""
    try:
        with transaction.atomic():
            output = version.video.platform_post
            post = output.post
            who = version.uploaded_by.display_name if version.uploaded_by else "Someone"
            if version.copied_from_label:
                # P2-B15: the same file used for another output; nothing was uploaded again.
                body = (
                    f"{who} used video {version.copied_from_label} as version {version.number} for "
                    f"{output.output_title}; "
                    f'it is ready to watch in "{content_label(post)}".'
                )
            else:
                body = (  # P2-B14: the output ("YouTube · Shorts"), as one channel may carry several
                    f"{who} uploaded video version {version.number} for {output.output_title}; "
                    f'it is ready to watch in "{content_label(post)}".'
                )
            _send(
                post,
                version_audience(post, version.uploaded_by),
                event_type=EventType.CONTENT_VIDEO_VERSION,
                title="New video version",
                action_url=f"{content_path(post, 'content')}&output={output.pk}&item={version.video.content_item.pk}&version={version.pk}",
                body=body,
                tab="content",
            )
    except Exception:  # noqa: BLE001 - a notification problem must not block the status copy
        logger.exception("Could not send the new-video notification for version %s", version.pk)


def notify_client_comment(post, actor, *, tab="discussion", isolate=True, action_url=""):
    """The content team sees client feedback without exposing the comment in alerts."""

    def send():
        _send(
            post,
            team_members(post.workspace, actor),
            event_type=EventType.CONTENT_CLIENT_COMMENT,
            title="New client comment in Discussion" if tab == "discussion" else "New client comment",
            body=f'{actor.display_name} commented on "{content_label(post)}".',
            tab=tab,
            action_url=action_url,
        )

    if not isolate:
        send()
        return
    try:
        with transaction.atomic():
            send()
    except Exception:  # noqa: BLE001 - saving a comment must succeed even if an alert fails
        logger.exception("Could not send client comment notification for post %s", post.pk)
