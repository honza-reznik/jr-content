# JR Content: přidáno 2026-11-27 (blok P2-B41, JRC-64), AGPL-3.0.
"""What happens around a change of two-factor authentication besides the change itself.

* Turning 2FA **on** signs the person out everywhere else (``sign_out_other_devices``): anyone who got in
  with the password alone before the second factor existed loses the session. The current browser stays
  signed in. The video (FreeFrame) tokens of the account are revoked too, they are only ever issued
  through a signed-in application session.
* Turning 2FA **on or off** sends a confirmation e-mail (``send_two_factor_notice``) with the time, the
  device and what to do if it was not the person.

Creating new recovery codes does neither: it needs a valid code from the app, adds no new way in and
signing the person out of every device for it would only be a nuisance.
"""

from __future__ import annotations

import logging
import re

from django.conf import settings
from django.contrib.sessions.models import Session
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone

from apps.common.mail import transactional
from apps.common.outbox import queue_email

logger = logging.getLogger(__name__)

MESSAGE_OTHER_DEVICES_SIGNED_OUT = "Other devices were signed out."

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
    """"Chrome on Linux" from the User-Agent header; "Unknown device" when there is nothing to read."""
    agent = (request.META.get("HTTP_USER_AGENT") or "") if request is not None else ""
    browser = next((name for name, pattern in _BROWSERS if re.search(pattern, agent)), "")
    system = next((name for name, pattern in _SYSTEMS if re.search(pattern, agent)), "")
    if browser and system:
        return f"{browser} on {system}"
    return browser or system or "Unknown device"


def sign_out_other_devices(user, current_session_key) -> int:
    """Delete every other signed-in session of ``user``; returns how many were removed.

    Sessions are stored in the database (``SESSION_ENGINE``), so signing out is deleting the row. The
    session of the request that turned 2FA on (``current_session_key``) is kept.
    """
    wanted = str(user.pk)
    stale = []
    for row in Session.objects.filter(expire_date__gt=timezone.now()).exclude(session_key=current_session_key):
        try:
            data = row.get_decoded()
        except Exception:  # noqa: BLE001 - a session we cannot read cannot belong to anyone we can sign out
            continue
        if str(data.get("_auth_user_id", "")) == wanted:
            stale.append(row.session_key)
    if stale:
        Session.objects.filter(session_key__in=stale).delete()
    _end_video_sessions(user)
    return len(stale)


def _end_video_sessions(user) -> None:
    """Revoke the FreeFrame tokens of the account (never raises; a failure is queued for retry)."""
    try:
        from apps.jrc_video.client import FreeFrameUserClient
        from apps.jrc_video.models import VideoAccount
        from apps.jrc_video.services import end_video_sessions

        if VideoAccount.objects.filter(user_id=user.pk).exists():
            end_video_sessions(user, FreeFrameUserClient(user))
    except Exception:  # noqa: BLE001 - the change of 2FA is already done and must not fail on the video side
        logger.exception("Could not end the video sessions of %s after turning on 2FA.", user.pk)


def send_two_factor_notice(user, *, enabled: bool, request=None) -> bool:
    """Queue the "Two-factor authentication was enabled/disabled" e-mail; never raises."""
    try:
        origin = (getattr(settings, "JRC_PUBLIC_ORIGIN", "") or "").rstrip("/")
        context = {
            "enabled": enabled,
            "state": "enabled" if enabled else "disabled",
            "when": timezone.now().strftime("%-d %B %Y, %H:%M UTC"),
            "device": describe_device(request),
            "ip_address": (request.META.get("REMOTE_ADDR") if request is not None else "") or "",
            "name": user.display_name,
            "security_url": origin + reverse("accounts:security") if origin else "",
            "signed_out_others": enabled,
        }
        msg = EmailMultiAlternatives(
            subject=f"Two-factor authentication was {context['state']}",
            body=render_to_string("accounts/email/two_factor_changed.txt", context),
            from_email=getattr(settings, "DEFAULT_FROM_EMAIL", "noreply@localhost"),
            to=[user.email],
            headers=transactional(),
        )
        msg.attach_alternative(render_to_string("accounts/email/two_factor_changed.html", context), "text/html")
        queue_email(msg)
        return True
    except Exception:  # noqa: BLE001 - a missing e-mail must not undo the change of 2FA
        logger.exception("Could not queue the two-factor e-mail for %s.", user.pk)
        return False
