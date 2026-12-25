"""Capture a PNG from one exact, currently visible macOS window."""

from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import subprocess
import tempfile
from pathlib import Path
from typing import Any

FORMAT = "codex-devtools-window-capture-v1"
MAX_TITLE_BYTES = 512


def _valid_bounds(bounds: object) -> bool:
    return (
        isinstance(bounds, dict)
        and all(
            isinstance(bounds.get(key), (int, float))
            and not isinstance(bounds.get(key), bool)
            and math.isfinite(bounds[key])
            for key in ("x", "y", "width", "height")
        )
        and bounds["width"] > 0
        and bounds["height"] > 0
    )


def select_window(
    windows: list[dict[str, Any]], pid: int, title: str
) -> dict[str, Any]:
    """Require one visible, ordinary window owned by PID with an exact title."""
    matches = []
    for window in windows:
        if not isinstance(window, dict):
            continue
        bounds = window.get("bounds")
        if not isinstance(bounds, dict):
            continue
        if (
            type(window.get("owner_pid")) is int
            and window["owner_pid"] == pid
            and type(window.get("layer")) is int
            and window["layer"] == 0
            and window.get("title") == title
            and window.get("visible") is True
            and type(window.get("window_id")) is int
            and window["window_id"] > 0
            and isinstance(window.get("owner_name"), str)
            and bool(window["owner_name"].strip())
            and _valid_bounds(bounds)
        ):
            matches.append(window)
    if len(matches) != 1:
        raise ValueError(
            f"exact visible PID/title window matched {len(matches)} windows; expected one"
        )
    return matches[0]


def _native(args: list[str], *, timeout: float = 30) -> dict[str, Any]:
    script = Path(__file__).with_name("window_capture.swift")
    try:
        result = subprocess.run(
            ["/usr/bin/swift", str(script), *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(f"native window capture helper failed: {error}") from error
    if result.returncode:
        message = result.stderr.strip()[-2000:]
        raise ValueError(
            message or f"native window capture helper exited {result.returncode}"
        )
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise ValueError(
            "native window capture helper returned invalid JSON"
        ) from error
    if not isinstance(report, dict):
        raise ValueError(  # noqa: TRY004 -- the CLI normalizes tool failures to exit code 2
            "native window capture helper returned an unexpected report"
        )
    return report


def _destination(path: Path) -> Path:
    requested = path.expanduser()
    if requested.is_symlink():
        raise ValueError("PNG output path must not be a symlink")
    destination = requested.resolve(strict=False)
    if destination.exists():
        raise ValueError("PNG output path already exists")
    if not destination.parent.is_dir():
        raise ValueError("PNG output parent must be an existing directory")
    return destination


def _png_dimensions(path: Path) -> tuple[int, int, bytes]:
    payload = path.read_bytes()
    if (
        len(payload) < 24
        or payload[:8] != b"\x89PNG\r\n\x1a\n"
        or payload[12:16] != b"IHDR"
    ):
        raise ValueError("window capture did not produce a valid PNG header")
    width = int.from_bytes(payload[16:20], "big")
    height = int.from_bytes(payload[20:24], "big")
    if width <= 0 or height <= 0:
        raise ValueError("window capture PNG has invalid dimensions")
    return width, height, payload


def capture_window(pid: int, title: str, output: Path) -> dict[str, Any]:
    """Capture one exact visible window without activating or changing it."""
    if platform.system() != "Darwin":
        raise ValueError("exact window PNG capture requires macOS")
    if type(pid) is not int or not 1 <= pid <= 2_147_483_647:
        raise ValueError("PID must be a positive 32-bit integer")
    if (
        not isinstance(title, str)
        or not title
        or len(title.encode("utf-8")) > MAX_TITLE_BYTES
        or "\x00" in title
    ):
        raise ValueError(
            f"window title must contain 1 to {MAX_TITLE_BYTES} UTF-8 bytes"
        )

    destination = _destination(output)
    inventory = _native(["--list", "--pid", str(pid)])
    target = inventory.get("target")
    if (
        inventory.get("format") != "codex-devtools-window-inventory-v1"
        or inventory.get("status") != "observed"
        or not isinstance(target, dict)
        or type(target.get("pid")) is not int
        or target["pid"] != pid
        or not isinstance(inventory.get("windows"), list)
    ):
        raise ValueError("native window inventory was incomplete")
    if inventory.get("screen_recording_permission") is not True:
        raise ValueError(
            "Screen Recording permission is unavailable; no permission prompt was requested"
        )
    selected = select_window(inventory["windows"], pid, title)

    with tempfile.TemporaryDirectory(
        prefix=".codex-window-capture-", dir=destination.parent
    ) as temporary_directory:
        temporary_png = Path(temporary_directory) / "capture.png"
        receipt = _native(
            [
                "--capture",
                "--pid",
                str(pid),
                "--window-title",
                title,
                "--owner-name",
                selected["owner_name"],
                "--window-id",
                str(selected["window_id"]),
                "--out",
                str(temporary_png),
            ]
        )
        native_target = receipt.get("target")
        if (
            receipt.get("format") != "codex-devtools-window-capture-native-v1"
            or receipt.get("status") != "captured"
            or not isinstance(native_target, dict)
            or native_target.get("pid") != pid
            or native_target.get("window_id") != selected["window_id"]
            or native_target.get("title") != title
            or native_target.get("owner_name") != selected["owner_name"]
            or not _valid_bounds(native_target.get("bounds"))
            or receipt.get("output") != str(temporary_png)
        ):
            raise ValueError(
                "native window capture receipt did not match the selected window"
            )
        width, height, payload = _png_dimensions(temporary_png)
        try:
            os.link(temporary_png, destination)
        except FileExistsError as error:
            raise ValueError("PNG output path already exists") from error

    return {
        "format": FORMAT,
        "status": "captured",
        "read_only": True,
        "target": {
            "pid": pid,
            "owner_name": selected["owner_name"],
            "window_id": selected["window_id"],
            "title": title,
            # Geometry from the native capture-time selection, not the inventory.
            "bounds": native_target["bounds"],
        },
        "output": str(destination),
        "png_sha256": hashlib.sha256(payload).hexdigest(),
        "png_bytes": len(payload),
        "pixel_width": width,
        "pixel_height": height,
        "screen_recording_permission": "preflighted_without_prompt",
    }
