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


@pytest.mark.parametrize(
    "level, role, tone", [(20, "status", "info"), (25, "status", "success"), (40, "alert", "error")]
)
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


def test_select_arrow_and_undo_icon_use_centered_outline_svg():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "static/jrc_ui"
    css = (root / "ui.css").read_text()
    js = (root / "ui.js").read_text()
    arrow = css.split(".jrc-select-arrow {", 1)[1].split("}", 1)[0]
    assert "display: grid" in arrow and "place-items: center" in arrow
    assert ".jrc-select-arrow svg" in css
    assert "jrc-undo-icon" in js and "createElementNS('http://www.w3.org/2000/svg', 'svg')" in js
    assert "↶" not in js


def test_calendar_notices_keep_toolbar_and_week_heading_in_normal_flow():
    from pathlib import Path

    css = (Path(__file__).resolve().parents[2] / "calendar/static/calendar/layout.css").read_text()
    assert "main:has(> #jrc-notices > :not([hidden])) .calendar-layout .calendar-toolbar" in css
    assert "main:has(> #jrc-notices > :not([hidden])) .calendar-layout .calendar-week-heading" in css
    assert "position: static" in css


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


def _rule(css, selector):
    import re

    match = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css)
    assert match, selector
    return match.group(1)


def test_select_uses_pure_accent_for_frame_and_selected_item():
    """P2-B34: frame = pure accent, selected item = accent background with automatic text, link colour only for text."""
    from pathlib import Path

    css = (Path(__file__).resolve().parents[1] / "static/jrc_ui/ui.css").read_text()
    focus = _rule(css, ".jrc-select-trigger:focus-visible, .jrc-select-trigger[aria-expanded=true]")
    assert "var(--accent)" in focus and "accent-link" not in focus and "primary-text" not in focus
    selected = _rule(css, ".jrc-select-option[aria-selected=true]")
    assert "background: var(--accent)" in selected and "color: var(--accent-text)" in selected
    assert "box-shadow: inset 0 0 0 2px var(--accent-text)" not in css
    assert "accent-soft" in _rule(css, ".jrc-select-option:hover, .jrc-select-option.is-active")
    assert "color: inherit" in _rule(css, ".jrc-select-check")
    arrow = _rule(css, ".jrc-select-arrow")
    assert "margin-left: auto" in arrow
    assert "flex: 1 1 auto" in _rule(css, ".jrc-select-value") and "ellipsis" in _rule(css, ".jrc-select-value")
    assert "padding: .45rem .8rem .45rem .65rem" in css


def test_channel_combobox_active_option_stays_soft_highlighted():
    """The channel combobox uses aria-selected for keyboard focus, not a saved selection."""
    from pathlib import Path

    css = (
        Path(__file__).resolve().parents[3] / "apps/jrc_production/static/jrc_production/detail-edit.css"
    ).read_text()
    assert ".channel-options .jrc-select-option[aria-selected=true]" in css
    active = _rule(css, ".channel-options .jrc-select-option[aria-selected=true]:hover")
    assert "background:var(--accent-soft)" in active
    assert "color:inherit" in active
    assert "font-weight:inherit" in active


def test_no_frame_or_outline_uses_the_darkened_link_colour():
    """P2-B34: borders, outlines and rings use --primary; --primary-text / --accent-link stay for writing."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    pattern = re.compile(
        r"(?:border[a-z-]*|outline[a-z-]*|box-shadow|--tw-ring-color)\s*:[^;}\"]*var\(--(?:primary-text|accent-link)\)"
    )
    found = []
    for path in [*root.glob("**/static/**/*.css"), *root.glob("**/*.html")]:
        text = str(path)
        if any(part in text for part in ("staticfiles", "node_modules", "/dist/", "/tests/")):
            continue
        found += [f"{path.name}: {m.group(0)}" for m in pattern.finditer(path.read_text())]
    assert not found, found[:10]
