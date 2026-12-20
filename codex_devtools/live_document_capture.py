"""Read-only capture bundle for one exact saved Live Beta Set."""

from __future__ import annotations

import hashlib
import json
import math
import os
import plistlib
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import ax_snapshot, live_transport_control
from .live_track_route import _utc_datetime, _validate_snapshot, _validate_transport
from .window_capture import FORMAT as WINDOW_CAPTURE_FORMAT
from .window_capture import _png_dimensions, capture_window

BETA_APP = Path("/Applications/Ableton Live 12 Beta.app")
BETA_EXEC = BETA_APP / "Contents/MacOS/Live"
_BUNDLE_ID = "com.ableton.live"
_MAX_OBSERVATION_SECONDS = 45.0
_TIMESTAMP_TOLERANCE_SECONDS = 0.001


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _valid_bounds(value: object) -> dict[str, float]:
    if not isinstance(value, dict):
        raise TypeError("window bounds are missing")
    result: dict[str, float] = {}
    for key in ("x", "y", "width", "height"):
        number = value.get(key)
        if (
            isinstance(number, bool)
            or not isinstance(number, (int, float))
            or not math.isfinite(number)
        ):
            raise ValueError("window bounds are malformed")
        result[key] = float(number)
    if result["width"] <= 0 or result["height"] <= 0:
        raise ValueError("window bounds have no area")
    return result


def _metadata(
    snapshot: dict[str, Any], *, pid: int, require_frontmost: bool = True
) -> dict[str, Any]:
    target = snapshot.get("target")
    if not isinstance(target, dict):
        raise TypeError("AX process identity is missing")
    if (
        target.get("bundle_identifier") != _BUNDLE_ID
        or target.get("bundle_path") != str(BETA_APP)
        or target.get("executable_path") != str(BETA_EXEC)
        or target.get("pid") != pid
        or (require_frontmost and target.get("frontmost") is not True)
    ):
        raise ValueError("exact foreground Live Beta identity did not verify")
    generation = target.get("process_generation")
    if type(generation) is not int or generation <= 0:
        raise ValueError("precise Live process generation is missing")
    window_id = target.get("window_id")
    if type(window_id) is not int or window_id <= 0:
        raise ValueError("exact visible CG window ID is missing")
    return {
        "generation": generation,
        "window_id": window_id,
        "bounds": _valid_bounds(target.get("window_bounds")),
    }


def _observe(pid: int, set_path: Path) -> dict[str, Any]:
    start_ns = time.monotonic_ns()
    ax_wall_start = datetime.now(UTC)
    ax = ax_snapshot.snapshot(
        pid,
        window_title=set_path.stem,
        max_elements=2048,
        max_depth=32,
        capture_metadata=True,
    )
    metadata = _metadata(ax, pid=pid)
    ax_end = time.monotonic_ns()
    ax_wall_end = datetime.now(UTC)
    transport_start = time.monotonic_ns()
    transport = live_transport_control.run_live_transport(
        pid,
        expected_bundle_id=_BUNDLE_ID,
        set_path=set_path,
        action=None,
        execute=False,
    )
    end_ns = time.monotonic_ns()
    wall_end = datetime.now(UTC)
    if (end_ns - start_ns) / 1e9 > _MAX_OBSERVATION_SECONDS:
        raise ValueError("bounded identity observation exceeded its deadline")
    flags = transport.get("transport") if isinstance(transport, dict) else None
    if not isinstance(flags, dict) or any(
        type(flags.get(k)) is not int or flags[k] != 0
        for k in ("play", "link", "arrangement_record", "session_record")
    ):
        raise ValueError("transport stopped flags must be integer zeros")
    title = _validate_transport(
        transport, pid=pid, bundle_id=_BUNDLE_ID, set_url=set_path.as_uri()
    )
    observed = _utc_datetime(
        ax.get("observed_at_utc"), field="AX observation timestamp"
    )
    if (observed - ax_wall_start).total_seconds() < -_TIMESTAMP_TOLERANCE_SECONDS or (
        observed - ax_wall_end
    ).total_seconds() > _TIMESTAMP_TOLERANCE_SECONDS:
        raise ValueError(
            "AX observation timestamp falls outside its bounded call interval"
        )
    launch, identity, window, _ = _validate_snapshot(
        ax,
        pid=pid,
        bundle_id=_BUNDLE_ID,
        set_path=set_path,
        window_title=title,
        now=wall_end,
        max_age_seconds=_MAX_OBSERVATION_SECONDS,
    )
    if ax.get("bounds", {}).get("children_unverified") is not False:
        raise ValueError("AX tree contains unverified children")
    focus = ax.get("focus_comparison")
    if not isinstance(focus, dict) or any(
        not isinstance(focus.get(key), dict)
        or focus[key].get("state") != "present"
        or focus[key].get("relation_to_selected_window") != "equal"
        for key in ("app_focused_window", "focused_ui_element_ax_window")
    ):
        raise ValueError(
            "frontmost AX focus and focused-element owner must match selected window"
        )
    if focus.get("selected_window") != {"index": window.get("index"), "title": title}:
        raise ValueError("focus comparison does not name the exact selected AX window")
    launch_date = _utc_datetime(launch, field="process launch identity")
    if not _launch_matches_generation(launch_date, metadata["generation"]):
        raise ValueError("precise process generation does not match launch date")
    # Keep observation intervals in the receipt for audit and freshness checks.
    interval = {
        "start_monotonic_ns": start_ns,
        "ax_end_monotonic_ns": ax_end,
        "transport_start_monotonic_ns": transport_start,
        "end_monotonic_ns": end_ns,
        "ax_start_utc": ax_wall_start.isoformat(),
        "ax_end_utc": ax_wall_end.isoformat(),
    }
    return {
        "ax": ax,
        "transport": transport,
        "title": title,
        "launch_date": launch,
        "window_identity": identity,
        "window": window,
        "metadata": metadata,
        "interval": interval,
    }


def _write_exclusive(directory: Path, name: str, data: bytes) -> dict[str, Any]:
    path = directory / name
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    return {"path": name, "bytes": len(data), "sha256": _sha256(data)}


def capture(pid: int, set_file: Path, output: Path) -> dict[str, Any]:
    """Observe, capture, and write one exact Beta Set bundle without UI actions."""
    requested_set = set_file.expanduser()
    if not requested_set.is_absolute():
        raise ValueError("--set must be an absolute path")
    set_path = requested_set.resolve(strict=True)
    if not set_path.is_file() or set_path.suffix.lower() != ".als":
        raise ValueError("--set must name an existing .als file")
    destination = output.expanduser().absolute()
    if (
        destination.exists()
        or destination.is_symlink()
        or not destination.parent.is_dir()
    ):
        raise ValueError("--out must be a new directory under an existing parent")
    set_before = set_path.read_bytes()
    started = time.monotonic_ns()
    before = _observe(pid, set_path)
    with tempfile.TemporaryDirectory(
        prefix=".live-document-capture-", dir=destination.parent
    ) as temp_dir:
        png_path = Path(temp_dir) / "capture.png"
        capture_started = time.monotonic_ns()
        png_receipt = capture_window(pid, before["title"], png_path)
        capture_finished = time.monotonic_ns()
        png_path = png_path.resolve(strict=True)
        pixel_width, pixel_height, png_bytes = _png_dimensions(png_path)
    after = _observe(pid, set_path)
    set_after = set_path.read_bytes()
    if _sha256(set_before) != _sha256(set_after):
        raise ValueError("saved Set changed during capture")
    if (
        before["title"],
        before["launch_date"],
        before["window_identity"],
        before["metadata"],
    ) != (
        after["title"],
        after["launch_date"],
        after["window_identity"],
        after["metadata"],
    ):
        raise ValueError(
            "process or exact AX/CG window identity changed during capture"
        )
    target = png_receipt.get("target")
    if (
        png_receipt.get("format") != WINDOW_CAPTURE_FORMAT
        or png_receipt.get("status") != "captured"
        or png_receipt.get("read_only") is not True
        or png_receipt.get("output") != str(png_path)
        or not isinstance(target, dict)
        or target.get("pid") != pid
        or target.get("title") != before["title"]
        or target.get("window_id") != before["metadata"]["window_id"]
        or _valid_bounds(target.get("bounds")) != before["metadata"]["bounds"]
    ):
        raise ValueError(
            "PNG receipt does not match exact before/after AX and CG identity"
        )
    if _sha256(png_bytes) != png_receipt.get("png_sha256"):
        raise ValueError("PNG bytes do not match capture receipt hash")
    if png_receipt.get("png_bytes") != len(png_bytes):
        raise ValueError("PNG size does not match capture receipt")
    if (
        png_receipt.get("pixel_width") != pixel_width
        or png_receipt.get("pixel_height") != pixel_height
    ):
        raise ValueError("PNG dimensions do not match capture receipt")
    if (
        capture_finished - capture_started > _MAX_OBSERVATION_SECONDS * 1e9
        or time.monotonic_ns() - started > _MAX_OBSERVATION_SECONDS * 1e9
    ):
        raise ValueError("capture bundle exceeded its monotonic deadline")

    destination.mkdir(mode=0o700)
    members: dict[str, dict[str, Any]] = {}
    for name, value in (
        ("ax-before.json", before["ax"]),
        ("transport-before.json", before["transport"]),
        ("ax-after.json", after["ax"]),
        ("transport-after.json", after["transport"]),
        ("capture-receipt.json", png_receipt),
    ):
        members[name] = _write_exclusive(
            destination,
            name,
            (json.dumps(value, indent=2, sort_keys=True) + "\n").encode(),
        )
    members["capture.png"] = _write_exclusive(destination, "capture.png", png_bytes)
    manifest = {
        "format": "codex-devtools-live-document-capture-v1",
        "status": "captured",
        "read_only": True,
        "pid": pid,
        "bundle_path": str(BETA_APP),
        "executable_path": str(BETA_EXEC),
        "process_generation": before["metadata"]["generation"],
        "launch_date": before["launch_date"],
        "set_path": str(set_path),
        "set_sha256": _sha256(set_after),
        "window_title": before["title"],
        "ax_window_identity": before["window_identity"],
        "ax_window_identity_semantics": "AX CFHash identity sampled in each bounded AX observation",
        "focus_comparison": before["ax"].get("focus_comparison"),
        "window_id": before["metadata"]["window_id"],
        "window_id_semantics": "CoreGraphics window number matched from a visible layer-0 window by PID, title, and AX frame",
        "window_bounds_points": before["metadata"]["bounds"],
        "window_bounds_semantics": "AX frame in screen points checked against the PNG capture receipt bounds",
        "png_sha256": members["capture.png"]["sha256"],
        "png_pixel_dimensions": [
            png_receipt.get("pixel_width"),
            png_receipt.get("pixel_height"),
        ],
        "capture_interval_monotonic_ns": [capture_started, capture_finished],
        "before_observation_interval": before["interval"],
        "after_observation_interval": after["interval"],
        "members": members,
        "limits": [
            "observations do not establish placement, selection, authorization, visual state, occlusion, or editor association",
            "identity and state are sequential samples and do not establish uninterrupted identity/state between observations",
            "45 seconds is an observation acceptance bound, not a native action timeout",
        ],
    }
    encoded = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    _write_exclusive(destination, "manifest.json", encoded)
    return manifest


def _strict_snapshot(
    snapshot: object,
    *,
    pid: int,
    title: str | None,
    started: datetime,
    finished: datetime,
    complete: bool,
) -> dict[str, Any]:
    if (
        not isinstance(snapshot, dict)
        or snapshot.get("format") != "codex-devtools-ax-snapshot-v1"
        or snapshot.get("status") != "observed"
        or snapshot.get("read_only") is not True
    ):
        raise ValueError("editor observation returned an unexpected AX snapshot")
    target = snapshot.get("target")
    bounds = snapshot.get("bounds")
    if (
        not isinstance(target, dict)
        or target.get("pid") != pid
        or target.get("bundle_identifier") != _BUNDLE_ID
    ):
        raise ValueError("editor observation AX process identity mismatch")
    if (
        not isinstance(bounds, dict)
        or bounds.get("windows_truncated") is not False
        or bounds.get("truncated") is not False
        or bounds.get("children_unverified") is not False
    ):
        raise ValueError("editor observation AX tree is truncated or unverified")
    if title is not None and bounds.get("window_title_filter") != title:
        raise ValueError("editor observation exact title filter mismatch")
    if title is None and bounds.get("window_title_filter") is not None:
        raise ValueError("editor observation broad AX inventory was filtered")
    observed = _utc_datetime(
        snapshot.get("observed_at_utc"), field="AX observation timestamp"
    )
    if (observed - started).total_seconds() < -_TIMESTAMP_TOLERANCE_SECONDS or (
        observed - finished
    ).total_seconds() > _TIMESTAMP_TOLERANCE_SECONDS:
        raise ValueError(
            "editor observation AX timestamp falls outside its call interval"
        )
    windows = snapshot.get("windows")
    trees = snapshot.get("trees")
    if not isinstance(windows, list) or not isinstance(trees, list):
        raise TypeError("editor observation windows or AX trees are missing")
    if (
        bounds.get("windows_observed") != len(windows)
        or type(bounds.get("window_count")) is not int
        or bounds.get("window_count") < len(windows)
        or (complete and bounds.get("window_count") != len(windows))
        or (complete and len(trees) != len(windows))
    ):
        raise ValueError("editor observation AX window/tree coverage is incomplete")
    if title is not None and len(trees) != 1:
        raise ValueError(
            "exact-title AX observation must contain one complete window tree"
        )
    if complete and bounds.get("windows_truncated") is not False:
        raise ValueError("editor observation AX window inventory is truncated")
    tree_indices: set[int] = set()
    for tree in trees:
        if not isinstance(tree, dict):
            raise TypeError("editor observation AX tree is malformed")
        window_index = tree.get("window_index")
        elements = tree.get("elements")
        if type(window_index) is not int or not 0 <= window_index < len(windows):
            raise ValueError("editor observation AX tree has an invalid window index")
        if window_index in tree_indices:
            raise ValueError("editor observation AX tree window index is duplicated")
        tree_indices.add(window_index)
        if not isinstance(elements, list) or not elements:
            raise TypeError("editor observation AX tree is malformed")
        seen: set[int] = set()
        for position, element in enumerate(elements):
            if not isinstance(element, dict):
                raise TypeError("editor observation AX element is malformed")
            index, depth, role = (
                element.get("index"),
                element.get("depth"),
                element.get("role"),
            )
            if (
                type(index) is not int
                or type(depth) is not int
                or index in seen
                or depth < 0
                or not isinstance(role, str)
                or not role
                or role == "AXUnknown"
                or element.get("identity") in (None, "")
            ):
                raise ValueError(
                    "editor observation AX element identity or role is unknown"
                )
            seen.add(index)
            if position == 0 and (
                depth != 0 or "parent_index" in element or role != "AXWindow"
            ):
                raise ValueError(
                    "editor observation AX tree root does not match its window"
                )
            if role in {"AXSheet", "AXDialog", "AXSystemDialog"} or element.get(
                "subrole"
            ) in {
                "AXDialog",
                "AXSystemDialog",
            }:
                raise ValueError("editor observation refuses a modal sheet or dialog")
        record = windows[window_index]
        root = elements[0]
        if (
            not isinstance(record, dict)
            or not isinstance(record.get("identity"), str)
            or record.get("identity") != root.get("identity")
            or record.get("title") != root.get("title")
            or (title is not None and record.get("title") != title)
        ):
            raise ValueError(
                "editor observation AX tree root does not match its window record"
            )
    return snapshot


def _snapshot_call(
    pid: int,
    title: str | None,
    *,
    metadata: bool,
    complete: bool,
    expected_live_beta_generation: int,
):
    started = datetime.now(UTC)
    result = ax_snapshot.snapshot(
        pid,
        window_title=title,
        max_elements=2048,
        max_depth=32,
        capture_metadata=metadata,
        expected_live_beta_generation=expected_live_beta_generation,
    )
    finished = datetime.now(UTC)
    return _strict_snapshot(
        result,
        pid=pid,
        title=title,
        started=started,
        finished=finished,
        complete=complete,
    )


def _same_window(left: object, right: object) -> bool:
    return (
        isinstance(left, dict)
        and isinstance(right, dict)
        and all(
            left.get(key) == right.get(key)
            for key in ("index", "identity", "title", "document")
        )
    )


def _window_document(record: dict[str, Any], *, label: str) -> str:
    truncated = record.get("truncated_attributes", [])
    errors = record.get("attribute_errors", {})
    if (
        "document" in truncated
        or (isinstance(errors, dict) and "document" in errors)
        or "document_error" in record
    ):
        raise ValueError(f"{label} AXDocument is truncated or unreadable")
    document = record.get("document")
    if not isinstance(document, str) or not document:
        raise ValueError(f"{label} AXDocument is missing or unreadable")
    return document


def _launch_milliseconds(value: datetime) -> int:
    delta = value - datetime(1970, 1, 1, tzinfo=UTC)
    return delta.days * 86_400_000 + delta.seconds * 1_000 + delta.microseconds // 1_000


def _generation_milliseconds(generation: int) -> int:
    return (generation + 500) // 1_000


def _launch_matches_generation(launch_date: datetime, generation: int) -> bool:
    # AX launch dates already carry the formatter's millisecond rounding. Keep
    # their serialized millisecond exact while rounding only the precise pin.
    return launch_date.microsecond % 1_000 == 0 and _launch_milliseconds(
        launch_date
    ) == _generation_milliseconds(generation)


def _editor_sample(
    pid: int, set_path: Path, editor_title: str, expected_generation: int
) -> dict[str, Any]:
    # The filtered editor observation verifies exact Beta process identity before
    # any broad AX inventory is requested. Filtered Set/editor records are then
    # compared with the complete inventory to bind independent AXDocument reads.
    editor_ax = _snapshot_call(
        pid,
        editor_title,
        metadata=True,
        complete=False,
        expected_live_beta_generation=expected_generation,
    )
    metadata = _metadata(editor_ax, pid=pid, require_frontmost=False)
    if metadata["generation"] != expected_generation:
        raise ValueError("exact Live process generation differs from expected pin")
    launch_date = _utc_datetime(
        editor_ax["target"].get("launch_date"), field="process launch identity"
    )
    if not _launch_matches_generation(launch_date, expected_generation):
        raise ValueError(
            "Live process launch date differs from expected generation at AX precision"
        )
    set_ax = _snapshot_call(
        pid,
        set_path.stem,
        metadata=False,
        complete=False,
        expected_live_beta_generation=expected_generation,
    )
    app_ax = _snapshot_call(
        pid,
        None,
        metadata=False,
        complete=True,
        expected_live_beta_generation=expected_generation,
    )
    for sample in (set_ax, app_ax):
        if (
            sample["target"].get("pid") != pid
            or sample["target"].get("bundle_identifier") != _BUNDLE_ID
        ):
            raise ValueError("Live process identity changed between AX samples")
        sample_launch = _utc_datetime(
            sample["target"].get("launch_date"), field="process launch identity"
        )
        if sample_launch != launch_date:
            raise ValueError(
                "Live process launch generation changed between AX samples"
            )
    set_url = set_path.as_uri()
    app_windows = app_ax["windows"]
    set_filtered = [
        item
        for item in set_ax["windows"]
        if isinstance(item, dict) and item.get("title") == set_path.stem
    ]
    set_matches = [
        item
        for item in app_windows
        if isinstance(item, dict) and item.get("title") == set_path.stem
    ]
    if len(set_filtered) != 1 or len(set_matches) != 1:
        raise ValueError("exact saved Set title matched zero or multiple windows")
    if (
        not _same_window(set_filtered[0], set_matches[0])
        or _window_document(set_filtered[0], label="filtered saved Set") != set_url
        or _window_document(set_matches[0], label="app-wide saved Set") != set_url
    ):
        raise ValueError("filtered and app-wide saved Set AX identity/document differ")
    editor_filtered = [
        item
        for item in editor_ax["windows"]
        if isinstance(item, dict) and item.get("title") == editor_title
    ]
    editor_matches = [
        item
        for item in app_windows
        if isinstance(item, dict) and item.get("title") == editor_title
    ]
    if len(editor_filtered) != 1 or len(editor_matches) != 1:
        raise ValueError("exact editor title matched zero or multiple AX windows")
    if not _same_window(editor_filtered[0], editor_matches[0]):
        raise ValueError("filtered and app-wide editor AX identity/document differ")
    editor_document = _window_document(editor_filtered[0], label="editor")
    if _window_document(editor_matches[0], label="app-wide editor") != editor_document:
        raise ValueError("filtered and app-wide editor AXDocument differs")
    selected_trees = editor_ax["trees"]
    if len(selected_trees) != 1:
        raise ValueError("exact editor AX tree is missing or ambiguous")
    selected_elements = selected_trees[0].get("elements")
    if not isinstance(selected_elements, list) or not selected_elements:
        raise ValueError("exact editor AX tree is empty")
    return {
        "app_ax": app_ax,
        "editor_ax": editor_ax,
        "set_ax": set_ax,
        "set_window_identity": set_matches[0]["identity"],
        "editor_window_identity": editor_matches[0]["identity"],
        "editor_document": editor_document,
        "metadata": metadata,
        "launch_date": launch_date.isoformat(timespec="microseconds").replace(
            "+00:00", "Z"
        ),
    }


def _live_build() -> tuple[str, str]:
    path = BETA_APP / "Contents" / "Info.plist"
    try:
        with path.open("rb") as stream:
            info = plistlib.load(stream)
    except (OSError, plistlib.InvalidFileException) as error:
        raise ValueError(
            "exact Live Beta bundle build metadata is unavailable"
        ) from error
    version, build = info.get("CFBundleShortVersionString"), info.get("CFBundleVersion")
    if (
        not isinstance(version, str)
        or not version
        or not isinstance(build, str)
        or not build
    ):
        raise ValueError("exact Live Beta bundle version/build is unavailable")
    return version, build


def capture_editor(
    pid: int,
    set_file: Path,
    editor_title: str,
    output: Path,
    *,
    expected_generation: int,
    expected_set_sha256: str,
    expected_live_version: str,
    expected_live_build: str,
) -> dict[str, Any]:
    if (
        not editor_title
        or editor_title == set_file.stem
        or len(editor_title.encode("utf-8")) > 256
    ):
        raise ValueError(
            "editor title must be a distinct exact title of at most 256 UTF-8 bytes"
        )
    if type(expected_generation) is not int or expected_generation <= 0:
        raise ValueError("expected process generation must be a positive integer")
    if (
        not isinstance(expected_set_sha256, str)
        or len(expected_set_sha256) != 64
        or any(c not in "0123456789abcdef" for c in expected_set_sha256)
    ):
        raise ValueError("expected Set SHA-256 must be lowercase hexadecimal")
    if not expected_live_version or not expected_live_build:
        raise ValueError("expected Live version and build are required")
    live_version, live_build = _live_build()
    if (live_version, live_build) != (expected_live_version, expected_live_build):
        raise ValueError("exact Live Beta version/build differs from expected pin")
    requested_set = set_file.expanduser()
    if not requested_set.is_absolute():
        raise ValueError("--set must be an absolute path")
    set_path = requested_set.resolve(strict=True)
    if not set_path.is_file() or set_path.suffix.lower() != ".als":
        raise ValueError("--set must name an existing .als file")
    destination = output.expanduser().absolute()
    if (
        destination.exists()
        or destination.is_symlink()
        or not destination.parent.is_dir()
    ):
        raise ValueError("--out must be a new directory under an existing parent")
    set_before = set_path.read_bytes()
    if _sha256(set_before) != expected_set_sha256:
        raise ValueError("saved Set bytes differ from expected pin")
    started = time.monotonic_ns()
    ax_start = datetime.now(UTC)
    before = _editor_sample(pid, set_path, editor_title, expected_generation)
    if before["metadata"]["generation"] != expected_generation:
        raise ValueError("exact Live process generation differs from expected pin")
    after = _editor_sample(pid, set_path, editor_title, expected_generation)
    set_after = set_path.read_bytes()
    if _sha256(set_after) != expected_set_sha256 or set_after != set_before:
        raise ValueError(
            "saved Set changed or no longer matches expected pin during editor capture"
        )
    for key in (
        "set_window_identity",
        "editor_window_identity",
        "editor_document",
        "launch_date",
        "metadata",
    ):
        if before[key] != after[key]:
            raise ValueError(
                "process or exact Set/editor window identity changed during capture"
            )
    if after["metadata"]["generation"] != expected_generation:
        raise ValueError("exact Live process generation changed during editor capture")
    if _live_build() != (expected_live_version, expected_live_build):
        raise ValueError("exact Live Beta version/build changed during editor capture")
    if (datetime.now(UTC) - ax_start).total_seconds() > _MAX_OBSERVATION_SECONDS or (
        time.monotonic_ns() - started
    ) > _MAX_OBSERVATION_SECONDS * 1e9:
        raise ValueError("editor observation exceeded its bounded freshness interval")
    destination.mkdir(mode=0o700)
    members: dict[str, dict[str, Any]] = {}
    for name, value in (
        ("app-ax-before.json", before["app_ax"]),
        ("set-ax-before.json", before["set_ax"]),
        ("editor-ax-before.json", before["editor_ax"]),
        ("app-ax-after.json", after["app_ax"]),
        ("set-ax-after.json", after["set_ax"]),
        ("editor-ax-after.json", after["editor_ax"]),
    ):
        members[name] = _write_exclusive(
            destination,
            name,
            (json.dumps(value, indent=2, sort_keys=True) + "\n").encode(),
        )
    manifest = {
        "format": "codex-devtools-live-editor-observation-v1",
        "status": "observed",
        "read_only": True,
        "pid": pid,
        "bundle_path": str(BETA_APP),
        "executable_path": str(BETA_EXEC),
        "process_generation": expected_generation,
        "live_version": live_version,
        "live_build": live_build,
        "set_path": str(set_path),
        "set_sha256": expected_set_sha256,
        "set_ax_window_identity": before["set_window_identity"],
        "editor_title": editor_title,
        "editor_ax_window_identity": before["editor_window_identity"],
        "editor_window_id": before["metadata"]["window_id"],
        "editor_window_bounds_points": before["metadata"]["bounds"],
        "visibility": "visible layer-0 CG window observed",
        "occlusion": "not assessed",
        "track_association": "not observed or inferred",
        "members": members,
        "elapsed_ms": (time.monotonic_ns() - started) / 1e6,
    }
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    manifest_path = destination / "manifest.json"
    descriptor = os.open(manifest_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(manifest_bytes)
        stream.flush()
        os.fsync(stream.fileno())
    return manifest
