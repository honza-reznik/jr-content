# JR Content: přidáno 2026-11-27 (blok P2-B41, JRC-64), AGPL-3.0.
"""Account notices and FreeFrame session revocation for changes to two-factor authentication."""

from __future__ import annotations

import logging
import re

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from apps.common.mail import transactional
from apps.common.outbox import queue_email

logger = logging.getLogger(__name__)

_BROWSERS = (
    ("Edge", r"Edg(?:e|A|iOS)?/"),
    ("Opera", r"OPR/|Opera"),
    ("Firefox", r"Firefox/|FxiOS/"),
    ("Chrome", r"Chrome/|CriOS/|HeadlessChrome/"),
    ("Safari", r"Safari/"),
)
_SYSTEMS = (
    ("Android", r"Android"),
    ("iPhone", r"iPhone"),
    ("iPad", r"iPad"),
    ("Windows", r"Windows"),
    ("macOS", r"Mac OS X|Macintosh"),
    ("Linux", r"Linux|X11"),
)


def describe_device(request) -> str:
    """ "Chrome on Linux" from the User-Agent header; "Unknown device" when there is nothing to read."""
    agent = (request.META.get("HTTP_USER_AGENT") or "") if request is not None else ""
    browser = next((name for name, pattern in _BROWSERS if re.search(pattern, agent)), "")
    system = next((name for name, pattern in _SYSTEMS if re.search(pattern, agent)), "")
    if browser and system:
        return f"{browser} on {system}"
    return browser or system or "Unknown device"


def revoke_video_sessions_after_commit(user) -> None:
    """Save the revocation with the 2FA change, then try it immediately after commit."""
    from apps.jrc_video.client import FreeFrameClient
    from apps.jrc_video.models import VideoAccount, VideoSessionRevocation
    from apps.jrc_video.services import revoke_session_request

    if not VideoAccount.objects.filter(user_id=user.pk).exists():
        return
    pending, _ = VideoSessionRevocation.objects.update_or_create(source_user_id=user.pk, defaults={"last_error": ""})
    # If FreeFrame is down or the web process stops here, the worker finds the same pending request.
    transaction.on_commit(lambda: revoke_session_request(pending, FreeFrameClient(timeout=(1, 2))), robust=True)


def send_two_factor_notice(user, *, enabled: bool, request, by_owner: bool = False) -> None:
    """Queue the account notice for the worker in the same transaction as the change."""
    try:
        origin = (getattr(settings, "JRC_PUBLIC_ORIGIN", "") or "").rstrip("/")
        context = {
            "enabled": enabled,
            "state": "enabled" if enabled else "disabled",
            "when": timezone.now().strftime("%-d %B %Y, %H:%M UTC"),
            "device": "" if by_owner else describe_device(request),
            "name": user.display_name,
            "security_url": origin + reverse("accounts:security") if origin else "",
            "reset_url": origin + reverse("account_reset_password") if origin else "",
            "by_owner": by_owner,
        }
        msg = EmailMultiAlternatives(
            subject=f"Two-factor authentication was {context['state']}",
            body=render_to_string("accounts/email/two_factor_changed.txt", context),
            from_email=getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@localhost"),
            to=[user.email],
            headers=transactional(),
        )
        msg.attach_alternative(render_to_string("accounts/email/two_factor_changed.html", context), "text/html")
        with transaction.atomic():
            queue_email(msg)
    except Exception:  # noqa: BLE001 - a missing e-mail must not undo the change of 2FA
        logger.exception("Could not queue the two-factor e-mail for %s.", user.pk)
