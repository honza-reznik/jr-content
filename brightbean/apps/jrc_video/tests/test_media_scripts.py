# JR Content: přidáno 2026-11-29 (blok P2-B46), AGPL-3.0.
"""Browser behaviour of the Content tab scripts that the server tests cannot see."""

import re
import subprocess
from pathlib import Path

import apps.jrc_video as package

STATIC = Path(package.__file__).parent / "static/jrc_video"
VERSION_ACTIONS = ("data-video-rename", "data-video-latest", "data-video-trash", "data-video-reuse")


def test_carousel_pointer_node_suite():
    """JRC-72 bod 7: a touch beside the grip neither throws nor drags; the grip alone reorders."""
    suite = Path(__file__).parent / "js/carousel_pointer.test.mjs"
    result = subprocess.run(
        ["timeout", "30s", "node", "--max-old-space-size=2048", "--test", str(suite)],
        capture_output=True,
        text=True,
        timeout=35,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_version_menu_entries_hide_with_the_hidden_attribute():
    """P2-B46 2. kontrola, nález 1: a ``display`` rule on menu entries overrode the ``hidden`` class,
    so "Make latest" showed on the newest version and "Rename" for a client."""
    css = (STATIC / "content.css").read_text()
    for selector, body in re.findall(r"([^{}]+)\{([^}]*)\}", css):
        entries = ".jrc-media-menu" in selector and re.search(r"\b(button|a)\b", selector)
        if entries and "display:" in body and "none" not in body:
            assert ":not([hidden])" in selector, selector.strip()
    tab = (STATIC / "video-tab.js").read_text()
    for action in VERSION_ACTIONS:
        assert f'row.querySelector("[{action}]").hidden = ' in tab, action
        assert f'show(row.querySelector("[{action}]")' not in tab, action
    assert "download.hidden = !v.download_url;" in tab
    # The newest version needs no "Make latest"; it is labelled instead.
    assert 'var makeLatest = c.can_upload && index > 0 && v.status === "ready";' in tab
    assert '(index === 0 ? " · Latest" : "")' in tab
