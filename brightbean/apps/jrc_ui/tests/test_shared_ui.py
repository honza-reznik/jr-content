"""P2-B22: the shared controls are available across the application shell."""

import pytest
from django.contrib.messages.storage.base import Message
from django.template.loader import render_to_string
from django.urls import reverse

from apps.members.models import WorkspaceMembership
from apps.workspaces.models import Workspace


@pytest.fixture
def workspace(organization, org_owner):
    workspace = Workspace.objects.create(organization=organization, name="Shared UI test")
    WorkspaceMembership.objects.create(workspace=workspace, user=org_owner, workspace_role="owner")
    return workspace


@pytest.mark.django_db
@pytest.mark.parametrize("view", ["calendar:calendar", "workspaces:settings", "jrc_channels:profile"])
def test_shared_controls_and_calendar_navigation(client, user, workspace, view):
    client.force_login(user)
    response = client.get(reverse(view, kwargs={"workspace_id": workspace.pk}))
    assert response.status_code == 200
    html = response.content.decode()
    assert "jrc_ui/ui.css" in html
    assert "jrc_ui/ui.js" in html
    if view == "calendar:calendar":
        assert html.index(">Content board</span>") < html.index(">Calendar</span>")
        assert "Calendar - Shared UI test" in html
        assert ">Calendar</h1>" in html
        assert ">Publish</h1>" not in html
    assert ">Publish</span>" not in html
    assert "jrc-profile-menu" in html
    assert "jrc-about-label" in html


@pytest.mark.parametrize("level, role, tone", [(20, "status", "info"), (25, "status", "info"), (40, "alert", "error")])
def test_login_messages_have_shared_lifecycle(level, role, tone, rf):
    html = render_to_string(
        "account/login.html", {"messages": [Message(level, "Synthetic notice")]}, request=rf.get("/accounts/login/")
    )
    assert f'data-jrc-notice="{tone}" role="{role}"' in html
    assert "Synthetic notice" in html


def test_shared_assets_are_collected():
    from django.contrib.staticfiles import finders

    assert finders.find("jrc_ui/ui.js")
    assert finders.find("jrc_ui/ui.css")


def test_calendar_select_keeps_platform_icons_and_native_alpine_model():
    html = render_to_string(
        "components/ui_select.html",
        {
            "model": "calendarFilters.channels",
            "multiple": True,
            "placeholder": "Channels",
            "onchange": "reloadCalendar()",
            "icon": "channel",
            "options": [{"value": "1", "label": "Example channel", "icon": "instagram"}],
        },
    )
    assert 'x-model="calendarFilters.channels"' in html
    assert '@change="reloadCalendar()"' in html
    assert 'data-jrc-select-icon="instagram"' in html
    assert 'data-icon="instagram"' in html
    assert "data-jrc-select-leading" in html


def test_every_used_accent_utility_has_a_shared_definition():
    """New utilities must not silently lose their client colour outside Tailwind."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    css = (root / "apps/jrc_ui/static/jrc_ui/ui.css").read_text()
    used = set()
    for base in [root / "templates", *list((root / "apps").glob("jrc_*"))]:
        for path in base.rglob("*"):
            if path.suffix in {".html", ".js"}:
                used.update(re.findall(r"[\w:-]+-accent-\d+(?:/\d+)?", path.read_text()))
    missing = {name for name in used if "." + name.replace(":", r"\:").replace("/", r"\/") not in css}
    assert not missing, missing
