# JR Content: přidáno 2026-11-07 (blok P1-B37), AGPL-3.0.
"""Guard: every path that deletes content or channel copies applies the one deletion rule (P1-B37).

The rule is ``apps.members.permissions.content_delete_blocker``: deleting needs the right to edit the
content, and deleting a planned copy also the right to take it out of the plan (``can_unschedule``).
The test reads the whole application code (``apps/``, no tests or migrations) and finds every
function that deletes a post or channel copy: a call of ``remove_platform_posts`` (the composer and
calendar helper) or ``.delete()`` on a receiver named like a post or copy. Each such function must
call the applicable permission check itself, or be listed below with the reason it does not have to.
"""

import ast

from apps.jrc_ui.tests.test_reviewed_content_writers import _calls, _functions, _own_nodes, _source_files

DELETE_RECEIVERS = {"post", "pp", "variant", "platform_post", "child", "copy", "output"}

# function (module:qualified name) -> why it does not apply the rule itself.
NOT_A_MEMBER_DELETION = {
    "composer/services.py:remove_platform_posts": "the shared helper; its callers apply the rule",
    "social_accounts/youtube_compliance.py:check_connection": (
        "YouTube API compliance: removes published copies whose video is gone from YouTube"
    ),
}

# Moving content to Trash already takes it out of the plan. Permanent deletion checks
# rights on the parent content; restore clears the saved date if the member cannot schedule.
TRASH_DELETION_PATHS = {
    "jrc_production/trash.py:manage_trash",
    "jrc_production/trash.py:manage_output_trash",
}


def _deletes(function):
    for node in _own_nodes(function):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if getattr(func, "id", None) == "remove_platform_posts" or getattr(func, "attr", None) == (
            "remove_platform_posts"
        ):
            return True
        if (
            isinstance(func, ast.Attribute)
            and func.attr == "delete"
            and isinstance(func.value, ast.Name)
            and func.value.id in DELETE_RECEIVERS
        ):
            return True
    return False


def find_deleters():
    found = {}
    for rel, tree in _source_files():
        for name, function in _functions(tree):
            if _deletes(function):
                found[f"{rel}:{name}"] = function
    return found


def test_every_deletion_path_applies_the_rule():
    unrouted = [
        key
        for key, function in find_deleters().items()
        if key not in NOT_A_MEMBER_DELETION
        and not _calls(function, "can_manage_trash" if key in TRASH_DELETION_PATHS else "content_delete_blocker")
    ]
    assert not unrouted, (
        "These functions delete content or channel copies without content_delete_blocker or can_manage_trash "
        "(apps.members.permissions), or list them in NOT_A_MEMBER_DELETION with the reason:\n" + "\n".join(unrouted)
    )


def test_the_exemption_list_names_real_deleters():
    deleters = find_deleters()
    stale = [key for key in NOT_A_MEMBER_DELETION if key not in deleters]
    assert not stale, f"Remove or fix these NOT_A_MEMBER_DELETION entries: {stale}"


def test_the_guard_sees_the_known_deletion_paths():
    deleters = find_deleters()
    for key in (
        "jrc_production/trash.py:manage_trash",
        "jrc_production/trash.py:manage_output_trash",
    ):
        assert key in deleters, key
    # Composer deletion and deselection use the same authorization services as the content board.
    trees = dict(_source_files())
    composer = dict(_functions(trees["composer/views.py"]))
    trash = dict(_functions(trees["jrc_production/trash.py"]))
    assert _calls(composer["post_delete"], "trash_content")
    assert _calls(composer["post_delete"], "trash_output")
    assert _calls(composer["_remove_deselected_platform_posts"], "trash_output")
    assert _calls(trash["trash_content"], "content_delete_blocker")
    assert _calls(trash["trash_output"], "content_delete_blocker")
    assert _calls(dict(_functions(trees["jrc_production/services.py"]))["remove_content_channel"], "trash_output")

    # Calendar deletion is reversible and must use the same authorization service as the board.
    functions = dict(_functions(trees["calendar/views.py"]))
    assert _calls(functions["bulk_platform_action"], "_calendar_output_action")
    assert _calls(functions["_calendar_output_action"], "trash_output")


def test_deselection_helper_is_only_called_after_the_rule():
    """Saves check the deselection before moving channels to Trash."""
    trees = dict(_source_files())

    def callers(name):
        return [
            (f"{rel}:{fname}", function)
            for rel, tree in trees.items()
            for fname, function in _functions(tree)
            if _calls(function, name)
        ]

    selection = dict(_functions(trees["composer/views.py"]))["_caption_selection_error"]
    assert _calls(selection, "content_delete_blocker")
    direct = callers("_remove_deselected_platform_posts")
    assert direct
    for key, function in direct:
        if key == "composer/views.py:_sync_platform_posts":
            sync_callers = callers("_sync_platform_posts")
            assert sync_callers
            for sync_key, sync_function in sync_callers:
                assert _calls(sync_function, "_caption_selection_error"), sync_key
        else:
            assert _calls(function, "_caption_selection_error"), key
