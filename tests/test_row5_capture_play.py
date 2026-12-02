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
from codex_devtools.midi_source_capture import READY_SCHEMA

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
            "result.captureSeconds == 28, result.tailSeconds == 5, result.marginSeconds == 3",
            source,
        )
        self.assertIn("options.captureSeconds!", source)
        self.assertIn("playSeconds: options.playForSeconds", source)
        self.assertIn("tailSeconds: options.tailSeconds!", source)
        self.assertIn("marginSeconds: options.marginSeconds!", source)
        self.assertIn(
            'try require(start <= latestStart, "READY-bound Play latest-start deadline expired; no Play action attempted")',
            source,
        )
        self.assertIn('try press(playControl, actionName: "play")', source)
        self.assertLess(
            source.index("try require(start <= latestStart"),
            source.index('try press(playControl, actionName: "play")'),
        )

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


if __name__ == "__main__":
    unittest.main()
