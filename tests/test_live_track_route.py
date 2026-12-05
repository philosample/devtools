import hashlib
import json
import subprocess
import unittest
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from codex_devtools.live_track_route import observe_live_track_output_route
from codex_devtools.live_transport_control import CLOCK_ID, FORMAT

PID = 384
BUNDLE = "com.ableton.live"
TRACK = "fixture:refocus-01a20a4f:seed-anchor"
SET_TITLE = "case"
LAUNCH_DATE = "2026-12-03T23:35:52.182Z"


def _snapshot(
    set_path: Path,
    *,
    observed_at: str | None = None,
    launch_date: str = LAUNCH_DATE,
    document: str | None = None,
    pid: int = PID,
    bundle: str = BUNDLE,
    output_type: str = "IAC Driver (Studio Capture)",
    output_channel: str = "Ch. 10",
    track_names: tuple[tuple[int, str], ...] = ((0, TRACK),),
    include_channel: bool = True,
    truncated: bool = False,
) -> dict:
    observed_at = observed_at or datetime.now(UTC).isoformat().replace("+00:00", "Z")
    elements = []
    for view_index, view in enumerate(("SessionView", "ArrangementView")):
        for offset, (track_index, track_name) in enumerate(track_names):
            group_index = 10 + view_index * 10 + offset * 3
            group_id = f"{view}.Track[{track_index}].Mixer"
            elements.append(
                {
                    "index": group_index,
                    "role": "AXGroup",
                    "title": track_name,
                    "identifier": group_id,
                }
            )
            elements.extend(
                [
                    {
                        "index": group_index + 1,
                        "parent_index": group_index,
                        "role": "AXPopUpButton",
                        "identifier": f"{group_id}.OutputType",
                        "value": output_type,
                    },
                ]
            )
            if include_channel:
                elements.append(
                    {
                        "index": group_index + 2,
                        "parent_index": group_index,
                        "role": "AXPopUpButton",
                        "identifier": f"{group_id}.OutputChannel",
                        "value": output_channel,
                    }
                )
    return {
        "format": "codex-devtools-ax-snapshot-v1",
        "status": "observed",
        "read_only": True,
        "observed_at_utc": observed_at,
        "target": {
            "pid": pid,
            "bundle_identifier": bundle,
            "launch_date": launch_date,
        },
        "bounds": {
            "truncated": truncated,
            "windows_truncated": False,
            "window_title_filter": SET_TITLE,
        },
        "windows": [
            {"index": 0, "title": "Window", "identity": "window-0"},
            {"index": 1, "title": "[controller]", "identity": "window-1"},
            {"index": 2, "title": "Window", "identity": "window-2"},
            {
                "index": 3,
                "title": SET_TITLE,
                "document": document or set_path.as_uri(),
                "identity": "window-identity-1",
            },
        ],
        "trees": [{"window_index": 3, "elements": elements}],
    }


def _transport(set_path: Path) -> dict:
    return {
        "format": FORMAT,
        "clock_id": CLOCK_ID,
        "status": "observed",
        "phase": "complete",
        "action": "inspect",
        "read_only": True,
        "target": {"pid": PID, "bundle_identifier": BUNDLE},
        "set_url": set_path.as_uri(),
        "set_window_title": SET_TITLE,
        "transport": {
            "play": 0,
            "link": 0,
            "arrangement_record": 0,
            "session_record": 0,
        },
        "actions": {},
        "manual_inspection_required": False,
    }


class LiveTrackRouteTests(unittest.TestCase):
    def _observe(self, set_path: Path, snapshots: list[dict], transport=None):
        with (
            patch(
                "codex_devtools.live_track_route.live_transport_control.run_live_transport",
                side_effect=transport or [_transport(set_path), _transport(set_path)],
            ) as inspect,
            patch(
                "codex_devtools.live_track_route.ax_snapshot.snapshot",
                side_effect=snapshots,
            ) as read_snapshot,
        ):
            result = observe_live_track_output_route(
                pid=PID,
                expected_bundle_id=BUNDLE,
                set_path=set_path,
                expected_track_name=TRACK,
                expected_output_type="IAC Driver (Studio Capture)",
                expected_output_channel="Ch. 10",
            )
        return result, inspect, read_snapshot

    def test_reads_exact_named_track_route_from_two_same_set_process_snapshots(self):
        with TemporaryDirectory(dir="/private/tmp") as temporary:
            set_path = Path(temporary) / "case.als"
            set_path.write_bytes(b"offline Set bytes are only identity")
            result, inspect, read_snapshot = self._observe(
                set_path,
                [_snapshot(set_path), _snapshot(set_path)],
            )
        self.assertEqual(result["status"], "observed")
        self.assertIs(result["read_only"], True)
        self.assertEqual(result["track_name"], TRACK)
        self.assertEqual(result["track_key"], "Track[0]")
        self.assertEqual(result["output_type"], "IAC Driver (Studio Capture)")
        self.assertEqual(result["output_channel"], "Ch. 10")
        self.assertEqual(result["target"]["launch_date"], LAUNCH_DATE)
        self.assertEqual(
            result["set_sha256"],
            hashlib.sha256(b"offline Set bytes are only identity").hexdigest(),
        )
        self.assertIs(result["stable_across_two_snapshots"], True)
        self.assertEqual(inspect.call_count, 2)
        self.assertEqual(read_snapshot.call_count, 2)

    def test_first_and_second_route_reads_use_public_inspect_default(self):
        import json
        import subprocess

        with TemporaryDirectory(dir="/private/tmp") as temporary:
            root = Path(temporary)
            set_path = root / "case.als"
            set_path.write_bytes(b"offline transport validation fixture")
            native_actions = []

            def run_native(command, **_kwargs):
                action_index = command.index("--action")
                action = command[action_index + 1]
                native_actions.append(action)
                self.assertEqual(action, "inspect")
                self.assertNotIn("--execute", command)
                return subprocess.CompletedProcess(
                    command, 0, json.dumps(_transport(set_path)), ""
                )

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
                    "codex_devtools.live_track_route.ax_snapshot.snapshot",
                    side_effect=[_snapshot(set_path), _snapshot(set_path)],
                ) as read_snapshot,
            ):
                result = observe_live_track_output_route(
                    pid=PID,
                    expected_bundle_id=BUNDLE,
                    set_path=set_path,
                    expected_track_name=TRACK,
                    expected_output_type="IAC Driver (Studio Capture)",
                    expected_output_channel="Ch. 10",
                )

        self.assertEqual(result["status"], "observed")
        self.assertEqual(native_actions, ["inspect", "inspect"])
        self.assertEqual(native_run.call_count, 2)
        self.assertEqual(cached_helper.call_count, 2)
        self.assertEqual(read_snapshot.call_count, 2)

    def test_ordinary_caller_accepts_complete_1810_element_grouped_snapshot(self):
        with TemporaryDirectory(dir="/private/tmp") as temporary:
            root = Path(temporary)
            set_path = root / "case.als"
            set_path.write_bytes(b"offline large route fixture")
            snapshots = [_snapshot(set_path), _snapshot(set_path)]
            for snapshot in snapshots:
                elements = snapshot["trees"][0]["elements"]
                elements.insert(
                    0,
                    {
                        "index": 0,
                        "depth": 0,
                        "role": "AXWindow",
                        "title": SET_TITLE,
                        "identifier": "Live.SetWindow",
                    },
                )
                for element in elements[1:]:
                    if element.get("identifier", "").endswith(".Mixer"):
                        element["parent_index"] = 0
                        element["depth"] = 1
                    elif element.get("identifier", "").endswith(
                        (".OutputType", ".OutputChannel")
                    ):
                        element["depth"] = 2
                parents = [0]
                next_index = 1000
                for depth, count in enumerate((4, 16, 64, 256, 512, 512, 439), start=1):
                    level = []
                    for row in range(count):
                        index = next_index
                        next_index += 1
                        parent_index = parents[row % len(parents)]
                        elements.append(
                            {
                                "index": index,
                                "parent_index": parent_index,
                                "depth": depth,
                                "role": "AXGroup",
                                "identifier": f"Live.Group[{index}]",
                            }
                        )
                        level.append(index)
                    parents = level
                self.assertEqual(len(elements), 1810)
                snapshot["bounds"].update(
                    {"max_elements": 2048, "max_depth": 32, "truncated": False}
                )
            native_actions = []

            def run_native(command, **_kwargs):
                action_index = command.index("--action")
                action = command[action_index + 1]
                native_actions.append(action)
                self.assertEqual(action, "inspect")
                self.assertNotIn("--execute", command)
                return subprocess.CompletedProcess(
                    command, 0, json.dumps(_transport(set_path)), ""
                )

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
                    "codex_devtools.live_track_route.ax_snapshot.snapshot",
                    side_effect=snapshots,
                ) as read_snapshot,
            ):
                result = observe_live_track_output_route(
                    pid=PID,
                    expected_bundle_id=BUNDLE,
                    set_path=set_path,
                    expected_track_name=TRACK,
                    expected_output_type="IAC Driver (Studio Capture)",
                    expected_output_channel="Ch. 10",
                )

        self.assertEqual(result["output_type"], "IAC Driver (Studio Capture)")
        self.assertEqual(result["output_channel"], "Ch. 10")
        self.assertEqual(native_actions, ["inspect", "inspect"])
        self.assertEqual(native_run.call_count, 2)
        self.assertEqual(cached_helper.call_count, 2)
        self.assertEqual(read_snapshot.call_count, 2)
        self.assertTrue(
            all(
                call.kwargs["max_elements"] == 2048
                for call in read_snapshot.call_args_list
            )
        )

    def test_refuses_other_track_and_wrong_expected_route(self):
        with TemporaryDirectory(dir="/private/tmp") as temporary:
            set_path = Path(temporary) / "case.als"
            set_path.write_bytes(b"Set")
            for snapshot, expected, message in (
                (
                    _snapshot(set_path, track_names=((0, "other-track"),)),
                    "track",
                    "missing",
                ),
                (
                    _snapshot(set_path, output_channel="Ch. 9"),
                    "route",
                    "does not match",
                ),
            ):
                with (
                    self.subTest(expected=expected),
                    patch(
                        "codex_devtools.live_track_route.live_transport_control.run_live_transport",
                        side_effect=[_transport(set_path), _transport(set_path)],
                    ),
                    patch(
                        "codex_devtools.live_track_route.ax_snapshot.snapshot",
                        side_effect=[snapshot, snapshot],
                    ),
                    self.assertRaisesRegex(ValueError, message),
                ):
                    observe_live_track_output_route(
                        pid=PID,
                        expected_bundle_id=BUNDLE,
                        set_path=set_path,
                        expected_track_name=TRACK,
                        expected_output_type="IAC Driver (Studio Capture)",
                        expected_output_channel="Ch. 10",
                    )

    def test_refuses_duplicate_named_track_paths(self):
        with TemporaryDirectory(dir="/private/tmp") as temporary:
            set_path = Path(temporary) / "case.als"
            set_path.write_bytes(b"Set")
            snapshot = _snapshot(
                set_path,
                track_names=((0, TRACK), (1, TRACK)),
            )
            with (
                patch(
                    "codex_devtools.live_track_route.live_transport_control.run_live_transport",
                    side_effect=[_transport(set_path), _transport(set_path)],
                ),
                patch(
                    "codex_devtools.live_track_route.ax_snapshot.snapshot",
                    side_effect=[snapshot, snapshot],
                ),
                self.assertRaisesRegex(ValueError, "ambiguous"),
            ):
                observe_live_track_output_route(
                    pid=PID,
                    expected_bundle_id=BUNDLE,
                    set_path=set_path,
                    expected_track_name=TRACK,
                    expected_output_type="IAC Driver (Studio Capture)",
                    expected_output_channel="Ch. 10",
                )

    def test_refuses_wrong_set_wrong_process_stale_and_truncated_snapshots(self):
        with TemporaryDirectory(dir="/private/tmp") as temporary:
            set_path = Path(temporary) / "case.als"
            set_path.write_bytes(b"Set")
            cases = (
                (
                    _snapshot(set_path, document="file:///wrong.als"),
                    "exact current Set",
                ),
                (_snapshot(set_path, pid=PID + 1), "wrong-process"),
                (
                    _snapshot(set_path, observed_at="2020-01-01T00:00:00Z"),
                    "stale",
                ),
                (_snapshot(set_path, truncated=True), "truncated"),
            )
            for snapshot, message in cases:
                with (
                    self.subTest(message=message),
                    patch(
                        "codex_devtools.live_track_route.live_transport_control.run_live_transport",
                        side_effect=[_transport(set_path), _transport(set_path)],
                    ),
                    patch(
                        "codex_devtools.live_track_route.ax_snapshot.snapshot",
                        side_effect=[snapshot, snapshot],
                    ),
                    self.assertRaisesRegex(ValueError, message),
                ):
                    observe_live_track_output_route(
                        pid=PID,
                        expected_bundle_id=BUNDLE,
                        set_path=set_path,
                        expected_track_name=TRACK,
                        expected_output_type="IAC Driver (Studio Capture)",
                        expected_output_channel="Ch. 10",
                    )

    def test_refuses_missing_route_values_process_replacement_and_route_change(self):
        with TemporaryDirectory(dir="/private/tmp") as temporary:
            set_path = Path(temporary) / "case.als"
            set_path.write_bytes(b"Set")
            missing = _snapshot(set_path, include_channel=False)
            replacement = _snapshot(set_path, launch_date="2026-12-03T23:35:53.182Z")
            changed = _snapshot(set_path, output_channel="Ch. 9")
            cases = (
                ([missing, missing], "missing or ambiguous"),
                (
                    [_snapshot(set_path), replacement],
                    "process or exact Set window changed",
                ),
                ([_snapshot(set_path), changed], "route changed during observation"),
            )
            for snapshots, message in cases:
                with (
                    self.subTest(message=message),
                    patch(
                        "codex_devtools.live_track_route.live_transport_control.run_live_transport",
                        side_effect=[_transport(set_path), _transport(set_path)],
                    ),
                    patch(
                        "codex_devtools.live_track_route.ax_snapshot.snapshot",
                        side_effect=snapshots,
                    ),
                    self.assertRaisesRegex(ValueError, message),
                ):
                    observe_live_track_output_route(
                        pid=PID,
                        expected_bundle_id=BUNDLE,
                        set_path=set_path,
                        expected_track_name=TRACK,
                        expected_output_type="IAC Driver (Studio Capture)",
                        expected_output_channel="Ch. 10",
                    )


if __name__ == "__main__":
    unittest.main()
