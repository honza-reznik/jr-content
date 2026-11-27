# JR Content: přidáno 2026-11-27 (blok P2-B41, JRC-64), AGPL-3.0.
"""Turning on 2FA signs the other devices out and e-mails the person; turning it off e-mails too."""

from unittest import mock

import pytest
from django.contrib.sessions.models import Session
from django.core import mail
from django.test import Client
from django.urls import reverse

from apps.accounts import security_notices, twofactor
from apps.accounts.tests.test_two_factor import NOW, PASSWORD, Clock, code_at, enable_2fa, is_logged_in  # noqa: F401
from apps.accounts.tests.test_two_factor import _clean_cache, clock  # noqa: F401

CHROME_LINUX = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
FIREFOX_WIN = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:130.0) Gecko/20100101 Firefox/130.0"


def deliver_queued():
    """What the worker does: send every queued e-mail (a request only queues them)."""
    from apps.common import outbox
    from apps.common.models import OutgoingEmail

    for pk in list(OutgoingEmail.objects.filter(status="pending").values_list("pk", flat=True)):
        outbox.deliver(str(pk))


def _enable(client, user):
    client.post(reverse("accounts:security"), {"action": "start"})
    user.refresh_from_db()
    return client.post(
        reverse("accounts:security"),
        {"action": "confirm", "code": code_at(user.totp_secret, NOW), "password": PASSWORD},
    )


def _two_devices(user):
    here = Client(HTTP_USER_AGENT=CHROME_LINUX)
    there = Client(HTTP_USER_AGENT=FIREFOX_WIN)
    here.force_login(user)
    there.force_login(user)
    return here, there


def test_enabling_signs_out_other_devices_but_not_this_one(user, clock):
    here, there = _two_devices(user)
    other_user_client = Client()
    from apps.accounts.models import User

    stranger = User.objects.create_user(email="other@example.com", password=PASSWORD, name="Other")
    other_user_client.force_login(stranger)

    with mock.patch.object(security_notices, "_end_video_sessions") as ended:
        response = _enable(here, user)

    assert response.status_code == 200
    assert is_logged_in(here)
    assert not is_logged_in(there)
    assert is_logged_in(other_user_client)  # somebody else's session is untouched
    assert there.get(reverse("accounts:security")).status_code == 302
    assert Session.objects.count() == 2
    ended.assert_called_once_with(user)
    assert b"Other devices were signed out." in response.content


def test_enabling_sends_the_confirmation_email(user, clock):
    here, _ = _two_devices(user)
    _enable(here, user)
    assert mail.outbox == [], "the request only queues the e-mail"
    deliver_queued()

    assert len(mail.outbox) == 1
    msg = mail.outbox[0]
    assert msg.to == [user.email]
    assert msg.subject == "Two-factor authentication was enabled"
    assert "Chrome on Linux" in msg.body
    assert "If this was not you" in msg.body
    assert "UTC" in msg.body
    html = msg.alternatives[0][0]
    assert "Chrome on Linux" in html and "enabled" in html


def test_failed_confirmation_signs_nobody_out_and_sends_nothing(user, clock):
    here, there = _two_devices(user)
    here.post(reverse("accounts:security"), {"action": "start"})
    user.refresh_from_db()
    response = here.post(reverse("accounts:security"), {"action": "confirm", "code": "000000", "password": PASSWORD})
    assert b"not valid" in response.content
    assert is_logged_in(here) and is_logged_in(there)
    deliver_queued()
    assert mail.outbox == []


def test_disabling_sends_email_and_keeps_sessions(user, clock):
    secret, _codes = enable_2fa(user, clock)
    here, there = _two_devices(user)
    mail.outbox.clear()

    response = here.post(
        reverse("accounts:security"),
        {"action": "disable", "password": PASSWORD, "code": code_at(secret, clock.now)},
    )

    assert response.status_code == 302
    user.refresh_from_db()
    assert not user.totp_enabled
    assert is_logged_in(here) and is_logged_in(there)
    deliver_queued()
    assert [m.subject for m in mail.outbox] == ["Two-factor authentication was disabled"]
    assert "Signing in now needs only your password" in mail.outbox[0].body


def test_new_recovery_codes_do_not_sign_out_or_send(user, clock):
    secret, _codes = enable_2fa(user, clock)
    here, there = _two_devices(user)
    mail.outbox.clear()

    response = here.post(reverse("accounts:security"), {"action": "regenerate", "code": code_at(secret, clock.now)})

    assert response.status_code == 200
    assert is_logged_in(here) and is_logged_in(there)
    deliver_queued()
    assert mail.outbox == []


def test_a_failing_mail_or_video_side_does_not_undo_enabling(user, clock):
    here, there = _two_devices(user)
    with mock.patch.object(security_notices, "queue_email", side_effect=RuntimeError("smtp down")):
        response = _enable(here, user)
    assert response.status_code == 200
    user.refresh_from_db()
    assert user.totp_enabled
    assert not is_logged_in(there)


def test_expired_sessions_and_undecodable_rows_are_skipped(user):
    here, _ = _two_devices(user)
    Session.objects.create(session_key="garbage" * 4, session_data="!!!", expire_date="2999-01-01T00:00:00Z")
    removed = security_notices.sign_out_other_devices(user, here.session.session_key)
    assert removed == 1


def test_video_sessions_are_revoked_for_a_user_with_a_video_account(user):
    with (
        mock.patch("apps.jrc_video.models.VideoAccount.objects") as objects,
        mock.patch("apps.jrc_video.services.end_video_sessions") as ended,
        mock.patch("apps.jrc_video.client.FreeFrameUserClient"),
    ):
        objects.filter.return_value.exists.return_value = True
        security_notices._end_video_sessions(user)
        ended.assert_called_once()


def test_video_side_without_account_is_left_alone(user):
    with mock.patch("apps.jrc_video.services.end_video_sessions") as ended:
        security_notices._end_video_sessions(user)
    ended.assert_not_called()


@pytest.mark.parametrize(
    "agent, expected",
    [
        (CHROME_LINUX, "Chrome on Linux"),
        (FIREFOX_WIN, "Firefox on Windows"),
        ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit Version/17 Safari/604.1", "Safari on iPhone"),
        ("curl/8", "Unknown device"),
        ("", "Unknown device"),
    ],
)
def test_describe_device(rf, agent, expected):
    request = rf.get("/", HTTP_USER_AGENT=agent) if agent else rf.get("/")
    assert security_notices.describe_device(request) == expected
