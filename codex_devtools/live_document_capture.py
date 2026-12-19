"""Read-only capture bundle for one exact saved Live Beta Set."""

from __future__ import annotations

import hashlib
import json
import math
import os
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


def _metadata(snapshot: dict[str, Any], *, pid: int) -> dict[str, Any]:
    target = snapshot.get("target")
    if not isinstance(target, dict):
        raise TypeError("AX process identity is missing")
    if (
        target.get("bundle_identifier") != _BUNDLE_ID
        or target.get("bundle_path") != str(BETA_APP)
        or target.get("executable_path") != str(BETA_EXEC)
        or target.get("pid") != pid
        or target.get("frontmost") is not True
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
    expected_generation_ms = int(
        _utc_datetime(launch, field="process launch identity").timestamp() * 1_000
    )
    if metadata["generation"] // 1_000 != expected_generation_ms:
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
