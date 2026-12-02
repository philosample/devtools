"""One-case Row 5 source capture bound to its validated READY marker."""

from __future__ import annotations

import platform
import subprocess
import tempfile
from pathlib import Path

from . import live_transport_control
from .midi_source_capture import capture_source

PLAY_SECONDS = 16
CAPTURE_SECONDS = 28
TAIL_SECONDS = 5
SAFETY_MARGIN_SECONDS = 3
MAX_CALLBACK_SECONDS = live_transport_control.NATIVE_TIMEOUT_SECONDS


def capture_stock_random(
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
    """Capture one passive source while one exact guarded 16-second Play runs.

    The helper is compiled before the listener is started. The only baseline is
    acquired after the listener's exact run/PID/source READY marker validates.
    """
    capture_out = capture_out.expanduser().absolute()
    transport_receipt = transport_receipt.expanduser().absolute()
    if capture_out == transport_receipt:
        raise ValueError("capture and transport receipts must be separate files")
    if capture_out.exists() or capture_out.is_symlink():
        raise ValueError(f"capture output already exists: {capture_out}")
    if transport_receipt.exists() or transport_receipt.is_symlink():
        raise ValueError(f"transport receipt already exists: {transport_receipt}")
    if platform.system() != "Darwin":
        raise ValueError("Row 5 guarded capture-play requires macOS")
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
    with tempfile.TemporaryDirectory(prefix="row5-live-transport-") as temporary:
        helper = Path(temporary) / "live_transport"
        try:
            compilation = live_transport_control._compile_helper(source, helper)
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            return {
                "status": "failed",
                "phase": "helper-compile",
                "error": str(error),
                "capture": None,
                "transport": None,
            }
        if compilation.returncode != 0:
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
            # capture_source calls this only after validating the marker against
            # this listener's run UUID, exact UID, live child PID and connected state.
            try:
                report = live_transport_control.run_live_transport(
                    pid,
                    expected_bundle_id=expected_bundle_id,
                    set_path=set_path,
                    action="play",
                    play_for_seconds=PLAY_SECONDS,
                    expected_count=expected_output_count,
                    receipt_path=transport_receipt,
                    execute=True,
                    _prepared_helper=helper,
                    _ready_monotonic_ns=marker["observed_monotonic_nanoseconds"],
                    _capture_seconds=CAPTURE_SECONDS,
                    _tail_seconds=TAIL_SECONDS,
                    _margin_seconds=SAFETY_MARGIN_SECONDS,
                )
                outcome = {
                    "status": report.get("status", "failed"),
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
            seconds=CAPTURE_SECONDS,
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
    result = {
        "format": "codex-devtools-row5-capture-play-v1",
        "status": status,
        "profile": {
            "play_seconds": PLAY_SECONDS,
            "capture_seconds": CAPTURE_SECONDS,
            "tail_seconds": TAIL_SECONDS,
            "safety_margin_seconds": SAFETY_MARGIN_SECONDS,
            "latest_start_after_ready_seconds": (
                CAPTURE_SECONDS - PLAY_SECONDS - TAIL_SECONDS - SAFETY_MARGIN_SECONDS
            ),
        },
        "capture": capture,
        "transport_outcome": outcome,
    }
    return result
