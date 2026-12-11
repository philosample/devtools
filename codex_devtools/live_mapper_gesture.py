"""Guarded TR Expression mapper launcher and passive paired Tab observation."""

from __future__ import annotations

import hashlib
import json
import platform
import subprocess
from pathlib import Path
from typing import Any

from .ax_snapshot import snapshot

FORMAT = "codex-devtools-live-mapper-gesture-v2"
LIVE_BUNDLE_ID = "com.ableton.live"
DEVICE_IDENTIFIER = "TrackView.Device[0]"
CONTROL_DESCRIPTION = "tr1000_expression_open_editor"
CONTROL_ROLE = "AXCheckBox"
MAX_ELEMENTS = 1500
MAX_DEPTH = 14


def _file_url(value: str) -> str:
    if not isinstance(value, str) or not value or not value.startswith("file:///"):
        raise ValueError("Set must be an absolute file:// URL")
    return value


def _expected_sha256(value: str) -> str:
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise ValueError(
            "expected Set SHA-256 must be 64 lowercase hexadecimal characters"
        )
    return value


def verify_set_file(set_path: Path, expected_sha256: str) -> dict:
    """Pin the local Set bytes before a native caller can dispatch."""
    if not isinstance(set_path, Path):
        raise TypeError("Set path must be a pathlib Path")
    if (
        not isinstance(expected_sha256, str)
        or len(expected_sha256) != 64
        or any(character not in "0123456789abcdef" for character in expected_sha256)
    ):
        raise ValueError(
            "expected Set SHA-256 must be 64 lowercase hexadecimal characters"
        )
    path = set_path.resolve(strict=True)
    if not path.is_file():
        raise ValueError("selected Set path is not a regular file")
    actual = hashlib.sha256(path.read_bytes()).hexdigest()
    if actual != expected_sha256:
        raise ValueError("selected Set bytes differ from the expected SHA-256")
    return {"path": str(path), "set_url": path.as_uri(), "sha256": actual}


def _snapshot_parts(value: object, pid: int) -> tuple[dict, list[dict]]:
    if (
        not isinstance(value, dict)
        or value.get("format") != "codex-devtools-ax-snapshot-v1"
        or value.get("status") != "observed"
        or value.get("read_only") is not True
        or value.get("target", {}).get("pid") != pid
        or value.get("target", {}).get("bundle_identifier") != LIVE_BUNDLE_ID
    ):
        raise ValueError(
            "snapshot is not a read-only observation of the exact Live PID"
        )
    launch_date = value.get("target", {}).get("launch_date")
    if not isinstance(launch_date, str) or not launch_date:
        raise ValueError("snapshot lacks the exact Live process launch date")
    bounds = value.get("bounds")
    if not isinstance(bounds, dict) or bounds.get("truncated") is not False:
        raise ValueError(
            "snapshot must be complete before resolving the mapper control"
        )
    trees = value.get("trees")
    if not isinstance(trees, list) or not trees:
        raise ValueError("snapshot has no AX trees")
    return value, trees


def _process_launch_date(value: object, pid: int) -> str:
    snapshot_value, _ = _snapshot_parts(value, pid)
    return snapshot_value["target"]["launch_date"]


def resolve_launcher_target(
    value: object,
    *,
    pid: int,
    set_url: str,
    device_title: str,
) -> dict:
    """Find the unique enabled first-device mapper checkbox in the exact Set."""
    expected_url = _file_url(set_url)
    if not isinstance(device_title, str) or not device_title.strip():
        raise ValueError("first-device title is required")
    snapshot_value, trees = _snapshot_parts(value, pid)
    bounds = snapshot_value["bounds"]
    if bounds.get("children_unverified") is not False:
        raise ValueError(
            "snapshot children must be verified before proving a unique mapper control"
        )
    if bounds.get("windows_truncated") is not False:
        raise ValueError("snapshot window identity table must be complete")
    windows = snapshot_value.get("windows")
    if not isinstance(windows, list):
        raise TypeError("snapshot lacks its complete window identity table")
    if (
        type(bounds.get("window_count")) is not int
        or type(bounds.get("windows_observed")) is not int
        or bounds["window_count"] != len(windows)
        or bounds["windows_observed"] != len(windows)
        or len(windows) != len(trees)
    ):
        raise ValueError("snapshot lacks one AX tree for every reported window")
    windows_by_index: dict[int, dict] = {}
    for window in windows:
        if not isinstance(window, dict):
            raise TypeError("snapshot window identity table contains an invalid row")
        index = window.get("index")
        identity = window.get("identity")
        if (
            type(index) is not int
            or index < 0
            or index in windows_by_index
            or not isinstance(identity, str)
            or not identity
        ):
            raise ValueError(
                "snapshot window identity table is incomplete or ambiguous"
            )
        windows_by_index[index] = window
    matching_windows: list[tuple[int, dict, list[dict]]] = []
    tree_indexes: set[int] = set()
    for tree in trees:
        elements = tree.get("elements") if isinstance(tree, dict) else None
        if not isinstance(elements, list) or not elements:
            raise ValueError("snapshot contains a missing or empty AX window tree")
        roots = [
            row
            for row in elements
            if isinstance(row, dict)
            and row.get("depth") == 0
            and row.get("role") == "AXWindow"
        ]
        if len(roots) != 1:
            raise ValueError("each AX tree must have one complete root window")
        window_index = tree.get("window_index")
        if (
            type(window_index) is not int
            or window_index not in windows_by_index
            or window_index in tree_indexes
        ):
            raise ValueError("snapshot AX trees do not uniquely match reported windows")
        tree_indexes.add(window_index)
        window = windows_by_index[window_index]
        root_identity = roots[0].get("identity")
        if not isinstance(root_identity, str) or root_identity != window["identity"]:
            raise ValueError("Set AX tree conflicts with its reported window identity")
        if window.get("document") == expected_url:
            matching_windows.append((window_index, roots[0], elements))
    if len(matching_windows) != 1:
        raise ValueError("exact Set URL must identify one AX window before dispatch")
    window_index, root, elements = matching_windows[0]
    by_index = {row.get("index"): row for row in elements if isinstance(row, dict)}
    if len(by_index) != len(elements):
        raise ValueError("AX tree contains missing or duplicate element indexes")

    named = [row for row in elements if row.get("description") == CONTROL_DESCRIPTION]
    if len(named) != 1:
        raise ValueError(
            "mapper checkbox description must match exactly once in the selected Set"
        )
    target = named[0]
    if target.get("role") != CONTROL_ROLE or target.get("enabled") is not True:
        raise ValueError("named mapper control is not an enabled AXCheckBox")
    target_value = target.get("value")
    attribute_errors = target.get("attribute_errors", {})
    if (
        not isinstance(attribute_errors, dict)
        or "value" in attribute_errors
        or type(target_value) not in {int, float}
        or target_value != 0
    ):
        raise ValueError(
            "named mapper checkbox value must be explicitly numeric zero before dispatch"
        )
    if target.get("identity") is None:
        raise ValueError("named mapper control has no native AX identity")

    ancestors: list[dict] = []
    parent_index = target.get("parent_index")
    seen: set[int] = set()
    while parent_index is not None:
        if (
            type(parent_index) is not int
            or parent_index in seen
            or parent_index not in by_index
        ):
            raise ValueError("mapper control has invalid AX ancestry")
        seen.add(parent_index)
        parent = by_index[parent_index]
        ancestors.append(parent)
        parent_index = parent.get("parent_index")
    devices = [
        row
        for row in ancestors
        if row.get("role") == "AXGroup"
        and row.get("identifier") == DEVICE_IDENTIFIER
        and row.get("title") == device_title
    ]
    if len(devices) != 1:
        raise ValueError("exact first-device ancestry must identify one device group")
    if ancestors[-1] is not root:
        raise ValueError(
            "mapper control ancestry does not terminate at the exact Set window"
        )
    return {
        "window_index": window_index,
        "set_window_identity": root.get("identity"),
        "set_url": expected_url,
        "control": {
            "identity": target["identity"],
            "role": CONTROL_ROLE,
            "description": CONTROL_DESCRIPTION,
            "enabled": True,
        },
        "device": {
            "identifier": DEVICE_IDENTIFIER,
            "title": device_title,
            "identity": devices[0].get("identity"),
        },
    }


def resolve_paired_observation(
    before: object,
    after: object,
    *,
    pid: int,
    set_url: str,
    mapper_window_title: str,
) -> dict:
    """Compare passive Set view and mapper focus IDs around one Tab gesture."""
    expected_url = _file_url(set_url)
    if (
        not isinstance(mapper_window_title, str)
        or mapper_window_title != "[tr1000_expression_editor]"
    ):
        raise ValueError("floating mapper title must be the exact launcher title")
    observations = []
    for label, value in (("before", before), ("after", after)):
        snapshot_value, _ = _snapshot_parts(value, pid)
        if snapshot_value.get("target", {}).get("bundle_identifier") != LIVE_BUNDLE_ID:
            raise ValueError("paired snapshot must target Live")
        paired = snapshot_value.get("paired_observation")
        if not isinstance(paired, dict):
            raise TypeError(f"{label} snapshot lacks focused-window and Set-view IDs")
        focused = paired.get("focused_window")
        mapper = paired.get("mapper_window")
        if not isinstance(mapper, dict) or mapper.get("title") != mapper_window_title:
            raise ValueError(
                f"{label} snapshot does not contain the launcher-receipt mapper window"
            )
        if (
            not isinstance(focused, dict)
            or focused.get("same_mapper_cf_equal") is not True
        ):
            raise ValueError(f"{label} focus is not the exact floating mapper window")
        owner = paired.get("focused_element_owner")
        if not isinstance(owner, dict) or owner.get("same_mapper_cf_equal") is not True:
            raise ValueError(
                f"{label} focused UI element is not owned by the exact mapper window"
            )
        set_window = paired.get("set_window")
        if (
            not isinstance(set_window, dict)
            or set_window.get("document_url") != expected_url
        ):
            raise ValueError(f"{label} main window is not the exact requested Set")
        view = paired.get("main_view")
        if (
            not isinstance(view, dict)
            or view.get("role") != "AXGroup"
            or view.get("identifier") not in {"SessionView", "ArrangementView"}
            or view.get("identity") is None
        ):
            raise ValueError(
                f"{label} snapshot lacks one passive Session/Arrangement view ID"
            )
        observations.append(
            {
                "mapper_window": {
                    "title": mapper.get("title"),
                },
                "focused_window": focused,
                "set_window": set_window,
                "main_view": view,
                "observed_at_utc": snapshot_value.get("observed_at_utc"),
                "target_launch_date": snapshot_value["target"]["launch_date"],
            }
        )
    pre, post = observations
    if pre["target_launch_date"] != post["target_launch_date"]:
        raise ValueError("Live process generation changed across paired observations")
    if pre["mapper_window"]["title"] != post["mapper_window"]["title"]:
        raise ValueError("floating mapper title changed across Tab")
    view_switched = pre["main_view"].get("identifier") != post["main_view"].get(
        "identifier"
    )
    return {
        "format": FORMAT,
        "status": "paired",
        "read_only_observation": True,
        "tab": {"key": "Tab", "count": 1, "destination": "same Live PID"},
        "before": pre,
        "after": post,
        "view_switched": view_switched,
        "evidence_limit": "offline pair validation does not prove native AX focus, Tab delivery or Live view behavior",
    }


def _run_native(args: list[str], *, timeout: int = 30) -> dict:
    if platform.system() != "Darwin":
        raise ValueError("Live mapper AX control requires macOS")
    script = Path(__file__).with_name("live_mapper_gesture.swift")
    try:
        result = subprocess.run(
            ["/usr/bin/swift", str(script), *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(f"native mapper helper failed: {error}") from error
    if result.returncode:
        raise ValueError(result.stderr.strip()[-2000:] or "native mapper helper failed")
    try:
        value: Any = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise ValueError("native mapper helper returned invalid JSON") from error
    if not isinstance(value, dict) or value.get("format") != FORMAT:
        raise ValueError("native mapper helper returned an unexpected receipt")
    return value


def validate_tab_receipt(
    value: object,
    *,
    pid: int,
    set_url: str,
    expected_set_sha256: str,
    mapper_window_title: str,
    process_launch_date: str,
) -> dict:
    """Validate a native same-Tab receipt without treating changed view as failure."""
    expected_url = _file_url(set_url)
    expected_hash = _expected_sha256(expected_set_sha256)
    tab = value.get("tab") if isinstance(value, dict) else None
    target = value.get("target") if isinstance(value, dict) else None
    if (
        not isinstance(value, dict)
        or value.get("format") != FORMAT
        or value.get("status") not in {"paired", "focus_changed", "outcome_unknown"}
        or not isinstance(tab, dict)
        or tab.get("count") != 1
        or tab.get("destination") != "same Live PID"
        or not isinstance(target, dict)
        or target.get("pid") != pid
        or target.get("bundle_identifier") != LIVE_BUNDLE_ID
        or target.get("launch_date") != process_launch_date
        or (
            value.get("status") == "outcome_unknown"
            and value.get("mapper_preserved_cf_equal") is not None
        )
        or (
            value.get("status") != "outcome_unknown"
            and type(value.get("mapper_preserved_cf_equal")) is not bool
        )
        or value.get("set_sha256") != expected_hash
    ):
        raise ValueError(
            "native Tab receipt does not bind one gesture to the requested Live PID"
        )
    before = value.get("before")
    after = value.get("after")
    if not isinstance(before, dict):
        raise TypeError("native Tab receipt must retain the pre-gesture observation")
    observations = [("before", before)]
    if isinstance(after, dict):
        observations.append(("after", after))
    elif value.get("status") != "outcome_unknown":
        raise TypeError("native Tab receipt must retain the post-gesture observation")
    for label, observation in observations:
        mapper = observation.get("mapper_window")
        focused = observation.get("focused_window")
        set_window = observation.get("set_window")
        view = observation.get("main_view")
        if (
            not isinstance(mapper, dict)
            or mapper.get("title") != mapper_window_title
            or not isinstance(focused, dict)
            or not isinstance(set_window, dict)
            or set_window.get("document_url") != expected_url
            or set_window.get("sha256") != expected_hash
            or not isinstance(view, dict)
            or view.get("identifier") not in {"SessionView", "ArrangementView"}
            or view.get("role") != "AXGroup"
        ):
            raise ValueError(
                f"native {label} observation is not bound to the exact mapper and Set"
            )
        if label == "before" and focused.get("same_mapper_cf_equal") is not True:
            raise ValueError(
                "native pre-gesture focused window is not CFEqual to the mapper"
            )
        owner = observation.get("focused_element_owner")
        if not isinstance(owner, dict) or (
            label == "before" and owner.get("same_mapper_cf_equal") is not True
        ):
            raise ValueError(
                f"native {label} focused element owner is not CFEqual to the mapper"
            )
    if isinstance(after, dict):
        mapper_preserved = value["mapper_preserved_cf_equal"]
        focus_preserved = mapper_preserved and all(
            row["focused_window"].get("same_mapper_cf_equal") is True
            and row["focused_element_owner"].get("same_mapper_cf_equal") is True
            for row in (before, after)
        )
        if value.get("focus_preserved") is not focus_preserved:
            raise ValueError(
                "native Tab receipt focus_preserved flag contradicts recorded focus identities"
            )
        if value.get("mapper_preserved") is not mapper_preserved:
            raise ValueError(
                "native Tab receipt mapper_preserved flag contradicts recorded mapper identities"
            )
        expected_status = (
            "paired" if focus_preserved and mapper_preserved else "focus_changed"
        )
        if value.get("status") != expected_status:
            raise ValueError(
                "native Tab receipt status contradicts recorded focus/mapper identities"
            )
    if value.get("status") == "paired" and (
        value.get("read_only_observation") is not True
        or tab.get("down_posted") is not True
        or tab.get("up_posted") is not True
        or value.get("focus_preserved") is not True
        or value.get("mapper_preserved") is not True
    ):
        raise ValueError(
            "native paired receipt does not prove one complete Tab with stable focus"
        )
    if isinstance(after, dict):
        expected_switch = before["main_view"].get("identifier") != after[
            "main_view"
        ].get("identifier")
        if value.get("view_switched") is not expected_switch:
            raise ValueError(
                "native paired receipt misreports the observed main-view change"
            )
    return value


def validate_launcher_receipt(
    value: object,
    *,
    pid: int,
    set_url: str,
    expected_set_sha256: str,
    process_launch_date: str,
) -> dict:
    """Keep the one attempted AXPress bound to its exact target and Live Set."""
    expected_url = _file_url(set_url)
    expected_hash = _expected_sha256(expected_set_sha256)
    if (
        not isinstance(value, dict)
        or value.get("format") != FORMAT
        or value.get("status") not in {"launched", "outcome_unknown"}
        or value.get("read_only") is not False
        or value.get("dispatch_count") != 1
        or value.get("action") != "AXPress"
        or value.get("set_url") != expected_url
        or value.get("set_sha256") != expected_hash
        or not isinstance(value.get("target_process"), dict)
        or value.get("target_process", {}).get("pid") != pid
        or value.get("target_process", {}).get("bundle_identifier") != LIVE_BUNDLE_ID
        or not isinstance(value.get("target_process", {}).get("launch_date"), str)
        or not value.get("target_process", {}).get("launch_date")
        or value.get("target_process", {}).get("launch_date") != process_launch_date
    ):
        raise ValueError(
            "native launch receipt does not bind one AXPress to the requested Live Set"
        )
    target = value.get("target")
    if (
        not isinstance(target, dict)
        or target.get("role") != CONTROL_ROLE
        or target.get("description") != CONTROL_DESCRIPTION
    ):
        raise ValueError(
            "native launch receipt does not identify the named mapper checkbox"
        )
    if value.get("status") == "launched":
        mapper = value.get("mapper_window")
        if (
            not isinstance(mapper, dict)
            or mapper.get("title") != "[tr1000_expression_editor]"
        ):
            raise ValueError(
                "native launch receipt does not identify the unique exact-title mapper window"
            )
    return value


def tab_pins_from_launcher_receipt(value: object) -> dict:
    """Extract Tab caller pins from one successful, exact v2 launch receipt."""
    if not isinstance(value, dict) or value.get("status") != "launched":
        raise ValueError("Tab requires a successful v2 launcher receipt")
    target_process = value.get("target_process")
    mapper = value.get("mapper_window")
    if not isinstance(target_process, dict) or not isinstance(mapper, dict):
        raise TypeError("launcher receipt lacks process or mapper identity")
    pid = target_process.get("pid")
    launch_date = target_process.get("launch_date")
    set_url = _file_url(value.get("set_url"))
    set_sha256 = _expected_sha256(value.get("set_sha256"))
    if type(pid) is not int or not 1 <= pid <= 2_147_483_647:
        raise ValueError("launcher receipt has an invalid Live PID")
    if not isinstance(launch_date, str) or not launch_date:
        raise ValueError("launcher receipt lacks the exact Live process launch date")
    mapper_title = mapper.get("title")
    if mapper_title != "[tr1000_expression_editor]":
        raise ValueError("launcher receipt lacks the exact mapper title")
    validate_launcher_receipt(
        value,
        pid=pid,
        set_url=set_url,
        expected_set_sha256=set_sha256,
        process_launch_date=launch_date,
    )
    return {
        "pid": pid,
        "set_url": set_url,
        "set_sha256": set_sha256,
        "mapper_window_title": mapper_title,
        "process_launch_date": launch_date,
    }


def read_launcher_receipt(path: Path) -> dict:
    """Read and validate the v2 launch receipt used to carry Tab caller pins."""
    if not isinstance(path, Path):
        raise TypeError("launcher receipt path must be a pathlib Path")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"cannot read launcher receipt: {error}") from error
    try:
        return tab_pins_from_launcher_receipt(value)
    except TypeError as error:
        raise ValueError(f"invalid launcher receipt: {error}") from error


def launch_mapper(
    pid: int,
    *,
    set_url: str,
    expected_set_sha256: str,
    device_title: str,
    execute: bool = False,
) -> dict:
    """Preflight the exact Set/device/control, then optionally press once."""
    if type(pid) is not int or not 1 <= pid <= 2_147_483_647:
        raise ValueError("PID must be a positive 32-bit integer")
    expected_hash = _expected_sha256(expected_set_sha256)
    observed = snapshot(pid, max_elements=MAX_ELEMENTS, max_depth=MAX_DEPTH)
    target = resolve_launcher_target(
        observed, pid=pid, set_url=set_url, device_title=device_title
    )
    process_launch_date = _process_launch_date(observed, pid)
    if not execute:
        return {
            "format": FORMAT,
            "status": "preflight_ready",
            "read_only": True,
            "target": target,
            "set_sha256": expected_hash,
            "target_process": {
                "pid": pid,
                "bundle_identifier": LIVE_BUNDLE_ID,
                "launch_date": process_launch_date,
            },
            "dispatch_count": 0,
        }
    report = _run_native(
        [
            "launch",
            "--pid",
            str(pid),
            "--set-url",
            set_url,
            "--set-sha256",
            expected_set_sha256,
            "--process-launch-date",
            process_launch_date,
            "--device-title",
            device_title,
            "--execute",
        ]
    )
    report["preflight_target"] = target
    report["set_sha256"] = expected_hash
    return validate_launcher_receipt(
        report,
        pid=pid,
        set_url=set_url,
        expected_set_sha256=expected_hash,
        process_launch_date=process_launch_date,
    )


def observe_tab(
    pid: int,
    *,
    set_url: str,
    expected_set_sha256: str,
    mapper_window_title: str,
    process_launch_date: str,
    execute: bool = False,
) -> dict:
    """Observe passive Set view IDs around one Tab without activating Live."""
    if type(pid) is not int or not 1 <= pid <= 2_147_483_647:
        raise ValueError("PID must be a positive 32-bit integer")
    if (
        not isinstance(mapper_window_title, str)
        or mapper_window_title != "[tr1000_expression_editor]"
    ):
        raise ValueError("floating mapper title must be the exact launcher title")
    if not isinstance(process_launch_date, str) or not process_launch_date:
        raise ValueError("exact Live process launch date is required")
    _file_url(set_url)
    expected_hash = _expected_sha256(expected_set_sha256)
    if not execute:
        return {
            "format": FORMAT,
            "status": "preflight_only",
            "read_only": True,
            "pid": pid,
            "set_url": set_url,
            "set_sha256": expected_hash,
            "mapper_window_title": mapper_window_title,
            "process_launch_date": process_launch_date,
            "tab_dispatch_count": 0,
        }
    receipt = _run_native(
        [
            "observe-tab",
            "--pid",
            str(pid),
            "--set-url",
            set_url,
            "--set-sha256",
            expected_set_sha256,
            "--process-launch-date",
            process_launch_date,
            "--mapper-window-title",
            mapper_window_title,
            "--execute",
        ]
    )
    receipt["set_sha256"] = expected_hash
    return validate_tab_receipt(
        receipt,
        pid=pid,
        set_url=set_url,
        expected_set_sha256=expected_hash,
        mapper_window_title=mapper_window_title,
        process_launch_date=process_launch_date,
    )
