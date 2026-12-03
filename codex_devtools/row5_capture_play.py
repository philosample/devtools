"""READY-bound passive MIDI capture with one exact guarded Live Play."""

from __future__ import annotations

import hashlib
import platform
import subprocess
import tempfile
from pathlib import Path

from . import live_transport_control
from .midi_source_capture import capture_source

MAX_CALLBACK_SECONDS = live_transport_control.NATIVE_TIMEOUT_SECONDS
PROFILES = {
    "row5-stock-random": {
        "play_seconds": 16,
        "capture_seconds": 28,
        "tail_seconds": 5,
        "margin_seconds": 3,
        "stop_ack_allowance_seconds": None,
        "require_arrangement_start": False,
    },
    "one-case": {
        "play_seconds": 2,
        "capture_seconds": 24,
        "tail_seconds": 1,
        "margin_seconds": 2,
        "stop_ack_allowance_seconds": 2,
        "require_arrangement_start": True,
    },
}


def assess_one_case_timing(
    ready: dict,
    capture: dict,
    transport: dict,
    *,
    pid: int,
    bundle_id: str,
    set_path: Path,
    source_uid: int,
) -> dict:
    """Require observed transitions and capture tail in the listener clock domain."""
    marker_ns = ready.get("observed_monotonic_nanoseconds")
    native = capture.get("native")
    capture_start = (
        native.get("startedMonotonicNanoseconds") if isinstance(native, dict) else None
    )
    capture_end = (
        native.get("packetCollectionEndedMonotonicNanoseconds")
        if isinstance(native, dict)
        else None
    )
    play_press = transport.get("play_started_at_monotonic_ns")
    play_on = transport.get("play_on_observed_monotonic_ns")
    stop_press = transport.get("stop_pressed_at_monotonic_ns")
    stop_off = transport.get("stop_off_observed_monotonic_ns")
    latest = transport.get("latest_play_start_monotonic_nanoseconds")
    packets = native.get("packets") if isinstance(native, dict) else None
    values = (
        marker_ns,
        capture_start,
        capture_end,
        play_press,
        play_on,
        stop_press,
        stop_off,
        latest,
    )
    if any(type(value) is not int or value <= 0 for value in values):
        return {
            "status": "incomplete",
            "reason": "actual READY, Play, Stop, or capture boundary timestamp is missing",
        }
    ordered = (
        capture_start
        <= marker_ns
        <= play_press
        <= play_on
        <= stop_press
        <= stop_off
        <= capture_end
    )
    latest_allowed = play_press <= latest
    tail_ns = capture_end - stop_off
    tail_met = tail_ns >= 1_000_000_000
    observed_packets = packets if isinstance(packets, list) else []
    source_matches = all(
        isinstance(packet, dict) and packet.get("sourceUniqueID") == source_uid
        for packet in observed_packets
    )
    packet_timestamps_valid = all(
        isinstance(packet, dict)
        and type(packet.get("observedMonotonicNanoseconds")) is int
        and capture_start <= packet["observedMonotonicNanoseconds"] <= capture_end
        for packet in observed_packets
    )
    play_packets = [
        packet
        for packet in observed_packets
        if isinstance(packet, dict)
        and type(packet.get("observedMonotonicNanoseconds")) is int
        and play_press <= packet["observedMonotonicNanoseconds"] < stop_press
    ]
    target = transport.get("target")
    transport_state = transport.get("transport")
    before_stop = transport.get("transport_before_stop")
    actions = transport.get("actions")
    semantic = (
        transport.get("status") == "complete"
        and isinstance(target, dict)
        and target.get("pid") == pid
        and target.get("bundle_identifier") == bundle_id
        and transport.get("set_url") == set_path.as_uri()
        and isinstance(transport_state, dict)
        and all(
            transport_state.get(key) == 0
            for key in ("play", "link", "arrangement_record", "session_record")
        )
        and isinstance(before_stop, dict)
        and before_stop.get("play") == 1
        and all(
            before_stop.get(key) == 0
            for key in ("link", "arrangement_record", "session_record")
        )
        and transport.get("play_readback") == "verified"
        and transport.get("stop_play_readback") == "verified"
        and isinstance(actions, dict)
        and actions.get("play", {}).get("outcome") == "known"
        and actions.get("stop", {}).get("outcome") == "known"
    )
    position = transport.get("arrangement_start")
    position_observed_at = (
        position.get("observed_at_monotonic_ns") if isinstance(position, dict) else None
    )
    position_matches = (
        isinstance(position, dict)
        and all(position.get(key) == 1 for key in ("bars", "beats", "subdivisions"))
        and type(position_observed_at) is int
        and 0 < position_observed_at <= play_press
    )
    return {
        "status": "passed"
        if ordered
        and latest_allowed
        and tail_met
        and source_matches
        and packet_timestamps_valid
        and bool(play_packets)
        and semantic
        and position_matches
        else "failed",
        "same_monotonic_clock": True,
        "capture_started_monotonic_ns": capture_start,
        "ready_monotonic_ns": marker_ns,
        "play_pressed_monotonic_ns": play_press,
        "play_on_observed_monotonic_ns": play_on,
        "stop_pressed_monotonic_ns": stop_press,
        "stop_off_observed_monotonic_ns": stop_off,
        "packet_collection_ended_monotonic_ns": capture_end,
        "latest_play_start_monotonic_ns": latest,
        "play_after_ready_ns": play_press - marker_ns,
        "capture_end_after_stop_ns": tail_ns,
        "observed_tail_minimum_ns": 1_000_000_000,
        "ordered_capture_play_stop": ordered,
        "latest_start_respected": latest_allowed,
        "tail_minimum_met": tail_met,
        "source_uid_matches": source_matches,
        "packet_timestamps_in_capture_window": packet_timestamps_valid,
        "packet_count": len(observed_packets),
        "packets_during_play": len(play_packets),
        "transport_semantics_match": semantic,
        "arrangement_start_matches": position_matches,
        "arrangement_position_observed_monotonic_ns": position_observed_at,
    }


def _capture_profile(
    profile_name: str,
    *,
    pid: int,
    expected_bundle_id: str,
    set_path: Path,
    source_uid: int,
    expected_output_count: int,
    capture_out: Path,
    transport_receipt: Path,
    max_events: int = 256,
    max_bytes: int = 4096,
) -> dict:
    if profile_name not in PROFILES:
        raise ValueError(
            "capture-play profile must be one of the fixed approved profiles"
        )
    profile = PROFILES[profile_name]
    play_seconds = profile["play_seconds"]
    capture_seconds = profile["capture_seconds"]
    tail_seconds = profile["tail_seconds"]
    margin_seconds = profile["margin_seconds"]
    stop_ack_allowance_seconds = profile["stop_ack_allowance_seconds"]
    latest_start_after_ready = (
        capture_seconds
        - play_seconds
        - (stop_ack_allowance_seconds or 0)
        - tail_seconds
        - margin_seconds
    )
    capture_out = capture_out.expanduser().absolute()
    transport_receipt = transport_receipt.expanduser().absolute()
    if capture_out == transport_receipt:
        raise ValueError("capture and transport receipts must be separate files")
    if capture_out.exists() or capture_out.is_symlink():
        raise ValueError(f"capture output already exists: {capture_out}")
    if transport_receipt.exists() or transport_receipt.is_symlink():
        raise ValueError(f"transport receipt already exists: {transport_receipt}")
    if platform.system() != "Darwin":
        raise ValueError("guarded capture-play requires macOS")
    if type(pid) is not int or not 1 <= pid <= 2_147_483_647:
        raise ValueError("PID must be a positive 32-bit integer")
    if not isinstance(expected_bundle_id, str) or not expected_bundle_id.strip():
        raise ValueError("expected bundle identifier is required")
    set_path = live_transport_control._set_file(set_path)
    if type(source_uid) is not int or not -(2**31) <= source_uid < 2**31:
        raise ValueError("source UID must be a signed 32-bit integer")
    if type(expected_output_count) is not int or not 1 <= expected_output_count <= 128:
        raise ValueError("expected output count must be between 1 and 128")

    source = Path(live_transport_control.__file__).with_name("live_transport.swift")
    outcome: dict = {
        "status": "not_attempted",
        "reason": "validated READY has not arrived",
    }
    with tempfile.TemporaryDirectory(prefix="codex-capture-play-") as temporary:
        helper = Path(temporary) / "live_transport"
        try:
            compilation = live_transport_control._compile_helper(source, helper)
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            if profile_name == "one-case":
                return {
                    "format": "codex-devtools-capture-play-v1",
                    "status": "failed",
                    "profile": {
                        "name": profile_name,
                        **profile,
                        "latest_start_after_ready_seconds": latest_start_after_ready,
                        "stop_ack_allowance_seconds": stop_ack_allowance_seconds,
                    },
                    "ready": None,
                    "capture_run_id_matches": False,
                    "capture": None,
                    "transport_outcome": {
                        "status": "failed",
                        "phase": "helper-compile",
                        "error": str(error),
                    },
                    "timing": {
                        "status": "incomplete",
                        "reason": "transport helper did not compile",
                    },
                    "artifacts": {},
                }
            return {
                "status": "failed",
                "phase": "helper-compile",
                "error": str(error),
                "capture": None,
                "transport": None,
            }
        if compilation.returncode != 0:
            if profile_name == "one-case":
                return {
                    "format": "codex-devtools-capture-play-v1",
                    "status": "failed",
                    "profile": {
                        "name": profile_name,
                        **profile,
                        "latest_start_after_ready_seconds": latest_start_after_ready,
                        "stop_ack_allowance_seconds": stop_ack_allowance_seconds,
                    },
                    "ready": None,
                    "capture_run_id_matches": False,
                    "capture": None,
                    "transport_outcome": {
                        "status": "failed",
                        "phase": "helper-compile",
                        "error": compilation.stderr.strip()[-2000:]
                        or "native transport helper compilation failed",
                    },
                    "timing": {
                        "status": "incomplete",
                        "reason": "transport helper did not compile",
                    },
                    "artifacts": {},
                }
            return {
                "status": "failed",
                "phase": "helper-compile",
                "error": compilation.stderr.strip()[-2000:]
                or "native transport helper compilation failed",
                "capture": None,
                "transport": None,
            }

        def play_from_ready(marker: dict) -> None:
            nonlocal outcome
            try:
                report = live_transport_control.run_live_transport(
                    pid,
                    expected_bundle_id=expected_bundle_id,
                    set_path=set_path,
                    action="play",
                    play_for_seconds=play_seconds,
                    expected_count=expected_output_count,
                    receipt_path=transport_receipt,
                    execute=True,
                    _prepared_helper=helper,
                    _ready_monotonic_ns=marker["observed_monotonic_nanoseconds"],
                    _capture_seconds=capture_seconds,
                    _tail_seconds=tail_seconds,
                    _margin_seconds=margin_seconds,
                    _require_arrangement_start=profile["require_arrangement_start"],
                    _stop_ack_allowance_seconds=stop_ack_allowance_seconds,
                )
                outcome = {
                    "status": report.get("status", "failed"),
                    "run_id": marker["run_id"],
                    "ready_monotonic_nanoseconds": marker[
                        "observed_monotonic_nanoseconds"
                    ],
                    "transport_receipt": str(transport_receipt),
                    "transport": report,
                }
            except (
                KeyError,
                OSError,
                RuntimeError,
                TypeError,
                ValueError,
                subprocess.SubprocessError,
            ) as error:
                outcome = {
                    "status": "failed",
                    "phase": "ready-bound-play",
                    "error": str(error),
                    "transport_receipt": str(transport_receipt),
                }

        capture = capture_source(
            capture_out,
            source_uid,
            seconds=capture_seconds,
            max_events=max_events,
            max_bytes=max_bytes,
            on_ready=play_from_ready,
            callback_wait_seconds=MAX_CALLBACK_SECONDS,
        )
    status = (
        "captured_and_played"
        if capture.get("status") == "captured" and outcome.get("status") == "complete"
        else "failed"
    )
    if profile_name == "one-case":
        ready = capture.get("ready")
        capture_id_matches = isinstance(ready, dict) and ready.get(
            "run_id"
        ) == capture.get("run_id") == outcome.get("run_id")
        timing = assess_one_case_timing(
            ready or {},
            capture,
            outcome.get("transport", {}),
            pid=pid,
            bundle_id=expected_bundle_id,
            set_path=set_path,
            source_uid=source_uid,
        )
        artifacts = {}
        for artifact_name, artifact_path in (
            ("capture", capture_out),
            ("transport", transport_receipt),
        ):
            if artifact_path.is_file() and not artifact_path.is_symlink():
                artifacts[artifact_name] = {
                    "path": str(artifact_path),
                    "sha256": hashlib.sha256(artifact_path.read_bytes()).hexdigest(),
                }
        artifacts_complete = set(artifacts) == {"capture", "transport"}
        if (
            not capture_id_matches
            or timing.get("status") != "passed"
            or not artifacts_complete
        ):
            status = "failed"
        return {
            "format": "codex-devtools-capture-play-v1",
            "status": status,
            "profile": {
                "name": profile_name,
                **profile,
                "latest_start_after_ready_seconds": latest_start_after_ready,
                "stop_ack_allowance_seconds": stop_ack_allowance_seconds,
            },
            "ready": ready,
            "capture_run_id_matches": capture_id_matches,
            "capture": capture,
            "transport_outcome": outcome,
            "timing": timing,
            "artifacts": artifacts,
        }
    return {
        "format": "codex-devtools-row5-capture-play-v1",
        "status": status,
        "profile": {
            "play_seconds": play_seconds,
            "capture_seconds": capture_seconds,
            "tail_seconds": tail_seconds,
            "safety_margin_seconds": margin_seconds,
            "latest_start_after_ready_seconds": 4,
        },
        "capture": capture,
        "transport_outcome": outcome,
    }


def capture_stock_random(**kwargs: object) -> dict:
    """Compatibility entry point for the frozen Row 5 profile."""
    return _capture_profile("row5-stock-random", **kwargs)


def capture_one_case(**kwargs: object) -> dict:
    """Run the fixed short guarded capture profile."""
    return _capture_profile("one-case", **kwargs)
