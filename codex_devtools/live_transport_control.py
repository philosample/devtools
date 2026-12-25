"""Inspect and explicitly bound the transport of one exact Live Set."""

from __future__ import annotations

import errno
import hashlib
import json
import math
import os
import platform
import shutil
import stat
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .live_midi_sync_control import (
    _replace_owned_json,
    _safe_new_path,
    _write_new_json,
    run_live_midi_sync,
)

FORMAT = "codex-devtools-live-transport-receipt-v1"
CLOCK_ID = "devtools.macos.dispatch-time.uptime-ns/v1"
ACTIVE_CHECKPOINT_FORMAT = "codex-devtools-live-transport-active-v1"
MIN_PLAY_SECONDS = 1
MAX_PLAY_SECONDS = 16
MAX_EXPECTED_OUTPUT_COUNT = 128
MAX_PENDING_ACK_WAIT_SECONDS = 30.0
COMPILE_TIMEOUT_SECONDS = 60
NATIVE_TIMEOUT_SECONDS = 240
_INSPECTION_CACHE_FORMAT = "codex-devtools-live-transport-helper-cache-v1"
_INSPECTION_CACHE_MAX_MANIFEST_BYTES = 32_768


def _read_private_json(path: Path, *, max_bytes: int, label: str) -> dict:
    descriptor: int | None = None
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.getuid()
            or before.st_nlink != 1
            or before.st_mode & 0o077
            or before.st_size > max_bytes
        ):
            raise ValueError(f"{label} file ownership, identity or mode is unsafe")
        chunks: list[bytes] = []
        remaining = max_bytes + 1
        while remaining:
            chunk = os.read(descriptor, min(remaining, 4096))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        after = os.fstat(descriptor)
        path_after = path.lstat()
        if (
            (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino)
            or (before.st_dev, before.st_ino) != (path_after.st_dev, path_after.st_ino)
            or not stat.S_ISREG(path_after.st_mode)
            or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or len(raw) != before.st_size
        ):
            raise ValueError(f"{label} changed while it was read")
        payload = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"{label} is unreadable or malformed") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)
    if not isinstance(payload, dict):
        raise TypeError(f"{label} must contain a JSON object")
    return payload


def _set_file(path: Path) -> Path:
    if not isinstance(path, Path):
        raise TypeError("exact Set path must be a Path")
    raw = str(path.expanduser())
    if (
        not path.expanduser().is_absolute()
        or os.path.normpath(raw) != raw
        or path.expanduser().suffix.lower() != ".als"
        or "\\" in raw
        or any(ord(character) < 32 for character in raw)
    ):
        raise ValueError("exact Set path must be normalized, absolute, and end in .als")
    resolved = path.expanduser()
    cursor = Path("/")
    for part in resolved.parts[1:-1]:
        cursor /= part
        try:
            mode = cursor.lstat().st_mode
        except OSError as error:
            raise ValueError(f"Set directory is unavailable: {cursor}") from error
        if not stat.S_ISDIR(mode):
            raise ValueError("Set path components must be real directories")
    try:
        mode = resolved.lstat().st_mode
    except OSError as error:
        raise ValueError(f"selected Set is unavailable: {resolved}") from error
    if not stat.S_ISREG(mode):
        raise ValueError("selected Set must be a regular file, not a symlink")
    return resolved


def _initial_receipt(
    action: str,
    pid: int,
    bundle_id: str,
    set_path: Path,
    play_for_seconds: int | None,
    attempt_id: str | None = None,
) -> dict:
    if action == "focus-window":
        actions = {
            "activate": {"attempted": False, "outcome": "not_attempted"},
            "raise": {"attempted": False, "outcome": "not_attempted"},
        }
    elif action == "position-window":
        actions = {"position": {"attempted": False, "outcome": "not_attempted"}}
    elif action == "inspect":
        actions = {}
    else:
        actions = {
            "settings_close": {"attempted": False, "outcome": "not_attempted"},
            "play": {"attempted": False, "outcome": "not_attempted"},
            "stop": {"attempted": False, "outcome": "not_attempted"},
        }
    return {
        "format": FORMAT,
        "clock_id": CLOCK_ID,
        "status": "stopped",
        "receipt_state": "pending" if attempt_id else None,
        "attempt_id": attempt_id,
        "phase": "preflight",
        "action": action,
        "read_only": action == "inspect",
        "target": {"pid": pid, "bundle_identifier": bundle_id},
        "set_url": set_path.as_uri(),
        "play_for_seconds": play_for_seconds,
        "actions": actions,
        "manual_inspection_required": False,
        "error": "native helper has not run; no action was attempted",
    }


def _validate_pending_ack(
    ack_path: Path,
    *,
    receipt_identity: tuple[int, int],
    attempt_id: str,
) -> tuple[bool, tuple[int, int] | None]:
    descriptor: int | None = None
    try:
        descriptor = os.open(ack_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.getuid()
            or before.st_nlink != 1
            or before.st_mode & 0o077
            or before.st_size > 4096
        ):
            raise ValueError("pending acknowledgment ownership or mode is unsafe")
        chunks: list[bytes] = []
        remaining = 4097
        while remaining:
            chunk = os.read(descriptor, min(remaining, 4096))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
        after = os.fstat(descriptor)
        path_after = ack_path.lstat()
        if (
            (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino)
            or (before.st_dev, before.st_ino) != (path_after.st_dev, path_after.st_ino)
            or not stat.S_ISREG(path_after.st_mode)
            or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or len(raw) != before.st_size
        ):
            raise ValueError("pending acknowledgment changed while being read")
        payload = json.loads(raw.decode("utf-8"))
    except FileNotFoundError:
        return False, None
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("pending acknowledgment is unreadable") from error
    except ValueError:
        raise
    finally:
        if descriptor is not None:
            os.close(descriptor)
    if (
        not isinstance(payload, dict)
        or payload.get("format") != "codex-devtools-live-transport-pending-ack-v1"
        or payload.get("attempt_id") != attempt_id
        or payload.get("pending_device") != receipt_identity[0]
        or payload.get("pending_inode") != receipt_identity[1]
    ):
        raise ValueError(
            "pending acknowledgment does not match the launch-ready receipt"
        )
    return True, (after.st_dev, after.st_ino)


def _wait_for_pending_ack(
    ack_path: Path,
    *,
    receipt_identity: tuple[int, int],
    attempt_id: str,
    timeout_seconds: float,
) -> tuple[int, int]:
    deadline = time.monotonic() + timeout_seconds
    while True:
        acknowledged, ack_identity = _validate_pending_ack(
            ack_path,
            receipt_identity=receipt_identity,
            attempt_id=attempt_id,
        )
        if acknowledged:
            if ack_identity is None:
                raise ValueError("pending acknowledgment identity is unavailable")
            return ack_identity
        if time.monotonic() >= deadline:
            raise TimeoutError(
                "caller did not acknowledge the launch-ready pending receipt"
            )
        time.sleep(min(0.01, max(0.0, deadline - time.monotonic())))


def read_active_transport_checkpoint(
    path: Path,
    *,
    expected_attempt_id: str,
    pid: int,
    bundle_id: str,
    set_path: Path,
    now_monotonic_ns: int,
    max_age_ns: int = 500_000_000,
    safety_margin_ns: int = 10_000_000,
) -> dict:
    """Read one fresh verified Play checkpoint before its native Stop deadline."""
    if (
        not isinstance(path, Path)
        or not path.is_absolute()
        or os.path.normpath(str(path)) != str(path)
        or type(now_monotonic_ns) is not int
        or now_monotonic_ns <= 0
        or type(max_age_ns) is not int
        or max_age_ns <= 0
        or type(safety_margin_ns) is not int
        or safety_margin_ns < 0
    ):
        raise ValueError("active checkpoint read bounds or path are invalid")
    try:
        if str(uuid.UUID(expected_attempt_id)) != expected_attempt_id:
            raise ValueError
    except (AttributeError, TypeError, ValueError) as error:
        raise ValueError(
            "active checkpoint attempt ID must be a canonical UUID"
        ) from error
    try:
        checkpoint = _read_private_json(
            path, max_bytes=65_536, label="active checkpoint"
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError("active checkpoint is unreadable or malformed") from error

    def timestamp(name: str) -> int:
        value = checkpoint.get(name) if isinstance(checkpoint, dict) else None
        if not isinstance(value, str) or not value.isdecimal():
            raise ValueError(f"active checkpoint {name} is invalid")
        parsed = int(value)
        if parsed <= 0:
            raise ValueError(f"active checkpoint {name} is invalid")
        return parsed

    if not isinstance(checkpoint, dict):
        raise TypeError("active checkpoint must be an object")
    target = checkpoint.get("target")
    published = timestamp("published_at_monotonic_ns_decimal")
    play_pressed = timestamp("play_started_at_monotonic_ns_decimal")
    play_observed = timestamp("play_on_observed_monotonic_ns_decimal")
    deadline = timestamp("stop_deadline_monotonic_ns_decimal")
    expires = timestamp("expires_at_monotonic_ns_decimal")
    if (
        checkpoint.get("format") != ACTIVE_CHECKPOINT_FORMAT
        or checkpoint.get("receipt_state") != "active"
        or checkpoint.get("status") != "playing"
        or checkpoint.get("attempt_id") != expected_attempt_id
        or checkpoint.get("clock_id") != CLOCK_ID
        or not isinstance(target, dict)
        or target.get("pid") != pid
        or target.get("bundle_identifier") != bundle_id
        or type(target.get("process_generation")) is not int
        or target["process_generation"] <= 0
        or type(target.get("launch_date_epoch_ms")) is not int
        or not _same_set_url(checkpoint.get("set_url"), set_path)
        or not isinstance(checkpoint.get("set_sha256"), str)
        or len(checkpoint["set_sha256"]) != 64
        or any(
            character not in "0123456789abcdef"
            for character in checkpoint["set_sha256"]
        )
        or checkpoint.get("play_readback") != "verified"
        or play_pressed > play_observed
        or play_observed > published
        or published >= deadline
        or deadline >= expires
        or type(checkpoint.get("maximum_play_seconds")) is not int
        or not 1 <= checkpoint["maximum_play_seconds"] <= MAX_PLAY_SECONDS
        or type(checkpoint.get("stop_ack_allowance_seconds")) is not int
        or checkpoint["stop_ack_allowance_seconds"] != 2
        or deadline - play_pressed != checkpoint["maximum_play_seconds"] * 1_000_000_000
        or expires - deadline != 2_000_000_000
        or now_monotonic_ns < published
        or now_monotonic_ns - published > max_age_ns
        or now_monotonic_ns + safety_margin_ns >= deadline
        or now_monotonic_ns >= expires
    ):
        raise ValueError(
            "active checkpoint is stale, mismatched, expired or too close to Stop"
        )
    return checkpoint


def _same_set_url(value: object, set_path: Path) -> bool:
    """Compare a native file URL with a Set path by decoded local path.

    Foundation and Path.as_uri() percent-encode some characters differently
    (for example apostrophe, plus and semicolon), so serialized URLs are not
    compared directly.
    """
    if not isinstance(value, str):
        return False
    parts = urlsplit(value)
    return (
        parts.scheme == "file"
        and parts.netloc == ""
        and not parts.query
        and not parts.fragment
        and Path(unquote(parts.path)) == set_path
    )


def _valid_report(
    report: object,
    *,
    action: str,
    pid: int,
    bundle_id: str,
    set_path: Path,
    play_for_seconds: int | None,
    returncode: int,
    attempt_id: str | None = None,
) -> bool:
    if not isinstance(report, dict) or report.get("format") != FORMAT:
        return False
    target = report.get("target")
    if (
        not isinstance(target, dict)
        or target.get("pid") != pid
        or target.get("bundle_identifier") != bundle_id
        or not _same_set_url(report.get("set_url"), set_path)
        or report.get("action") != action
        or report.get("clock_id") != CLOCK_ID
        or report.get("read_only") is not (action == "inspect")
        or type(report.get("manual_inspection_required")) is not bool
    ):
        return False
    if action == "inspect":
        if returncode == 1:
            phase = report.get("phase")
            error = report.get("error")
            return (
                report.get("status") == "stopped"
                and not report["manual_inspection_required"]
                and isinstance(phase, str)
                and bool(phase.strip())
                and isinstance(error, str)
                and bool(error.strip())
                and report.get("actions") == {}
                and "transport" not in report
            )
        transport = report.get("transport")
        return (
            returncode == 0
            and report.get("status") == "observed"
            and not report["manual_inspection_required"]
            and isinstance(transport, dict)
            and all(
                type(transport.get(name)) is int and transport[name] in (0, 1)
                for name in ("play", "link", "arrangement_record", "session_record")
            )
            and report.get("actions") == {}
        )
    if attempt_id is not None and (
        action != "play"
        or not isinstance(attempt_id, str)
        or report.get("attempt_id") != attempt_id
    ):
        return False
    rows = report.get("actions")
    if not isinstance(rows, dict) or set(rows) != {"settings_close", "play", "stop"}:
        return False
    allowed = {"not_attempted", "known", "unknown", "verified_noop"}
    for row in rows.values():
        if (
            not isinstance(row, dict)
            or type(row.get("attempted")) is not bool
            or row.get("outcome") not in allowed
            or row["attempted"]
            is (row["outcome"] in {"not_attempted", "verified_noop"})
        ):
            return False
    unknown = any(row["outcome"] == "unknown" for row in rows.values())
    play_attempted_without_verified_stop = (
        action == "play"
        and rows["play"]["outcome"] in {"known", "unknown"}
        and rows["stop"]["outcome"] != "known"
    )
    transport = report.get("transport")
    transport_before_stop = report.get("transport_before_stop")
    monitored_states = ("link", "arrangement_record", "session_record")
    if transport_before_stop is not None and (
        action != "play"
        or not isinstance(transport_before_stop, dict)
        or any(
            type(transport_before_stop.get(name)) is not int
            or transport_before_stop[name] not in (0, 1)
            for name in ("play", *monitored_states)
        )
    ):
        return False
    transport_state_needs_review = action == "play" and any(
        isinstance(state, dict)
        and any(state.get(name) == 1 for name in monitored_states)
        for state in (transport_before_stop, transport)
    )
    if report["manual_inspection_required"] is not (
        unknown or play_attempted_without_verified_stop or transport_state_needs_review
    ):
        return False
    if action == "play" and rows["play"]["attempted"]:
        if report.get("play_readback") not in {
            "verified",
            "not_observed_before_bound",
            "unknown",
        }:
            return False
        if rows["play"]["outcome"] == "known" and report["play_readback"] != "verified":
            return False
    if rows["stop"]["attempted"]:
        if report.get("stop_play_readback") not in {
            "verified",
            "not_observed_before_bound",
            "unknown",
        }:
            return False
        if (
            rows["stop"]["outcome"] == "known"
            and report["stop_play_readback"] != "verified"
        ):
            return False
    if action == "play" and rows["stop"]["attempted"] and transport_before_stop is None:
        return False
    if report.get("play_for_seconds") != play_for_seconds:
        return False
    if report.get("status") == "complete":
        transport = report.get("transport")
        if (
            returncode != 0
            or not isinstance(transport, dict)
            or any(
                type(transport.get(name)) is not int or transport[name] not in (0, 1)
                for name in ("play", "link", "arrangement_record", "session_record")
            )
            or transport.get("play") != 0
        ):
            return False
        if action == "play":
            return (
                rows["settings_close"]["outcome"] == "known"
                and rows["play"]["outcome"] == "known"
                and rows["stop"]["outcome"] == "known"
            )
        return (
            rows["play"]["outcome"] == "not_attempted"
            and rows["settings_close"]["outcome"] == "not_attempted"
            and rows["stop"]["outcome"] in {"known", "verified_noop"}
        )
    return (
        returncode == 1
        and report.get("status") == "stopped"
        and isinstance(report.get("phase"), str)
        and isinstance(report.get("error"), str)
    )


def _valid_focus_report(
    report: object,
    *,
    execute: bool,
    pid: int,
    bundle_id: str,
    set_path: Path,
    identity: str,
    generation: int,
    preflight_hash: str | None,
    returncode: int,
) -> bool:
    expected_format = (
        "codex-devtools-live-focus-window-result-v1"
        if execute
        else "codex-devtools-live-focus-window-preflight-v1"
    )
    expected_status = "complete" if execute else "preflight_ready"
    if (
        not isinstance(report, dict)
        or report.get("format") != expected_format
        or report.get("status") != expected_status
    ):
        return False
    target = report.get("target")
    window = report.get("window")
    geometry = window.get("geometry") if isinstance(window, dict) else None
    valid_geometry = (
        isinstance(geometry, dict)
        and set(geometry) == {"x", "y", "width", "height"}
        and all(
            type(value) in (int, float) and math.isfinite(value)
            for value in geometry.values()
        )
        and geometry["width"] > 0
        and geometry["height"] > 0
    )
    candidates = window.get("cg_candidates") if isinstance(window, dict) else None
    valid_candidates = (
        isinstance(candidates, list)
        and 0 < len(candidates) <= 64
        and all(
            isinstance(candidate, dict)
            and set(candidate) == {"number", "layer"}
            and type(candidate.get("number")) is int
            and candidate["number"] >= 0
            and type(candidate.get("layer")) is int
            and candidate["layer"] in {0, 3}
            for candidate in candidates
        )
        and len({candidate["number"] for candidate in candidates}) == len(candidates)
        and candidates
        == sorted(
            candidates, key=lambda candidate: (candidate["number"], candidate["layer"])
        )
    )
    return (
        returncode == 0
        and report.get("read_only") is (not execute)
        and isinstance(target, dict)
        and target.get("pid") == pid
        and target.get("bundle_identifier") == bundle_id
        and target.get("process_generation") == generation
        and _same_set_url(report.get("set_url"), set_path)
        and isinstance(window, dict)
        and window.get("identity") == identity
        and window.get("role") == "AXWindow"
        and isinstance(window.get("subrole"), str)
        and isinstance(window.get("title"), str)
        and bool(window["title"])
        and (
            window.get("identifier") is None
            or isinstance(window.get("identifier"), str)
        )
        and (window.get("document") is None or isinstance(window.get("document"), str))
        and valid_geometry
        and valid_candidates
        and (
            window.get("window_number") is None
            or (
                type(window.get("window_number")) is int
                and any(
                    candidate["number"] == window["window_number"]
                    for candidate in candidates
                )
            )
        )
        and isinstance(report.get("set_window_identity"), str)
        and (
            report.get("actions") == {"activate": "known", "raise": "known"}
            if execute
            else report.get("actions") == {}
        )
        and (
            execute
            or (
                isinstance(report.get("snapshot_observed_at_utc"), str)
                and isinstance(report.get("snapshot_launch_date"), str)
            )
        )
        and (not execute or report.get("preflight_sha256") == preflight_hash)
    )


def _valid_focus_pre_action_refusal(
    report: object,
    *,
    pid: int,
    bundle_id: str,
    set_path: Path,
    identity: str,
    set_window_identity: str,
    generation: int,
    preflight_hash: str,
    returncode: int,
) -> bool:
    """Accept only native focus failures that explicitly precede both actions."""
    if not isinstance(report, dict) or returncode != 1:
        return False
    actions = report.get("actions")
    target = report.get("target")

    def not_attempted(value: object) -> bool:
        return (
            isinstance(value, dict)
            and set(value) == {"attempted", "outcome"}
            and value.get("attempted") is False
            and type(value.get("outcome")) is str
            and value.get("outcome") == "not_attempted"
        )

    return (
        report.get("format") == FORMAT
        and report.get("status") == "stopped"
        and report.get("phase") == "focus-window-preflight"
        and report.get("action") == "focus-window"
        and report.get("read_only") is False
        and isinstance(report.get("error"), str)
        and bool(report["error"])
        and report.get("manual_inspection_required") is False
        and isinstance(target, dict)
        and type(target.get("pid")) is int
        and target.get("pid") == pid
        and target.get("bundle_identifier") == bundle_id
        and type(report.get("target_process_generation")) is int
        and report.get("target_process_generation") == generation
        and _same_set_url(report.get("set_url"), set_path)
        and report.get("focus_window_identity") == identity
        and report.get("set_window_identity") == set_window_identity
        and report.get("preflight_sha256") == preflight_hash
        and isinstance(actions, dict)
        and set(actions) == {"activate", "raise"}
        and not_attempted(actions.get("activate"))
        and not_attempted(actions.get("raise"))
    )


def _native_focus_diagnostic(report: object, returncode: int) -> dict:
    diagnostic = {"returncode": returncode, "json_object": isinstance(report, dict)}
    if isinstance(report, dict):
        for field, maximum in (("status", 32), ("phase", 128), ("error", 512)):
            value = report.get(field)
            if isinstance(value, str):
                diagnostic[field] = value[:maximum]
    return diagnostic


def _valid_position_report(
    report: object,
    *,
    execute: bool,
    pid: int,
    bundle_id: str,
    set_path: Path,
    identity: str,
    generation: int,
    position: tuple[float, float] | None,
    preflight_hash: str | None,
    returncode: int,
) -> bool:
    if not isinstance(report, dict):
        return False
    expected_format = (
        "codex-devtools-live-position-window-result-v1"
        if execute
        else "codex-devtools-live-position-window-preflight-v1"
    )
    expected_status = "complete" if execute else "preflight_ready"
    target = report.get("target")
    window = report.get("window")
    geometry = window.get("geometry") if isinstance(window, dict) else None
    requested = report.get("requested_position")
    valid_geometry = (
        isinstance(geometry, dict)
        and set(geometry) == {"x", "y", "width", "height"}
        and all(
            type(value) in (int, float) and math.isfinite(value)
            for value in geometry.values()
        )
        and geometry["width"] > 0
        and geometry["height"] > 0
    )
    valid_position = (
        isinstance(requested, dict)
        and set(requested) == {"x", "y"}
        and all(
            type(value) in (int, float) and math.isfinite(value)
            for value in requested.values()
        )
        and position is not None
        and math.isclose(requested["x"], position[0], abs_tol=0.001)
        and math.isclose(requested["y"], position[1], abs_tol=0.001)
    )
    candidates = window.get("cg_candidates") if isinstance(window, dict) else None
    valid_candidates = (
        isinstance(candidates, list)
        and 0 < len(candidates) <= 64
        and all(
            isinstance(candidate, dict)
            and set(candidate) == {"number", "layer"}
            and type(candidate.get("number")) is int
            and candidate["number"] >= 0
            and type(candidate.get("layer")) is int
            and candidate["layer"] in {0, 3}
            for candidate in candidates
        )
        and len({candidate["number"] for candidate in candidates}) == len(candidates)
        and candidates
        == sorted(
            candidates, key=lambda candidate: (candidate["number"], candidate["layer"])
        )
    )
    base_valid = (
        report.get("format") == expected_format
        and report.get("status") == expected_status
        and report.get("read_only") is (not execute)
        and isinstance(target, dict)
        and target.get("pid") == pid
        and target.get("bundle_identifier") == bundle_id
        and target.get("process_generation") == generation
        and _same_set_url(report.get("set_url"), set_path)
        and isinstance(report.get("set_window_identity"), str)
        and bool(report["set_window_identity"])
        and isinstance(window, dict)
        and window.get("identity") == identity
        and window.get("role") == "AXWindow"
        and isinstance(window.get("subrole"), str)
        and isinstance(window.get("title"), str)
        and bool(window["title"])
        and (
            window.get("identifier") is None
            or isinstance(window.get("identifier"), str)
        )
        and (window.get("document") is None or isinstance(window.get("document"), str))
        and valid_geometry
        and valid_candidates
        and (
            window.get("window_number") is None
            or (
                type(window.get("window_number")) is int
                and any(
                    candidate["number"] == window["window_number"]
                    for candidate in candidates
                )
            )
        )
        and report.get("position_settable") is True
        and valid_position
        and report.get("actions") == ({"position": "known"} if execute else {})
    )
    if not base_valid:
        return False
    if not execute:
        return returncode == 0 and report.get("manual_inspection_required") is False
    after = report.get("window_after")
    after_geometry = after.get("geometry") if isinstance(after, dict) else None
    before_geometry = geometry
    after_candidates = after.get("cg_candidates") if isinstance(after, dict) else None
    valid_after_candidates = (
        isinstance(after_candidates, list)
        and 0 < len(after_candidates) <= 64
        and all(
            isinstance(candidate, dict)
            and set(candidate) == {"number", "layer"}
            and type(candidate.get("number")) is int
            and candidate["number"] >= 0
            and type(candidate.get("layer")) is int
            and candidate["layer"] in {0, 3}
            for candidate in after_candidates
        )
        and len({candidate["number"] for candidate in after_candidates})
        == len(after_candidates)
        and after_candidates
        == sorted(
            after_candidates,
            key=lambda candidate: (candidate["number"], candidate["layer"]),
        )
    )
    return (
        returncode == 0
        and report.get("preflight_sha256") == preflight_hash
        and report.get("manual_inspection_required") is False
        and isinstance(after, dict)
        and after.get("identity") == identity
        and after.get("role") == window.get("role")
        and after.get("subrole") == window.get("subrole")
        and after.get("title") == window.get("title")
        and after.get("identifier") == window.get("identifier")
        and after.get("document") == window.get("document")
        and valid_after_candidates
        and isinstance(after_geometry, dict)
        and set(after_geometry) == {"x", "y", "width", "height"}
        and all(
            type(value) in (int, float) and math.isfinite(value)
            for value in after_geometry.values()
        )
        and abs(after_geometry.get("x", math.inf) - requested["x"]) < 0.5
        and abs(after_geometry.get("y", math.inf) - requested["y"]) < 0.5
        and abs(after_geometry.get("width", math.inf) - before_geometry["width"])
        < 0.001
        and abs(after_geometry.get("height", math.inf) - before_geometry["height"])
        < 0.001
    )


def _helper_compile_command(source: Path, binary: Path) -> list[str]:
    return [
        "/usr/bin/xcrun",
        "swiftc",
        "-framework",
        "ApplicationServices",
        "-framework",
        "AppKit",
        "-framework",
        "CoreGraphics",
        "-framework",
        "CryptoKit",
        str(source),
        "-o",
        str(binary),
    ]


def _compile_helper(source: Path, binary: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        _helper_compile_command(source, binary),
        check=False,
        capture_output=True,
        text=True,
        timeout=COMPILE_TIMEOUT_SECONDS,
    )


def _toolchain_identity() -> dict[str, object]:
    """Describe the exact local Swift compiler and SDK used for this helper."""
    commands = (
        ["/usr/bin/xcrun", "--find", "swiftc"],
        ["/usr/bin/xcrun", "swiftc", "--version"],
        ["/usr/bin/xcrun", "--sdk", "macosx", "--show-sdk-path"],
        ["/usr/bin/xcrun", "--sdk", "macosx", "--show-sdk-version"],
        ["/usr/bin/xcode-select", "-p"],
    )
    outputs: list[str] = []
    for command in commands:
        result = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )
        if result.returncode:
            raise RuntimeError(
                f"cannot identify Swift toolchain ({command[-1]}): "
                f"{result.stderr.strip()[-1000:]}"
            )
        value = result.stdout.strip()
        if not value or len(value) > 4096:
            raise RuntimeError("Swift toolchain returned an invalid identity value")
        outputs.append(value)
    compiler = Path(outputs[0]).resolve(strict=True)
    compiler_stat = compiler.stat()
    return {
        "compiler_path": str(compiler),
        "compiler_size": compiler_stat.st_size,
        "compiler_mtime_ns": compiler_stat.st_mtime_ns,
        "compiler_sha256": _hash_file(compiler),
        "compiler_version": outputs[1],
        "sdk_path": str(Path(outputs[2]).resolve(strict=True)),
        "sdk_version": outputs[3],
        "selected_developer_directory": str(Path(outputs[4]).resolve(strict=True)),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "os_version": f"{platform.system()}-{platform.release()}",
    }


def _inspection_cache_root() -> Path:
    return Path.home() / "Library" / "Caches" / "codex-devtools" / "live-transport"


def _check_cache_directory(path: Path, *, create: bool = False) -> None:
    if create:
        try:
            path.mkdir(mode=0o700)
        except FileExistsError:
            pass
    try:
        info = path.lstat()
    except OSError as error:
        raise RuntimeError(
            f"inspection helper cache directory is unavailable: {path}"
        ) from error
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise RuntimeError(f"inspection helper cache directory is unsafe: {path}")


def _prepare_inspection_cache(root: Path) -> None:
    home = Path.home()
    if root == _inspection_cache_root():
        for directory in (home / "Library", home / "Library" / "Caches"):
            try:
                info = directory.lstat()
            except OSError as error:
                raise RuntimeError(
                    f"user cache parent is unavailable: {directory}"
                ) from error
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
                raise RuntimeError(f"user cache parent is unsafe: {directory}")
    _check_cache_directory(root.parent, create=True)
    _check_cache_directory(root, create=True)


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _cache_entry_binary(entry: Path, expected_identity: dict[str, object]) -> Path:
    try:
        directory = entry.lstat()
        manifest_path = entry / "manifest.json"
        binary = entry / "live_transport"
        manifest_info = manifest_path.lstat()
        binary_info = binary.lstat()
        if (
            not stat.S_ISDIR(directory.st_mode)
            or directory.st_uid != os.getuid()
            or stat.S_IMODE(directory.st_mode) != 0o700
            or not stat.S_ISREG(manifest_info.st_mode)
            or manifest_info.st_uid != os.getuid()
            or stat.S_IMODE(manifest_info.st_mode) != 0o600
            or manifest_info.st_size > _INSPECTION_CACHE_MAX_MANIFEST_BYTES
            or not stat.S_ISREG(binary_info.st_mode)
            or binary_info.st_uid != os.getuid()
            or stat.S_IMODE(binary_info.st_mode) != 0o700
        ):
            raise RuntimeError("inspection helper cache entry has unsafe file metadata")
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise RuntimeError(
            "inspection helper cache entry is unreadable or corrupt"
        ) from error
    if (
        not isinstance(manifest, dict)
        or set(manifest) != {"format", "identity", "binary_sha256"}
        or manifest.get("format") != _INSPECTION_CACHE_FORMAT
        or manifest.get("identity") != expected_identity
        or not isinstance(manifest.get("binary_sha256"), str)
        or len(manifest["binary_sha256"]) != 64
        or any(
            character not in "0123456789abcdef"
            for character in manifest["binary_sha256"]
        )
    ):
        raise RuntimeError(
            "inspection helper cache manifest does not match its identity"
        )
    if _hash_file(binary) != manifest["binary_sha256"]:
        raise RuntimeError("inspection helper cache binary hash mismatch")
    return binary


def _cached_inspection_helper(source: Path, *, cache_root: Path | None = None) -> Path:
    """Compile once per exact source/toolchain identity for read-only inspect."""
    root = cache_root or _inspection_cache_root()
    _prepare_inspection_cache(root)
    source_bytes = source.read_bytes()
    identity: dict[str, object] = {
        "source_sha256": hashlib.sha256(source_bytes).hexdigest(),
        "compile_argv": _helper_compile_command(Path("<SOURCE>"), Path("<BINARY>")),
        "toolchain": _toolchain_identity(),
    }
    identity_bytes = json.dumps(
        identity, sort_keys=True, separators=(",", ":")
    ).encode()
    key = hashlib.sha256(identity_bytes).hexdigest()
    entry = root / key
    if entry.exists() or entry.is_symlink():
        return _cache_entry_binary(entry, identity)

    staging = Path(tempfile.mkdtemp(prefix=".building-", dir=root))
    try:
        if (
            source.read_bytes() != source_bytes
            or _toolchain_identity() != identity["toolchain"]
        ):
            raise RuntimeError(
                "Swift source or toolchain changed before helper compilation"
            )
        binary = staging / "live_transport"
        compilation = _compile_helper(source, binary)
        if compilation.returncode:
            raise RuntimeError(
                compilation.stderr.strip()[-2000:] or "native helper compilation failed"
            )
        os.chmod(binary, 0o700)
        if (
            source.read_bytes() != source_bytes
            or _toolchain_identity() != identity["toolchain"]
        ):
            raise RuntimeError(
                "Swift source or toolchain changed during helper compilation"
            )
        manifest = {
            "format": _INSPECTION_CACHE_FORMAT,
            "identity": identity,
            "binary_sha256": _hash_file(binary),
        }
        manifest_bytes = json.dumps(
            manifest, sort_keys=True, separators=(",", ":")
        ).encode()
        if len(manifest_bytes) > _INSPECTION_CACHE_MAX_MANIFEST_BYTES:
            raise RuntimeError(
                "inspection helper cache manifest exceeds its size bound"
            )
        manifest_path = staging / "manifest.json"
        manifest_path.write_bytes(manifest_bytes)
        os.chmod(manifest_path, 0o600)
        try:
            os.rename(staging, entry)
        except OSError as error:
            if error.errno not in {errno.EEXIST, errno.ENOTEMPTY}:
                raise
            return _cache_entry_binary(entry, identity)
        return _cache_entry_binary(entry, identity)
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def _native_command(
    binary: Path,
    *,
    pid: int,
    bundle_id: str,
    set_path: Path,
    action: str,
    play_for_seconds: int | None,
    expected_count: int | None,
    baseline_path: Path | None,
    baseline_hash: str | None,
    window_identity: str | None = None,
    expected_generation: int | None = None,
    snapshot_observed_at_utc: str | None = None,
    snapshot_launch_date: str | None = None,
    preflight_path: Path | None = None,
    preflight_hash: str | None = None,
    position: tuple[float, float] | None = None,
    ready_monotonic_ns: int | None = None,
    capture_seconds: int | None = None,
    tail_seconds: int | None = None,
    margin_seconds: int | None = None,
    require_arrangement_start: bool = False,
    stop_ack_allowance_seconds: int | None = None,
    attempt_id: str | None = None,
    active_checkpoint_path: Path | None = None,
    set_sha256: str | None = None,
    expected_pending_device: int | None = None,
    expected_pending_inode: int | None = None,
) -> list[str]:
    command = [
        str(binary),
        "--pid",
        str(pid),
        "--bundle-id",
        bundle_id,
        "--set",
        str(set_path),
        "--action",
        action,
    ]
    if (
        action in {"play", "stop"}
        or (action == "focus-window" and preflight_path is not None)
        or (action == "position-window" and preflight_path is not None)
    ):
        command.append("--execute")
    if play_for_seconds is not None:
        command.extend(("--play-for-seconds", str(play_for_seconds)))
    if action == "play":
        if attempt_id is None or active_checkpoint_path is None or set_sha256 is None:
            raise ValueError(
                "Play requires a reserved active checkpoint and Set identity"
            )
        command.extend(("--attempt-id", attempt_id))
        command.extend(("--active-checkpoint", str(active_checkpoint_path)))
        command.extend(("--set-sha256", set_sha256))
        if (expected_pending_device is None) != (expected_pending_inode is None):
            raise ValueError(
                "expected pending device and inode must be supplied together"
            )
        if expected_pending_device is not None:
            command.extend(("--expected-pending-device", str(expected_pending_device)))
            command.extend(("--expected-pending-inode", str(expected_pending_inode)))
    if expected_count is not None:
        command.extend(("--expected-count", str(expected_count)))
    if baseline_path is not None and baseline_hash is not None:
        command.extend(
            ("--baseline", str(baseline_path), "--baseline-sha256", baseline_hash)
        )
    if ready_monotonic_ns is not None:
        command.extend(("--ready-monotonic-ns", str(ready_monotonic_ns)))
        command.extend(("--capture-seconds", str(capture_seconds)))
        command.extend(("--tail-seconds", str(tail_seconds)))
        command.extend(("--margin-seconds", str(margin_seconds)))
        if stop_ack_allowance_seconds is not None:
            command.extend(
                ("--stop-ack-allowance-seconds", str(stop_ack_allowance_seconds))
            )
        if require_arrangement_start:
            command.append("--require-arrangement-start")
    if window_identity is not None:
        command.extend(("--window-identity", window_identity))
    if expected_generation is not None:
        command.extend(("--expected-generation", str(expected_generation)))
    if snapshot_observed_at_utc is not None:
        command.extend(("--snapshot-observed-at-utc", snapshot_observed_at_utc))
    if snapshot_launch_date is not None:
        command.extend(("--snapshot-launch-date", snapshot_launch_date))
    if position is not None:
        command.extend(
            ("--position-x", repr(position[0]), "--position-y", repr(position[1]))
        )
    if preflight_path is not None and preflight_hash is not None:
        command.extend(
            (
                "--preflight-receipt",
                str(preflight_path),
                "--preflight-sha256",
                preflight_hash,
            )
        )
    return command


def run_live_transport(
    pid: int,
    *,
    expected_bundle_id: str,
    set_path: Path,
    action: str | None = None,
    play_for_seconds: int | None = None,
    expected_count: int | None = None,
    receipt_path: Path | None = None,
    pending_ack_path: Path | None = None,
    pending_ack_timeout_seconds: float = 10.0,
    attempt_id: str | None = None,
    execute: bool = False,
    window_identity: str | None = None,
    expected_generation: int | None = None,
    snapshot_observed_at_utc: str | None = None,
    snapshot_launch_date: str | None = None,
    preflight_receipt_path: Path | None = None,
    preflight_sha256: str | None = None,
    position_x: float | None = None,
    position_y: float | None = None,
    _prepared_helper: Path | None = None,
    _ready_monotonic_ns: int | None = None,
    _capture_seconds: int | None = None,
    _tail_seconds: int | None = None,
    _margin_seconds: int | None = None,
    _require_arrangement_start: bool = False,
    _stop_ack_allowance_seconds: int | None = None,
    _attempt_id: str | None = None,
) -> dict:
    """Inspect by default; explicitly play briefly or stop one exact Set."""
    if platform.system() != "Darwin":
        raise ValueError("native Live transport control requires macOS")
    if type(pid) is not int or not 1 <= pid <= 2_147_483_647:
        raise ValueError("PID must be a positive 32-bit integer")
    if not isinstance(expected_bundle_id, str) or not expected_bundle_id.strip():
        raise ValueError("expected bundle identifier is required")
    focus_options = (
        window_identity,
        expected_generation,
        snapshot_observed_at_utc,
        snapshot_launch_date,
        preflight_receipt_path,
        preflight_sha256,
    )
    if action not in {"focus-window", "position-window"} and any(
        value is not None for value in focus_options
    ):
        raise ValueError(
            "window options require --action focus-window or position-window"
        )
    if action != "position-window" and (
        position_x is not None or position_y is not None
    ):
        raise ValueError("position coordinates require --action position-window")
    if (position_x is None) != (position_y is None):
        raise ValueError("position-window requires both --position-x and --position-y")
    if position_x is not None and (
        type(position_x) not in (int, float)
        or type(position_y) not in (int, float)
        or not math.isfinite(position_x)
        or not math.isfinite(position_y)
    ):
        raise ValueError("position coordinates must be finite numbers")
    requested_position = (
        (float(position_x), float(position_y)) if position_x is not None else None
    )
    source_set = _set_file(set_path)
    set_sha256 = (
        hashlib.sha256(source_set.read_bytes()).hexdigest()
        if execute and action == "play"
        else None
    )
    if not execute:
        if action in {"focus-window", "position-window"}:
            if play_for_seconds is not None or expected_count is not None:
                raise ValueError(f"transport options are invalid for {action}")
            if preflight_receipt_path is not None or preflight_sha256 is not None:
                raise ValueError(
                    f"preflight receipt options are valid only for {action} execution"
                )
            selected_action = action
        elif (
            action is not None
            or play_for_seconds is not None
            or expected_count is not None
            or receipt_path is not None
        ):
            raise ValueError("action options and --receipt require explicit --execute")
        else:
            selected_action = "inspect"
    else:
        if action not in {"play", "stop", "focus-window", "position-window"}:
            raise ValueError(
                "--execute requires --action play, stop, focus-window, or position-window"
            )
        if receipt_path is None:
            raise ValueError("--execute requires a new --receipt path")
        if action in {"focus-window", "position-window"}:
            if play_for_seconds is not None or expected_count is not None:
                raise ValueError("transport options are invalid for focus-window")
            if type(expected_generation) is not int or expected_generation <= 0:
                raise ValueError(f"{action} requires the inspected process generation")
            if (
                preflight_receipt_path is None
                or not isinstance(preflight_sha256, str)
                or len(preflight_sha256) != 64
            ):
                raise ValueError(
                    f"{action} execution requires a preflight receipt and its reviewed SHA-256"
                )
            if window_identity is not None:
                raise ValueError(
                    f"{action} execution uses the identity pinned in its preflight receipt"
                )
            if requested_position is not None:
                raise ValueError(
                    "position coordinates are valid only during position-window preflight"
                )
        elif action == "play":
            if (
                type(play_for_seconds) is not int
                or not MIN_PLAY_SECONDS <= play_for_seconds <= MAX_PLAY_SECONDS
            ):
                raise ValueError(
                    f"play duration must be an integer from 1 to {MAX_PLAY_SECONDS} seconds"
                )
            if (
                type(expected_count) is not int
                or not 1 <= expected_count <= MAX_EXPECTED_OUTPUT_COUNT
            ):
                raise ValueError(
                    "Play requires an independently supplied expected output count from 1 to 128"
                )
        elif play_for_seconds is not None or expected_count is not None:
            raise ValueError(
                "--play-for-seconds and --expected-count are valid only for play"
            )
        selected_action = action

    if pending_ack_path is not None:
        if selected_action != "play" or not execute:
            raise ValueError("pending acknowledgment is valid only for explicit Play")
        if (
            receipt_path is None
            or not isinstance(pending_ack_timeout_seconds, (int, float))
            or isinstance(pending_ack_timeout_seconds, bool)
            or not math.isfinite(pending_ack_timeout_seconds)
            or not 0.05 <= pending_ack_timeout_seconds <= MAX_PENDING_ACK_WAIT_SECONDS
        ):
            raise ValueError("pending acknowledgment path or wait bound is invalid")
        receipt_path = _safe_new_path(receipt_path, "receipt")
        pending_ack_path = _safe_new_path(pending_ack_path, "pending acknowledgment")
        if receipt_path == pending_ack_path:
            raise ValueError("pending acknowledgment must use a distinct path")
        if receipt_path.parent != pending_ack_path.parent:
            raise ValueError(
                "pending acknowledgment and receipt must share one directory"
            )
    elif pending_ack_timeout_seconds != 10.0:
        raise ValueError(
            "pending acknowledgment timeout requires its acknowledgment path"
        )

    ready_values = (
        _ready_monotonic_ns,
        _capture_seconds,
        _tail_seconds,
        _margin_seconds,
        _stop_ack_allowance_seconds,
    )
    if any(value is not None for value in ready_values):
        if (
            selected_action != "play"
            or type(_require_arrangement_start) is not bool
            or type(_ready_monotonic_ns) is not int
            or _ready_monotonic_ns <= 0
            or any(type(value) is not int for value in ready_values[1:4])
            or (
                _stop_ack_allowance_seconds is not None
                and type(_stop_ack_allowance_seconds) is not int
            )
            or not (
                (
                    play_for_seconds,
                    _capture_seconds,
                    _tail_seconds,
                    _margin_seconds,
                    _require_arrangement_start,
                    _stop_ack_allowance_seconds,
                )
                in {(16, 28, 5, 3, False, None), (2, 24, 1, 2, True, 2)}
            )
        ):
            raise ValueError(
                "READY-bound Play requires an approved fixed capture profile"
            )
        if (
            _prepared_helper is None
            or not _prepared_helper.is_file()
            or _prepared_helper.is_symlink()
        ):
            raise ValueError("READY-bound Play requires the precompiled regular helper")
    elif _require_arrangement_start or _stop_ack_allowance_seconds is not None:
        raise ValueError(
            "Arrangement start and Stop acknowledgement guards require the approved READY profile"
        )
    elif _prepared_helper is not None and (
        selected_action != "play"
        or not _prepared_helper.is_file()
        or _prepared_helper.is_symlink()
    ):
        raise ValueError(
            "prepared helper is valid only for Play and must be a regular file"
        )

    attempt_id = attempt_id if attempt_id is not None else _attempt_id
    if execute and selected_action in {"play", "stop"}:
        if attempt_id is None:
            attempt_id = str(uuid.uuid4())
        try:
            if str(uuid.UUID(attempt_id)) != attempt_id:
                raise ValueError
        except (AttributeError, TypeError, ValueError) as error:
            raise ValueError("transport attempt ID must be a canonical UUID") from error
    initial = _initial_receipt(
        selected_action,
        pid,
        expected_bundle_id,
        source_set,
        play_for_seconds,
        attempt_id,
    )
    if selected_action in {"focus-window", "position-window"} and not execute:
        initial["read_only"] = True
        initial["actions"] = {}
        if not isinstance(window_identity, str) or not window_identity.isdecimal():
            raise ValueError(
                f"{selected_action} preflight requires a CFHash window identity from a fresh AX snapshot"
            )
        if type(expected_generation) is not int or expected_generation <= 0:
            raise ValueError(
                f"{selected_action} preflight requires the inspected process generation"
            )
        if (
            not isinstance(snapshot_observed_at_utc, str)
            or not snapshot_observed_at_utc
        ):
            raise ValueError(
                f"{selected_action} preflight requires the fresh AX snapshot observation time"
            )
        if not isinstance(snapshot_launch_date, str) or not snapshot_launch_date:
            raise ValueError(
                f"{selected_action} preflight requires the AX snapshot process launch date"
            )
        if receipt_path is None:
            raise ValueError(f"{selected_action} preflight requires a new receipt path")
        if selected_action == "position-window" and requested_position is None:
            raise ValueError(
                "position-window preflight requires finite --position-x and --position-y"
            )
    if selected_action in {"focus-window", "position-window"} and execute:
        preflight_path = preflight_receipt_path
        if (
            preflight_path is None
            or not preflight_path.is_file()
            or preflight_path.is_symlink()
        ):
            raise ValueError(
                f"{selected_action} preflight receipt must be an existing regular file"
            )
        actual_hash = hashlib.sha256(preflight_path.read_bytes()).hexdigest()
        if actual_hash != preflight_sha256:
            raise ValueError(
                f"{selected_action} preflight receipt hash does not match the reviewed SHA-256"
            )
        if selected_action == "position-window":
            try:
                pinned = json.loads(preflight_path.read_text(encoding="utf-8"))
                pinned_position = pinned["requested_position"]
                requested_position = (
                    float(pinned_position["x"]),
                    float(pinned_position["y"]),
                )
                if not all(math.isfinite(value) for value in requested_position):
                    raise ValueError
            except (
                OSError,
                UnicodeError,
                json.JSONDecodeError,
                KeyError,
                TypeError,
                ValueError,
            ) as error:
                raise ValueError(
                    "position-window preflight has no valid pinned destination"
                ) from error
    identity = None
    if execute or selected_action in {"focus-window", "position-window"}:
        receipt_path = _safe_new_path(receipt_path, "receipt")
        identity = _write_new_json(receipt_path, initial, mode=0o600)
        if selected_action == "play":
            os.chmod(receipt_path, 0o600)

    def save(report: dict, *, terminal: bool = True) -> dict:
        nonlocal identity
        if attempt_id is not None:
            report["attempt_id"] = attempt_id
            if terminal:
                unknown = report.get("manual_inspection_required") is True or any(
                    isinstance(row, dict) and row.get("outcome") == "unknown"
                    for row in (report.get("actions") or {}).values()
                )
                report["receipt_state"] = (
                    "terminal_success"
                    if report.get("status") == "complete"
                    else "terminal_unknown"
                    if unknown
                    else "terminal_refusal"
                )
            else:
                report["receipt_state"] = "pending"
        if receipt_path is not None and identity is not None:
            current = receipt_path.lstat()
            if (current.st_dev, current.st_ino) != identity:
                try:
                    active = _read_private_json(
                        receipt_path,
                        max_bytes=65_536,
                        label="active Play checkpoint",
                    )
                except (
                    OSError,
                    UnicodeError,
                    json.JSONDecodeError,
                    TypeError,
                    ValueError,
                ) as error:
                    raise ValueError(
                        "active Play checkpoint became unreadable"
                    ) from error
                if (
                    selected_action != "play"
                    or not isinstance(active, dict)
                    or active.get("format") != ACTIVE_CHECKPOINT_FORMAT
                    or active.get("attempt_id") != attempt_id
                    or active.get("receipt_state") != "active"
                    or active.get("clock_id") != CLOCK_ID
                    or not _same_set_url(active.get("set_url"), source_set)
                    or active.get("set_sha256") != set_sha256
                    or not stat.S_ISREG(current.st_mode)
                    or stat.S_ISLNK(current.st_mode)
                    or current.st_uid != os.getuid()
                    or current.st_nlink != 1
                    or current.st_mode & 0o077
                    or current.st_size > 65_536
                ):
                    raise ValueError(
                        "receipt identity changed outside the guarded active checkpoint"
                    )
                identity = (current.st_dev, current.st_ino)
            identity = _replace_owned_json(receipt_path, identity, report)
        return report

    if selected_action != "inspect" and receipt_path is None:
        raise ValueError("action requires a receipt path")
    try:
        with tempfile.TemporaryDirectory(
            prefix="live-transport-", dir="/private/tmp"
        ) as temporary:
            temporary_dir = Path(temporary)
            binary = temporary_dir / "live_transport"
            source = Path(__file__).with_name("live_transport.swift")
            compilation = None
            try:
                if _prepared_helper is not None:
                    binary = _prepared_helper
                elif selected_action == "inspect":
                    binary = _cached_inspection_helper(source)
                else:
                    compilation = _compile_helper(source, binary)
            except (OSError, RuntimeError, subprocess.SubprocessError) as error:
                initial["phase"] = "helper-compile"
                initial["error"] = f"native helper compile failed: {error}"
                return (
                    save(initial)
                    if execute or selected_action in {"focus-window", "position-window"}
                    else initial
                )
            if compilation is not None and compilation.returncode:
                initial["phase"] = "helper-compile"
                initial["error"] = (
                    compilation.stderr.strip()[-2000:]
                    or "native helper compilation failed"
                )
                return (
                    save(initial)
                    if execute or selected_action in {"focus-window", "position-window"}
                    else initial
                )

            baseline_path = None
            baseline_hash = None
            if selected_action == "play":
                initial["phase"] = "output-isolation-preflight"
                initial["error"] = "complete output Sync inspection has not passed"
                save(initial, terminal=False)
                try:
                    baseline = run_live_midi_sync(
                        pid,
                        expected_bundle_id=expected_bundle_id,
                        expected_count=expected_count,
                    )
                    outputs = baseline.get("outputs")
                    if (
                        baseline.get("expected_output_count") != expected_count
                        or not isinstance(outputs, list)
                        or len(outputs) != expected_count
                    ):
                        raise ValueError(
                            f"output Sync row count does not match expected {expected_count}"
                        )
                    if not all(row.get("value") == 0 for row in outputs):
                        raise ValueError(
                            f"all {expected_count} output Sync controls must be off before Play"
                        )
                    baseline_path = temporary_dir / "baseline.json"
                    _write_new_json(baseline_path, baseline)
                    baseline_hash = hashlib.sha256(
                        baseline_path.read_bytes()
                    ).hexdigest()
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    initial["phase"] = "output-isolation-preflight"
                    initial["error"] = str(error)
                    return save(initial)

            pending_acknowledgment = None
            if pending_ack_path is not None:
                launch_ready = {
                    **initial,
                    "receipt_state": "pending",
                    "launch_ready": True,
                }
                identity = _replace_owned_json(receipt_path, identity, launch_ready)
                try:
                    ack_identity = _wait_for_pending_ack(
                        pending_ack_path,
                        receipt_identity=identity,
                        attempt_id=attempt_id,
                        timeout_seconds=float(pending_ack_timeout_seconds),
                    )
                    pending_acknowledgment = {
                        "state": "verified",
                        "attempt_id": attempt_id,
                        "pending_device": identity[0],
                        "pending_inode": identity[1],
                        "ack_device": ack_identity[0],
                        "ack_inode": ack_identity[1],
                    }
                    ack_stat = pending_ack_path.lstat()
                    if (
                        stat.S_ISLNK(ack_stat.st_mode)
                        or (
                            ack_stat.st_dev,
                            ack_stat.st_ino,
                        )
                        != ack_identity
                    ):
                        raise ValueError(
                            "pending acknowledgment changed after validation"
                        )
                    pending_ack_path.unlink()
                except (OSError, TimeoutError, ValueError) as error:
                    refused = {
                        **initial,
                        "phase": "pending-acknowledgment",
                        "error": str(error),
                    }
                    save(refused)
                    return refused
            command = _native_command(
                binary,
                pid=pid,
                bundle_id=expected_bundle_id,
                set_path=source_set,
                action=selected_action,
                play_for_seconds=play_for_seconds,
                expected_count=expected_count,
                baseline_path=baseline_path,
                baseline_hash=baseline_hash,
                window_identity=window_identity,
                expected_generation=expected_generation,
                snapshot_observed_at_utc=snapshot_observed_at_utc,
                snapshot_launch_date=snapshot_launch_date,
                preflight_path=preflight_receipt_path,
                preflight_hash=preflight_sha256,
                position=requested_position
                if selected_action == "position-window" and not execute
                else None,
                ready_monotonic_ns=_ready_monotonic_ns,
                capture_seconds=_capture_seconds,
                tail_seconds=_tail_seconds,
                margin_seconds=_margin_seconds,
                require_arrangement_start=_require_arrangement_start,
                stop_ack_allowance_seconds=_stop_ack_allowance_seconds,
                attempt_id=attempt_id if selected_action == "play" else None,
                active_checkpoint_path=receipt_path
                if selected_action == "play"
                else None,
                set_sha256=set_sha256,
                expected_pending_device=identity[0]
                if pending_ack_path is not None
                else None,
                expected_pending_inode=identity[1]
                if pending_ack_path is not None
                else None,
            )
            try:
                result = subprocess.run(
                    command,
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=NATIVE_TIMEOUT_SECONDS,
                )
            except subprocess.TimeoutExpired:
                uncertain = _initial_receipt(
                    selected_action,
                    pid,
                    expected_bundle_id,
                    source_set,
                    play_for_seconds,
                )
                uncertain["phase"] = "native-helper-timeout"
                uncertain["error"] = (
                    "native helper timed out; exact Live transport state requires inspection"
                )
                if selected_action == "inspect":
                    uncertain["error"] = (
                        "native inspection timed out; transport observation is unavailable"
                    )
                elif selected_action in {"focus-window", "position-window"}:
                    if execute:
                        names = (
                            ("position",)
                            if selected_action == "position-window"
                            else ("activate", "raise")
                        )
                        for name in names:
                            uncertain["actions"][name] = {
                                "attempted": True,
                                "outcome": "unknown",
                            }
                        uncertain["error"] = (
                            f"{selected_action} helper timed out; inspect the Live window before retry"
                        )
                        uncertain["manual_inspection_required"] = True
                    else:
                        uncertain["read_only"] = True
                        uncertain["actions"] = {}
                        uncertain["error"] = (
                            "read-only window preflight timed out; no focus action was attempted"
                        )
                elif selected_action == "play":
                    for name in ("settings_close", "play", "stop"):
                        uncertain["actions"][name] = {
                            "attempted": True,
                            "outcome": "unknown",
                        }
                else:
                    uncertain["actions"]["stop"] = {
                        "attempted": True,
                        "outcome": "unknown",
                    }
                if selected_action not in {"focus-window", "position-window"}:
                    uncertain["manual_inspection_required"] = (
                        selected_action != "inspect"
                    )
                return (
                    save(uncertain)
                    if execute or selected_action in {"focus-window", "position-window"}
                    else uncertain
                )
            try:
                report = json.loads(result.stdout)
            except json.JSONDecodeError:
                report = None
            if selected_action in {"focus-window", "position-window"}:
                focus_identity = window_identity
                focus_set_window_identity = None
                if execute:
                    try:
                        preflight_data = json.loads(
                            preflight_receipt_path.read_text(encoding="utf-8")
                        )
                        focus_identity = preflight_data["window"]["identity"]
                        focus_set_window_identity = preflight_data[
                            "set_window_identity"
                        ]
                    except (
                        OSError,
                        UnicodeError,
                        json.JSONDecodeError,
                        KeyError,
                        TypeError,
                    ) as error:
                        raise ValueError(
                            f"{selected_action} preflight receipt has no valid selected identity"
                        ) from error
                if (
                    selected_action == "focus-window"
                    and execute
                    and _valid_focus_pre_action_refusal(
                        report,
                        pid=pid,
                        bundle_id=expected_bundle_id,
                        set_path=source_set,
                        identity=focus_identity or "",
                        set_window_identity=focus_set_window_identity or "",
                        generation=expected_generation or 0,
                        preflight_hash=preflight_sha256 or "",
                        returncode=result.returncode,
                    )
                ):
                    report["native_helper"] = _native_focus_diagnostic(
                        report, result.returncode
                    )
                    return save(report)
                valid = (
                    _valid_position_report(
                        report,
                        execute=execute,
                        pid=pid,
                        bundle_id=expected_bundle_id,
                        set_path=source_set,
                        identity=focus_identity or "",
                        generation=expected_generation or 0,
                        position=requested_position,
                        preflight_hash=preflight_sha256,
                        returncode=result.returncode,
                    )
                    if selected_action == "position-window"
                    else _valid_focus_report(
                        report,
                        execute=execute,
                        pid=pid,
                        bundle_id=expected_bundle_id,
                        set_path=source_set,
                        identity=focus_identity or "",
                        generation=expected_generation or 0,
                        preflight_hash=preflight_sha256,
                        returncode=result.returncode,
                    )
                )
            else:
                valid = _valid_report(
                    report,
                    action=selected_action,
                    pid=pid,
                    bundle_id=expected_bundle_id,
                    set_path=source_set,
                    play_for_seconds=play_for_seconds,
                    returncode=result.returncode,
                    attempt_id=(
                        attempt_id
                        if selected_action == "play" and _ready_monotonic_ns is not None
                        else None
                    ),
                )
            if not valid:
                uncertain = _initial_receipt(
                    selected_action,
                    pid,
                    expected_bundle_id,
                    source_set,
                    play_for_seconds,
                )
                uncertain["phase"] = "native-helper-invalid-receipt"
                uncertain["error"] = (
                    "native helper returned an invalid or incomplete receipt; inspect Live before retry"
                )
                if (
                    selected_action == "play"
                    and isinstance(report, dict)
                    and report.get("attempt_id") != attempt_id
                ):
                    uncertain["phase"] = "native-helper-attempt-mismatch"
                    uncertain["error"] = (
                        "native helper attempt ID did not match this Play; inspect Live before retry"
                    )
                if selected_action in {"focus-window", "position-window"}:
                    uncertain["native_helper"] = _native_focus_diagnostic(
                        report, result.returncode
                    )
                if selected_action == "play":
                    for name in ("settings_close", "play", "stop"):
                        uncertain["actions"][name] = {
                            "attempted": True,
                            "outcome": "unknown",
                        }
                elif selected_action == "stop":
                    uncertain["actions"]["stop"] = {
                        "attempted": True,
                        "outcome": "unknown",
                    }
                if selected_action in {"focus-window", "position-window"}:
                    if execute:
                        names = (
                            ("position",)
                            if selected_action == "position-window"
                            else ("activate", "raise")
                        )
                        for name in names:
                            uncertain["actions"][name] = {
                                "attempted": True,
                                "outcome": "unknown",
                            }
                        uncertain["manual_inspection_required"] = True
                    else:
                        uncertain["read_only"] = True
                        uncertain["actions"] = {}
                        uncertain["manual_inspection_required"] = False
                else:
                    uncertain["manual_inspection_required"] = (
                        selected_action != "inspect"
                    )
                if selected_action == "inspect":
                    uncertain.update(
                        format=FORMAT,
                        status="stopped",
                        read_only=True,
                        target={"pid": pid, "bundle_identifier": expected_bundle_id},
                        set_url=source_set.as_uri(),
                        actions={},
                    )
                    return uncertain
                return (
                    save(uncertain)
                    if execute or selected_action in {"focus-window", "position-window"}
                    else uncertain
                )
            if pending_acknowledgment is not None and isinstance(report, dict):
                report["pending_acknowledgment"] = pending_acknowledgment
            return (
                save(report)
                if execute or selected_action in {"focus-window", "position-window"}
                else report
            )
    except OSError as error:
        initial["phase"] = "native-helper-launch"
        initial["error"] = f"native helper launch failed: {error}"
        return (
            save(initial)
            if execute or selected_action in {"focus-window", "position-window"}
            else initial
        )
