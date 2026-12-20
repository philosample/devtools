"""Offline CLI coverage for the read-only Live document evidence bundle."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import struct
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from codex_devtools.cli import main
from codex_devtools.live_document_capture import (
    _generation_milliseconds,
    _launch_matches_generation,
    _launch_milliseconds,
)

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

    def test_cli_accepts_foundation_rounded_launch_millisecond(self):
        self.generation = 1_797_742_214_808_619
        self.launch = "2026-12-20T04:50:14.809Z"

        code, _, _, manifest, mocks, _ = self._run()

        self.assertEqual(code, 0)
        self.assertEqual(manifest["process_generation"], self.generation)
        self.assertEqual(manifest["launch_date"], self.launch)
        mocks[2].assert_called_once()

    def test_cli_rejects_launch_millisecond_that_does_not_match_rounding(self):
        self.generation = 1_797_742_214_808_619
        for index, launch in enumerate(
            (
                "2026-12-20T04:50:14.808Z",
                "2026-12-20T04:50:14.808999Z",
                "2026-12-20T04:50:14.809001Z",
            )
        ):
            with self.subTest(launch=launch):
                self.launch = launch
                self.output = self.root / f"refusal-{index}"
                code, _, stderr, _, mocks, _ = self._run()
                self.assertNotEqual(code, 0)
                self.assertIn(
                    "precise process generation does not match launch date", stderr
                )
                mocks[2].assert_not_called()

    def test_editor_cli_accepts_rounded_pair_and_rejects_submillisecond_neighbor(self):
        self.generation = 1_797_742_214_808_619
        self.launch = "2026-12-20T04:50:14.809Z"

        code, stdout, stderr, ax_mock, capture_mock, calls = self._run_editor()

        self.assertEqual(code, 0, stderr)
        manifest = json.loads(stdout)
        self.assertEqual(manifest["process_generation"], self.generation)
        self.assertEqual(calls, 6)
        self.assertEqual(ax_mock.call_count, 6)
        capture_mock.assert_not_called()

        for index, launch in enumerate(
            (
                "2026-12-20T04:50:14.808Z",
                "2026-12-20T04:50:14.808999Z",
                "2026-12-20T04:50:14.809001Z",
            )
        ):
            with self.subTest(launch=launch):
                self.output = self.root / f"editor-refusal-{index}"
                self.launch = launch
                code, _, stderr, ax_mock, capture_mock, calls = self._run_editor()
                self.assertNotEqual(code, 0)
                self.assertIn("launch date differs from expected generation", stderr)
                self.assertEqual(calls, 1)
                self.assertEqual(ax_mock.call_count, 1)
                capture_mock.assert_not_called()

    def test_launch_generation_rounding_boundaries_and_second_rollover(self):
        cases = (
            (1_797_742_214_808_499, "2026-12-20T04:50:14.808Z"),
            (1_797_742_214_808_500, "2026-12-20T04:50:14.809Z"),
            (1_797_742_214_808_501, "2026-12-20T04:50:14.809Z"),
            (1_797_742_214_999_499, "2026-12-20T04:50:14.999Z"),
            (1_797_742_214_999_500, "2026-12-20T04:50:15.000Z"),
        )
        for generation, launch in cases:
            with self.subTest(generation=generation, launch=launch):
                launch_date = datetime.fromisoformat(launch.replace("Z", "+00:00"))
                self.assertEqual(
                    _launch_milliseconds(launch_date),
                    _generation_milliseconds(generation),
                )
        for launch in (
            "2026-12-20T04:50:14.808999+00:00",
            "2026-12-20T04:50:14.809001+00:00",
        ):
            with self.subTest(launch=launch):
                noncanonical = datetime.fromisoformat(launch)
                self.assertFalse(
                    _launch_matches_generation(noncanonical, 1_797_742_214_808_619)
                )

    def test_cli_refuses_malformed_launch_or_nonpositive_generation(self):
        for launch, generation in (
            ("not-a-timestamp", self.generation),
            (self.launch, 0),
            (self.launch, -1),
        ):
            with self.subTest(launch=launch, generation=generation):
                self.launch = launch
                self.generation = generation
                code, _, _, _, mocks, _ = self._run()
                self.assertNotEqual(code, 0)
                mocks[2].assert_not_called()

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
        ):
            self.ax_mutations = [{}, mutation]
            code, _, _, _, mocks, _ = self._run()
            self.assertNotEqual(code, 0)
            mocks[2].assert_called_once()

    def test_refuses_one_microsecond_generation_drift_inside_same_millisecond(self):
        self.ax_mutations = [
            {},
            {
                "target": {
                    **self.ax()["target"],
                    "process_generation": self.generation + 1,
                }
            },
        ]

        code, _, stderr, _, mocks, _ = self._run()

        self.assertNotEqual(code, 0)
        self.assertIn("process or exact AX/CG window identity changed", stderr)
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

    def _editor_snapshots(
        self,
        *,
        set_document=None,
        editor_count=1,
        modal=False,
        generation=None,
        stale=False,
        unverified=False,
        incomplete=False,
        filtered_identity=None,
        launch_drift=False,
        editor_launch_drift=False,
        document_truncated=False,
        variant="row-menu",
    ):
        generation = self.generation if generation is None else generation
        windows = [
            {
                "index": 0,
                "title": "[Markov Transition Editor]",
                "identity": "AX:EDITOR",
                "document": "file:///archive/Markov%20Transition%20Editor.maxpat",
            },
            {
                "index": 1,
                "title": TITLE,
                "identity": "AX:SET",
                "document": self.set_path.as_uri(),
            },
        ]
        windows.extend(
            {
                "index": index + 2,
                "title": "[Markov Transition Editor]",
                "identity": f"AX:EDITOR:{index}",
            }
            for index in range(max(0, editor_count - 1))
        )
        editor_elements = [
            {
                "index": 0,
                "depth": 0,
                "identity": "AX:EDITOR",
                "role": "AXWindow",
                "title": windows[0]["title"],
            },
            {
                "index": 1,
                "depth": 1,
                "identity": f"AX:MENU:{variant}",
                "role": "AXMenuItem",
                "title": variant,
            },
        ]
        set_elements = [
            {
                "index": 2,
                "depth": 0,
                "identity": "AX:SET",
                "role": "AXWindow",
                "title": TITLE,
            }
        ]
        if modal:
            editor_elements.append(
                {
                    "index": 3,
                    "depth": 1,
                    "identity": "modal",
                    "role": "AXWindow",
                    "subrole": "AXSystemDialog",
                }
            )

        def snapshot(filter_title, tree_indices):
            value = self.ax()
            value["observed_at_utc"] = (
                datetime.now(UTC)
                .isoformat(timespec="microseconds")
                .replace("+00:00", "Z")
            )
            value["target"]["process_generation"] = generation
            if launch_drift and filter_title is None:
                value["target"]["launch_date"] = "2026-12-20T10:00:00.123456Z"
            if editor_launch_drift and filter_title == "[Markov Transition Editor]":
                value["target"]["launch_date"] = "2026-12-20T10:00:00.123456Z"
            value["target"]["frontmost"] = False
            value["target"]["window_id"] = 8766
            value["target"]["window_bounds"] = {
                "x": 25.0,
                "y": 44.0,
                "width": 1120.0,
                "height": 648.0,
            }
            value["bounds"].update(
                {
                    "windows_observed": len(windows),
                    "window_count": len(windows),
                    "windows_truncated": False,
                    "truncated": False,
                    "children_unverified": unverified,
                    "window_title_filter": filter_title,
                }
            )
            if incomplete:
                value["bounds"]["window_count"] += 1
            records = [dict(item) for item in windows]
            if filter_title == "[Markov Transition Editor]" and filtered_identity:
                records[0]["identity"] = filtered_identity
            if filter_title == "[Markov Transition Editor]" and document_truncated:
                records[0]["truncated_attributes"] = ["document"]
            if filter_title == TITLE and set_document:
                records[1]["document"] = set_document
            value["windows"] = records
            elements = {0: editor_elements, 1: set_elements}
            for index in range(2, len(windows)):
                elements[index] = [
                    {
                        "index": index + 1,
                        "depth": 0,
                        "identity": windows[index]["identity"],
                        "role": "AXWindow",
                        "title": windows[index]["title"],
                    }
                ]
            value["trees"] = [
                {"window_index": index, "elements": elements[index]}
                for index in tree_indices
            ]
            return value

        return {
            "editor": snapshot("[Markov Transition Editor]", [0]),
            "set": snapshot(TITLE, [1]),
            "app": snapshot(None, [0, 1]),
        }

    def _run_editor(
        self,
        *,
        set_document=None,
        editor_count=1,
        modal=False,
        generation=None,
        stale=False,
        unverified=False,
        expected_set_sha=SET_HASH,
        expected_live_build="12345",
        incomplete=False,
        filtered_identity=None,
        launch_drift=False,
        editor_launch_drift=False,
        post_capture_drift=False,
        post_capture_document_drift=False,
        document_truncated=False,
        missing_editor=False,
        variant="row-menu",
    ):
        samples = self._editor_snapshots(
            set_document=set_document,
            editor_count=editor_count,
            modal=modal,
            generation=generation,
            stale=stale,
            unverified=unverified,
            incomplete=incomplete,
            filtered_identity=filtered_identity,
            launch_drift=launch_drift,
            editor_launch_drift=editor_launch_drift,
            document_truncated=document_truncated,
            variant=variant,
        )
        calls = 0

        def ax_side_effect(pid, **kwargs):
            nonlocal calls
            calls += 1
            title = kwargs.get("window_title")
            if missing_editor and title == "[Markov Transition Editor]":
                raise ValueError("exact window title matched zero windows")
            sample = samples[
                "app" if title is None else "set" if title == TITLE else "editor"
            ]
            if title is None:
                sample["trees"] = [
                    {
                        "window_index": index,
                        "elements": [
                            {
                                "index": index * 2,
                                "depth": 0,
                                "identity": samples["app"]["windows"][index][
                                    "identity"
                                ],
                                "role": "AXWindow",
                                "title": samples["app"]["windows"][index]["title"],
                            }
                        ]
                        if index >= 2
                        else samples["app"]["trees"][index]["elements"],
                    }
                    for index in range(len(samples["app"]["windows"]))
                ]
            result = json.loads(json.dumps(sample))
            if not kwargs.get("capture_metadata", False):
                for key in (
                    "bundle_path",
                    "executable_path",
                    "process_generation",
                    "frontmost",
                    "window_id",
                    "window_bounds",
                ):
                    result["target"].pop(key, None)
            elif title is None:
                self.fail("metadata capture must use an exact editor title")
            if title is not None:
                selected = next(
                    index
                    for index, window in enumerate(result["windows"])
                    if window.get("title") == title
                )
                for index, window in enumerate(result["windows"]):
                    if index != selected:
                        window.pop("document", None)
            result["observed_at_utc"] = (
                datetime.now(UTC)
                .isoformat(timespec="microseconds")
                .replace("+00:00", "Z")
            )
            if stale:
                result["observed_at_utc"] = (
                    (datetime.now(UTC) - timedelta(seconds=2))
                    .isoformat(timespec="microseconds")
                    .replace("+00:00", "Z")
                )
            if (
                post_capture_drift
                and calls > 3
                and title
                in {
                    None,
                    "[Markov Transition Editor]",
                }
            ):
                result["windows"][0]["identity"] = "AX:EDITOR:changed"
                editor_tree = next(
                    tree for tree in result["trees"] if tree["window_index"] == 0
                )
                editor_tree["elements"][0]["identity"] = "AX:EDITOR:changed"
            if (
                post_capture_document_drift
                and calls > 3
                and title in {None, "[Markov Transition Editor]"}
            ):
                result["windows"][0]["document"] = "file:///archive/Changed.maxpat"
            return result

        def capture_side_effect(pid, title, output):
            output.write_bytes(self.payload)
            return {
                "format": "codex-devtools-window-capture-v1",
                "status": "captured",
                "read_only": True,
                "target": {
                    "pid": PID,
                    "owner_name": "Live",
                    "window_id": 8766,
                    "title": "[Markov Transition Editor]",
                    "bounds": {"x": 25.0, "y": 44.0, "width": 1120.0, "height": 648.0},
                },
                "output": str(output.resolve()),
                "png_sha256": hashlib.sha256(self.payload).hexdigest(),
                "png_bytes": len(self.payload),
                "pixel_width": 2,
                "pixel_height": 2,
            }

        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch(
                "codex_devtools.ax_snapshot.snapshot",
                autospec=True,
                side_effect=ax_side_effect,
            ) as ax_mock,
            patch(
                "codex_devtools.live_document_capture.capture_window",
                autospec=True,
                side_effect=capture_side_effect,
            ) as capture_mock,
            patch(
                "codex_devtools.live_document_capture._live_build",
                return_value=("12.4.25b4", expected_live_build),
            ),
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
        ):
            args = [
                "ax",
                "live-document-capture",
                "--pid",
                str(PID),
                "--set",
                str(self.set_path),
                "--out",
                str(self.output),
                "--editor-title",
                "[Markov Transition Editor]",
                "--expected-generation",
                str(self.generation),
                "--expected-set-sha256",
                expected_set_sha,
                "--expected-live-version",
                "12.4.25b4",
                "--expected-live-build",
                "12345",
            ]
            code = main(args)
        return code, stdout.getvalue(), stderr.getvalue(), ax_mock, capture_mock, calls

    def test_editor_mode_supports_both_archived_markov_observation_callers(self):
        persisted_variants = []
        persisted_bounds = []
        for caller in (
            "markov-open-row-menu-once.swift",
            "markov-open-state-menu-once.swift",
        ):
            with self.subTest(caller=caller):
                self.output = self.root / caller.replace(".swift", "-observation")
                variant = "Row" if "row-menu" in caller else "State"
                code, stdout, _, ax_mock, capture_mock, calls = self._run_editor(
                    variant=variant
                )
                self.assertEqual(code, 0)
                manifest = json.loads(stdout)
                self.assertEqual(
                    manifest["format"], "codex-devtools-live-editor-observation-v1"
                )
                self.assertTrue(manifest["read_only"])
                self.assertEqual(manifest["editor_title"], "[Markov Transition Editor]")
                self.assertEqual(manifest["set_sha256"], SET_HASH)
                self.assertEqual(manifest["occlusion"], "not assessed")
                self.assertEqual(
                    manifest["track_association"], "not observed or inferred"
                )
                self.assertEqual(calls, 6)
                self.assertEqual(ax_mock.call_count, 6)
                self.assertEqual(
                    [
                        call.kwargs["expected_live_beta_generation"]
                        for call in ax_mock.call_args_list
                    ],
                    [self.generation] * 6,
                )
                self.assertEqual(
                    [
                        call.kwargs["capture_metadata"]
                        for call in ax_mock.call_args_list
                    ],
                    [True, False, False, True, False, False],
                )
                capture_mock.assert_not_called()
                persisted_manifest = json.loads(
                    (self.output / "manifest.json").read_text()
                )
                self.assertEqual(persisted_manifest, manifest)
                before = json.loads((self.output / "editor-ax-before.json").read_text())
                after = json.loads((self.output / "editor-ax-after.json").read_text())
                before_record = next(
                    item
                    for item in before["windows"]
                    if item.get("title") == manifest["editor_title"]
                )
                after_record = next(
                    item
                    for item in after["windows"]
                    if item.get("title") == manifest["editor_title"]
                )
                self.assertEqual(before_record["document"], after_record["document"])
                self.assertEqual(
                    before_record["document"],
                    "file:///archive/Markov%20Transition%20Editor.maxpat",
                )
                persisted_variants.append(after["trees"][0]["elements"][1]["title"])
                persisted_bounds.append(manifest["editor_window_bounds_points"])
                for filename, pin in manifest["members"].items():
                    payload = (self.output / filename).read_bytes()
                    self.assertEqual(hashlib.sha256(payload).hexdigest(), pin["sha256"])
        self.assertEqual(persisted_variants, ["Row", "State"])
        self.assertEqual(persisted_bounds[0], persisted_bounds[1])

    def test_editor_mode_refuses_document_ambiguity_modal_and_generation_drift(self):
        for index, (kwargs, error) in enumerate(
            (
                ({"set_document": "file:///wrong.als"}, "AX identity/document differ"),
                ({"editor_count": 2}, "multiple AX windows"),
                ({"missing_editor": True}, "matched zero windows"),
                ({"modal": True}, "modal"),
                ({"generation": self.generation + 1000}, "generation"),
                ({"stale": True}, "timestamp falls outside"),
                ({"launch_drift": True}, "launch generation changed"),
                (
                    {"editor_launch_drift": True},
                    "launch date differs from expected generation",
                ),
                ({"post_capture_drift": True}, "identity changed during capture"),
                (
                    {"post_capture_document_drift": True},
                    "identity changed during capture",
                ),
                ({"unverified": True}, "truncated or unverified"),
                ({"document_truncated": True}, "truncated or unreadable"),
                ({"incomplete": True}, "coverage is incomplete"),
                ({"filtered_identity": "AX:DRIFT"}, "root does not match"),
                ({"expected_set_sha": "0" * 64}, "expected pin"),
                ({"expected_live_build": "wrong"}, "version/build"),
            )
        ):
            with self.subTest(error=error):
                self.output = self.root / f"refusal-{index}"
                code, _, stderr, _, capture_mock, _ = self._run_editor(**kwargs)
                self.assertNotEqual(code, 0)
                self.assertIn(error, stderr)
                capture_mock.assert_not_called()

    def test_editor_cli_pins_beta_before_ax_and_refuses_before_later_capture(self):
        self.output = self.root / "pinned-preflight-refusal"
        stdout, stderr = io.StringIO(), io.StringIO()
        process_boundary = Mock(
            return_value=SimpleNamespace(
                returncode=2,
                stdout="",
                stderr="PID is not the pinned Ableton Live 12 Beta process generation\n",
            )
        )
        with (
            patch("codex_devtools.ax_snapshot.platform.system", return_value="Darwin"),
            patch("codex_devtools.ax_snapshot.subprocess.run", process_boundary),
            patch(
                "codex_devtools.live_document_capture._live_build",
                return_value=("12.4.25b4", "12345"),
            ),
            patch(
                "codex_devtools.live_document_capture.capture_window", autospec=True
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
                    "--editor-title",
                    "[Markov Transition Editor]",
                    "--expected-generation",
                    str(self.generation),
                    "--expected-set-sha256",
                    SET_HASH,
                    "--expected-live-version",
                    "12.4.25b4",
                    "--expected-live-build",
                    "12345",
                ]
            )
        self.assertNotEqual(code, 0)
        self.assertIn(
            "pinned Ableton Live 12 Beta process generation", stderr.getvalue()
        )
        process_boundary.assert_called_once()
        command = process_boundary.call_args.args[0]
        generation_flag = command.index("--expected-live-beta-generation")
        self.assertEqual(command[generation_flag + 1], str(self.generation))
        self.assertIn("--capture-metadata", command)
        capture_mock.assert_not_called()

        source = Path(__file__).parents[1] / "codex_devtools" / "ax_snapshot.swift"
        main_body = source.read_text().split("func main() {", maxsplit=1)[1]
        self.assertLess(
            main_body.index(
                "requireExpectedLiveBeta(options.pid, generation: generation)"
            ),
            main_body.index("AXIsProcessTrusted()"),
        )
        self.assertLess(
            main_body.index("matchesExpectedLiveBeta(app, pid: options.pid"),
            main_body.index("let appElement = AXUIElementCreateApplication"),
        )
        self.assertLess(
            main_body.index(
                "requireExpectedLiveBeta(options.pid, generation: generation)"
            ),
            main_body.index("CGWindowListCopyWindowInfo"),
        )

    def test_editor_mode_requires_all_pins_and_legacy_default_stays_unchanged(self):
        with (
            contextlib.redirect_stderr(io.StringIO()),
            patch("codex_devtools.cli._json_out"),
            patch("codex_devtools.ax_snapshot.snapshot", autospec=True) as ax_provider,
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
                    "--editor-title",
                    "[Markov Transition Editor]",
                ]
            )
        self.assertNotEqual(code, 0)
        ax_provider.assert_not_called()


if __name__ == "__main__":
    unittest.main()
