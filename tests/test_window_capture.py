import contextlib
import io
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from codex_devtools import window_capture
from codex_devtools.cli import main


def window(*, pid=123, title="Expression Editor", window_id=45, layer=0, visible=True):
    return {
        "owner_pid": pid,
        "owner_name": "Ableton Live",
        "window_id": window_id,
        "title": title,
        "layer": layer,
        "visible": visible,
        "bounds": {"x": 12, "y": 34, "width": 480, "height": 320},
    }


def png_header(width=480, height=320):
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">II", width, height)
    )


class WindowSelectionTests(unittest.TestCase):
    def test_selects_one_visible_exact_pid_and_title(self):
        selected = window_capture.select_window(
            [window(pid=999), window(title="Other"), window()], 123, "Expression Editor"
        )
        self.assertEqual(selected["window_id"], 45)
        self.assertEqual(selected["owner_name"], "Ableton Live")

    def test_rejects_missing_ambiguous_and_non_window_matches(self):
        cases = [
            [],
            [window(), window(window_id=46)],
            [window(visible=False)],
            [window(layer=3)],
            [window(pid=True)],
            [
                {
                    **window(),
                    "bounds": {"x": 0, "y": 0, "width": float("nan"), "height": 10},
                }
            ],
            [{**window(), "owner_name": ""}],
        ]
        for inventory in cases:
            with (
                self.subTest(inventory=inventory),
                self.assertRaisesRegex(ValueError, "matched .* expected one"),
            ):
                window_capture.select_window(inventory, 123, "Expression Editor")


class WindowCaptureTests(unittest.TestCase):
    def inventory(self, windows=None, *, permission=True):
        return {
            "format": "codex-devtools-window-inventory-v1",
            "status": "observed",
            "screen_recording_permission": permission,
            "target": {"pid": 123, "process_name": "Ableton Live"},
            "windows": [window()] if windows is None else windows,
        }

    def capture_reports(self, destination, *, payload=None, collision=None):
        payload = png_header() if payload is None else payload
        selected = window()

        def run(args):
            if args[0] == "--list":
                return self.inventory()
            output = Path(args[args.index("--out") + 1])
            output.write_bytes(payload)
            if collision is not None:
                destination.write_text(collision)
            return {
                "format": "codex-devtools-window-capture-native-v1",
                "status": "captured",
                "target": {
                    "pid": 123,
                    "owner_name": selected["owner_name"],
                    "window_id": selected["window_id"],
                    "title": selected["title"],
                    "bounds": selected["bounds"],
                },
                "output": str(output),
            }

        return run

    def test_capture_cli_path_writes_png_and_identity_receipt(self):
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / "window.png"
            runner = self.capture_reports(destination)
            with (
                patch.object(window_capture.platform, "system", return_value="Darwin"),
                patch.object(window_capture, "_native", side_effect=runner),
            ):
                result = window_capture.capture_window(
                    123, "Expression Editor", destination
                )
            self.assertEqual(destination.read_bytes(), png_header())
            self.assertEqual(result["target"]["pid"], 123)
            self.assertEqual(result["target"]["owner_name"], "Ableton Live")
            self.assertEqual(result["target"]["window_id"], 45)
            self.assertEqual(result["pixel_width"], 480)
            self.assertEqual(result["pixel_height"], 320)
            self.assertEqual(result["status"], "captured")
            self.assertFalse(list(Path(folder).glob(".codex-window-capture-*")))

    def test_receipt_reports_bounds_from_capture_time_selection(self):
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / "window.png"
            base = self.capture_reports(destination)
            moved = {"x": 300, "y": 220, "width": 600, "height": 400}

            def runner(args):
                report = base(args)
                if args[0] != "--list":
                    report["target"]["bounds"] = moved
                return report

            with (
                patch.object(window_capture.platform, "system", return_value="Darwin"),
                patch.object(window_capture, "_native", side_effect=runner),
            ):
                result = window_capture.capture_window(
                    123, "Expression Editor", destination
                )
            # The inventory reported x=12; the window moved before the capture.
            self.assertEqual(result["target"]["bounds"], moved)

    def test_native_receipt_without_capture_time_bounds_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / "window.png"
            base = self.capture_reports(destination)

            def runner(args):
                report = base(args)
                if args[0] != "--list":
                    report["target"].pop("bounds")
                return report

            with (
                patch.object(window_capture.platform, "system", return_value="Darwin"),
                patch.object(window_capture, "_native", side_effect=runner),
                self.assertRaisesRegex(ValueError, "did not match"),
            ):
                window_capture.capture_window(123, "Expression Editor", destination)
            self.assertFalse(destination.exists())

    def test_capture_cli_path_refuses_existing_output_before_native_calls(self):
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / "window.png"
            destination.write_bytes(b"preserve")
            with (
                patch.object(window_capture.platform, "system", return_value="Darwin"),
                patch.object(window_capture, "_native") as native,
                self.assertRaisesRegex(ValueError, "already exists"),
            ):
                window_capture.capture_window(123, "Expression Editor", destination)
            native.assert_not_called()
            self.assertEqual(destination.read_bytes(), b"preserve")

    def test_capture_cli_path_refuses_screen_recording_permission_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / "window.png"
            with (
                patch.object(window_capture.platform, "system", return_value="Darwin"),
                patch.object(
                    window_capture,
                    "_native",
                    return_value=self.inventory(permission=False),
                ) as native,
                self.assertRaisesRegex(ValueError, "permission is unavailable"),
            ):
                window_capture.capture_window(123, "Expression Editor", destination)
            self.assertEqual(native.call_count, 1)
            self.assertFalse(destination.exists())

    def test_capture_cli_path_refuses_ambiguous_exact_window(self):
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / "window.png"
            inventory = self.inventory([window(), window(window_id=46)])
            with (
                patch.object(window_capture.platform, "system", return_value="Darwin"),
                patch.object(
                    window_capture, "_native", return_value=inventory
                ) as native,
                self.assertRaisesRegex(ValueError, "matched 2 windows"),
            ):
                window_capture.capture_window(123, "Expression Editor", destination)
            self.assertEqual(native.call_count, 1)
            self.assertFalse(destination.exists())

    def test_capture_cli_path_does_not_replace_a_racing_destination(self):
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / "window.png"
            runner = self.capture_reports(destination, collision="racer")
            with (
                patch.object(window_capture.platform, "system", return_value="Darwin"),
                patch.object(window_capture, "_native", side_effect=runner),
                self.assertRaisesRegex(ValueError, "already exists"),
            ):
                window_capture.capture_window(123, "Expression Editor", destination)
            self.assertEqual(destination.read_text(), "racer")

    def test_capture_cli_path_does_not_publish_invalid_png(self):
        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / "window.png"
            runner = self.capture_reports(destination, payload=b"not a PNG")
            with (
                patch.object(window_capture.platform, "system", return_value="Darwin"),
                patch.object(window_capture, "_native", side_effect=runner),
                self.assertRaisesRegex(ValueError, "valid PNG header"),
            ):
                window_capture.capture_window(123, "Expression Editor", destination)
            self.assertFalse(destination.exists())

    def test_capture_cli_rejects_non_macos_before_native_calls(self):
        with tempfile.TemporaryDirectory() as folder:
            with (
                patch.object(window_capture.platform, "system", return_value="Linux"),
                patch.object(window_capture, "_native") as native,
                self.assertRaisesRegex(ValueError, "requires macOS"),
            ):
                window_capture.capture_window(
                    123, "Expression Editor", Path(folder) / "window.png"
                )
            native.assert_not_called()

    def test_cli_dispatch_success_and_failure_exit_codes(self):
        receipt = {
            "format": window_capture.FORMAT,
            "status": "captured",
            "output": "/tmp/window.png",
        }
        output = io.StringIO()
        with (
            patch("codex_devtools.window_capture.capture_window", return_value=receipt),
            contextlib.redirect_stdout(output),
        ):
            self.assertEqual(
                main(
                    [
                        "window",
                        "capture",
                        "--pid",
                        "123",
                        "--window-title",
                        "Editor",
                        "--out",
                        "/tmp/window.png",
                    ]
                ),
                0,
            )
        self.assertEqual(json.loads(output.getvalue()), receipt)

        error = io.StringIO()
        # Force the macOS platform check to pass so the PID validation, which
        # runs after it, is the check under test on every host.
        with (
            patch.object(window_capture.platform, "system", return_value="Darwin"),
            contextlib.redirect_stderr(error),
        ):
            self.assertEqual(
                main(
                    [
                        "window",
                        "capture",
                        "--pid",
                        "0",
                        "--window-title",
                        "Editor",
                        "--out",
                        "/tmp/window.png",
                    ]
                ),
                2,
            )
        self.assertIn("PID must be a positive 32-bit integer", error.getvalue())


if __name__ == "__main__":
    unittest.main()
