# JR Content: přidáno 2026-11-27 (blok P2-B41, JRC-64), AGPL-3.0.
"""Turning on 2FA signs the other devices out and e-mails the person; turning it off e-mails too."""

from datetime import timedelta
from unittest import mock

import pytest
from django.contrib.auth import HASH_SESSION_KEY
from django.contrib.auth.models import AbstractBaseUser
from django.core import mail
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from oauth2_provider.models import (
    get_access_token_model,
    get_application_model,
    get_grant_model,
    get_refresh_token_model,
)
from requests import Timeout

from apps.accounts import security_notices, twofactor
from apps.accounts.models import User
from apps.accounts.signals import provision_organization_and_workspace
from apps.accounts.tests.test_two_factor import (
    NOW,
    PASSWORD,
    code_at,
    enable_2fa,
    is_logged_in,
)
from apps.accounts.tests.test_two_factor import (
    _clean_cache as _clean_cache,
)
from apps.accounts.tests.test_two_factor import (
    clock as clock,
)
from apps.common import outbox
from apps.common.models import OutgoingEmail
from apps.jrc_video.client import FreeFrameClient
from apps.jrc_video.models import VideoAccount, VideoSessionRevocation

CHROME_LINUX = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
FIREFOX_WIN = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:130.0) Gecko/20100101 Firefox/130.0"
SECURITY = "accounts:security"


def deliver_queued():
    """What the worker does: send every queued e-mail (a request only queues them)."""
    for pk in OutgoingEmail.objects.filter(status=OutgoingEmail.Status.PENDING).values_list("pk", flat=True):
        outbox.deliver(str(pk))


def _enable(client, user):
    client.post(reverse(SECURITY), {"action": "start"})
    user.refresh_from_db()
    return client.post(
        reverse(SECURITY),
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
    stranger = User.objects.create_user(
        email="other@example.com", password=PASSWORD, tos_accepted_at=user.tos_accepted_at
    )
    other_user_client.force_login(stranger)
    current_key = here.session.session_key

    response = _enable(here, user)

    assert response.status_code == 200
    assert here.session.session_key != current_key
    assert here.get(reverse(SECURITY)).status_code == 200
    assert other_user_client.get(reverse(SECURITY)).status_code == 200
    assert there.get(reverse(SECURITY)).url.startswith(reverse("account_login"))
    assert not is_logged_in(there)
    assert b"Other devices were signed out." in response.content


def test_enabling_revokes_mcp_credentials_for_this_user(user, client, clock):
    provision_organization_and_workspace(user)
    application_model = get_application_model()
    redirect_uri = "https://client.example.invalid/callback"
    application = application_model.objects.create(
        name="Test MCP connector",
        client_type=application_model.CLIENT_PUBLIC,
        authorization_grant_type=application_model.GRANT_AUTHORIZATION_CODE,
        redirect_uris=redirect_uri,
    )
    expires = timezone.now() + timedelta(hours=1)
    access = get_access_token_model().objects.create(
        user=user, application=application, token="valid-mcp-access", expires=expires, scope="mcp"
    )
    refresh = get_refresh_token_model().objects.create(
        user=user, application=application, token="valid-mcp-refresh", access_token=access
    )
    grant = get_grant_model().objects.create(
        user=user,
        application=application,
        code="pending-mcp-grant",
        expires=expires,
        redirect_uri=redirect_uri,
        scope="mcp",
    )
    other_user = User.objects.create_user(email="another-mcp-user@example.invalid")
    provision_organization_and_workspace(other_user)
    other_access = get_access_token_model().objects.create(
        user=other_user, application=application, token="other-mcp-access", expires=expires, scope="mcp"
    )

    def mcp_status(token):
        response = Client().post(
            "/api/v1/mcp/",
            data={"jsonrpc": "2.0", "method": "tools/list", "id": 1},
            content_type="application/json",
            secure=True,
            HTTP_AUTHORIZATION=f"Bearer {token}",
        )
        return response.status_code

    assert mcp_status(access.token) == 200
    client.force_login(user)
    assert _enable(client, user).status_code == 200
    assert mcp_status(access.token) == 401
    assert not get_refresh_token_model().objects.filter(pk=refresh.pk).exists()
    assert not get_grant_model().objects.filter(pk=grant.pk).exists()
    assert mcp_status(other_access.token) == 200


def test_session_signed_with_legacy_hash_still_works(user, client):
    assert user.session_auth_version is None
    client.force_login(user)
    session = client.session
    session[HASH_SESSION_KEY] = AbstractBaseUser._get_session_auth_hash(user)
    session.save()

    assert client.get(reverse(SECURITY)).status_code == 200


def test_changing_password_still_signs_out_other_devices_after_enabling_2fa(user, clock):
    here, there = _two_devices(user)
    assert _enable(here, user).status_code == 200
    user.refresh_from_db()
    there.force_login(user)
    assert there.get(reverse(SECURITY)).status_code == 200

    new_password = "another-test-password"
    response = here.post(
        reverse("accounts:settings"),
        {
            "action": "update_password",
            "current_password": PASSWORD,
            "password": new_password,
            "password_confirm": new_password,
        },
    )

    assert response.status_code == 302
    user.refresh_from_db()
    assert user.check_password(new_password)
    assert here.get(reverse(SECURITY)).status_code == 200
    assert there.get(reverse(SECURITY)).url.startswith(reverse("account_login"))


def test_enabling_sends_the_confirmation_email(user, clock, settings):
    settings.JRC_PUBLIC_ORIGIN = "https://jrc.example.invalid"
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
    assert settings.JRC_PUBLIC_ORIGIN + reverse("account_reset_password") in msg.body
    html = msg.alternatives[0][0]
    assert "Chrome on Linux" in html and "enabled" in html


def test_failed_confirmation_signs_nobody_out_and_sends_nothing(user, clock):
    here, there = _two_devices(user)
    here.post(reverse(SECURITY), {"action": "start"})
    user.refresh_from_db()
    response = here.post(reverse(SECURITY), {"action": "confirm", "code": "not-a-code", "password": PASSWORD})
    assert b"not valid" in response.content
    assert here.get(reverse(SECURITY)).status_code == there.get(reverse(SECURITY)).status_code == 200
    deliver_queued()
    assert mail.outbox == []


def test_disabling_sends_email_and_does_not_restore_old_sessions(user, clock):
    here, stale = _two_devices(user)
    _enable(here, user)
    deliver_queued()
    mail.outbox.clear()
    user.refresh_from_db()
    new_device = Client()
    new_device.force_login(user)
    clock.now += twofactor.PERIOD

    response = here.post(
        reverse(SECURITY),
        {"action": "disable", "password": PASSWORD, "code": code_at(user.totp_secret, clock.now)},
    )

    assert response.status_code == 302
    user.refresh_from_db()
    assert not user.totp_enabled
    assert here.get(reverse(SECURITY)).status_code == new_device.get(reverse(SECURITY)).status_code == 200
    assert stale.get(reverse(SECURITY)).url.startswith(reverse("account_login"))
    deliver_queued()
    assert [m.subject for m in mail.outbox] == ["Two-factor authentication was disabled"]
    assert "Your second factor is no longer required" in mail.outbox[0].body
    assert "Chrome on Linux" in mail.outbox[0].body


def test_new_recovery_codes_do_not_sign_out_or_send(user, clock):
    secret, _codes = enable_2fa(user, clock)
    here, there = _two_devices(user)
    mail.outbox.clear()

    response = here.post(reverse(SECURITY), {"action": "regenerate", "code": code_at(secret, clock.now)})

    assert response.status_code == 200
    assert here.get(reverse(SECURITY)).status_code == there.get(reverse(SECURITY)).status_code == 200
    deliver_queued()
    assert mail.outbox == []


def test_a_failing_outbox_does_not_undo_enabling(user, clock):
    here, there = _two_devices(user)
    with mock.patch.object(security_notices, "queue_email", side_effect=RuntimeError("cannot queue")):
        response = _enable(here, user)
    assert response.status_code == 200
    user.refresh_from_db()
    assert user.totp_enabled
    assert here.get(reverse(SECURITY)).status_code == 200
    assert there.get(reverse(SECURITY)).url.startswith(reverse("account_login"))


@pytest.mark.parametrize("offline", [False, True])
def test_video_revocation_runs_after_commit_or_waits_for_retry(
    user, clock, offline, django_capture_on_commit_callbacks
):
    VideoAccount.objects.create(user=user, ff_user_id=user.pk, synced_at=timezone.now())
    here, there = _two_devices(user)
    ff_response = mock.Mock(status_code=200)
    ff_response.json.return_value = {"id": str(user.pk)}
    with (
        mock.patch.object(FreeFrameClient, "_authenticate"),
        mock.patch(
            "apps.jrc_video.client.requests.request",
            return_value=ff_response,
            side_effect=Timeout if offline else None,
        ) as call,
        django_capture_on_commit_callbacks(execute=True),
    ):
        response = _enable(here, user)
        assert VideoSessionRevocation.objects.filter(source_user_id=user.pk).exists()
        call.assert_not_called()

    assert response.status_code == 200
    assert there.get(reverse(SECURITY)).status_code == 302
    call.assert_called_once()
    method, url = call.call_args.args
    assert method == "POST" and url.endswith(f"/jrc-sync/accounts/{user.pk}/revoke-sessions")
    assert call.call_args.kwargs["timeout"] == (1, 2)
    assert VideoSessionRevocation.objects.filter(source_user_id=user.pk).exists() is offline


@pytest.mark.parametrize(
    "agent, expected",
    [
        (CHROME_LINUX, "Chrome on Linux"),
        (FIREFOX_WIN, "Firefox on Windows"),
        (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit Version/17 Safari/604.1",
            "Safari on iPhone",
        ),
        ("curl/8", "Unknown device"),
        ("", "Unknown device"),
    ],
)
def test_describe_device(rf, agent, expected):
    request = rf.get("/", HTTP_USER_AGENT=agent) if agent else rf.get("/")
    assert security_notices.describe_device(request) == expected
