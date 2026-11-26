"""P2-B27: a still from the requested version, with the player's live access rule."""

# ruff: noqa: F401, F811
import uuid
from unittest.mock import patch

import pytest
from django.http import HttpResponse

from apps.jrc_video.models import VideoAccount
from apps.jrc_video.tests.test_transcripts import versions
from apps.jrc_video.tests.test_upload import ff, make_user, setup, url, workspace

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("role", ["owner", "manager", "editor", "client", "viewer"])
def test_poster_uses_exact_version_and_persons_client(client, workspace, setup, versions, user, role):
    version = versions[0]
    person = make_user(workspace, f"poster-{role}@example.invalid", role)
    client.force_login(person)
    path = url("version_poster", workspace, setup, ("version_id", version.pk))
    rows = [
        {"id": str(versions[1].ff_version_id), "files": [{"s3_key_thumbnail": "wrong.jpg"}]},
        {"id": str(version.ff_version_id), "files": [{"s3_key_thumbnail": "right.jpg"}]},
    ]
    with (
        patch("apps.jrc_video.client.FreeFrameUserClient.request", return_value=rows),
        patch("apps.jrc_storage.views.proxy_video_file", return_value=HttpResponse(b"poster")) as proxy,
    ):
        response = client.get(path)
        assert response.status_code == 200
        assert proxy.call_args.args[2] == "/files/right.jpg"
        assert proxy.call_args.args[1].user == person
        assert "no-store" in response["Cache-Control"]
        assert client.post(path).status_code == 405
    assert client.get(path.replace(str(setup.pk), str(uuid.uuid4()))).status_code == 404
    person.workspace_memberships.all().delete()
    assert client.get(path).status_code == 404


def test_poster_requires_ready_version_and_synced_account(client, workspace, setup, versions, user):
    client.force_login(user)
    path = url("version_poster", workspace, setup, ("version_id", versions[0].pk))
    versions[0].status = "processing"
    versions[0].save()
    assert client.get(path).status_code == 404
    versions[0].status = "ready"
    versions[0].save()
    VideoAccount.objects.filter(user=user).delete()
    assert client.get(path).status_code == 404
