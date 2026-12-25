"""Applies DEVTOOLS_TEST_SELECTION (linux | macos) to the collected suite.

Unset or ``all`` leaves collection untouched. See ``platform_selection.py``.
"""

import os

import pytest
from platform_selection import load_macos_only, read_selection, select_ids


def pytest_collection_modifyitems(config, items):
    try:
        selection = read_selection(os.environ)
        if selection == "all":
            return
        kept_ids = set(
            select_ids([item.nodeid for item in items], load_macos_only(), selection)
        )
    except ValueError as exc:
        raise pytest.UsageError(str(exc)) from exc
    kept = [item for item in items if item.nodeid in kept_ids]
    deselected = [item for item in items if item.nodeid not in kept_ids]
    if deselected:
        config.hook.pytest_deselected(items=deselected)
    items[:] = kept
