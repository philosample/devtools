import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import nullcontext, redirect_stdout
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from codex_devtools.cli import main
from codex_devtools.live_transport_control import CLOCK_ID, FORMAT, run_live_transport
from codex_devtools.midi_source_capture import MONOTONIC_CLOCK_ID, READY_SCHEMA
from codex_devtools.row5_capture_play import (
    MAX_RECEIPT_ARTIFACT_BYTES,
    capture_stock_random,
)

PID = 384
LISTENER_PID = 9017
BUNDLE = "com.ableton.live"


def zero_sync_baseline():
    names = [f"Output {index:02d}" for index in range(18)]
    return {
        "format": "codex-devtools-live-midi-sync-baseline-v1",
        "status": "observed",
        "read_only": True,
        "observed_at_utc": "2026-12-02T12:00:00.000Z",
        "target": {"pid": PID, "bundle_identifier": BUNDLE},
        "expected_output_count": 18,
        "outputs": [
            {
                "name": name,
                "description": f"{name}: MIDI Output: Sync",
                "role": "AXCheckBox",
                "enabled": True,
                "value": 0,
            }
            for name in names
        ],
    }


def complete_play_report(set_path):
    return {
        "format": FORMAT,
        "clock_id": MONOTONIC_CLOCK_ID,
        "status": "complete",
        "phase": "complete",
        "action": "play",
        "read_only": False,
        "target": {"pid": PID, "bundle_identifier": BUNDLE, "process_name": "Live"},
        "set_url": set_path.as_uri(),
        "set_window_title": set_path.stem,
        "transport": {
            "play": 0,
            "link": 0,
            "arrangement_record": 0,
            "session_record": 0,
        },
        "transport_before_stop": {
            "play": 1,
            "link": 0,
            "arrangement_record": 0,
            "session_record": 0,
        },
        "play_readback": "verified",
        "stop_play_readback": "verified",
        "play_for_seconds": 16,
        "actions": {
            "settings_close": {"attempted": True, "outcome": "known"},
            "play": {"attempted": True, "outcome": "known"},
            "stop": {"attempted": True, "outcome": "known"},
        },
        "manual_inspection_required": False,
    }


def row5_route_snapshot(set_path, *, output_channel="Ch. 10"):
    observed_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    elements = []
    for view_index, view in enumerate(("SessionView", "ArrangementView")):
        group_index = 10 + view_index * 10
        group_id = f"{view}.Track[0].Mixer"
        elements.extend(
            [
                {
                    "index": group_index,
                    "role": "AXGroup",
                    "title": "fixture:row5-full-preflight:seed-anchor",
                    "identifier": group_id,
                },
                {
                    "index": group_index + 1,
                    "parent_index": group_index,
                    "role": "AXPopUpButton",
                    "identifier": f"{group_id}.OutputType",
                    "value": "IAC Driver (Studio Capture)",
                },
                {
                    "index": group_index + 2,
                    "parent_index": group_index,
                    "role": "AXPopUpButton",
                    "identifier": f"{group_id}.OutputChannel",
                    "value": output_channel,
                },
            ]
        )
    return {
        "format": "codex-devtools-ax-snapshot-v1",
        "status": "observed",
        "read_only": True,
        "observed_at_utc": observed_at,
        "target": {
            "pid": PID,
            "bundle_identifier": BUNDLE,
            "launch_date": "2026-12-03T23:35:52.182Z",
        },
        "bounds": {
            "truncated": False,
            "windows_truncated": False,
            "window_title_filter": set_path.stem,
        },
        "windows": [
            {
                "index": 3,
                "title": set_path.stem,
                "document": set_path.as_uri(),
                "identity": "synthetic-row5-set-window-1",
            }
        ],
        "trees": [{"window_index": 3, "elements": elements}],
    }


def row5_fixture_pin(set_path, snapshots):
    normalized_snapshots = json.loads(json.dumps(snapshots))
    for snapshot in normalized_snapshots:
        snapshot["observed_at_utc"] = "<fresh-synthetic-time>"
        snapshot["bounds"]["window_title_filter"] = "<set-stem>"
        snapshot["windows"][0]["title"] = "<set-stem>"
        snapshot["windows"][0]["document"] = "<set-uri>"
    fixture = {
        "set_bytes_sha256": hashlib.sha256(set_path.read_bytes()).hexdigest(),
        "transport": {
            "status": "observed",
            "action": "inspect",
            "read_only": True,
            "guarded_action_eligible": True,
            "set_url": "<set-uri>",
            "target": {"pid": PID, "bundle_identifier": BUNDLE},
            "transport": {
                "play": 0,
                "link": 0,
                "arrangement_record": 0,
                "session_record": 0,
            },
        },
        "settings": {
            "window": {"title": "Settings", "identity": "synthetic-settings-1"},
            "expected_output_count": 18,
            "output_sync_values": [0] * 18,
            "expected_input_count": 12,
            "input_route_name": "Mock Row5 Input",
            "input_flags": {"Track": 0, "Sync": 0, "Remote Control": 0},
        },
        "source": {
            "direction": "source",
            "uniqueID": 7123,
            "offline": False,
            "name": "Mock Row5 Capture",
            "displayName": "Mock Row5 Capture",
        },
        "track_name": "fixture:row5-full-preflight:seed-anchor",
        "expected_source_name": "Mock Row5 Capture",
        "source_unique_id": 7123,
        "expected_route": {
            "output_type": "IAC Driver (Studio Capture)",
            "output_channel": "Ch. 10",
        },
        "ready": {
            "event": "READY",
            "schema": READY_SCHEMA,
            "run_id": "f2044274-a741-4df0-94ed-7aa6490a66ef",
            "source_uid": 7123,
            "process_id": PID,
            "connected": True,
            "clock_id": MONOTONIC_CLOCK_ID,
            "observed_monotonic_nanoseconds": 9_000_000_000,
        },
        "listener_result": {"status": "captured"},
        "play_result": {
            "status": "complete",
            "play_seconds": 16,
            "capture_seconds": 28,
            "tail_seconds": 5,
            "margin_seconds": 3,
            "actions": {"play": "known", "stop": "known"},
        },
        "ax_snapshots": normalized_snapshots,
    }
    return hashlib.sha256(
        json.dumps(fixture, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def row5_transport_inspection(set_path):
    return {
        "format": FORMAT,
        "clock_id": CLOCK_ID,
        "status": "observed",
        "phase": "complete",
        "action": "inspect",
        "read_only": True,
        "guarded_action_eligible": True,
        "target": {"pid": PID, "bundle_identifier": BUNDLE},
        "set_url": set_path.as_uri(),
        "set_window_title": set_path.stem,
        "transport": {
            "play": 0,
            "link": 0,
            "arrangement_record": 0,
            "session_record": 0,
        },
        "actions": {},
        "manual_inspection_required": False,
    }


def row5_assessed_capture(ready, source_uid=7123):
    return {
        "status": "captured",
        "run_id": ready["run_id"],
        "ready_validated": True,
        "ready": dict(ready),
        "native": {
            "runID": ready["run_id"],
            "processID": ready.get("process_id", PID),
            "requestedSourceUID": source_uid,
            "source": {"uniqueID": source_uid, "offline": False},
            "clock_id": MONOTONIC_CLOCK_ID,
            "startedMonotonicNanoseconds": 9_000_000_000,
            "packetCollectionEndedMonotonicNanoseconds": 37_000_000_000,
            "packets": [
                {
                    "sourceUniqueID": source_uid,
                    "coreMIDITimestamp": 500,
                    "observedMonotonicNanoseconds": 12_000_000_000,
                    "sequence": 1,
                    "bytes": [0x90, 60, 100],
                },
                {
                    "sourceUniqueID": source_uid,
                    "coreMIDITimestamp": 501,
                    "observedMonotonicNanoseconds": 28_000_000_000,
                    "sequence": 2,
                    "bytes": [0x80, 60, 0],
                },
            ],
        },
    }


def row5_assessed_transport(set_path, attempt_id):
    return {
        "format": FORMAT,
        "clock_id": MONOTONIC_CLOCK_ID,
        "status": "complete",
        "phase": "complete",
        "action": "play",
        "read_only": False,
        "attempt_id": attempt_id,
        "target": {"pid": PID, "bundle_identifier": BUNDLE},
        "set_url": set_path.as_uri(),
        "play_started_at_monotonic_ns": 11_000_000_000,
        "play_on_observed_monotonic_ns": 11_100_000_000,
        "stop_pressed_at_monotonic_ns": 27_000_000_000,
        "stop_off_observed_monotonic_ns": 27_200_000_000,
        "latest_play_start_monotonic_nanoseconds": 14_000_000_000,
        "transport_before_stop": {
            "play": 1,
            "link": 0,
            "arrangement_record": 0,
            "session_record": 0,
        },
        "transport": {
            "play": 0,
            "link": 0,
            "arrangement_record": 0,
            "session_record": 0,
        },
        "play_readback": "verified",
        "stop_play_readback": "verified",
        "actions": {
            "play": {"outcome": "known"},
            "stop": {"outcome": "known"},
        },
    }


def invoke_one_case_cli(root, *, profile_name="one-case", external_tamper=None):
    set_path = root / "one-case.als"
    set_path.write_bytes(b"synthetic one-case Set identity")
    capture_path = root / "capture.json"
    transport_path = root / "transport.json"
    marker = {
        "event": "READY",
        "schema": READY_SCHEMA,
        "run_id": "synthetic-one-case-run",
        "source_uid": 7123,
        "process_id": LISTENER_PID,
        "connected": True,
        "clock_id": MONOTONIC_CLOCK_ID,
        "observed_monotonic_nanoseconds": 10_000_000_000,
    }
    capture = row5_assessed_capture(marker)
    capture["native"]["packets"][1]["observedMonotonicNanoseconds"] = 12_500_000_000
    capture["native"]["packetCollectionEndedMonotonicNanoseconds"] = 40_000_000_000
    writers_done = threading.Event()
    tamper_done = threading.Event()
    transport_report = None

    def external_actor():
        if not writers_done.wait(5):
            return
        artifact_path = {
            "capture": capture_path,
            "transport": transport_path,
        }[external_tamper]
        payload = json.loads(artifact_path.read_text(encoding="utf-8"))
        if external_tamper == "capture":
            payload["native"]["requestedSourceUID"] = 9002
        else:
            payload["play_readback"] = "unverified"
        artifact_path.write_text(json.dumps(payload), encoding="utf-8")
        tamper_done.set()

    tamper_thread = None
    if external_tamper is not None:
        tamper_thread = threading.Thread(target=external_actor, daemon=True)
        tamper_thread.start()

    def run_transport(_pid, **kwargs):
        nonlocal transport_report
        if kwargs.get("action") != "play":
            return {
                "status": "observed",
                "action": "inspect",
                "read_only": True,
                "guarded_action_eligible": True,
                "set_url": set_path.as_uri(),
                "target": {"pid": PID, "bundle_identifier": BUNDLE},
                "transport": {
                    "play": 0,
                    "link": 0,
                    "arrangement_record": 0,
                    "session_record": 0,
                },
            }
        transport_report = row5_assessed_transport(set_path, kwargs["_attempt_id"])
        transport_report.update(
            {
                "play_started_at_monotonic_ns": 11_000_000_000,
                "play_on_observed_monotonic_ns": 11_000_001_000,
                "stop_pressed_at_monotonic_ns": 13_000_000_000,
                "stop_off_observed_monotonic_ns": 13_000_001_000,
                "latest_play_start_monotonic_nanoseconds": 14_000_000_000,
                "arrangement_start": {
                    "bars": 1,
                    "beats": 1,
                    "subdivisions": 1,
                    "observed_at_monotonic_ns": 10_900_000_000,
                },
            }
        )
        kwargs["receipt_path"].write_text(
            json.dumps(transport_report), encoding="utf-8"
        )
        return transport_report

    def capture_source(out, _source_uid, **kwargs):
        kwargs["on_ready"](marker)
        out.write_text(json.dumps(capture), encoding="utf-8")
        writers_done.set()
        if external_tamper is not None and not tamper_done.wait(5):
            raise RuntimeError("external one-case artifact mutator did not finish")
        return capture

    arguments = [
        "midi",
        "capture-play",
        "--profile",
        profile_name,
        "--pid",
        str(PID),
        "--expected-bundle-id",
        BUNDLE,
        "--set",
        str(set_path),
        "--expected-output-count",
        "18",
        "--source-uid",
        "7123",
        "--capture-out",
        str(capture_path),
        "--transport-receipt",
        str(transport_path),
    ]
    if profile_name == "one-case-preflight":
        arguments.extend(
            [
                "--expected-source-name",
                "Mock IAC",
                "--expected-input-count",
                "12",
                "--input-route-name",
                "Mock Input",
                "--expected-track-name",
                "fixture:one-case:seed-anchor",
                "--expected-output-type",
                "IAC Driver (Studio Capture)",
                "--expected-output-channel",
                "Ch. 10",
            ]
        )
    output = StringIO()
    with (
        patch(
            "codex_devtools.row5_capture_play.platform.system", return_value="Darwin"
        ),
        patch(
            "codex_devtools.row5_capture_play.live_transport_control._compile_helper",
            return_value=subprocess.CompletedProcess([], 0, "", ""),
        ),
        patch(
            "codex_devtools.row5_capture_play.capture_source",
            side_effect=capture_source,
        ),
        patch(
            "codex_devtools.row5_capture_play.live_transport_control.run_live_transport",
            side_effect=run_transport,
        ),
        (
            patch(
                "codex_devtools.row5_capture_play._preflight_capture_play",
                return_value={"status": "passed"},
            )
            if profile_name == "one-case-preflight"
            else nullcontext()
        ),
        redirect_stdout(output),
    ):
        code = main(arguments)
    return (
        code,
        json.loads(output.getvalue()),
        capture_path,
        transport_path,
        capture,
        transport_report,
    )


def invoke_capture_cli_with_native_attempt(root, *, profile_name, native_attempt_mode):
    set_path = root / "attempt-check.als"
    set_path.write_bytes(b"synthetic attempt-correlation Set")
    capture_path = root / "capture.json"
    transport_path = root / "transport.json"
    marker = {
        "event": "READY",
        "schema": READY_SCHEMA,
        "run_id": "synthetic-attempt-check-run",
        "source_uid": 7123,
        "process_id": LISTENER_PID,
        "connected": True,
        "clock_id": MONOTONIC_CLOCK_ID,
        "observed_monotonic_nanoseconds": 10_000_000_000,
    }
    capture = row5_assessed_capture(marker)
    capture["native"]["packets"][1]["observedMonotonicNanoseconds"] = 12_500_000_000
    capture["native"]["packetCollectionEndedMonotonicNanoseconds"] = 40_000_000_000
    play_seconds = 16 if profile_name == "row5-stock-random" else 2
    stop_pressed = 11_000_000_000 + play_seconds * 1_000_000_000

    def compile_helper(_source, helper):
        helper.write_bytes(b"offline test helper")
        return subprocess.CompletedProcess(["swiftc"], 0, "", "")

    def capture_source(out, _source_uid, **kwargs):
        kwargs["on_ready"](marker)
        out.write_text(json.dumps(capture), encoding="utf-8")
        return capture

    def fake_native_helper(command, **_kwargs):
        expected_attempt = command[command.index("--attempt-id") + 1]
        native_attempt = {
            "foreign": "00000000-0000-0000-0000-000000000000",
            "matching": expected_attempt,
        }.get(native_attempt_mode)
        report = complete_play_report(set_path)
        report["play_for_seconds"] = play_seconds
        if native_attempt is not None:
            report["attempt_id"] = native_attempt
        report.update(
            {
                "play_started_at_monotonic_ns": 11_000_000_000,
                "play_on_observed_monotonic_ns": 11_000_001_000,
                "stop_pressed_at_monotonic_ns": stop_pressed,
                "stop_off_observed_monotonic_ns": stop_pressed + 1_000_000,
                "latest_play_start_monotonic_nanoseconds": 14_000_000_000,
            }
        )
        if profile_name != "row5-stock-random":
            report["arrangement_start"] = {
                "bars": 1,
                "beats": 1,
                "subdivisions": 1,
                "observed_at_monotonic_ns": 10_900_000_000,
            }
        return subprocess.CompletedProcess(command, 0, json.dumps(report), "")

    if profile_name == "row5-stock-random":
        arguments = [
            "midi",
            "row5-capture-play",
            "--pid",
            str(PID),
            "--expected-bundle-id",
            BUNDLE,
            "--set",
            str(set_path),
            "--expected-output-count",
            "18",
            "--source-uid",
            "7123",
            "--expected-source-name",
            "Mock Row5 Capture",
            "--expected-input-count",
            "12",
            "--input-route-name",
            "Mock Row5 Input",
            "--expected-track-name",
            "fixture:row5-full-preflight:seed-anchor",
            "--expected-output-type",
            "IAC Driver (Studio Capture)",
            "--expected-output-channel",
            "Ch. 10",
            "--capture-out",
            str(capture_path),
            "--transport-receipt",
            str(transport_path),
        ]
        preflight_patch = patch(
            "codex_devtools.row5_capture_play._preflight_capture_play",
            return_value={"status": "passed"},
        )
    else:
        arguments = [
            "midi",
            "capture-play",
            "--profile",
            profile_name,
            "--pid",
            str(PID),
            "--expected-bundle-id",
            BUNDLE,
            "--set",
            str(set_path),
            "--expected-output-count",
            "18",
            "--source-uid",
            "7123",
            "--capture-out",
            str(capture_path),
            "--transport-receipt",
            str(transport_path),
        ]
        if profile_name == "one-case-preflight":
            arguments.extend(
                [
                    "--expected-source-name",
                    "Mock IAC",
                    "--expected-input-count",
                    "12",
                    "--input-route-name",
                    "Mock Input",
                    "--expected-track-name",
                    "fixture:one-case:seed-anchor",
                    "--expected-output-type",
                    "IAC Driver (Studio Capture)",
                    "--expected-output-channel",
                    "Ch. 10",
                ]
            )
        preflight_patch = (
            patch(
                "codex_devtools.row5_capture_play._preflight_capture_play",
                return_value={"status": "passed"},
            )
            if profile_name == "one-case-preflight"
            else nullcontext()
        )

    output = StringIO()
    one_case_preflight_patch = (
        patch("codex_devtools.row5_capture_play._preflight_one_case_action_capacity")
        if profile_name == "one-case"
        else nullcontext()
    )
    with (
        patch(
            "codex_devtools.row5_capture_play.platform.system", return_value="Darwin"
        ),
        patch(
            "codex_devtools.row5_capture_play.live_transport_control._compile_helper",
            side_effect=compile_helper,
        ),
        patch(
            "codex_devtools.row5_capture_play.capture_source",
            side_effect=capture_source,
        ),
        patch(
            "codex_devtools.live_transport_control.run_live_midi_sync",
            return_value=zero_sync_baseline(),
        ),
        patch(
            "codex_devtools.live_transport_control.subprocess.run",
            side_effect=fake_native_helper,
        ),
        one_case_preflight_patch,
        preflight_patch,
        redirect_stdout(output),
    ):
        code = main(arguments)
    return code, json.loads(output.getvalue()), capture_path, transport_path


def invoke_row5_cli(
    root,
    *,
    mutate_capture=None,
    mutate_transport=None,
    write_capture=True,
    write_transport=True,
    symlink_capture=False,
    symlink_transport=False,
    external_tamper=None,
    deep_receipt_json=None,
):
    set_path = root / "case.als"
    set_path.write_bytes(b"synthetic Row5 Set identity")
    capture_path = root / "capture.json"
    transport_path = root / "transport.json"
    marker = {
        "event": "READY",
        "schema": READY_SCHEMA,
        "run_id": "synthetic-row5-run",
        "source_uid": 7123,
        "process_id": LISTENER_PID,
        "connected": True,
        "clock_id": MONOTONIC_CLOCK_ID,
        "observed_monotonic_nanoseconds": 10_000_000_000,
    }
    capture = row5_assessed_capture(marker)
    if mutate_capture is not None:
        mutate_capture(capture, marker)
    writers_done = threading.Event()
    tamper_done = threading.Event()

    def external_actor():
        if not writers_done.wait(5):
            return
        artifact_name = external_tamper.split("-", maxsplit=1)[0]
        artifact_path = {
            "capture": capture_path,
            "transport": transport_path,
        }[artifact_name]
        if external_tamper.endswith("-fifo"):
            artifact_path.unlink()
            os.mkfifo(artifact_path)
            tamper_done.set()
            return
        if external_tamper.endswith("-malformed"):
            artifact_path.write_text("{not valid JSON", encoding="utf-8")
            tamper_done.set()
            return
        if external_tamper.endswith("-oversized"):
            with artifact_path.open("r+b") as stream:
                stream.truncate(MAX_RECEIPT_ARTIFACT_BYTES + 1)
            tamper_done.set()
            return
        if external_tamper.endswith("-deep"):
            artifact_path.write_text(deep_receipt_json, encoding="utf-8")
            tamper_done.set()
            return
        if external_tamper.endswith("-duplicate"):
            content = artifact_path.read_text(encoding="utf-8")
            if artifact_name == "capture":
                needle = '"status": "captured",'
            else:
                needle = '"play_readback": "verified",'
            content = content.replace(needle, f"{needle}\n  {needle}", 1)
            artifact_path.write_text(content, encoding="utf-8")
            tamper_done.set()
            return
        payload = json.loads(artifact_path.read_text(encoding="utf-8"))
        if external_tamper == "capture":
            payload["native"]["requestedSourceUID"] = 9002
        elif external_tamper == "capture-false":
            payload["native"]["packets"][1]["bytes"][2] = False
        elif external_tamper == "transport-false":
            payload["transport"]["play"] = False
        else:
            payload["play_readback"] = "unverified"
        artifact_path.write_text(json.dumps(payload), encoding="utf-8")
        tamper_done.set()

    tamper_thread = None
    if external_tamper is not None:
        tamper_thread = threading.Thread(target=external_actor, daemon=True)
        tamper_thread.start()

    def capture_source(out, _source_uid, **kwargs):
        kwargs["on_ready"](marker)
        if write_capture:
            if symlink_capture:
                target = out.with_name("capture-target.json")
                target.write_text(json.dumps(capture), encoding="utf-8")
                out.symlink_to(target)
            else:
                out.write_text(json.dumps(capture), encoding="utf-8")
        if external_tamper is not None:
            writers_done.set()
            if not tamper_done.wait(5):
                raise RuntimeError("external artifact mutator did not finish")
        return capture

    def run_transport(_pid, **kwargs):
        report = row5_assessed_transport(set_path, kwargs["_attempt_id"])
        if mutate_transport is not None:
            mutate_transport(report)
        if write_transport:
            if symlink_transport:
                target = kwargs["receipt_path"].with_name("transport-target.json")
                target.write_text(json.dumps(report), encoding="utf-8")
                kwargs["receipt_path"].symlink_to(target)
            else:
                kwargs["receipt_path"].write_text(json.dumps(report), encoding="utf-8")
        return report

    output = StringIO()
    with (
        patch(
            "codex_devtools.row5_capture_play.platform.system", return_value="Darwin"
        ),
        patch(
            "codex_devtools.row5_capture_play._preflight_capture_play",
            return_value={"status": "passed"},
        ),
        patch(
            "codex_devtools.row5_capture_play.live_transport_control._compile_helper",
            return_value=subprocess.CompletedProcess([], 0, "", ""),
        ),
        patch(
            "codex_devtools.row5_capture_play.capture_source",
            side_effect=capture_source,
        ),
        patch(
            "codex_devtools.row5_capture_play.live_transport_control.run_live_transport",
            side_effect=run_transport,
        ),
        redirect_stdout(output),
    ):
        code = main(
            [
                "midi",
                "row5-capture-play",
                "--pid",
                str(PID),
                "--expected-bundle-id",
                BUNDLE,
                "--set",
                str(set_path),
                "--expected-output-count",
                "18",
                "--source-uid",
                "7123",
                "--expected-source-name",
                "Mock Row5 Capture",
                "--expected-input-count",
                "12",
                "--input-route-name",
                "Mock Row5 Input",
                "--expected-track-name",
                "fixture:row5-full-preflight:seed-anchor",
                "--expected-output-type",
                "IAC Driver (Studio Capture)",
                "--expected-output-channel",
                "Ch. 10",
                "--capture-out",
                str(capture_path),
                "--transport-receipt",
                str(transport_path),
            ]
        )
    return code, json.loads(output.getvalue()), capture_path, transport_path


class Row5CapturePlayTests(unittest.TestCase):
    def test_row5_cli_fails_closed_on_fifo_receipts_without_blocking(self):
        script = """
import stat
import sys
import tempfile
from pathlib import Path
sys.path.insert(0, "tests")
from test_row5_capture_play import invoke_row5_cli

artifact_name = sys.argv[1]
with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
    code, result, capture_path, transport_path = invoke_row5_cli(
        Path(temporary), external_tamper=f"{artifact_name}-fifo"
    )
    artifact_path = capture_path if artifact_name == "capture" else transport_path
    assert stat.S_ISFIFO(artifact_path.lstat().st_mode)
    assert code == 1
    assert result["status"] == "failed"
    assert artifact_name not in result["artifacts"]
"""
        root = Path(__file__).resolve().parents[1]
        for artifact_name in ("capture", "transport"):
            with self.subTest(artifact=artifact_name):
                completed = subprocess.run(
                    [sys.executable, "-c", script, artifact_name],
                    cwd=root,
                    capture_output=True,
                    check=False,
                    text=True,
                    timeout=8,
                )
                self.assertEqual(
                    completed.returncode,
                    0,
                    msg=f"FIFO child failed: {completed.stdout}\n{completed.stderr}",
                )

    def test_timing_decodes_coalesced_messages_and_refuses_unassessable_bytes(self):
        from codex_devtools.row5_capture_play import assess_one_case_timing

        billion = 1_000_000_000
        set_path = Path("/private/tmp/case.als")
        ready = {
            "clock_id": MONOTONIC_CLOCK_ID,
            "observed_monotonic_nanoseconds": 10 * billion,
        }
        capture = {
            "native": {
                "clock_id": MONOTONIC_CLOCK_ID,
                "startedMonotonicNanoseconds": 9 * billion,
                "packetCollectionEndedMonotonicNanoseconds": 40 * billion,
                "packets": [
                    {
                        "sourceUniqueID": 7123,
                        "coreMIDITimestamp": 500,
                        "observedMonotonicNanoseconds": 12 * billion,
                        "sequence": 5,
                        "bytes": [
                            0x90,
                            60,
                            100,
                            0x80,
                            60,
                            0,
                            0x90,
                            67,
                            100,
                            0x90,
                            67,
                            0,
                            0xB0,
                            1,
                            64,
                        ],
                    }
                ],
            }
        }
        transport = complete_play_report(set_path)
        transport.update(
            {
                "clock_id": MONOTONIC_CLOCK_ID,
                "play_started_at_monotonic_ns": 11 * billion,
                "play_on_observed_monotonic_ns": 11 * billion + 10,
                "stop_pressed_at_monotonic_ns": 13 * billion,
                "stop_off_observed_monotonic_ns": 13 * billion + 20,
                "latest_play_start_monotonic_nanoseconds": 27 * billion,
                "arrangement_start": {
                    "bars": 1,
                    "beats": 1,
                    "subdivisions": 1,
                    "observed_at_monotonic_ns": 10_900_000_000,
                },
            }
        )
        args = {
            "pid": PID,
            "bundle_id": BUNDLE,
            "set_path": set_path,
            "source_uid": 7123,
        }

        timing = assess_one_case_timing(ready, capture, transport, **args)
        self.assertEqual(timing["status"], "passed")
        self.assertTrue(timing["packet_messages_assessable"])
        self.assertEqual(timing["raw_releases"]["note_on_count"], 2)
        self.assertEqual(timing["raw_releases"]["note_off_count"], 2)
        self.assertEqual(
            [event["pitch"] for event in timing["raw_releases"]["events"]],
            [60, 60, 67, 67],
        )
        self.assertEqual(
            [event["kind"] for event in timing["raw_releases"]["events"]],
            ["note_on", "note_off", "note_on", "note_off"],
        )
        self.assertEqual(
            [event["byte_offset"] for event in timing["raw_releases"]["events"]],
            [0, 3, 6, 9],
        )
        self.assertTrue(
            all(
                event["sequence"] == 5
                and event["source_unique_id"] == 7123
                and event["observed_monotonic_nanoseconds"] == 12 * billion
                and event["core_midi_timestamp"] == 500
                for event in timing["raw_releases"]["events"]
            )
        )

        # A coalesced payload containing extra unmatched notes must not be
        # discarded as if no note activity occurred.
        capture["native"]["packets"] = [
            {
                "sourceUniqueID": 7123,
                "coreMIDITimestamp": 501,
                "observedMonotonicNanoseconds": 12 * billion,
                "sequence": 5,
                "bytes": [0x90, 64, 100, 0x90, 67, 100],
            }
        ]
        timing = assess_one_case_timing(ready, capture, transport, **args)
        self.assertEqual(timing["status"], "failed")
        self.assertFalse(timing["raw_releases"]["zero_note_debt"])
        self.assertEqual(
            [event["pitch"] for event in timing["raw_releases"]["events"]],
            [64, 67],
        )

        for malformed in ([0x90, 60], [0x90, 60, 100, 0x80], [0xF0, 1, 0xF7]):
            with self.subTest(malformed=malformed):
                capture["native"]["packets"] = [
                    {
                        "sourceUniqueID": 7123,
                        "coreMIDITimestamp": 502,
                        "observedMonotonicNanoseconds": 12 * billion,
                        "sequence": 5,
                        "bytes": malformed,
                    }
                ]
                timing = assess_one_case_timing(ready, capture, transport, **args)
                self.assertEqual(timing["status"], "failed")
                self.assertFalse(timing["packet_messages_assessable"])
                self.assertFalse(timing["play_note_release"]["passed"])
                self.assertTrue(timing["packet_message_errors"])

    def test_timing_refuses_cross_packet_note_order_without_strict_coremidi_time(self):
        from codex_devtools.row5_capture_play import assess_one_case_timing

        billion = 1_000_000_000
        set_path = Path("/private/tmp/case.als")
        ready = {
            "clock_id": MONOTONIC_CLOCK_ID,
            "observed_monotonic_nanoseconds": 10 * billion,
        }
        transport = complete_play_report(set_path)
        transport.update(
            {
                "clock_id": MONOTONIC_CLOCK_ID,
                "play_started_at_monotonic_ns": 11 * billion,
                "play_on_observed_monotonic_ns": 11 * billion + 10,
                "stop_pressed_at_monotonic_ns": 13 * billion,
                "stop_off_observed_monotonic_ns": 13 * billion + 20,
                "latest_play_start_monotonic_nanoseconds": 27 * billion,
                "arrangement_start": {
                    "bars": 1,
                    "beats": 1,
                    "subdivisions": 1,
                    "observed_at_monotonic_ns": 10_900_000_000,
                },
            }
        )
        args = {
            "pid": PID,
            "bundle_id": BUNDLE,
            "set_path": set_path,
            "source_uid": 7123,
        }

        def assess(core_timestamps):
            packets = [
                {
                    "sourceUniqueID": 7123,
                    "observedMonotonicNanoseconds": 12 * billion,
                    "sequence": index,
                    "bytes": raw,
                }
                for index, raw in enumerate(([0x90, 60, 100], [0x80, 60, 0]))
            ]
            for packet, timestamp in zip(packets, core_timestamps, strict=True):
                if timestamp is not None:
                    packet["coreMIDITimestamp"] = timestamp
            capture = {
                "native": {
                    "clock_id": MONOTONIC_CLOCK_ID,
                    "startedMonotonicNanoseconds": 9 * billion,
                    "packetCollectionEndedMonotonicNanoseconds": 40 * billion,
                    "packets": packets,
                }
            }
            return assess_one_case_timing(ready, capture, transport, **args)

        for case, timestamps in (
            ("inverted", (200, 100)),
            ("equal-across-packets", (200, 200)),
            ("zero-sentinel", (0, 100)),
            ("missing", (100, None)),
        ):
            with self.subTest(case=case):
                timing = assess(timestamps)
                self.assertEqual(timing["status"], "failed")
                self.assertFalse(timing["note_event_order_assessable"])
                self.assertTrue(timing["note_event_order_errors"])
                self.assertFalse(timing["raw_releases"]["passed"])
                self.assertFalse(timing["raw_releases"]["zero_note_debt"])
                self.assertFalse(timing["play_note_release"]["passed"])
                self.assertFalse(
                    timing["play_note_release"]["all_play_note_debt_released"]
                )

    def test_equal_tick_packets_with_distinct_notes_are_admitted(self):
        from codex_devtools.row5_capture_play import assess_one_case_timing

        billion = 1_000_000_000
        set_path = Path("/private/tmp/case.als")
        ready = {
            "clock_id": MONOTONIC_CLOCK_ID,
            "observed_monotonic_nanoseconds": 10 * billion,
        }
        capture = {
            "native": {
                "clock_id": MONOTONIC_CLOCK_ID,
                "startedMonotonicNanoseconds": 9 * billion,
                "packetCollectionEndedMonotonicNanoseconds": 40 * billion,
                "packets": [
                    {
                        "sourceUniqueID": 7123,
                        "sequence": 0,
                        "coreMIDITimestamp": 500,
                        "observedMonotonicNanoseconds": 12 * billion,
                        "bytes": [0x90, 60, 100, 0x80, 60, 0],
                    },
                    {
                        "sourceUniqueID": 7123,
                        "sequence": 1,
                        "coreMIDITimestamp": 500,
                        "observedMonotonicNanoseconds": 13 * billion,
                        "bytes": [0x90, 67, 100, 0x80, 67, 0],
                    },
                ],
            }
        }
        transport = complete_play_report(set_path)
        transport.update(
            {
                "clock_id": MONOTONIC_CLOCK_ID,
                "play_started_at_monotonic_ns": 11 * billion,
                "play_on_observed_monotonic_ns": 11 * billion + 10,
                "stop_pressed_at_monotonic_ns": 15 * billion,
                "stop_off_observed_monotonic_ns": 15 * billion + 20,
                "latest_play_start_monotonic_nanoseconds": 27 * billion,
                "arrangement_start": {
                    "bars": 1,
                    "beats": 1,
                    "subdivisions": 1,
                    "observed_at_monotonic_ns": 10_900_000_000,
                },
            }
        )

        timing = assess_one_case_timing(
            ready,
            capture,
            transport,
            pid=PID,
            bundle_id=BUNDLE,
            set_path=set_path,
            source_uid=7123,
        )
        self.assertEqual(timing["status"], "passed")
        self.assertTrue(timing["note_event_order_assessable"])
        self.assertTrue(timing["raw_releases"]["passed"])
        self.assertTrue(timing["play_note_release"]["passed"])
        self.assertEqual(timing["play_note_release"]["matched_release_count"], 2)
        self.assertEqual(
            [
                (event["sequence"], event["pitch"], event["byte_offset"])
                for event in timing["raw_releases"]["events"]
            ],
            [(0, 60, 0), (0, 60, 3), (1, 67, 0), (1, 67, 3)],
        )

        capture["native"]["packets"] = [
            {
                "sourceUniqueID": 7123,
                "sequence": sequence,
                "coreMIDITimestamp": 600 + sequence // 6,
                "observedMonotonicNanoseconds": 12 * billion,
                "bytes": [0x90, 60 + sequence, 100, 0x80, 60 + sequence, 0],
            }
            for sequence in range(36)
        ]
        timing = assess_one_case_timing(
            ready,
            capture,
            transport,
            pid=PID,
            bundle_id=BUNDLE,
            set_path=set_path,
            source_uid=7123,
        )
        self.assertEqual(timing["status"], "passed")
        self.assertTrue(timing["note_event_order_assessable"])
        self.assertTrue(timing["raw_releases"]["passed"])
        self.assertTrue(timing["play_note_release"]["passed"])
        self.assertEqual(timing["play_note_release"]["matched_release_count"], 36)

    def test_long_strictly_ordered_note_trace_does_not_consume_tie_budget(self):
        from codex_devtools.row5_capture_play import assess_one_case_timing

        billion = 1_000_000_000
        set_path = Path("/private/tmp/case.als")
        ready = {
            "clock_id": MONOTONIC_CLOCK_ID,
            "observed_monotonic_nanoseconds": 10 * billion,
        }
        transport = complete_play_report(set_path)
        transport.update(
            {
                "clock_id": MONOTONIC_CLOCK_ID,
                "play_started_at_monotonic_ns": 11 * billion,
                "play_on_observed_monotonic_ns": 11 * billion + 10,
                "stop_pressed_at_monotonic_ns": 13 * billion,
                "stop_off_observed_monotonic_ns": 13 * billion + 20,
                "latest_play_start_monotonic_nanoseconds": 27 * billion,
                "arrangement_start": {
                    "bars": 1,
                    "beats": 1,
                    "subdivisions": 1,
                    "observed_at_monotonic_ns": 10_900_000_000,
                },
            }
        )

        for packet_count in (4096, 4097):
            with self.subTest(packet_count=packet_count):
                capture = {
                    "native": {
                        "clock_id": MONOTONIC_CLOCK_ID,
                        "startedMonotonicNanoseconds": 9 * billion,
                        "packetCollectionEndedMonotonicNanoseconds": 40 * billion,
                        "packets": [
                            {
                                "sourceUniqueID": 7123,
                                "sequence": sequence,
                                "coreMIDITimestamp": sequence + 1,
                                "observedMonotonicNanoseconds": 12 * billion,
                                "bytes": [
                                    0x90,
                                    60 + sequence % 12,
                                    100,
                                    0x80,
                                    60 + sequence % 12,
                                    0,
                                ],
                            }
                            for sequence in range(packet_count)
                        ],
                    }
                }
                timing = assess_one_case_timing(
                    ready,
                    capture,
                    transport,
                    pid=PID,
                    bundle_id=BUNDLE,
                    set_path=set_path,
                    source_uid=7123,
                )
                self.assertEqual(timing["status"], "passed")
                self.assertEqual(timing["packet_count"], packet_count)
                self.assertTrue(timing["note_event_order_assessable"])
                self.assertEqual(timing["raw_releases"]["note_on_count"], packet_count)
                self.assertEqual(
                    timing["play_note_release"]["matched_release_count"],
                    packet_count,
                )

    def test_overlapping_equal_tick_work_still_fails_closed_at_global_budget(self):
        from codex_devtools.row5_capture_play import assess_one_case_timing

        billion = 1_000_000_000
        set_path = Path("/private/tmp/case.als")
        ready = {
            "clock_id": MONOTONIC_CLOCK_ID,
            "observed_monotonic_nanoseconds": 10 * billion,
        }
        capture = {
            "native": {
                "clock_id": MONOTONIC_CLOCK_ID,
                "startedMonotonicNanoseconds": 9 * billion,
                "packetCollectionEndedMonotonicNanoseconds": 40 * billion,
                "packets": [
                    {
                        "sourceUniqueID": 7123,
                        "sequence": sequence,
                        "coreMIDITimestamp": 500,
                        "observedMonotonicNanoseconds": 12 * billion,
                        "bytes": ([0x90, 60, 100] if sequence < 7 else [0x80, 60, 0]),
                    }
                    for sequence in range(13)
                ],
            }
        }
        transport = complete_play_report(set_path)
        transport.update(
            {
                "clock_id": MONOTONIC_CLOCK_ID,
                "play_started_at_monotonic_ns": 11 * billion,
                "play_on_observed_monotonic_ns": 11 * billion + 10,
                "stop_pressed_at_monotonic_ns": 13 * billion,
                "stop_off_observed_monotonic_ns": 13 * billion + 20,
                "latest_play_start_monotonic_nanoseconds": 27 * billion,
                "arrangement_start": {
                    "bars": 1,
                    "beats": 1,
                    "subdivisions": 1,
                    "observed_at_monotonic_ns": 10_900_000_000,
                },
            }
        )

        timing = assess_one_case_timing(
            ready,
            capture,
            transport,
            pid=PID,
            bundle_id=BUNDLE,
            set_path=set_path,
            source_uid=7123,
        )
        self.assertEqual(timing["status"], "failed")
        self.assertFalse(timing["note_event_order_assessable"])
        self.assertIn(
            "global order bound", timing["note_event_order_errors"][0]["reason"]
        )
        self.assertIsNone(timing["play_note_release"]["matched_release_count"])

    def test_equal_tick_order_checks_play_boundary_classification(self):
        from codex_devtools.row5_capture_play import assess_one_case_timing

        billion = 1_000_000_000
        set_path = Path("/private/tmp/case.als")
        ready = {
            "clock_id": MONOTONIC_CLOCK_ID,
            "observed_monotonic_nanoseconds": 10 * billion,
        }
        capture = {
            "native": {
                "clock_id": MONOTONIC_CLOCK_ID,
                "startedMonotonicNanoseconds": 9 * billion,
                "packetCollectionEndedMonotonicNanoseconds": 40 * billion,
                "packets": [
                    {
                        "sourceUniqueID": 7123,
                        "sequence": 0,
                        "coreMIDITimestamp": 100,
                        "observedMonotonicNanoseconds": 10_500_000_000,
                        "bytes": [0x90, 60, 100],
                    },
                    {
                        "sourceUniqueID": 7123,
                        "sequence": 1,
                        "coreMIDITimestamp": 200,
                        "observedMonotonicNanoseconds": 10_600_000_000,
                        "bytes": [0x80, 60, 0],
                    },
                    {
                        "sourceUniqueID": 7123,
                        "sequence": 2,
                        "coreMIDITimestamp": 200,
                        "observedMonotonicNanoseconds": 12 * billion,
                        "bytes": [0x90, 60, 100],
                    },
                ],
            }
        }
        transport = complete_play_report(set_path)
        transport.update(
            {
                "clock_id": MONOTONIC_CLOCK_ID,
                "play_started_at_monotonic_ns": 11 * billion,
                "play_on_observed_monotonic_ns": 11 * billion + 10,
                "stop_pressed_at_monotonic_ns": 13 * billion,
                "stop_off_observed_monotonic_ns": 13 * billion + 20,
                "latest_play_start_monotonic_nanoseconds": 27 * billion,
                "arrangement_start": {
                    "bars": 1,
                    "beats": 1,
                    "subdivisions": 1,
                    "observed_at_monotonic_ns": 10_900_000_000,
                },
            }
        )

        timing = assess_one_case_timing(
            ready,
            capture,
            transport,
            pid=PID,
            bundle_id=BUNDLE,
            set_path=set_path,
            source_uid=7123,
        )
        self.assertEqual(timing["status"], "failed")
        self.assertFalse(timing["note_event_order_assessable"])
        self.assertIn(
            "cross-packet order changes", timing["note_event_order_errors"][0]["reason"]
        )
        self.assertFalse(timing["raw_releases"]["passed"])
        self.assertFalse(timing["play_note_release"]["passed"])
        self.assertIsNone(timing["play_note_release"]["matched_release_count"])

    def test_transport_and_capture_sources_share_uptime_clock_and_real_boundaries(self):
        root = Path(__file__).resolve().parents[1] / "codex_devtools"
        transport = (root / "live_transport.swift").read_text(encoding="utf-8")
        capture = (root / "midi_source_capture.swift").read_text(encoding="utf-8")
        self.assertIn("DispatchTime.now().uptimeNanoseconds", transport)
        self.assertIn('"clock_id": transportClockID', transport)
        self.assertIn('receipt["stop_attempt_at_monotonic_ns"] = $0', transport)
        self.assertIn('receipt["stop_play_readback_at_monotonic_ns"] = $0', transport)
        self.assertIn(
            'receipt["stop_attempt_at_monotonic_ns_decimal"] = String($0)',
            transport,
        )
        self.assertIn(
            'receipt["stop_play_readback_at_monotonic_ns_decimal"] = String($0)',
            transport,
        )
        self.assertIn("DispatchTime.now().uptimeNanoseconds", capture)
        for field in (
            'receipt["play_started_at_monotonic_ns"] = $0',
            'receipt["play_on_observed_monotonic_ns"] = $0',
            'receipt["stop_pressed_at_monotonic_ns"] = $0',
            'receipt["stop_off_observed_monotonic_ns"] = $0',
        ):
            self.assertIn(field, transport)
        self.assertIn(
            "observedMonotonicNanoseconds: DispatchTime.now().uptimeNanoseconds",
            capture,
        )
        self.assertIn(
            '"observed_monotonic_nanoseconds": DispatchTime.now().uptimeNanoseconds',
            capture,
        )

    def test_observe_only_admission_refuses_before_listener_or_play(self):
        from codex_devtools.row5_capture_play import capture_stock_random

        with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
            root = Path(temporary)
            set_path = root / "case.als"
            set_path.write_bytes(b"offline Set fixture")
            settings = {"title": "Settings", "identity": "window-123"}
            transport = {
                "status": "observed",
                "action": "inspect",
                "read_only": True,
                "guarded_action_eligible": False,
                "set_url": set_path.as_uri(),
                "target": {"pid": PID, "bundle_identifier": BUNDLE},
                "transport": {
                    "play": 0,
                    "link": 0,
                    "arrangement_record": 0,
                    "session_record": 0,
                },
            }
            sync = {
                "status": "observed",
                "read_only": True,
                "expected_output_count": 18,
                "settings_window": settings,
                "outputs": [{"value": 0} for _ in range(18)],
            }
            inputs = {
                "status": "observed",
                "read_only": True,
                "expected_input_count": 12,
                "settings_window": settings,
                "checkboxes": [
                    {
                        "description": f"IAC Driver Studio Capture: MIDI Input: {flag}",
                        "value": 0,
                    }
                    for flag in ("Track", "Sync", "Remote Control")
                ],
            }
            with (
                patch(
                    "codex_devtools.row5_capture_play.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "codex_devtools.row5_capture_play.live_transport_control.run_live_transport",
                    return_value=transport,
                ) as inspect_transport,
                patch(
                    "codex_devtools.row5_capture_play.run_live_midi_sync",
                    return_value=sync,
                ),
                patch(
                    "codex_devtools.row5_capture_play.run_live_midi_inputs",
                    return_value=inputs,
                ),
                patch(
                    "codex_devtools.row5_capture_play.midi_endpoints",
                    return_value=[
                        {
                            "direction": "source",
                            "uniqueID": 7123,
                            "offline": False,
                            "name": "Mock IAC",
                            "displayName": "Mock IAC",
                        }
                    ],
                ),
                patch(
                    "codex_devtools.row5_capture_play.observe_live_track_output_route",
                    return_value={
                        "status": "observed",
                        "read_only": True,
                        "set_url": set_path.as_uri(),
                        "set_sha256": hashlib.sha256(set_path.read_bytes()).hexdigest(),
                        "target": {"pid": PID, "bundle_identifier": BUNDLE},
                        "track_name": "fixture:refocus-01a20a4f:seed-anchor",
                        "output_type": "IAC Driver (Studio Capture)",
                        "output_channel": "Ch. 10",
                    },
                ) as route_read,
                patch("codex_devtools.row5_capture_play.capture_source") as capture,
                patch(
                    "codex_devtools.row5_capture_play.live_transport_control._compile_helper"
                ) as compile_helper,
            ):
                result = capture_stock_random(
                    pid=PID,
                    expected_bundle_id=BUNDLE,
                    set_path=set_path,
                    source_uid=7123,
                    expected_source_name="Mock IAC",
                    expected_input_count=12,
                    input_route_name="IAC Driver Studio Capture",
                    expected_track_name="fixture:refocus-01a20a4f:seed-anchor",
                    expected_output_type="IAC Driver (Studio Capture)",
                    expected_output_channel="Ch. 10",
                    expected_output_count=18,
                    capture_out=root / "capture.json",
                    transport_receipt=root / "transport.json",
                )
        self.assertEqual(result["status"], "refused")
        self.assertEqual(result["phase"], "pre-listener-preflight")
        self.assertIn("outside guarded Play action bounds", result["error"])
        self.assertRegex(result["attempt_id"], r"^[0-9a-f-]{36}$")
        self.assertEqual(result["transport_outcome"]["status"], "not_attempted")
        capture.assert_not_called()
        compile_helper.assert_not_called()
        route_read.assert_called_once()
        inspect_transport.assert_called_once_with(
            PID,
            expected_bundle_id=BUNDLE,
            set_path=set_path,
        )

    def test_one_case_observe_only_admission_refuses_before_ready_or_play(self):
        from codex_devtools.row5_capture_play import capture_one_case_preflight

        with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
            root = Path(temporary)
            set_path = root / "one-case.als"
            set_path.write_bytes(b"offline one-case fixture")
            settings = {"title": "Settings", "identity": "window-123"}
            transport = {
                "status": "observed",
                "action": "inspect",
                "read_only": True,
                "guarded_action_eligible": False,
                "set_url": set_path.as_uri(),
                "target": {"pid": PID, "bundle_identifier": BUNDLE},
                "transport": {
                    "play": 0,
                    "link": 0,
                    "arrangement_record": 0,
                    "session_record": 0,
                },
            }
            sync = {
                "status": "observed",
                "read_only": True,
                "expected_output_count": 18,
                "settings_window": settings,
                "outputs": [{"value": 0} for _ in range(18)],
            }
            inputs = {
                "status": "observed",
                "read_only": True,
                "expected_input_count": 12,
                "settings_window": settings,
                "checkboxes": [
                    {
                        "description": f"Mock Input: MIDI Input: {flag}",
                        "value": 0,
                    }
                    for flag in ("Track", "Sync", "Remote Control")
                ],
            }
            with (
                patch(
                    "codex_devtools.row5_capture_play.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "codex_devtools.row5_capture_play.live_transport_control.run_live_transport",
                    return_value=transport,
                ) as run_transport,
                patch(
                    "codex_devtools.row5_capture_play.run_live_midi_sync",
                    return_value=sync,
                ),
                patch(
                    "codex_devtools.row5_capture_play.run_live_midi_inputs",
                    return_value=inputs,
                ),
                patch(
                    "codex_devtools.row5_capture_play.midi_endpoints",
                    return_value=[
                        {
                            "direction": "source",
                            "uniqueID": 7123,
                            "offline": False,
                            "name": "Mock IAC",
                            "displayName": "Mock IAC",
                        }
                    ],
                ),
                patch(
                    "codex_devtools.row5_capture_play.observe_live_track_output_route",
                    return_value={
                        "status": "observed",
                        "read_only": True,
                        "set_url": set_path.as_uri(),
                        "set_sha256": hashlib.sha256(set_path.read_bytes()).hexdigest(),
                        "target": {"pid": PID, "bundle_identifier": BUNDLE},
                        "track_name": "fixture:one-case:seed-anchor",
                        "output_type": "IAC Driver (Studio Capture)",
                        "output_channel": "Ch. 10",
                    },
                ),
                patch("codex_devtools.row5_capture_play.capture_source") as listener,
                patch(
                    "codex_devtools.row5_capture_play.live_transport_control._compile_helper"
                ) as compile_helper,
            ):
                result = capture_one_case_preflight(
                    pid=PID,
                    expected_bundle_id=BUNDLE,
                    set_path=set_path,
                    source_uid=7123,
                    expected_source_name="Mock IAC",
                    expected_input_count=12,
                    input_route_name="Mock Input",
                    expected_track_name="fixture:one-case:seed-anchor",
                    expected_output_type="IAC Driver (Studio Capture)",
                    expected_output_channel="Ch. 10",
                    expected_output_count=18,
                    capture_out=root / "capture.json",
                    transport_receipt=root / "transport.json",
                )

        self.assertEqual(result["status"], "refused")
        self.assertEqual(result["phase"], "pre-listener-preflight")
        self.assertIn("outside guarded Play action bounds", result["error"])
        self.assertIsNone(result["capture"])
        self.assertEqual(result["transport_outcome"]["status"], "not_attempted")
        self.assertNotIn("ready", result)
        run_transport.assert_called_once_with(
            PID,
            expected_bundle_id=BUNDLE,
            set_path=set_path,
        )
        listener.assert_not_called()
        compile_helper.assert_not_called()

    def test_legacy_one_case_capacity_refusal_precedes_listener_and_ready(self):
        from codex_devtools.row5_capture_play import capture_one_case

        with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
            root = Path(temporary)
            set_path = root / "legacy-one-case.als"
            set_path.write_bytes(b"offline legacy one-case fixture")
            transport = {
                "status": "observed",
                "action": "inspect",
                "read_only": True,
                "guarded_action_eligible": False,
                "set_url": set_path.as_uri(),
                "target": {"pid": PID, "bundle_identifier": BUNDLE},
                "transport": {
                    "play": 0,
                    "link": 0,
                    "arrangement_record": 0,
                    "session_record": 0,
                },
            }
            with (
                patch(
                    "codex_devtools.row5_capture_play.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "codex_devtools.row5_capture_play.live_transport_control.run_live_transport",
                    return_value=transport,
                ) as run_transport,
                patch("codex_devtools.row5_capture_play.capture_source") as listener,
                patch(
                    "codex_devtools.row5_capture_play.live_transport_control._compile_helper"
                ) as compile_helper,
            ):
                result = capture_one_case(
                    pid=PID,
                    expected_bundle_id=BUNDLE,
                    set_path=set_path,
                    source_uid=7123,
                    expected_output_count=18,
                    capture_out=root / "capture.json",
                    transport_receipt=root / "transport.json",
                )

        self.assertEqual(result["status"], "refused")
        self.assertEqual(result["phase"], "pre-listener-preflight")
        self.assertIn("outside guarded Play action bounds", result["error"])
        self.assertIsNone(result["capture"])
        self.assertEqual(result["transport_outcome"]["status"], "not_attempted")
        self.assertNotIn("ready", result)
        run_transport.assert_called_once_with(
            PID,
            expected_bundle_id=BUNDLE,
            set_path=set_path,
        )
        listener.assert_not_called()
        compile_helper.assert_not_called()

    def test_row5_and_one_case_callers_use_public_inspect_default(self):
        from codex_devtools.row5_capture_play import capture_one_case_preflight

        callers = (
            ("ordinary Row5", capture_stock_random),
            ("one-case-preflight", capture_one_case_preflight),
        )
        for name, caller in callers:
            for route_case, observed_channel in (
                ("matching route", "Ch. 10"),
                ("wrong route", "Ch. 11"),
            ):
                with (
                    self.subTest(caller=name, route=route_case),
                    tempfile.TemporaryDirectory(dir="/private/tmp") as temporary,
                ):
                    root = Path(temporary)
                    set_path = root / "case.als"
                    set_path.write_bytes(b"offline transport validation fixture")
                    settings = {"title": "Settings", "identity": "settings-window"}
                    sync = {
                        "status": "observed",
                        "read_only": True,
                        "expected_output_count": 18,
                        "settings_window": settings,
                        "outputs": [{"value": 0} for _ in range(18)],
                    }
                    inputs = {
                        "status": "observed",
                        "read_only": True,
                        "expected_input_count": 12,
                        "settings_window": settings,
                        "checkboxes": [
                            {
                                "description": f"Mock Input: MIDI Input: {flag}",
                                "value": 0,
                            }
                            for flag in ("Track", "Sync", "Remote Control")
                        ],
                    }
                    snapshots = [
                        row5_route_snapshot(
                            set_path,
                            output_channel=observed_channel,
                        )
                        for _ in range(4)
                    ]
                    native_actions = []

                    def run_native(
                        command,
                        *,
                        _native_actions=native_actions,
                        _set_path=set_path,
                        **_kwargs,
                    ):
                        action_index = command.index("--action")
                        action = command[action_index + 1]
                        _native_actions.append(action)
                        self.assertEqual(action, "inspect")
                        self.assertNotIn("--execute", command)
                        return subprocess.CompletedProcess(
                            command,
                            0,
                            json.dumps(row5_transport_inspection(_set_path)),
                            "",
                        )

                    def compile_helper(_source, helper):
                        helper.write_bytes(b"offline prepared helper")
                        return subprocess.CompletedProcess(["swiftc"], 0, "", "")

                    def failed_listener(*_args, **_kwargs):
                        return {
                            "status": "failed",
                            "ready_validated": False,
                            "error": "synthetic listener refusal",
                        }

                    with (
                        patch(
                            "codex_devtools.live_transport_control.platform.system",
                            return_value="Darwin",
                        ),
                        patch(
                            "codex_devtools.live_transport_control._cached_inspection_helper",
                            return_value=root / "fake-live-transport",
                        ) as cached_helper,
                        patch(
                            "codex_devtools.live_transport_control.subprocess.run",
                            side_effect=run_native,
                        ) as native_run,
                        patch(
                            "codex_devtools.live_transport_control._compile_helper",
                            side_effect=compile_helper,
                        ) as play_compile,
                        patch(
                            "codex_devtools.row5_capture_play.run_live_midi_sync",
                            return_value=sync,
                        ),
                        patch(
                            "codex_devtools.row5_capture_play.run_live_midi_inputs",
                            return_value=inputs,
                        ),
                        patch(
                            "codex_devtools.row5_capture_play.midi_endpoints",
                            return_value=[
                                {
                                    "direction": "source",
                                    "uniqueID": 7123,
                                    "offline": False,
                                    "name": "Mock Capture",
                                    "displayName": "Mock Capture",
                                }
                            ],
                        ),
                        patch(
                            "codex_devtools.live_track_route.ax_snapshot.snapshot",
                            side_effect=snapshots,
                        ) as ax_read,
                        patch(
                            "codex_devtools.row5_capture_play.capture_source",
                            side_effect=failed_listener,
                        ) as listener,
                    ):
                        result = caller(
                            pid=PID,
                            expected_bundle_id=BUNDLE,
                            set_path=set_path,
                            source_uid=7123,
                            expected_source_name="Mock Capture",
                            expected_input_count=12,
                            input_route_name="Mock Input",
                            expected_track_name="fixture:row5-full-preflight:seed-anchor",
                            expected_output_type="IAC Driver (Studio Capture)",
                            expected_output_channel="Ch. 10",
                            expected_output_count=18,
                            capture_out=root / "capture.json",
                            transport_receipt=root / "transport.json",
                        )

                    expected_status = (
                        "failed" if observed_channel == "Ch. 10" else "refused"
                    )
                    self.assertEqual(result["status"], expected_status)
                    expected_inspections = 6 if expected_status == "failed" else 3
                    expected_snapshots = 4 if expected_status == "failed" else 2
                    self.assertEqual(native_actions, ["inspect"] * expected_inspections)
                    self.assertEqual(native_run.call_count, expected_inspections)
                    self.assertEqual(cached_helper.call_count, expected_inspections)
                    self.assertEqual(ax_read.call_count, expected_snapshots)
                    if expected_status == "failed":
                        play_compile.assert_called_once()
                        listener.assert_called_once()
                    else:
                        self.assertIn("does not match", result["error"])
                        play_compile.assert_not_called()
                        listener.assert_not_called()

    def test_ordinary_row5_wrong_set_pane_route_and_bounded_reads_refuse_before_io(
        self,
    ):
        scenarios = (
            "wrong Set",
            "absent MIDI Settings pane",
            "wrong named route",
            "bounded Settings read failure",
            "stale route read",
        )
        for scenario in scenarios:
            with self.subTest(scenario=scenario):
                with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
                    root = Path(temporary)
                    set_path = root / "case.als"
                    set_path.write_bytes(b"offline Set fixture")
                    settings = {"title": "Settings", "identity": "window-123"}
                    transport = {
                        "status": "observed",
                        "action": "inspect",
                        "read_only": True,
                        "guarded_action_eligible": True,
                        "set_url": (
                            "file:///wrong.als"
                            if scenario == "wrong Set"
                            else set_path.as_uri()
                        ),
                        "target": {"pid": PID, "bundle_identifier": BUNDLE},
                        "transport": {
                            "play": 0,
                            "link": 0,
                            "arrangement_record": 0,
                            "session_record": 0,
                        },
                    }
                    sync = {
                        "status": "observed",
                        "read_only": True,
                        "expected_output_count": 18,
                        "settings_window": (
                            None
                            if scenario == "absent MIDI Settings pane"
                            else settings
                        ),
                        "outputs": [{"value": 0} for _ in range(18)],
                    }
                    inputs = {
                        "status": "observed",
                        "read_only": True,
                        "expected_input_count": 12,
                        "settings_window": settings,
                        "checkboxes": [
                            {
                                "description": f"IAC Driver Studio Capture: MIDI Input: {flag}",
                                "value": 0,
                            }
                            for flag in ("Track", "Sync", "Remote Control")
                        ],
                    }
                    route = {
                        "status": "observed",
                        "read_only": True,
                        "set_url": set_path.as_uri(),
                        "set_sha256": hashlib.sha256(set_path.read_bytes()).hexdigest(),
                        "target": {"pid": PID, "bundle_identifier": BUNDLE},
                        "track_name": "fixture:refocus-01a20a4f:seed-anchor",
                        "output_type": "IAC Driver (Studio Capture)",
                        "output_channel": (
                            "Ch. 11" if scenario == "wrong named route" else "Ch. 10"
                        ),
                    }
                    sync_error = (
                        subprocess.TimeoutExpired("ax snapshot", 2)
                        if scenario == "bounded Settings read failure"
                        else None
                    )
                    route_error = (
                        ValueError("Live route AX snapshot is stale")
                        if scenario == "stale route read"
                        else None
                    )
                    with (
                        patch(
                            "codex_devtools.row5_capture_play.platform.system",
                            return_value="Darwin",
                        ),
                        patch(
                            "codex_devtools.row5_capture_play.live_transport_control.run_live_transport",
                            return_value=transport,
                        ) as transport_calls,
                        patch(
                            "codex_devtools.row5_capture_play.run_live_midi_sync",
                            side_effect=sync_error,
                            return_value=sync,
                        ),
                        patch(
                            "codex_devtools.row5_capture_play.run_live_midi_inputs",
                            return_value=inputs,
                        ),
                        patch(
                            "codex_devtools.row5_capture_play.midi_endpoints",
                            return_value=[
                                {
                                    "direction": "source",
                                    "uniqueID": 7123,
                                    "offline": False,
                                    "name": "Mock IAC",
                                    "displayName": "Mock IAC",
                                }
                            ],
                        ),
                        patch(
                            "codex_devtools.row5_capture_play.observe_live_track_output_route",
                            side_effect=route_error,
                            return_value=route,
                        ),
                        patch(
                            "codex_devtools.row5_capture_play.live_transport_control._compile_helper"
                        ) as compile_helper,
                        patch(
                            "codex_devtools.row5_capture_play.capture_source"
                        ) as capture,
                    ):
                        result = capture_stock_random(
                            pid=PID,
                            expected_bundle_id=BUNDLE,
                            set_path=set_path,
                            source_uid=7123,
                            expected_source_name="Mock IAC",
                            expected_input_count=12,
                            input_route_name="IAC Driver Studio Capture",
                            expected_track_name="fixture:refocus-01a20a4f:seed-anchor",
                            expected_output_type="IAC Driver (Studio Capture)",
                            expected_output_channel="Ch. 10",
                            expected_output_count=18,
                            capture_out=root / "capture.json",
                            transport_receipt=root / "transport.json",
                        )
                self.assertEqual(result["status"], "refused")
                self.assertEqual(result["phase"], "pre-listener-preflight")
                self.assertEqual(result["capture"], None)
                self.assertEqual(result["transport_outcome"]["status"], "not_attempted")
                transport_calls.assert_called_once()
                self.assertNotIn("action", transport_calls.call_args.kwargs)
                compile_helper.assert_not_called()
                capture.assert_not_called()

    def test_stale_second_preflight_refuses_after_compile_but_before_listener(self):
        from codex_devtools.row5_capture_play import capture_stock_random

        with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
            root = Path(temporary)
            set_path = root / "case.als"
            set_path.write_bytes(b"offline Set fixture")
            with (
                patch(
                    "codex_devtools.row5_capture_play.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "codex_devtools.row5_capture_play._preflight_capture_play",
                    side_effect=[
                        {"status": "passed"},
                        ValueError("route snapshot stale before listener startup"),
                    ],
                ) as preflight,
                patch(
                    "codex_devtools.row5_capture_play.live_transport_control._compile_helper",
                    return_value=subprocess.CompletedProcess([], 0, "", ""),
                ) as compile_helper,
                patch("codex_devtools.row5_capture_play.capture_source") as capture,
            ):
                result = capture_stock_random(
                    pid=PID,
                    expected_bundle_id=BUNDLE,
                    set_path=set_path,
                    source_uid=7123,
                    expected_source_name="Mock IAC",
                    expected_input_count=12,
                    input_route_name="IAC Driver Studio Capture",
                    expected_track_name="fixture:refocus-01a20a4f:seed-anchor",
                    expected_output_type="IAC Driver (Studio Capture)",
                    expected_output_channel="Ch. 10",
                    expected_output_count=18,
                    capture_out=root / "capture.json",
                    transport_receipt=root / "transport.json",
                )
        self.assertEqual(result["status"], "refused")
        self.assertEqual(result["phase"], "pre-listener-preflight")
        self.assertIn("stale before listener", result["error"])
        self.assertEqual(preflight.call_count, 2)
        compile_helper.assert_called_once()
        capture.assert_not_called()

    def test_preflight_reads_exact_stopped_set_settings_endpoint_and_route_observer(
        self,
    ):
        from codex_devtools.row5_capture_play import _preflight_capture_play

        with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
            set_path = Path(temporary) / "case.als"
            set_path.write_bytes(b"offline Set fixture")
            calls = []
            transport = {
                "status": "observed",
                "action": "inspect",
                "read_only": True,
                "guarded_action_eligible": True,
                "set_url": set_path.as_uri(),
                "target": {"pid": PID, "bundle_identifier": BUNDLE},
                "transport": {
                    "play": 0,
                    "link": 0,
                    "arrangement_record": 0,
                    "session_record": 0,
                },
            }
            settings = {"title": "Settings", "identity": "window-123"}
            sync = {
                "status": "observed",
                "read_only": True,
                "expected_output_count": 2,
                "settings_window": settings,
                "outputs": [{"value": 0}, {"value": 0}],
            }
            inputs = {
                "status": "observed",
                "read_only": True,
                "expected_input_count": 1,
                "settings_window": settings,
                "checkboxes": [
                    {
                        "description": f"IAC Driver Studio Capture: MIDI Input: {flag}",
                        "value": 0,
                    }
                    for flag in ("Track", "Sync", "Remote Control")
                ],
            }

            def inspect(*_args, **kwargs):
                calls.append("transport")
                self.assertNotIn("action", kwargs)
                return transport

            def inspect_sync(*_args, **_kwargs):
                calls.append("sync")
                return sync

            def inspect_inputs(*_args, **_kwargs):
                calls.append("inputs")
                return inputs

            def endpoints():
                calls.append("endpoints")
                return [
                    {
                        "direction": "source",
                        "uniqueID": 7123,
                        "offline": False,
                        "name": "Mock IAC",
                        "displayName": "Mock IAC",
                    }
                ]

            def route_read(*_args, **_kwargs):
                calls.append("case-named-track-route")
                return {
                    "status": "observed",
                    "read_only": True,
                    "set_url": set_path.as_uri(),
                    "set_sha256": hashlib.sha256(set_path.read_bytes()).hexdigest(),
                    "target": {"pid": PID, "bundle_identifier": BUNDLE},
                    "track_name": "fixture:refocus-01a20a4f:seed-anchor",
                    "output_type": "IAC Driver (Studio Capture)",
                    "output_channel": "Ch. 10",
                }

            with (
                patch(
                    "codex_devtools.row5_capture_play.live_transport_control.run_live_transport",
                    side_effect=inspect,
                ),
                patch(
                    "codex_devtools.row5_capture_play.run_live_midi_sync",
                    side_effect=inspect_sync,
                ),
                patch(
                    "codex_devtools.row5_capture_play.run_live_midi_inputs",
                    side_effect=inspect_inputs,
                ),
                patch(
                    "codex_devtools.row5_capture_play.midi_endpoints",
                    side_effect=endpoints,
                ),
                patch(
                    "codex_devtools.row5_capture_play.observe_live_track_output_route",
                    side_effect=route_read,
                ),
            ):
                result = _preflight_capture_play(
                    pid=PID,
                    expected_bundle_id=BUNDLE,
                    set_path=set_path,
                    expected_input_count=1,
                    expected_output_count=2,
                    source_uid=7123,
                    expected_source_name="Mock IAC",
                    input_route_name="IAC Driver Studio Capture",
                    expected_track_name="fixture:refocus-01a20a4f:seed-anchor",
                    expected_output_type="IAC Driver (Studio Capture)",
                    expected_output_channel="Ch. 10",
                )
        self.assertEqual(
            calls,
            ["transport", "sync", "inputs", "endpoints", "case-named-track-route"],
        )
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["source_endpoint"]["unique_id"], 7123)
        self.assertEqual(
            result["live_track_output_route"]["output_type"],
            "IAC Driver (Studio Capture)",
        )
        self.assertEqual(result["live_track_output_route"]["output_channel"], "Ch. 10")

    def test_preflight_rejects_wrong_set_or_live_settings_before_endpoint_resolution(
        self,
    ):
        from codex_devtools.row5_capture_play import _preflight_capture_play

        with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
            set_path = Path(temporary) / "case.als"
            set_path.write_bytes(b"offline Set fixture")
            for mutated in (
                {"set_url": "file:///wrong.als"},
                {
                    "transport": {
                        "play": 1,
                        "link": 0,
                        "arrangement_record": 0,
                        "session_record": 0,
                    }
                },
            ):
                transport = {
                    "status": "observed",
                    "action": "inspect",
                    "read_only": True,
                    "guarded_action_eligible": True,
                    "set_url": set_path.as_uri(),
                    "target": {"pid": PID, "bundle_identifier": BUNDLE},
                    "transport": {
                        "play": 0,
                        "link": 0,
                        "arrangement_record": 0,
                        "session_record": 0,
                    },
                    **mutated,
                }
                with (
                    patch(
                        "codex_devtools.row5_capture_play.live_transport_control.run_live_transport",
                        return_value=transport,
                    ),
                    patch(
                        "codex_devtools.row5_capture_play.midi_endpoints"
                    ) as endpoints,
                    self.assertRaisesRegex(ValueError, "exact Set transport"),
                ):
                    _preflight_capture_play(
                        pid=PID,
                        expected_bundle_id=BUNDLE,
                        set_path=set_path,
                        expected_input_count=1,
                        expected_output_count=2,
                        source_uid=7123,
                        expected_source_name="Mock IAC",
                        input_route_name="IAC Driver Studio Capture",
                        expected_track_name="fixture:refocus-01a20a4f:seed-anchor",
                        expected_output_type="IAC Driver (Studio Capture)",
                        expected_output_channel="Ch. 10",
                    )
                endpoints.assert_not_called()

    def test_cli_routes_exact_inputs_to_composite_command(self):
        output = StringIO()
        with (
            patch(
                "codex_devtools.row5_capture_play.capture_stock_random",
                return_value={"status": "captured_and_played"},
            ) as capture,
            redirect_stdout(output),
        ):
            code = main(
                [
                    "midi",
                    "row5-capture-play",
                    "--pid",
                    "384",
                    "--expected-bundle-id",
                    BUNDLE,
                    "--set",
                    "/private/tmp/stock-random.als",
                    "--expected-output-count",
                    "18",
                    "--source-uid",
                    "7123",
                    "--expected-source-name",
                    "IAC Driver Studio Capture",
                    "--expected-input-count",
                    "12",
                    "--input-route-name",
                    "IAC Driver Studio Capture",
                    "--expected-track-name",
                    "fixture:refocus-01a20a4f:seed-anchor",
                    "--expected-output-type",
                    "IAC Driver (Studio Capture)",
                    "--expected-output-channel",
                    "Ch. 10",
                    "--capture-out",
                    "/private/tmp/capture.json",
                    "--transport-receipt",
                    "/private/tmp/transport.json",
                ]
            )
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(output.getvalue()), {"status": "captured_and_played"}
        )
        self.assertEqual(capture.call_args.kwargs["pid"], 384)
        self.assertEqual(capture.call_args.kwargs["source_uid"], 7123)
        self.assertEqual(
            capture.call_args.kwargs["expected_track_name"],
            "fixture:refocus-01a20a4f:seed-anchor",
        )
        self.assertEqual(capture.call_args.kwargs["expected_output_count"], 18)

    def test_legacy_row5_cli_without_route_inputs_refuses_without_dispatch(self):
        output = StringIO()
        with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
            root = Path(temporary)
            set_path = root / "stock-random.als"
            set_path.write_bytes(b"offline Set fixture")
            with (
                patch(
                    "codex_devtools.row5_capture_play.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "codex_devtools.row5_capture_play.live_transport_control._compile_helper"
                ) as compile_helper,
                patch("codex_devtools.row5_capture_play.capture_source") as capture,
                redirect_stdout(output),
            ):
                code = main(
                    [
                        "midi",
                        "row5-capture-play",
                        "--pid",
                        str(PID),
                        "--expected-bundle-id",
                        BUNDLE,
                        "--set",
                        str(set_path),
                        "--expected-output-count",
                        "18",
                        "--source-uid",
                        "7123",
                        "--capture-out",
                        str(root / "capture.json"),
                        "--transport-receipt",
                        str(root / "transport.json"),
                    ]
                )
        result = json.loads(output.getvalue())
        self.assertEqual(code, 1)
        self.assertEqual(result["status"], "refused")
        self.assertEqual(result["phase"], "pre-listener-preflight")
        self.assertEqual(result["transport_outcome"]["status"], "not_attempted")
        compile_helper.assert_not_called()
        capture.assert_not_called()

    def test_one_case_cli_routes_profile_and_help_is_host_independent(self):
        output = StringIO()
        with (
            patch(
                "codex_devtools.row5_capture_play.capture_one_case",
                return_value={"status": "captured_and_played"},
            ) as capture,
            redirect_stdout(output),
        ):
            code = main(
                [
                    "midi",
                    "capture-play",
                    "--profile",
                    "one-case",
                    "--pid",
                    "384",
                    "--expected-bundle-id",
                    BUNDLE,
                    "--set",
                    "/private/tmp/case.als",
                    "--expected-output-count",
                    "18",
                    "--source-uid",
                    "7123",
                    "--capture-out",
                    "/private/tmp/capture.json",
                    "--transport-receipt",
                    "/private/tmp/transport.json",
                ]
            )
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(output.getvalue()), {"status": "captured_and_played"}
        )
        self.assertEqual(capture.call_args.kwargs["pid"], 384)
        help_output = StringIO()
        with redirect_stdout(help_output), self.assertRaises(SystemExit) as raised:
            main(["midi", "capture-play", "--help"])
        self.assertEqual(raised.exception.code, 0)
        self.assertIn("--profile {one-case,one-case-preflight}", help_output.getvalue())

    def test_one_case_cli_requires_receipts_to_match_assessed_objects(self):
        for profile_name in ("one-case", "one-case-preflight"):
            for external_tamper in (None, "capture", "transport"):
                with (
                    self.subTest(
                        profile=profile_name, artifact=external_tamper or "unchanged"
                    ),
                    tempfile.TemporaryDirectory(dir="/private/tmp") as temporary,
                ):
                    (
                        code,
                        result,
                        capture_path,
                        transport_path,
                        assessed_capture,
                        assessed_transport,
                    ) = invoke_one_case_cli(
                        Path(temporary),
                        profile_name=profile_name,
                        external_tamper=external_tamper,
                    )
                    artifacts = result["artifacts"]
                    self.assertEqual(result["timing"]["status"], "passed")
                    self.assertEqual(result["profile"]["name"], profile_name)
                    self.assertEqual(result["profile"]["play_seconds"], 2)
                    self.assertEqual(result["profile"]["capture_seconds"], 24)
                    self.assertEqual(result["profile"]["tail_seconds"], 1)
                    self.assertEqual(result["profile"]["stop_ack_allowance_seconds"], 2)
                    self.assertTrue(result["timing"]["arrangement_start_required"])
                    if external_tamper is None:
                        self.assertEqual(code, 0)
                        self.assertEqual(result["status"], "captured_and_played")
                        for name, path, expected in (
                            ("capture", capture_path, assessed_capture),
                            ("transport", transport_path, assessed_transport),
                        ):
                            self.assertEqual(
                                artifacts[name]["sha256"],
                                hashlib.sha256(path.read_bytes()).hexdigest(),
                            )
                            self.assertEqual(
                                json.loads(path.read_text(encoding="utf-8")),
                                expected,
                            )
                    else:
                        self.assertEqual(code, 1)
                        self.assertEqual(result["status"], "failed")
                        self.assertEqual(result["capture"], assessed_capture)
                        self.assertEqual(
                            result["transport_outcome"]["transport"],
                            assessed_transport,
                        )
                        self.assertNotIn(external_tamper, artifacts)
                        other_artifact = (
                            "transport" if external_tamper == "capture" else "capture"
                        )
                        self.assertIn(other_artifact, artifacts)
                        path = (
                            capture_path
                            if external_tamper == "capture"
                            else transport_path
                        )
                        expected = (
                            assessed_capture
                            if external_tamper == "capture"
                            else assessed_transport
                        )
                        self.assertNotEqual(
                            json.loads(path.read_text(encoding="utf-8")), expected
                        )

    def test_guarded_capture_cli_requires_native_attempt_correlation(self):
        for profile_name in (
            "one-case",
            "one-case-preflight",
            "row5-stock-random",
        ):
            for native_attempt_mode in ("matching", "foreign", "missing"):
                with (
                    self.subTest(
                        profile=profile_name,
                        native_attempt=native_attempt_mode,
                    ),
                    tempfile.TemporaryDirectory(dir="/private/tmp") as temporary,
                ):
                    code, result, _, transport_path = (
                        invoke_capture_cli_with_native_attempt(
                            Path(temporary),
                            profile_name=profile_name,
                            native_attempt_mode=native_attempt_mode,
                        )
                    )
                    self.assertTrue(result["capture_run_id_matches"])
                    if profile_name != "row5-stock-random":
                        self.assertEqual(result["profile"]["name"], profile_name)
                    transport = result["transport_outcome"]["transport"]
                    saved_transport = json.loads(
                        transport_path.read_text(encoding="utf-8")
                    )
                    if native_attempt_mode != "matching":
                        self.assertEqual(code, 1)
                        self.assertEqual(result["status"], "failed")
                        self.assertFalse(result["attempt_id_matches"])
                        self.assertEqual(transport["status"], "stopped")
                        self.assertEqual(
                            transport["phase"], "native-helper-attempt-mismatch"
                        )
                        self.assertTrue(transport["manual_inspection_required"])
                        self.assertEqual(
                            transport["actions"]["play"]["outcome"], "unknown"
                        )
                        self.assertEqual(
                            transport["actions"]["stop"]["outcome"], "unknown"
                        )
                        self.assertEqual(transport["attempt_id"], result["attempt_id"])
                        self.assertEqual(saved_transport, transport)
                    else:
                        self.assertEqual(code, 0)
                        self.assertEqual(result["status"], "captured_and_played")
                        self.assertTrue(result["attempt_id_matches"])
                        self.assertEqual(transport["status"], "complete")
                        self.assertEqual(transport["attempt_id"], result["attempt_id"])
                        self.assertEqual(saved_transport, transport)

    def test_preflight_cli_routes_exact_case_track_and_output_expectations(self):
        output = StringIO()
        with (
            patch(
                "codex_devtools.row5_capture_play.capture_one_case_preflight",
                return_value={"status": "captured_and_played"},
            ) as capture,
            redirect_stdout(output),
        ):
            code = main(
                [
                    "midi",
                    "capture-play",
                    "--profile",
                    "one-case-preflight",
                    "--pid",
                    "384",
                    "--expected-bundle-id",
                    BUNDLE,
                    "--set",
                    "/private/tmp/case.als",
                    "--expected-output-count",
                    "18",
                    "--source-uid",
                    "7123",
                    "--expected-source-name",
                    "Mock IAC",
                    "--expected-input-count",
                    "12",
                    "--input-route-name",
                    "IAC Driver Studio Capture",
                    "--expected-track-name",
                    "fixture:refocus-01a20a4f:seed-anchor",
                    "--expected-output-type",
                    "IAC Driver (Studio Capture)",
                    "--expected-output-channel",
                    "Ch. 10",
                    "--capture-out",
                    "/private/tmp/capture.json",
                    "--transport-receipt",
                    "/private/tmp/transport.json",
                ]
            )
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(output.getvalue()), {"status": "captured_and_played"}
        )
        self.assertEqual(
            capture.call_args.kwargs["expected_track_name"],
            "fixture:refocus-01a20a4f:seed-anchor",
        )
        self.assertEqual(
            capture.call_args.kwargs["expected_output_type"],
            "IAC Driver (Studio Capture)",
        )
        self.assertEqual(capture.call_args.kwargs["expected_output_channel"], "Ch. 10")

    def test_guarded_transport_accepts_16_and_rejects_17(self):
        with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
            root = Path(temporary)
            set_path = root / "stock-random.als"
            set_path.write_bytes(b"offline Set fixture")
            completed = subprocess.CompletedProcess(
                ["helper"], 0, json.dumps(complete_play_report(set_path)), ""
            )
            with (
                patch(
                    "codex_devtools.live_transport_control.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "codex_devtools.live_transport_control._compile_helper",
                    return_value=subprocess.CompletedProcess(["swiftc"], 0, "", ""),
                ),
                patch(
                    "codex_devtools.live_transport_control.run_live_midi_sync",
                    return_value=zero_sync_baseline(),
                ),
                patch(
                    "codex_devtools.live_transport_control.subprocess.run",
                    return_value=completed,
                ),
            ):
                result = run_live_transport(
                    PID,
                    expected_bundle_id=BUNDLE,
                    set_path=set_path,
                    action="play",
                    play_for_seconds=16,
                    expected_count=18,
                    receipt_path=root / "transport.json",
                    execute=True,
                )
                self.assertEqual(result["status"], "complete")
                with self.assertRaisesRegex(ValueError, "1 to 16"):
                    run_live_transport(
                        PID,
                        expected_bundle_id=BUNDLE,
                        set_path=set_path,
                        action="play",
                        play_for_seconds=17,
                        expected_count=18,
                        receipt_path=root / "too-long.json",
                        execute=True,
                    )

    def test_helper_is_prepared_before_listener_and_ready_binds_same_guarded_play(self):
        with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
            root = Path(temporary)
            set_path = root / "stock-random.als"
            set_path.write_bytes(b"offline Set fixture")
            events = []
            marker = {
                "event": "READY",
                "schema": READY_SCHEMA,
                "run_id": "f2044274-a741-4df0-94ed-7aa6490a66ef",
                "source_uid": 7123,
                "process_id": 384,
                "connected": True,
                "clock_id": MONOTONIC_CLOCK_ID,
                "observed_monotonic_nanoseconds": 9_000_000_000,
            }

            def compile_helper(source, helper):
                events.append(("compile", source))
                helper.write_bytes(b"offline test helper")
                return subprocess.CompletedProcess(["swiftc"], 0, "", "")

            def preflight(**_kwargs):
                events.append(("preflight",))
                return {"status": "passed", "live_track_output_route": {}}

            def capture_source(out, source_uid, **kwargs):
                events.append(
                    ("listener", kwargs["seconds"], kwargs["callback_wait_seconds"])
                )
                kwargs["on_ready"](marker)
                capture = row5_assessed_capture(marker, source_uid)
                out.write_text(json.dumps(capture), encoding="utf-8")
                return capture

            def run_transport(*args, **kwargs):
                events.append(("play", kwargs["_ready_monotonic_ns"]))
                self.assertEqual(
                    kwargs["_prepared_helper"].read_bytes(), b"offline test helper"
                )
                self.assertEqual(kwargs["play_for_seconds"], 16)
                self.assertEqual(kwargs["_capture_seconds"], 28)
                self.assertEqual(kwargs["_tail_seconds"], 5)
                self.assertEqual(kwargs["_margin_seconds"], 3)
                report = row5_assessed_transport(set_path, kwargs["_attempt_id"])
                kwargs["receipt_path"].write_text(json.dumps(report), encoding="utf-8")
                return report

            with (
                patch(
                    "codex_devtools.row5_capture_play._preflight_capture_play",
                    side_effect=preflight,
                ),
                patch(
                    "codex_devtools.row5_capture_play.live_transport_control._compile_helper",
                    side_effect=compile_helper,
                ),
                patch(
                    "codex_devtools.row5_capture_play.capture_source",
                    side_effect=capture_source,
                ),
                patch(
                    "codex_devtools.row5_capture_play.live_transport_control.run_live_transport",
                    side_effect=run_transport,
                ),
            ):
                result = capture_stock_random(
                    pid=384,
                    expected_bundle_id="com.ableton.live",
                    set_path=set_path,
                    source_uid=7123,
                    expected_source_name="Mock IAC",
                    expected_input_count=12,
                    input_route_name="IAC Driver Studio Capture",
                    expected_track_name="fixture:refocus-01a20a4f:seed-anchor",
                    expected_output_type="IAC Driver (Studio Capture)",
                    expected_output_channel="Ch. 10",
                    expected_output_count=18,
                    capture_out=root / "capture.json",
                    transport_receipt=root / "transport.json",
                )
            self.assertEqual(result["status"], "captured_and_played")
            self.assertEqual(
                [row[0] for row in events],
                ["preflight", "compile", "preflight", "listener", "play"],
            )
            self.assertEqual(events[4][1], marker["observed_monotonic_nanoseconds"])
            self.assertEqual(result["profile"]["latest_start_after_ready_seconds"], 4)

    def test_row5_cli_returns_assessed_receipts_and_hashes(self):
        with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
            root = Path(temporary)
            code, result, capture_path, transport_path = invoke_row5_cli(root)
            capture_sha256 = hashlib.sha256(capture_path.read_bytes()).hexdigest()
            transport_sha256 = hashlib.sha256(transport_path.read_bytes()).hexdigest()

        self.assertEqual(code, 0)
        self.assertEqual(result["status"], "captured_and_played")
        self.assertTrue(result["capture_run_id_matches"])
        self.assertTrue(result["attempt_id_matches"])
        self.assertEqual(result["ready"]["run_id"], result["capture"]["run_id"])
        self.assertNotEqual(result["ready"]["process_id"], PID)
        self.assertEqual(
            result["capture"]["native"]["processID"],
            result["ready"]["process_id"],
        )
        self.assertEqual(result["transport_outcome"]["transport"]["target"]["pid"], PID)
        self.assertEqual(result["timing"]["status"], "passed")
        self.assertEqual(result["timing"]["play_overlap"]["status"], "observed")
        self.assertTrue(result["timing"]["raw_releases"]["passed"])
        self.assertTrue(result["timing"]["play_note_release"]["passed"])
        self.assertTrue(result["timing"]["tail"]["passed"])
        self.assertEqual(result["timing"]["tail"]["minimum_ns"], 5_000_000_000)
        self.assertFalse(result["timing"]["arrangement_start_required"])
        self.assertIsNone(result["timing"]["arrangement_start_matches"])
        self.assertEqual(
            result["artifacts"]["capture"]["sha256"],
            capture_sha256,
        )
        self.assertEqual(
            result["artifacts"]["transport"]["sha256"],
            transport_sha256,
        )

    def test_row5_cli_rejects_post_writer_receipt_changes(self):
        deep_receipt_json = "[" * 500_000 + "0" + "]" * 500_000
        with self.assertRaises(RecursionError):
            json.loads(deep_receipt_json)

        for tamper_kind in (
            "capture",
            "transport",
            "capture-malformed",
            "transport-malformed",
            "capture-oversized",
            "transport-oversized",
            "capture-false",
            "transport-false",
            "capture-duplicate",
            "transport-duplicate",
            "capture-deep",
            "transport-deep",
        ):
            artifact_name = tamper_kind.split("-", maxsplit=1)[0]
            with self.subTest(artifact=tamper_kind):
                with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
                    root = Path(temporary)
                    code, result, capture_path, transport_path = invoke_row5_cli(
                        root,
                        external_tamper=tamper_kind,
                        deep_receipt_json=(
                            deep_receipt_json if tamper_kind.endswith("-deep") else None
                        ),
                    )
                    artifact_path = (
                        capture_path if artifact_name == "capture" else transport_path
                    )
                    saved_artifact = (
                        None
                        if tamper_kind.endswith(("-malformed", "-oversized", "-deep"))
                        else json.loads(artifact_path.read_text(encoding="utf-8"))
                    )
                    saved_text = (
                        artifact_path.read_text(encoding="utf-8")
                        if tamper_kind.endswith(("-malformed", "-duplicate"))
                        else None
                    )
                    saved_size = (
                        artifact_path.stat().st_size
                        if tamper_kind.endswith(("-oversized", "-deep"))
                        else None
                    )

                self.assertEqual(code, 1)
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["capture"]["status"], "captured")
                self.assertEqual(result["transport_outcome"]["status"], "complete")
                self.assertNotIn(artifact_name, result["artifacts"])
                if tamper_kind.endswith("-malformed"):
                    self.assertEqual(saved_text, "{not valid JSON")
                if tamper_kind.endswith("-duplicate"):
                    self.assertEqual(
                        saved_text.count(
                            '"status": "captured"'
                            if artifact_name == "capture"
                            else '"play_readback": "verified"'
                        ),
                        2,
                    )
                if tamper_kind.endswith("-oversized"):
                    self.assertEqual(saved_size, MAX_RECEIPT_ARTIFACT_BYTES + 1)
                if tamper_kind.endswith("-deep"):
                    self.assertEqual(saved_size, len(deep_receipt_json.encode()))
                if tamper_kind == "capture":
                    self.assertEqual(
                        result["capture"]["native"]["requestedSourceUID"], 7123
                    )
                    self.assertEqual(
                        saved_artifact["native"]["requestedSourceUID"], 9002
                    )
                elif tamper_kind == "transport":
                    self.assertEqual(
                        result["transport_outcome"]["transport"]["play_readback"],
                        "verified",
                    )
                    self.assertEqual(saved_artifact["play_readback"], "unverified")
                elif tamper_kind == "capture-false":
                    self.assertEqual(
                        result["capture"]["native"]["packets"][1]["bytes"][2], 0
                    )
                    self.assertIs(
                        saved_artifact["native"]["packets"][1]["bytes"][2], False
                    )
                elif tamper_kind == "transport-false":
                    self.assertEqual(
                        result["transport_outcome"]["transport"]["transport"]["play"], 0
                    )
                    self.assertIs(saved_artifact["transport"]["play"], False)

    def test_row5_cli_fails_closed_on_incomplete_receipts(self):
        def empty_packets(capture, _marker):
            capture["native"]["packets"] = []

        def no_play_overlap(capture, _marker):
            capture["native"]["packets"][0]["observedMonotonicNanoseconds"] = (
                10_500_000_000
            )

        def unbalanced_notes(capture, _marker):
            capture["native"]["packets"].pop()

        def short_tail(capture, _marker):
            capture["native"]["packetCollectionEndedMonotonicNanoseconds"] = (
                32_000_000_000
            )

        def source_mismatch(capture, _marker):
            capture["native"]["packets"][0]["sourceUniqueID"] = 9002

        def run_id_mismatch(capture, _marker):
            capture["run_id"] = "different-run"

        def native_run_id_mismatch(capture, _marker):
            capture["native"]["runID"] = "different-native-run"

        def native_process_mismatch(capture, _marker):
            capture["native"]["processID"] = LISTENER_PID + 1

        def native_source_mismatch(capture, _marker):
            capture["native"]["requestedSourceUID"] = 9002

        def clock_mismatch(capture, marker):
            marker["clock_id"] = "different-clock"
            capture["ready"]["clock_id"] = "different-clock"

        def attempt_mismatch(report):
            report["attempt_id"] = "different-attempt"

        def missing_transition_timestamp(report):
            report.pop("play_on_observed_monotonic_ns")

        def unverified_play_readback(report):
            report["play_readback"] = "unverified"

        cases = (
            ("empty packets", empty_packets, None, True, True),
            ("no Play overlap", no_play_overlap, None, True, True),
            ("unbalanced raw notes", unbalanced_notes, None, True, True),
            ("short Row5 tail", short_tail, None, True, True),
            ("wrong source UID", source_mismatch, None, True, True),
            ("capture run mismatch", run_id_mismatch, None, True, True),
            ("native run mismatch", native_run_id_mismatch, None, True, True),
            ("native process mismatch", native_process_mismatch, None, True, True),
            ("native source mismatch", native_source_mismatch, None, True, True),
            ("READY clock mismatch", clock_mismatch, None, True, True),
            (
                "callback READY mismatch",
                lambda _capture, marker: marker.update(run_id="different-callback-run"),
                None,
                True,
                True,
            ),
            ("transport attempt mismatch", None, attempt_mismatch, True, True),
            (
                "missing transition timestamp",
                None,
                missing_transition_timestamp,
                True,
                True,
            ),
            (
                "unverified transport readback",
                None,
                unverified_play_readback,
                True,
                True,
            ),
            ("missing capture artifact", None, None, False, True),
            ("missing transport artifact", None, None, True, False),
            ("symlink capture artifact", None, None, True, True, True, False),
            ("symlink transport artifact", None, None, True, True, False, True),
        )
        for case in cases:
            (
                name,
                mutate_capture,
                mutate_transport,
                write_capture,
                write_transport,
                *symlinks,
            ) = case
            symlink_capture, symlink_transport = symlinks or (False, False)
            with self.subTest(case=name):
                with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
                    code, result, _, _ = invoke_row5_cli(
                        Path(temporary),
                        mutate_capture=mutate_capture,
                        mutate_transport=mutate_transport,
                        write_capture=write_capture,
                        write_transport=write_transport,
                        symlink_capture=symlink_capture,
                        symlink_transport=symlink_transport,
                    )
                self.assertEqual(code, 1)
                self.assertEqual(result["capture"]["status"], "captured")
                self.assertEqual(result["transport_outcome"]["status"], "complete")
                self.assertEqual(result["status"], "failed")
                if name == "capture run mismatch":
                    self.assertFalse(result["capture_run_id_matches"])
                if name == "transport attempt mismatch":
                    self.assertFalse(result["attempt_id_matches"])
                if name == "short Row5 tail":
                    self.assertFalse(result["timing"]["tail"]["passed"])
                if name == "missing transition timestamp":
                    self.assertEqual(result["timing"]["status"], "incomplete")
                if name == "unverified transport readback":
                    self.assertEqual(result["timing"]["status"], "failed")
                if name == "no Play overlap":
                    self.assertEqual(
                        result["timing"]["play_overlap"]["status"], "missing"
                    )
                if name == "missing capture artifact":
                    self.assertNotIn("capture", result["artifacts"])
                if name == "missing transport artifact":
                    self.assertNotIn("transport", result["artifacts"])
                if name in {"symlink capture artifact", "symlink transport artifact"}:
                    key = (
                        "capture" if name == "symlink capture artifact" else "transport"
                    )
                    self.assertNotIn(key, result["artifacts"])

    def test_ordinary_row5_runs_real_preflight_and_route_parser_before_listener(self):
        from codex_devtools.live_transport_control import (
            _compile_helper as compile_live_helper,
        )

        marker = {
            "event": "READY",
            "schema": READY_SCHEMA,
            "run_id": "f2044274-a741-4df0-94ed-7aa6490a66ef",
            "source_uid": 7123,
            "process_id": PID,
            "connected": True,
            "clock_id": MONOTONIC_CLOCK_ID,
            "observed_monotonic_nanoseconds": 9_000_000_000,
        }
        route_cases = (
            (
                "correct route",
                "Ch. 10",
                True,
                "41389fd79fdfad825772623d788c4884dcde30e15683286cb05c50899ff9e89a",
            ),
            (
                "wrong route",
                "Ch. 11",
                False,
                "321e9b6e4ca9b6ca956edce82b0c16e7b34338c33796f40bfb637304b812fab0",
            ),
        )
        for (
            case_name,
            observed_channel,
            should_capture,
            expected_fixture_sha256,
        ) in route_cases:
            with self.subTest(case=case_name):
                with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
                    root = Path(temporary)
                    set_path = root / "row5-case.als"
                    set_path.write_bytes(
                        b"assembled row5 full-preflight set identity fixture"
                    )
                    settings_window = {
                        "title": "Settings",
                        "identity": "synthetic-settings-1",
                    }
                    sync = {
                        "status": "observed",
                        "read_only": True,
                        "expected_output_count": 18,
                        "settings_window": settings_window,
                        "outputs": [{"value": 0} for _ in range(18)],
                    }
                    inputs = {
                        "status": "observed",
                        "read_only": True,
                        "expected_input_count": 12,
                        "settings_window": settings_window,
                        "checkboxes": [
                            {
                                "description": f"Mock Row5 Input: MIDI Input: {flag}",
                                "value": 0,
                            }
                            for flag in ("Track", "Sync", "Remote Control")
                        ],
                    }
                    snapshots = [
                        row5_route_snapshot(set_path, output_channel=observed_channel)
                        for _ in range(4)
                    ]
                    fixture_sha256 = row5_fixture_pin(set_path, snapshots)
                    self.assertEqual(fixture_sha256, expected_fixture_sha256)
                    events = []
                    transport_actions = []

                    def run_transport(
                        _pid,
                        *,
                        action=None,
                        _set_path=set_path,
                        _transport_actions=transport_actions,
                        _events=events,
                        **_kwargs,
                    ):
                        selected_action = action or "inspect"
                        _transport_actions.append(selected_action)
                        if selected_action == "inspect":
                            return row5_transport_inspection(_set_path)
                        _events.append("play")
                        self.assertEqual(action, "play")
                        self.assertEqual(
                            _kwargs["_ready_monotonic_ns"],
                            marker["observed_monotonic_nanoseconds"],
                        )
                        self.assertEqual(_kwargs["play_for_seconds"], 16)
                        self.assertEqual(_kwargs["_capture_seconds"], 28)
                        self.assertEqual(_kwargs["_tail_seconds"], 5)
                        self.assertEqual(_kwargs["_margin_seconds"], 3)
                        report = row5_assessed_transport(
                            _set_path, _kwargs["_attempt_id"]
                        )
                        _kwargs["receipt_path"].write_text(
                            json.dumps(report), encoding="utf-8"
                        )
                        return report

                    def start_listener(_out, _source_uid, *, _events=events, **kwargs):
                        _events.append("listener")
                        kwargs["on_ready"](marker)
                        capture = row5_assessed_capture(marker, _source_uid)
                        _out.write_text(json.dumps(capture), encoding="utf-8")
                        return capture

                    def compile_helper(
                        source, helper, *, _events=events, _compile=compile_live_helper
                    ):
                        _events.append("compile")
                        return _compile(source, helper)

                    with (
                        patch(
                            "codex_devtools.row5_capture_play.live_transport_control.run_live_transport",
                            side_effect=run_transport,
                        ),
                        patch(
                            "codex_devtools.row5_capture_play.run_live_midi_sync",
                            return_value=sync,
                        ) as sync_read,
                        patch(
                            "codex_devtools.row5_capture_play.run_live_midi_inputs",
                            return_value=inputs,
                        ) as input_read,
                        patch(
                            "codex_devtools.row5_capture_play.midi_endpoints",
                            return_value=[
                                {
                                    "direction": "source",
                                    "uniqueID": 7123,
                                    "offline": False,
                                    "name": "Mock Row5 Capture",
                                    "displayName": "Mock Row5 Capture",
                                }
                            ],
                        ) as endpoint_read,
                        patch(
                            "codex_devtools.live_track_route.ax_snapshot.snapshot",
                            side_effect=snapshots,
                        ) as ax_read,
                        patch(
                            "codex_devtools.row5_capture_play.live_transport_control._compile_helper",
                            side_effect=compile_helper,
                        ) as compile_call,
                        patch(
                            "codex_devtools.row5_capture_play.capture_source",
                            side_effect=start_listener,
                        ) as listener_call,
                    ):
                        result = capture_stock_random(
                            pid=PID,
                            expected_bundle_id=BUNDLE,
                            set_path=set_path,
                            source_uid=7123,
                            expected_source_name="Mock Row5 Capture",
                            expected_input_count=12,
                            input_route_name="Mock Row5 Input",
                            expected_track_name="fixture:row5-full-preflight:seed-anchor",
                            expected_output_type="IAC Driver (Studio Capture)",
                            expected_output_channel="Ch. 10",
                            expected_output_count=18,
                            capture_out=root / "capture.json",
                            transport_receipt=root / "transport.json",
                        )

                self.assertEqual(
                    result["status"],
                    "captured_and_played" if should_capture else "refused",
                )
                self.assertRegex(result["attempt_id"], r"^[0-9a-f-]{36}$")
                self.assertEqual(ax_read.call_count, 4 if should_capture else 2)
                self.assertEqual(sync_read.call_count, 2 if should_capture else 1)
                self.assertEqual(input_read.call_count, 2 if should_capture else 1)
                self.assertEqual(endpoint_read.call_count, 2 if should_capture else 1)
                if should_capture:
                    self.assertEqual(events, ["compile", "listener", "play"])
                    self.assertEqual(transport_actions, ["inspect"] * 6 + ["play"])
                    self.assertEqual(result["preflight"]["status"], "passed")
                    route = result["preflight"]["live_track_output_route"]
                    self.assertEqual(
                        route["track_name"], "fixture:row5-full-preflight:seed-anchor"
                    )
                    self.assertEqual(route["output_channel"], "Ch. 10")
                    self.assertEqual(
                        route["views_observed"], ["SessionView", "ArrangementView"]
                    )
                    self.assertEqual(compile_call.call_count, 1)
                    self.assertEqual(listener_call.call_count, 1)
                else:
                    self.assertEqual(result["phase"], "pre-listener-preflight")
                    self.assertIn("does not match the expected route", result["error"])
                    self.assertEqual(events, [])
                    self.assertEqual(transport_actions, ["inspect"] * 3)
                    compile_call.assert_not_called()
                    listener_call.assert_not_called()

    def test_one_case_entry_uses_fixed_budget_and_requires_real_boundaries(self):
        from codex_devtools.row5_capture_play import capture_one_case

        with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
            root = Path(temporary)
            set_path = root / "one-case.als"
            set_path.write_bytes(b"offline Set fixture")
            marker = {
                "event": "READY",
                "schema": READY_SCHEMA,
                "run_id": "f2044274-a741-4df0-94ed-7aa6490a66ef",
                "source_uid": 7123,
                "process_id": 901,
                "connected": True,
                "clock_id": MONOTONIC_CLOCK_ID,
                "observed_monotonic_nanoseconds": 10_000_000_000,
            }

            def compile_helper(_source, helper):
                helper.write_bytes(b"offline test helper")
                return subprocess.CompletedProcess(["swiftc"], 0, "", "")

            def capture_source(out, source_uid, **kwargs):
                kwargs["on_ready"](marker)
                packets = [
                    {
                        "sequence": 0,
                        "sourceUniqueID": source_uid,
                        "coreMIDITimestamp": 1,
                        "observedMonotonicNanoseconds": 11_005_000_000,
                        "bytes": [0x90, 60, 100],
                    },
                    {
                        "sequence": 1,
                        "sourceUniqueID": source_uid,
                        "coreMIDITimestamp": 2,
                        "observedMonotonicNanoseconds": 12_500_000_000,
                        "bytes": [0x80, 60, 0],
                    },
                ]
                native = {
                    "status": "captured",
                    "clock_id": MONOTONIC_CLOCK_ID,
                    "runID": marker["run_id"],
                    "processID": marker["process_id"],
                    "requestedSourceUID": source_uid,
                    "source": {
                        "uniqueID": source_uid,
                        "offline": False,
                        "name": "Mock IAC",
                        "displayName": "Mock IAC",
                    },
                    "requestedSeconds": 24,
                    "maxEvents": 256,
                    "maxBytes": 4096,
                    "packets": packets,
                    "packetCount": len(packets),
                    "byteCount": 6,
                    "startedMonotonicNanoseconds": 9_000_000_000,
                    "packetCollectionEndedMonotonicNanoseconds": 40_000_000_000,
                    "completedMonotonicNanoseconds": 90_000_000_000,
                    "elapsedMonotonicNanoseconds": 81_000_000_000,
                    "cleanup": {
                        "sourceDisconnected": True,
                        "inputPortDisposed": True,
                        "clientDisposed": True,
                    },
                    "error": None,
                }
                receipt = {
                    "format": "codex-devtools-raw-midi-source-capture-v1",
                    "status": "captured",
                    "run_id": marker["run_id"],
                    "ready": marker,
                    "native_returncode": 0,
                    "ready_validated": True,
                    "native": native,
                }
                out.write_text(json.dumps(receipt))
                return receipt

            transport_actions = []

            def run_transport(*args, **kwargs):
                action = kwargs.get("action") or "inspect"
                transport_actions.append(action)
                if action == "inspect":
                    return {
                        "status": "observed",
                        "action": "inspect",
                        "read_only": True,
                        "guarded_action_eligible": True,
                        "set_url": set_path.as_uri(),
                        "target": {"pid": 384, "bundle_identifier": BUNDLE},
                        "transport": {
                            "play": 0,
                            "link": 0,
                            "arrangement_record": 0,
                            "session_record": 0,
                        },
                    }
                self.assertEqual(kwargs["play_for_seconds"], 2)
                self.assertEqual(kwargs["_capture_seconds"], 24)
                self.assertEqual(kwargs["_tail_seconds"], 1)
                self.assertEqual(kwargs["_margin_seconds"], 2)
                self.assertTrue(kwargs["_require_arrangement_start"])
                self.assertEqual(kwargs["_stop_ack_allowance_seconds"], 2)
                report = {
                    "status": "complete",
                    "attempt_id": kwargs["_attempt_id"],
                    "clock_id": MONOTONIC_CLOCK_ID,
                    "play_started_at_monotonic_ns": 11_000_000_000,
                    "play_on_observed_monotonic_ns": 11_000_001_000,
                    "stop_pressed_at_monotonic_ns": 13_000_000_000,
                    "stop_off_observed_monotonic_ns": 13_000_001_000,
                    "latest_play_start_monotonic_nanoseconds": 27_000_000_000,
                    "arrangement_start": {
                        "bars": 1,
                        "beats": 1,
                        "subdivisions": 1,
                        "observed_at_monotonic_ns": 10_900_000_000,
                    },
                    "target": {"pid": 384, "bundle_identifier": BUNDLE},
                    "set_url": set_path.as_uri(),
                    "play_readback": "verified",
                    "stop_play_readback": "verified",
                    "transport_before_stop": {
                        "play": 1,
                        "link": 0,
                        "arrangement_record": 0,
                        "session_record": 0,
                    },
                    "transport": {
                        "play": 0,
                        "link": 0,
                        "arrangement_record": 0,
                        "session_record": 0,
                    },
                    "actions": {
                        "play": {"outcome": "known"},
                        "stop": {"outcome": "known"},
                    },
                }
                kwargs["receipt_path"].write_text(json.dumps(report))
                return report

            with (
                patch(
                    "codex_devtools.row5_capture_play.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "codex_devtools.row5_capture_play.live_transport_control._compile_helper",
                    side_effect=compile_helper,
                ),
                patch(
                    "codex_devtools.row5_capture_play.capture_source",
                    side_effect=capture_source,
                ),
                patch(
                    "codex_devtools.row5_capture_play.live_transport_control.run_live_transport",
                    side_effect=run_transport,
                ),
            ):
                result = capture_one_case(
                    pid=384,
                    expected_bundle_id=BUNDLE,
                    set_path=set_path,
                    source_uid=7123,
                    expected_output_count=18,
                    capture_out=root / "capture.json",
                    transport_receipt=root / "transport.json",
                )
            self.assertEqual(result["format"], "codex-devtools-capture-play-v1")
            self.assertEqual(result["status"], "captured_and_played")
            self.assertEqual(transport_actions, ["inspect", "play"])
            self.assertEqual(result["profile"]["latest_start_after_ready_seconds"], 17)
            self.assertTrue(result["capture_run_id_matches"])
            self.assertEqual(result["timing"]["status"], "passed")

    def test_helper_compile_failure_never_starts_listener(self):
        with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
            root = Path(temporary)
            set_path = root / "stock-random.als"
            set_path.write_bytes(b"offline Set fixture")
            with (
                patch(
                    "codex_devtools.row5_capture_play.live_transport_control._compile_helper",
                    return_value=subprocess.CompletedProcess(
                        ["swiftc"], 1, "", "compile failed"
                    ),
                ),
                patch(
                    "codex_devtools.row5_capture_play._preflight_capture_play",
                    return_value={"status": "passed"},
                ),
                patch("codex_devtools.row5_capture_play.capture_source") as capture,
            ):
                result = capture_stock_random(
                    pid=384,
                    expected_bundle_id="com.ableton.live",
                    set_path=set_path,
                    source_uid=7123,
                    expected_source_name="Mock IAC",
                    expected_input_count=12,
                    input_route_name="IAC Driver Studio Capture",
                    expected_track_name="fixture:refocus-01a20a4f:seed-anchor",
                    expected_output_type="IAC Driver (Studio Capture)",
                    expected_output_channel="Ch. 10",
                    expected_output_count=18,
                    capture_out=root / "capture.json",
                    transport_receipt=root / "transport.json",
                )
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["phase"], "helper-compile")
            capture.assert_not_called()

    def test_listener_without_validated_ready_never_calls_play(self):
        with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
            root = Path(temporary)
            set_path = root / "stock-random.als"
            set_path.write_bytes(b"offline Set fixture")

            def failed_capture(*args, **kwargs):
                return {
                    "status": "failed",
                    "ready_validated": False,
                    "error": "READY identity mismatch",
                }

            with (
                patch(
                    "codex_devtools.row5_capture_play.live_transport_control._compile_helper",
                    side_effect=lambda _source, helper: (
                        helper.write_bytes(b"offline test helper"),
                        subprocess.CompletedProcess(["swiftc"], 0, "", ""),
                    )[1],
                ),
                patch(
                    "codex_devtools.row5_capture_play._preflight_capture_play",
                    return_value={"status": "passed"},
                ),
                patch(
                    "codex_devtools.row5_capture_play.capture_source",
                    side_effect=failed_capture,
                ),
                patch(
                    "codex_devtools.row5_capture_play.live_transport_control.run_live_transport"
                ) as play,
            ):
                result = capture_stock_random(
                    pid=384,
                    expected_bundle_id="com.ableton.live",
                    set_path=set_path,
                    source_uid=7123,
                    expected_source_name="Mock IAC",
                    expected_input_count=12,
                    input_route_name="IAC Driver Studio Capture",
                    expected_track_name="fixture:refocus-01a20a4f:seed-anchor",
                    expected_output_type="IAC Driver (Studio Capture)",
                    expected_output_channel="Ch. 10",
                    expected_output_count=18,
                    capture_out=root / "capture.json",
                    transport_receipt=root / "transport.json",
                )
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["transport_outcome"]["status"], "not_attempted")
            play.assert_not_called()

    def test_duplicate_or_existing_receipt_paths_fail_before_compile(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "same.json"
            with (
                patch(
                    "codex_devtools.row5_capture_play.live_transport_control._compile_helper"
                ) as compile_helper,
                self.assertRaisesRegex(ValueError, "separate files"),
            ):
                capture_stock_random(
                    pid=384,
                    expected_bundle_id="com.ableton.live",
                    set_path=Path(temporary) / "stock-random.als",
                    source_uid=7123,
                    expected_output_count=18,
                    capture_out=path,
                    transport_receipt=path,
                )
            compile_helper.assert_not_called()

    def test_swift_deadline_is_derived_from_ready_budget_and_rechecked_before_play(
        self,
    ):
        source = (
            Path(__file__).parents[1] / "codex_devtools" / "live_transport.swift"
        ).read_text()
        self.assertIn("func readyPlayLatestStart() throws -> UInt64?", source)
        self.assertIn(
            "let row5 = result.playForSeconds == 16 && result.captureSeconds == 28 && result.tailSeconds == 5 && result.marginSeconds == 3",
            source,
        )
        self.assertIn(
            "let oneCase = result.playForSeconds == 2 && result.captureSeconds == 24 && result.tailSeconds == 1 && result.marginSeconds == 2 && result.stopAcknowledgementAllowanceSeconds == 2 && result.requireArrangementStart",
            source,
        )
        self.assertIn("result.stopAcknowledgementAllowanceSeconds == 2", source)
        self.assertIn('receipt["play_started_at_monotonic_ns"] = $0', source)
        self.assertIn('receipt["stop_pressed_at_monotonic_ns"]', source)
        self.assertIn('receipt["stop_off_observed_monotonic_ns"]', source)
        self.assertIn("exactArrangementPositionControls(setWindow)", source)
        self.assertIn("currentArrangementStartObservation(positionControls)", source)
        press_body = source.split("func press(", 1)[1].split("func exactControls(", 1)[
            0
        ]
        self.assertLess(
            press_body.index("actionNames(element)"), press_body.index("let dispatchAt")
        )
        self.assertLess(
            press_body.index("let dispatchAt"),
            press_body.index("AXUIElementPerformAction"),
        )
        self.assertIn("latestStart: UInt64? = nil", source)
        self.assertIn("options.captureSeconds!", source)
        self.assertIn("playSeconds: options.playForSeconds", source)
        self.assertIn("tailSeconds: options.tailSeconds!", source)
        self.assertIn("marginSeconds: options.marginSeconds!", source)
        self.assertIn(
            "try require(row5PlayStartIsAllowed(now: dispatchAt, latestStart: latestStart)",
            press_body,
        )
        listener = (
            Path(__file__).parents[1] / "codex_devtools" / "midi_source_capture.swift"
        ).read_text()
        self.assertIn("let snapshot = state.finishCollection()", listener)
        self.assertLess(
            listener.index("let snapshot = state.finishCollection()"),
            listener.index("MIDIPortDisconnectSource(input, source)"),
        )
        self.assertIn(
            "packetCollectionEndedMonotonicNanoseconds = snapshot.2", listener
        )

    def test_one_case_timing_requires_actual_transitions_and_full_tail(self):
        from codex_devtools.row5_capture_play import assess_one_case_timing

        billion = 1_000_000_000
        ready = {"observed_monotonic_nanoseconds": 10 * billion}
        ready["clock_id"] = MONOTONIC_CLOCK_ID
        capture = {
            "native": {
                "clock_id": MONOTONIC_CLOCK_ID,
                "startedMonotonicNanoseconds": 9 * billion,
                "packetCollectionEndedMonotonicNanoseconds": 40 * billion,
                "completedMonotonicNanoseconds": 90 * billion,
                "packets": [
                    {
                        "sourceUniqueID": 7123,
                        "observedMonotonicNanoseconds": 11 * billion + 5,
                        "sequence": 0,
                        "coreMIDITimestamp": 100,
                        "bytes": [0x90, 60, 100],
                    },
                    {
                        "sourceUniqueID": 7123,
                        "observedMonotonicNanoseconds": 12 * billion,
                        "sequence": 1,
                        "coreMIDITimestamp": 200,
                        "bytes": [0x80, 60, 0],
                    },
                ],
            }
        }
        transport = {
            "clock_id": MONOTONIC_CLOCK_ID,
            "play_started_at_monotonic_ns": 11 * billion,
            "play_on_observed_monotonic_ns": 11 * billion + 10,
            "stop_pressed_at_monotonic_ns": 13 * billion,
            "stop_off_observed_monotonic_ns": 13 * billion + 20,
            "latest_play_start_monotonic_nanoseconds": 27 * billion,
            "status": "complete",
            "target": {"pid": 384, "bundle_identifier": BUNDLE},
            "set_url": Path("/private/tmp/case.als").as_uri(),
            "transport": {
                "play": 0,
                "link": 0,
                "arrangement_record": 0,
                "session_record": 0,
            },
            "transport_before_stop": {
                "play": 1,
                "link": 0,
                "arrangement_record": 0,
                "session_record": 0,
            },
            "play_readback": "verified",
            "stop_play_readback": "verified",
            "actions": {"play": {"outcome": "known"}, "stop": {"outcome": "known"}},
            "arrangement_start": {
                "bars": 1,
                "beats": 1,
                "subdivisions": 1,
                "observed_at_monotonic_ns": 10_900_000_000,
            },
        }
        args = {
            "pid": 384,
            "bundle_id": BUNDLE,
            "set_path": Path("/private/tmp/case.als"),
            "source_uid": 7123,
        }
        self.assertEqual(
            assess_one_case_timing(ready, capture, transport, **args)["status"],
            "passed",
        )
        timing = assess_one_case_timing(ready, capture, transport, **args)
        self.assertTrue(timing["ready_observed"])
        self.assertEqual(timing["play_overlap"]["status"], "observed")
        self.assertTrue(timing["raw_releases"]["passed"])
        self.assertEqual(timing["tail"]["duration_ns"], 26_999_999_980)
        transport["clock_id"] = "wrong-clock"
        mismatched_clock = assess_one_case_timing(ready, capture, transport, **args)
        self.assertFalse(mismatched_clock["same_monotonic_clock"])
        self.assertEqual(mismatched_clock["status"], "failed")
        transport["clock_id"] = MONOTONIC_CLOCK_ID
        transport.pop("stop_off_observed_monotonic_ns")
        self.assertEqual(
            assess_one_case_timing(ready, capture, transport, **args)["status"],
            "incomplete",
        )
        transport["stop_off_observed_monotonic_ns"] = 39_500_000_000
        self.assertEqual(
            assess_one_case_timing(ready, capture, transport, **args)[
                "tail_minimum_met"
            ],
            False,
        )
        transport["arrangement_start"].pop("observed_at_monotonic_ns")
        self.assertFalse(
            assess_one_case_timing(ready, capture, transport, **args)[
                "arrangement_start_matches"
            ]
        )

    def test_timing_requires_note_on_during_play_and_matching_release(self):
        from codex_devtools.row5_capture_play import assess_one_case_timing

        billion = 1_000_000_000
        set_path = Path("/private/tmp/case.als")
        ready = {
            "clock_id": MONOTONIC_CLOCK_ID,
            "observed_monotonic_nanoseconds": 10 * billion,
        }
        capture = {
            "native": {
                "clock_id": MONOTONIC_CLOCK_ID,
                "startedMonotonicNanoseconds": 9 * billion,
                "packetCollectionEndedMonotonicNanoseconds": 40 * billion,
                "packets": [
                    {
                        "sourceUniqueID": 7123,
                        "observedMonotonicNanoseconds": 10_500_000_000,
                        "sequence": 0,
                        "coreMIDITimestamp": 100,
                        "bytes": [0x99, 60, 100],
                    },
                    {
                        "sourceUniqueID": 7123,
                        "observedMonotonicNanoseconds": 12 * billion,
                        "sequence": 1,
                        "coreMIDITimestamp": 150,
                        "bytes": [0xB9, 1, 64],
                    },
                    {
                        "sourceUniqueID": 7123,
                        "observedMonotonicNanoseconds": 14 * billion,
                        "sequence": 2,
                        "coreMIDITimestamp": 200,
                        "bytes": [0x89, 60, 0],
                    },
                ],
            }
        }
        transport = complete_play_report(set_path)
        transport.update(
            {
                "clock_id": MONOTONIC_CLOCK_ID,
                "play_started_at_monotonic_ns": 11 * billion,
                "play_on_observed_monotonic_ns": 11 * billion + 10,
                "stop_pressed_at_monotonic_ns": 13 * billion,
                "stop_off_observed_monotonic_ns": 13 * billion + 20,
                "latest_play_start_monotonic_nanoseconds": 27 * billion,
                "arrangement_start": {
                    "bars": 1,
                    "beats": 1,
                    "subdivisions": 1,
                    "observed_at_monotonic_ns": 10_900_000_000,
                },
            }
        )
        args = {
            "pid": PID,
            "bundle_id": BUNDLE,
            "set_path": set_path,
            "source_uid": 7123,
        }

        timing = assess_one_case_timing(ready, capture, transport, **args)
        self.assertEqual(timing["raw_releases"]["passed"], True)
        self.assertEqual(timing["play_overlap"]["status"], "missing")
        self.assertEqual(timing["play_note_release"]["passed"], False)
        self.assertEqual(timing["status"], "failed")

        capture["native"]["packets"] = [
            {
                "sourceUniqueID": 7123,
                "observedMonotonicNanoseconds": 12 * billion,
                "sequence": 0,
                "coreMIDITimestamp": 300,
                "bytes": [0x99, 60, 100],
            },
            {
                "sourceUniqueID": 7123,
                "observedMonotonicNanoseconds": 14 * billion,
                "sequence": 1,
                "coreMIDITimestamp": 400,
                "bytes": [0x99, 60, 0],
            },
        ]
        timing = assess_one_case_timing(ready, capture, transport, **args)
        self.assertEqual(timing["status"], "passed")
        self.assertEqual(timing["play_note_release"]["matched_release_count"], 1)

        for mismatched_release in ([0x88, 60, 0], [0x99, 61, 0]):
            with self.subTest(mismatched_release=mismatched_release):
                capture["native"]["packets"][1]["bytes"] = mismatched_release
                timing = assess_one_case_timing(ready, capture, transport, **args)
                self.assertEqual(timing["play_note_release"]["passed"], False)
                self.assertEqual(timing["status"], "failed")

    def test_production_swift_deadline_accepts_on_time_and_refuses_expired_start(self):
        swiftc = shutil.which("swiftc")
        if swiftc is None:
            self.skipTest(
                "Swift compiler unavailable; source contract test still covers the gate"
            )
        source = (
            Path(__file__).parents[1] / "codex_devtools" / "live_transport.swift"
        ).read_text()
        snippet = source.split("func row5LatestPlayStart(", 1)[1].split(
            "func readyPlayLatestStart()", 1
        )[0]
        harness = (
            "func row5LatestPlayStart("
            + snippet
            + "\nlet ready: UInt64 = 9_000_000_000\n"
            + "let deadline = row5LatestPlayStart(ready: ready, captureSeconds: 28, playSeconds: 16, tailSeconds: 5, marginSeconds: 3)!\n"
            + "precondition(deadline == 13_000_000_000)\n"
            + "precondition(row5PlayStartIsAllowed(now: deadline, latestStart: deadline))\n"
            + "precondition(!row5PlayStartIsAllowed(now: deadline + 1, latestStart: deadline))\n"
            + "precondition(row5LatestPlayStart(ready: ready, captureSeconds: 28, playSeconds: 16, tailSeconds: 10, marginSeconds: 3) == nil)\n"
            + "let oneCaseDeadline = row5LatestPlayStart(ready: ready, captureSeconds: 24, playSeconds: 2, tailSeconds: 1, marginSeconds: 2, stopAcknowledgementAllowanceSeconds: 2)!\n"
            + "precondition(oneCaseDeadline == 26_000_000_000)\n"
        )
        with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
            root = Path(temporary)
            main = root / "main.swift"
            binary = root / "deadline"
            main.write_text(harness, encoding="utf-8")
            compiled = subprocess.run(
                [swiftc, str(main), "-o", str(binary)],
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            result = subprocess.run(
                [str(binary)], capture_output=True, text=True, check=False, timeout=5
            )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_production_arrangement_position_guard_accepts_only_one_one_one(self):
        swiftc = shutil.which("swiftc")
        if swiftc is None:
            self.skipTest(
                "Swift compiler unavailable; source contract test covers the guard"
            )
        source = (
            Path(__file__).parents[1] / "codex_devtools" / "live_transport.swift"
        ).read_text()
        snippet = source.split("func arrangementStartIsOneOneOne(", 1)[1].split(
            "\n}", 1
        )[0]
        harness = (
            "func arrangementStartIsOneOneOne("
            + snippet
            + "\n}\n"
            + "precondition(arrangementStartIsOneOneOne(bars: 1, beats: 1, subdivisions: 1))\n"
            + "precondition(!arrangementStartIsOneOneOne(bars: 32, beats: 1, subdivisions: 3))\n"
        )
        with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
            root = Path(temporary)
            main = root / "main.swift"
            binary = root / "arrangement-guard"
            main.write_text(harness, encoding="utf-8")
            compiled = subprocess.run(
                [swiftc, str(main), "-o", str(binary)],
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            result = subprocess.run(
                [str(binary)], capture_output=True, text=True, check=False, timeout=5
            )
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
