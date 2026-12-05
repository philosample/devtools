import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from codex_devtools.cli import main
from codex_devtools.live_transport_control import FORMAT, run_live_transport
from codex_devtools.midi_source_capture import MONOTONIC_CLOCK_ID, READY_SCHEMA

PID = 384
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


from codex_devtools.row5_capture_play import capture_stock_random


class Row5CapturePlayTests(unittest.TestCase):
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

    def test_pre_listener_failure_refuses_without_starting_listener_or_play(self):
        from codex_devtools.row5_capture_play import capture_one_case_preflight

        with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
            root = Path(temporary)
            set_path = root / "case.als"
            set_path.write_bytes(b"offline Set fixture")
            settings = {"title": "Settings", "identity": "window-123"}
            transport = {
                "status": "observed",
                "action": "inspect",
                "read_only": True,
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
                    side_effect=ValueError("exact route unavailable"),
                ) as route_read,
                patch("codex_devtools.row5_capture_play.capture_source") as capture,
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
        self.assertIn("exact route unavailable", result["error"])
        self.assertRegex(result["attempt_id"], r"^[0-9a-f-]{36}$")
        self.assertEqual(result["transport_outcome"]["status"], "not_attempted")
        capture.assert_not_called()
        compile_helper.assert_not_called()
        route_read.assert_called_once()
        inspect_transport.assert_called_once_with(
            PID,
            expected_bundle_id=BUNDLE,
            set_path=set_path,
            action="inspect",
        )

    def test_stale_second_preflight_refuses_after_compile_but_before_listener(self):
        from codex_devtools.row5_capture_play import capture_one_case_preflight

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
                result = capture_one_case_preflight(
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
                self.assertEqual(kwargs["action"], "inspect")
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
        self.assertEqual(capture.call_args.kwargs["expected_output_count"], 18)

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

            def capture_source(out, source_uid, **kwargs):
                events.append(
                    ("listener", kwargs["seconds"], kwargs["callback_wait_seconds"])
                )
                kwargs["on_ready"](marker)
                return {"status": "captured", "ready_validated": True, "ready": marker}

            def run_transport(*args, **kwargs):
                events.append(("play", kwargs["_ready_monotonic_ns"]))
                self.assertEqual(
                    kwargs["_prepared_helper"].read_bytes(), b"offline test helper"
                )
                self.assertEqual(kwargs["play_for_seconds"], 16)
                self.assertEqual(kwargs["_capture_seconds"], 28)
                self.assertEqual(kwargs["_tail_seconds"], 5)
                self.assertEqual(kwargs["_margin_seconds"], 3)
                return {"status": "complete", "actions": {"play": {"outcome": "known"}}}

            with (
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
                    expected_output_count=18,
                    capture_out=root / "capture.json",
                    transport_receipt=root / "transport.json",
                )
            self.assertEqual(result["status"], "captured_and_played")
            self.assertEqual(
                [row[0] for row in events], ["compile", "listener", "play"]
            )
            self.assertEqual(events[2][1], marker["observed_monotonic_nanoseconds"])
            self.assertEqual(result["profile"]["latest_start_after_ready_seconds"], 4)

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

            def run_transport(*args, **kwargs):
                self.assertEqual(kwargs["play_for_seconds"], 2)
                self.assertEqual(kwargs["_capture_seconds"], 24)
                self.assertEqual(kwargs["_tail_seconds"], 1)
                self.assertEqual(kwargs["_margin_seconds"], 2)
                self.assertTrue(kwargs["_require_arrangement_start"])
                self.assertEqual(kwargs["_stop_ack_allowance_seconds"], 2)
                report = {
                    "status": "complete",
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
                kwargs["receipt_path"].write_text("offline transport artifact")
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
                patch("codex_devtools.row5_capture_play.capture_source") as capture,
            ):
                result = capture_stock_random(
                    pid=384,
                    expected_bundle_id="com.ableton.live",
                    set_path=set_path,
                    source_uid=7123,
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
