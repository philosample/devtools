"""Offline CLI coverage for the read-only Live document evidence bundle."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import struct
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from codex_devtools.cli import main

PID = 4242
APP = "/Applications/Ableton Live 12 Beta.app"
EXEC = f"{APP}/Contents/MacOS/Live"
TITLE = "Capture Fixture"
SET_HASH = hashlib.sha256(b"saved set bytes").hexdigest()


def _png(width: int = 2, height: int = 2) -> bytes:
    header = bytearray(24)
    header[:8] = b"\x89PNG\r\n\x1a\n"
    header[12:16] = b"IHDR"
    header[16:20] = struct.pack(">I", width)
    header[20:24] = struct.pack(">I", height)
    return bytes(header)


class LiveDocumentCaptureCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.set_path = self.root / f"{TITLE}.als"
        self.set_path.write_bytes(b"saved set bytes")
        self.output = self.root / "bundle"
        self.payload = _png()
        launch = datetime.fromtimestamp(1_797_699_072.829422, UTC)
        self.launch = launch.isoformat(timespec="milliseconds").replace("+00:00", "Z")
        self.generation = 1_797_699_072_829_422
        self.ax_mutations: list[dict] = []
        self.transport_mutations: list[dict] = []
        self.capture_mutation: dict = {}
        self.change_set_during_capture = False

    def ax(self, **changes: object) -> dict:
        frame = {"x": 120.0, "y": 80.0, "width": 640.0, "height": 480.0}
        window = {
            "index": 0,
            "title": TITLE,
            "identity": "AX:991",
            "document": self.set_path.as_uri(),
        }
        value = {
            "format": "codex-devtools-ax-snapshot-v1",
            "status": "observed",
            "observed_at_utc": datetime.now(UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "read_only": True,
            "target": {
                "pid": PID,
                "process_name": "Live",
                "bundle_identifier": "com.ableton.live",
                "bundle_path": APP,
                "executable_path": EXEC,
                "launch_date": self.launch,
                "process_generation": self.generation,
                "frontmost": True,
                "window_id": 8765,
                "window_bounds": frame,
            },
            "bounds": {
                "max_elements": 2048,
                "max_depth": 32,
                "max_windows": 64,
                "windows_observed": 1,
                "window_count": 1,
                "windows_truncated": False,
                "elements_observed": 1,
                "truncated": False,
                "children_unverified": False,
                "window_title_filter": TITLE,
            },
            "windows": [window],
            "trees": [{"window_index": 0, "elements": []}],
            "focus_comparison": {
                "selected_window": {"index": 0, "title": TITLE},
                "app_focused_window": {
                    "state": "present",
                    "relation_to_selected_window": "equal",
                },
                "focused_ui_element_ax_window": {
                    "state": "present",
                    "relation_to_selected_window": "equal",
                },
            },
        }
        value.update(changes)
        return value

    def transport(self, **changes: object) -> dict:
        value = {
            "format": "codex-devtools-live-transport-receipt-v1",
            "status": "observed",
            "action": "inspect",
            "read_only": True,
            "target": {"pid": PID, "bundle_identifier": "com.ableton.live"},
            "set_url": self.set_path.as_uri(),
            "set_window_title": TITLE,
            "transport": {
                "play": 0,
                "link": 0,
                "arrangement_record": 0,
                "session_record": 0,
            },
        }
        value.update(changes)
        return value

    def _run(self) -> tuple[int, str, str, object, object, object]:
        ax_calls = 0

        def ax_side_effect(*args, **kwargs):
            nonlocal ax_calls
            ax_calls += 1
            changes = self.ax_mutations.pop(0) if self.ax_mutations else {}
            return self.ax(**changes)

        transport_calls = 0

        def transport_side_effect(*args, **kwargs):
            nonlocal transport_calls
            transport_calls += 1
            changes = (
                self.transport_mutations.pop(0) if self.transport_mutations else {}
            )
            return self.transport(**changes)

        def capture_side_effect(pid, title, output):
            output.write_bytes(self.payload)
            receipt = {
                "format": "codex-devtools-window-capture-v1",
                "status": "captured",
                "read_only": True,
                "target": {
                    "pid": PID,
                    "owner_name": "Live",
                    "window_id": 8765,
                    "title": TITLE,
                    "bounds": {"x": 120.0, "y": 80.0, "width": 640.0, "height": 480.0},
                },
                "output": str(output.resolve()),
                "png_sha256": hashlib.sha256(self.payload).hexdigest(),
                "png_bytes": len(self.payload),
                "pixel_width": 2,
                "pixel_height": 2,
            }
            receipt.update(self.capture_mutation)
            if self.change_set_during_capture:
                self.set_path.write_bytes(b"changed during capture")
            return receipt

        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch(
                "codex_devtools.ax_snapshot.snapshot",
                autospec=True,
                side_effect=ax_side_effect,
            ) as ax_mock,
            patch(
                "codex_devtools.live_transport_control.run_live_transport",
                autospec=True,
                side_effect=transport_side_effect,
            ) as transport_mock,
            patch(
                "codex_devtools.live_document_capture.capture_window",
                autospec=True,
                side_effect=capture_side_effect,
            ) as capture_mock,
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            code = main(
                [
                    "ax",
                    "live-document-capture",
                    "--pid",
                    str(PID),
                    "--set",
                    str(self.set_path),
                    "--out",
                    str(self.output),
                ]
            )
        rendered = json.loads(stdout.getvalue()) if stdout.getvalue().strip() else None
        return (
            code,
            stdout.getvalue(),
            stderr.getvalue(),
            rendered,
            (ax_mock, transport_mock, capture_mock),
            ax_calls,
        )

    def test_cli_creates_hashed_bundle_with_exact_provider_calls(self):
        code, _, _, manifest, mocks, ax_calls = self._run()
        ax_mock, transport_mock, capture_mock = mocks
        self.assertEqual(code, 0)
        self.assertEqual(ax_calls, 2)
        self.assertEqual(ax_mock.call_args_list[0].args, (PID,))
        self.assertEqual(
            ax_mock.call_args_list[0].kwargs,
            {
                "window_title": TITLE,
                "max_elements": 2048,
                "max_depth": 32,
                "capture_metadata": True,
            },
        )
        self.assertEqual(transport_mock.call_count, 2)
        self.assertTrue(
            all(
                call.kwargs.get("execute") is False
                and call.kwargs.get("action") is None
                for call in transport_mock.call_args_list
            )
        )
        capture_mock.assert_called_once()
        self.assertEqual(manifest["png_pixel_dimensions"], [2, 2])
        self.assertEqual(manifest["window_bounds_points"]["width"], 640.0)
        self.assertEqual(manifest["window_id"], 8765)
        self.assertIn("CoreGraphics window number", manifest["window_id_semantics"])
        self.assertIn("AX CFHash", manifest["ax_window_identity_semantics"])
        self.assertIn(
            "checked against the PNG capture receipt",
            manifest["window_bounds_semantics"],
        )
        self.assertEqual((self.output / "capture.png").read_bytes(), self.payload)
        for name, meta in manifest["members"].items():
            data = (self.output / name).read_bytes()
            self.assertEqual(meta["bytes"], len(data))
            self.assertEqual(meta["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(
            json.loads((self.output / "manifest.json").read_text())["status"],
            "captured",
        )

    def test_refuses_wrong_beta_before_capture(self):
        self.ax_mutations = [
            {
                "target": {
                    **self.ax()["target"],
                    "bundle_path": "/Applications/Ableton Live Suite.app",
                }
            }
        ]
        code, _, stderr, _, mocks, _ = self._run()
        self.assertNotEqual(code, 0)
        self.assertIn("exact foreground Live Beta", stderr)
        mocks[2].assert_not_called()

    def test_refuses_missing_or_unknown_identity_and_focus(self):
        for change in (
            {"target": {**self.ax()["target"], "window_id": None}},
            {
                "focus_comparison": {
                    **self.ax()["focus_comparison"],
                    "app_focused_window": {"state": "unreadable"},
                }
            },
        ):
            self.ax_mutations = [change]
            code, _, _, _, mocks, _ = self._run()
            self.assertNotEqual(code, 0)
            mocks[2].assert_not_called()

    def test_refuses_elapsed_observation_over_45_seconds_without_sleep(self):
        with patch(
            "codex_devtools.live_document_capture.time",
            SimpleNamespace(
                monotonic_ns=Mock(side_effect=[0, 1, 2, 3, 46_000_000_000])
            ),
        ):
            code, _, _, _, mocks, _ = self._run()
        self.assertNotEqual(code, 0)
        mocks[2].assert_not_called()

    def test_refuses_stale_truncated_or_unfocused_observation(self):
        for mutation in (
            {"observed_at_utc": "2000-01-01T00:00:00.000Z"},
            {"bounds": {**self.ax()["bounds"], "truncated": True}},
            {
                "windows": [
                    {**self.ax()["windows"][0], "document": "file:///other/Set.als"}
                ]
            },
            {
                "focus_comparison": {
                    "app_focused_window": {
                        "state": "present",
                        "relation_to_selected_window": "different",
                    },
                    "focused_ui_element_ax_window": {
                        "state": "present",
                        "relation_to_selected_window": "equal",
                    },
                }
            },
        ):
            with self.subTest(mutation=mutation):
                self.ax_mutations = [mutation]
                code, _, _, _, mocks, _ = self._run()
                self.assertNotEqual(code, 0)
                mocks[2].assert_not_called()

    def test_refuses_playing_or_boolean_transport_flag(self):
        for flags in (
            {"play": 1, "link": 0, "arrangement_record": 0, "session_record": 0},
            {"play": False, "link": 0, "arrangement_record": 0, "session_record": 0},
        ):
            self.transport_mutations = [{"transport": flags}]
            code, _, _, _, mocks, _ = self._run()
            self.assertNotEqual(code, 0)
            mocks[2].assert_not_called()

    def test_refuses_post_capture_generation_or_window_mismatch(self):
        for mutation in (
            {"target": {**self.ax()["target"], "window_id": 9876}},
            {
                "target": {
                    **self.ax()["target"],
                    "window_bounds": {
                        **self.ax()["target"]["window_bounds"],
                        "x": 121.0,
                    },
                }
            },
            {
                "target": {
                    **self.ax()["target"],
                    "process_generation": self.generation + 1,
                }
            },
        ):
            self.ax_mutations = [{}, mutation]
            code, _, _, _, mocks, _ = self._run()
            self.assertNotEqual(code, 0)
            mocks[2].assert_called_once()

    def test_refuses_capture_receipt_window_mismatch(self):
        for change in (
            {
                "target": {
                    "pid": PID,
                    "owner_name": "Live",
                    "window_id": 8766,
                    "title": TITLE,
                    "bounds": {"x": 120.0, "y": 80.0, "width": 640.0, "height": 480.0},
                }
            },
            {
                "target": {
                    "pid": PID,
                    "owner_name": "Live",
                    "window_id": 8765,
                    "title": TITLE,
                    "bounds": {"x": 120.0, "y": 80.0, "width": 639.0, "height": 480.0},
                }
            },
        ):
            self.capture_mutation = change
            code, _, _, _, mocks, _ = self._run()
            self.assertNotEqual(code, 0)
            mocks[2].assert_called_once()

    def test_refuses_changed_set_bad_png_and_existing_output_without_overwrite(self):
        self.change_set_during_capture = True
        code, _, _, _, _, _ = self._run()
        self.assertNotEqual(code, 0)
        self.set_path.write_bytes(b"saved set bytes")
        self.change_set_during_capture = False
        self.payload = _png()
        self.capture_mutation = {"png_sha256": "0" * 64}
        code, _, _, _, _, _ = self._run()
        self.assertNotEqual(code, 0)
        self.set_path.write_bytes(b"saved set bytes")
        sentinel = self.root / "existing"
        sentinel.mkdir()
        (sentinel / "keep").write_text("untouched")
        with (
            patch("codex_devtools.cli._json_out"),
            patch("codex_devtools.ax_snapshot.snapshot", autospec=True) as ax_provider,
            patch(
                "codex_devtools.live_transport_control.run_live_transport",
                autospec=True,
            ) as transport_provider,
            patch(
                "codex_devtools.live_document_capture.capture_window", autospec=True
            ) as capture_provider,
        ):
            code = main(
                [
                    "ax",
                    "live-document-capture",
                    "--pid",
                    str(PID),
                    "--set",
                    str(self.set_path),
                    "--out",
                    str(sentinel),
                ]
            )
        self.assertNotEqual(code, 0)
        self.assertEqual((sentinel / "keep").read_text(), "untouched")
        ax_provider.assert_not_called()
        transport_provider.assert_not_called()
        capture_provider.assert_not_called()

    def test_cli_has_no_execute_option(self):
        with (
            contextlib.redirect_stderr(io.StringIO()),
            patch("codex_devtools.ax_snapshot.snapshot", autospec=True) as ax_provider,
            patch(
                "codex_devtools.live_transport_control.run_live_transport",
                autospec=True,
            ) as transport_provider,
            patch(
                "codex_devtools.live_document_capture.capture_window", autospec=True
            ) as capture_provider,
            self.assertRaises(SystemExit) as raised,
        ):
            main(
                [
                    "ax",
                    "live-document-capture",
                    "--pid",
                    str(PID),
                    "--set",
                    str(self.set_path),
                    "--out",
                    str(self.output),
                    "--execute",
                ]
            )
        self.assertEqual(raised.exception.code, 2)
        ax_provider.assert_not_called()
        transport_provider.assert_not_called()
        capture_provider.assert_not_called()


if __name__ == "__main__":
    unittest.main()
