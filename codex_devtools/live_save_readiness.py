"""Inspect and close the exact Live File menu without saving or opening a Set."""

from __future__ import annotations

import json
import platform
import re
import subprocess
from pathlib import Path

from .live_set_lifecycle import _directory_chain, _set_path
from .live_set_open import _read_set

FORMAT = "codex-devtools-live-save-readiness-v1"


def _validate_report(
    report: object, *, pid: int, bundle: str, source: Path, pin: dict
) -> dict:
    keys = {
        "actions",
        "file_menu",
        "format",
        "read_only",
        "save_enabled",
        "source_file",
        "source_set_url",
        "status",
        "target",
    }
    if not isinstance(report, dict) or set(report) != keys:
        raise ValueError("native Save readiness receipt has unknown or missing fields")
    target = report.get("target")
    menu = report.get("file_menu")
    actions = report.get("actions")
    if (
        report.get("format") != FORMAT
        or report.get("status") != "observed"
        or report.get("read_only") is not False
        or report.get("source_set_url") != source.as_uri()
        or report.get("source_file") != pin
        or type(report.get("save_enabled")) is not bool
        or not isinstance(target, dict)
        or set(target) != {"pid", "bundle_identifier", "process_generation"}
        or type(target.get("pid")) is not int
        or target.get("pid") != pid
        or target.get("bundle_identifier") != bundle
        or type(target.get("process_generation")) is not int
        or target.get("process_generation") <= 0
        or not isinstance(menu, dict)
        or menu
        != {
            "role": "AXMenuBarItem",
            "title": "File",
            "selected_at_inspection": True,
            "selected_after": False,
            "cancel_action": "AXCancel_succeeded",
        }
        or not isinstance(actions, dict)
        or actions
        != {
            "focus": "verified",
            "file_menu": "AXCancel_succeeded",
            "save": "not_attempted",
            "open": "not_attempted",
        }
    ):
        raise ValueError(
            "native Save readiness receipt does not bind a canceled exact File menu and source"
        )
    return report


def inspect_live_save_readiness(
    pid: int,
    *,
    expected_bundle_id: str,
    set_path: Path,
    set_sha256: str,
    app_bundle: Path,
    allow_ui_activation: bool = False,
) -> dict:
    """Read exact Live Save menu enabled state and leave the menu closed.

    This is not a read-only inspection: it activates the exact Live window and
    opens then cancels its File menu, so it requires explicit ``allow_ui_activation``.
    It never presses Save, accepts a prompt, or opens a Set.
    """
    if allow_ui_activation is not True:
        raise ValueError(
            "Save readiness activates Live and opens the File menu; "
            "pass --allow-ui-activation to authorize that UI change"
        )
    if type(pid) is not int or pid <= 0:
        raise ValueError("positive exact Live PID required")
    if not isinstance(expected_bundle_id, str) or not expected_bundle_id.strip():
        raise ValueError("exact Live bundle identifier required")
    if (
        not isinstance(set_sha256, str)
        or re.fullmatch(r"[0-9a-f]{64}", set_sha256) is None
    ):
        raise ValueError("reviewed Set SHA-256 required")
    source = _set_path(set_path, must_exist=True)
    _directory_chain(source.parent, outside_git=True)
    _, source_pin = _read_set(source, set_sha256)
    app = app_bundle
    if (
        not app.is_absolute()
        or app.suffix != ".app"
        or app.resolve(strict=True) != app
        or not app.is_dir()
    ):
        raise ValueError("exact canonical Live.app directory required")
    if platform.system() != "Darwin":
        raise RuntimeError("native Live Save readiness requires macOS")
    command = [
        "/usr/bin/swift",
        str(Path(__file__).with_name("live_set_lifecycle.swift")),
        "--probe-save-readiness",
        "--pid",
        str(pid),
        "--bundle-id",
        expected_bundle_id,
        "--source-set",
        str(source),
        "--source-sha256",
        set_sha256,
        "--app",
        str(app),
    ]
    try:
        result = subprocess.run(
            command, check=False, capture_output=True, text=True, timeout=30
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(
            "Save readiness outcome unknown; inspect Live and do not retry"
        ) from error
    if len(result.stdout.encode()) > 64 * 1024:
        raise ValueError("native Save readiness receipt exceeds bounds")
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(
            "native Save readiness returned no receipt; inspect Live and do not retry"
        ) from error
    if result.returncode != 0:
        if isinstance(report, dict) and report.get("status") == "stopped":
            return report
        raise RuntimeError(
            "native Save readiness failed without a stopped receipt; inspect Live and do not retry"
        )
    return _validate_report(
        report, pid=pid, bundle=expected_bundle_id, source=source, pin=source_pin
    )
