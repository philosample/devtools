import copy
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from codex_devtools.cli import main
from codex_devtools.live_midi_combined_restore import (
    _inputs_projection,
    preview,
    run_combined_restore,
)
from codex_devtools.live_midi_inputs_control import (
    historical_restore_expected as input_historical_restore_expected,
)
from codex_devtools.live_midi_inputs_control import (
    reconcile as input_reconcile,
)
from codex_devtools.live_midi_sync_control import baseline_from_snapshot
from codex_devtools.live_midi_sync_control import (
    historical_restore_expected as sync_historical_restore_expected,
)

PID = 7654
BUNDLE = "com.ableton.live"
INPUT_COUNT = 2
OUTPUT_COUNT = 2
APPROVED = (
    "Synthetic Port A: MIDI Input: Track",
    "Synthetic Port B: MIDI Input: Track",
    "Synthetic Output A: MIDI Output: Sync",
)


def make_original():
    descriptions = [
        ("Synthetic Port A: MIDI Input: Track", 1),
        ("Synthetic Port A: MIDI Input: Sync", 1),
        ("Synthetic Port A: MIDI Input: Remote Control", 0),
        ("Synthetic Port B: MIDI Input: Track", 1),
        ("Synthetic Port B: MIDI Input: Sync", 0),
        ("Synthetic Port B: MIDI Input: Remote Control", 1),
        ("Synthetic Output A: MIDI Output: Sync", 1),
        ("Synthetic Output B: MIDI Output: Sync", 0),
        ("Synthetic unrelated checkbox", 0),
    ]
    elements = [
        {
            "index": index,
            "identity": f"old-{index}",
            "depth": 1,
            "role": "AXCheckBox",
            "description": description,
            "enabled": True,
            "value": value,
        }
        for index, (description, value) in enumerate(descriptions, start=1)
    ]
    snapshot = {
        "format": "codex-devtools-ax-snapshot-v1",
        "status": "observed",
        "read_only": True,
        "observed_at_utc": (datetime.now(timezone.utc) - timedelta(hours=2))
        .isoformat()
        .replace("+00:00", "Z"),
        "target": {
            "pid": PID,
            "process_name": "Live",
            "bundle_identifier": BUNDLE,
            "launch_date": "2026-12-02T12:00:00.000Z",
        },
        "bounds": {
            "max_elements": 1500,
            "max_depth": 12,
            "max_windows": 64,
            "windows_observed": 1,
            "window_count": 1,
            "windows_truncated": False,
            "elements_observed": len(elements) + 1,
            "truncated": False,
            "window_title_filter": "Settings",
        },
        "windows": [{"index": 0, "title": "Settings", "identity": "old-window"}],
        "trees": [
            {
                "window_index": 0,
                "elements": [
                    {
                        "index": 0,
                        "identity": "root",
                        "depth": 0,
                        "role": "AXWindow",
                        "title": "Settings",
                    },
                    *elements,
                ],
            }
        ],
    }
    sync_original = baseline_from_snapshot(
        snapshot,
        expected_pid=PID,
        expected_bundle_id=BUNDLE,
        expected_count=OUTPUT_COUNT,
    )
    input_original = _inputs_projection(sync_original, INPUT_COUNT)
    return input_original, sync_original


def make_current(originals=None, *, turn_off=True):
    _, sync_original = originals or make_original()
    current = copy.deepcopy(sync_original)
    current["observed_at_utc"] = (
        datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    )
    current["settings_window"]["identity"] = "fresh-settings-window"
    current["settings_window"]["index"] = 1
    current["bounds"]["window_count"] = 2
    current["bounds"]["windows_observed"] = 2
    current["target"]["process_name"] = "Live"
    for row in current["checkboxes"]:
        row["identity"] = f"fresh-{row['index']}"
        if (
            turn_off
            and row["description"].endswith(": MIDI Input: Track")
            and row["value"] == 1
        ):
            row["value"] = 0
        if turn_off and row["description"] == "Synthetic Output A: MIDI Output: Sync":
            row["value"] = 0
    by_description = {row["description"]: row for row in current["checkboxes"]}
    for output in current["outputs"]:
        row = by_description[output["description"]]
        output["identity"] = row["identity"]
        output["value"] = row["value"]
    return current


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
    return path


class CombinedRestoreTests(unittest.TestCase):
    def write_sources(self, root, current=None):
        original_input, original_sync = make_original()
        current = (
            make_current((original_input, original_sync))
            if current is None
            else current
        )
        paths = {
            "input": root / "synthetic-input-original.json",
            "sync": root / "synthetic-sync-original.json",
            "current": root / "synthetic-current.json",
        }
        write_json(paths["input"], original_input)
        write_json(paths["sync"], original_sync)
        write_json(paths["current"], current)
        return original_input, original_sync, current, paths

    def cli_args(self, paths, *, execute=False, receipt=None):
        args = [
            "ax",
            "live-midi-combined-restore",
            "--pid",
            str(PID),
            "--expected-bundle-id",
            BUNDLE,
            "--expected-input-count",
            str(INPUT_COUNT),
            "--expected-output-count",
            str(OUTPUT_COUNT),
            "--input-baseline",
            str(paths["input"]),
            "--sync-baseline",
            str(paths["sync"]),
            "--current-inventory",
            str(paths["current"]),
        ]
        for description in APPROVED:
            args.extend(["--approve-description", description])
        if execute:
            args.append("--execute")
            args.extend(["--receipt", str(receipt)])
        return args

    def test_real_cli_preview_rebinds_fresh_ids_and_lists_only_approved_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, originals, current, paths = self.write_sources(root)
            original_sync_hash = hashlib.sha256(paths["sync"].read_bytes()).hexdigest()
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                self.assertEqual(main(self.cli_args(paths)), 0)
            report = json.loads(stdout.getvalue())
        self.assertEqual(report["status"], "preview")
        self.assertTrue(report["settings_window_identity_changed"])
        self.assertTrue(report["checkbox_identity_set_changed"])
        self.assertEqual(
            {(row["family"], row["description"]) for row in report["actions"]},
            {
                ("input-track", "Synthetic Port A: MIDI Input: Track"),
                ("input-track", "Synthetic Port B: MIDI Input: Track"),
                ("output-sync", "Synthetic Output A: MIDI Output: Sync"),
            },
        )
        self.assertTrue(
            all(
                row["control_identity"].startswith("fresh-")
                for row in report["actions"]
            )
        )
        self.assertEqual(original_sync_hash, report["original_sync_sha256"])
        self.assertEqual(current["target"], originals["target"])

    def test_real_cli_guarded_action_rechecks_each_full_state_and_completes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, _, current, paths = self.write_sources(root)
            state = copy.deepcopy(current)
            calls = []

            def observe(*_args):
                observed = copy.deepcopy(state)
                for row in observed["checkboxes"]:
                    row["identity"] = f"rebound-{len(calls)}-{row['index']}"
                by_description = {
                    row["description"]: row for row in observed["checkboxes"]
                }
                for output in observed["outputs"]:
                    output["identity"] = by_description[output["description"]][
                        "identity"
                    ]
                calls.append("observe")
                return observed

            def action(
                family,
                _pid,
                _bundle,
                _input_count,
                _output_count,
                baseline_path,
                current_path,
                _receipt_path,
            ):
                baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
                family_current = json.loads(current_path.read_text(encoding="utf-8"))
                self.assertEqual(baseline["status"], "observed")
                self.assertEqual(baseline["read_only"], True)
                self.assertEqual(
                    {
                        row["description"]: row["identity"]
                        for row in baseline["checkboxes"]
                    },
                    {
                        row["description"]: row["identity"]
                        for row in family_current["checkboxes"]
                    },
                )
                self.assertEqual(
                    baseline["observed_at_utc"],
                    family_current["observed_at_utc"],
                )
                if family == "input-track":
                    input_historical_restore_expected(baseline, family_current)
                else:
                    sync_historical_restore_expected(baseline, family_current)
                current_rows = {
                    row["description"]: row for row in family_current["checkboxes"]
                }
                target = next(
                    row
                    for row in baseline["checkboxes"]
                    if row["value"] == 1
                    and current_rows[row["description"]]["value"] == 0
                    and (
                        row["description"].endswith(": MIDI Input: Track")
                        if family == "input-track"
                        else row["description"]
                        == "Synthetic Output A: MIDI Output: Sync"
                    )
                )
                calls.append((family, target["identity"], target["description"]))
                next(
                    row
                    for row in state["checkboxes"]
                    if row["description"] == target["description"]
                )["value"] = 1
                by_description = {
                    row["description"]: row for row in state["checkboxes"]
                }
                for output in state["outputs"]:
                    output["value"] = by_description[output["description"]]["value"]
                return {
                    "status": "complete",
                    "manual_inspection_required": False,
                    "actions": [
                        {
                            "description": target["description"],
                            "attempted": True,
                            "desired_value": 1,
                            "outcome": "known",
                            "actual_value": 1,
                        }
                    ],
                }

            receipt = root / "synthetic-receipt.json"
            stdout = io.StringIO()
            with (
                patch(
                    "codex_devtools.live_midi_combined_restore._observe",
                    side_effect=observe,
                ),
                patch(
                    "codex_devtools.live_midi_combined_restore._action_call",
                    side_effect=action,
                ),
                redirect_stdout(stdout),
            ):
                result = main(self.cli_args(paths, execute=True, receipt=receipt))
            report = json.loads(stdout.getvalue())
            saved = json.loads(receipt.read_text(encoding="utf-8"))
            self.assertEqual(result, 0, report["error"])
        self.assertEqual(report, saved)
        self.assertEqual(report["status"], "complete")
        self.assertEqual(
            [call[0] for call in calls if isinstance(call, tuple)],
            ["input-track", "input-track", "output-sync"],
        )
        self.assertEqual(len([call for call in calls if call == "observe"]), 8)
        self.assertFalse(report["manual_inspection_required"])
        self.assertTrue(
            all(action["outcome"] == "known" for action in report["actions"])
        )

    def test_unknown_action_is_recorded_and_later_actions_are_not_replayed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, _, _, paths = self.write_sources(root)
            calls = []
            receipt = root / "synthetic-receipt.json"
            with (
                patch(
                    "codex_devtools.live_midi_combined_restore._observe",
                    return_value=make_current(),
                ),
                patch(
                    "codex_devtools.live_midi_combined_restore._action_call",
                    side_effect=lambda *args: (
                        calls.append(args[0])
                        or {"status": "stopped", "actions": [{"outcome": "unknown"}]}
                    ),
                ),
            ):
                report = run_combined_restore(
                    PID,
                    expected_bundle_id=BUNDLE,
                    expected_input_count=INPUT_COUNT,
                    expected_output_count=OUTPUT_COUNT,
                    approved_descriptions=APPROVED,
                    input_baseline_path=paths["input"],
                    sync_baseline_path=paths["sync"],
                    current_inventory_path=paths["current"],
                    receipt_path=receipt,
                    execute=True,
                )
        self.assertEqual(report["status"], "stopped")
        self.assertEqual(calls, ["input-track"])
        self.assertTrue(report["manual_inspection_required"])
        self.assertTrue(report["actions"][0]["attempted"])
        self.assertEqual(report["actions"][0]["outcome"], "unknown")

    def test_full_state_drift_before_action_stops_without_press(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, _, current, paths = self.write_sources(root)
            drifted = copy.deepcopy(current)
            drifted["checkboxes"][8]["value"] = 1
            observations = [copy.deepcopy(current), drifted]
            actions = []
            receipt = root / "synthetic-receipt.json"
            with (
                patch(
                    "codex_devtools.live_midi_combined_restore._observe",
                    side_effect=lambda *_args: observations.pop(0),
                ),
                patch(
                    "codex_devtools.live_midi_combined_restore._action_call",
                    side_effect=lambda *args: actions.append(args),
                ),
            ):
                report = run_combined_restore(
                    PID,
                    expected_bundle_id=BUNDLE,
                    expected_input_count=INPUT_COUNT,
                    expected_output_count=OUTPUT_COUNT,
                    approved_descriptions=APPROVED,
                    input_baseline_path=paths["input"],
                    sync_baseline_path=paths["sync"],
                    current_inventory_path=paths["current"],
                    receipt_path=receipt,
                    execute=True,
                )
        self.assertEqual(report["status"], "stopped")
        self.assertIn("differs outside approved", report["error"])
        self.assertEqual(actions, [])
        self.assertFalse(report["manual_inspection_required"])
        self.assertFalse(report["actions"][0]["attempted"])

    def test_post_action_unrelated_drift_stops_and_marks_manual_inspection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, _, current, paths = self.write_sources(root)
            state = copy.deepcopy(current)
            calls = []

            def observe(*_args):
                calls.append("observe")
                observed = copy.deepcopy(state)
                if len(calls) >= 3:
                    observed["checkboxes"][8]["value"] = 1
                return observed

            def action(*args):
                calls.append("action")
                return {
                    "status": "complete",
                    "manual_inspection_required": False,
                    "actions": [
                        {
                            "description": "Synthetic Port A: MIDI Input: Track",
                            "attempted": True,
                            "desired_value": 1,
                            "outcome": "known",
                            "actual_value": 1,
                        }
                    ],
                }

            receipt = root / "synthetic-receipt.json"
            with (
                patch(
                    "codex_devtools.live_midi_combined_restore._observe",
                    side_effect=observe,
                ),
                patch(
                    "codex_devtools.live_midi_combined_restore._action_call",
                    side_effect=action,
                ),
            ):
                report = run_combined_restore(
                    PID,
                    expected_bundle_id=BUNDLE,
                    expected_input_count=INPUT_COUNT,
                    expected_output_count=OUTPUT_COUNT,
                    approved_descriptions=APPROVED,
                    input_baseline_path=paths["input"],
                    sync_baseline_path=paths["sync"],
                    current_inventory_path=paths["current"],
                    receipt_path=receipt,
                    execute=True,
                )
        self.assertEqual(report["status"], "stopped")
        self.assertTrue(report["manual_inspection_required"])
        self.assertEqual(report["actions"][0]["outcome"], "known")
        self.assertIn("differs outside approved", report["error"])

    def test_original_baseline_replacement_after_preflight_stops_before_press(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, _, current, paths = self.write_sources(root)
            calls = []

            def observe(*_args):
                calls.append("observe")
                if len(calls) == 1:
                    paths["input"].write_text("{}", encoding="utf-8")
                return copy.deepcopy(current)

            receipt = root / "synthetic-receipt.json"
            with (
                patch(
                    "codex_devtools.live_midi_combined_restore._observe",
                    side_effect=observe,
                ),
                patch(
                    "codex_devtools.live_midi_combined_restore._action_call",
                    side_effect=lambda *args: self.fail(
                        "changed original must block action"
                    ),
                ),
            ):
                report = run_combined_restore(
                    PID,
                    expected_bundle_id=BUNDLE,
                    expected_input_count=INPUT_COUNT,
                    expected_output_count=OUTPUT_COUNT,
                    approved_descriptions=APPROVED,
                    input_baseline_path=paths["input"],
                    sync_baseline_path=paths["sync"],
                    current_inventory_path=paths["current"],
                    receipt_path=receipt,
                    execute=True,
                )
        self.assertEqual(report["status"], "stopped")
        self.assertIn("immutable original", report["error"])
        self.assertFalse(report["manual_inspection_required"])

    def test_stale_current_inventory_and_wrong_output_count_are_rejected(self):
        original_input, original_sync = make_original()
        stale = make_current((original_input, original_sync))
        stale["observed_at_utc"] = (
            (datetime.now(timezone.utc) - timedelta(minutes=10))
            .isoformat()
            .replace("+00:00", "Z")
        )
        for args in (
            {
                "current": stale,
                "input_count": INPUT_COUNT,
                "output_count": OUTPUT_COUNT,
            },
            {
                "current": make_current((original_input, original_sync)),
                "input_count": INPUT_COUNT,
                "output_count": OUTPUT_COUNT + 1,
            },
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                preview(
                    original_input,
                    original_sync,
                    args["current"],
                    pid=PID,
                    bundle=BUNDLE,
                    input_count=args["input_count"],
                    output_count=args["output_count"],
                    approved_descriptions=APPROVED,
                )

    def test_input_projection_uses_real_input_family_schema(self):
        original_input, original_sync = make_original()
        projected = _inputs_projection(original_sync, INPUT_COUNT)
        expected = {
            row["identity"]: row["value"] for row in original_input["checkboxes"]
        }
        input_reconcile(original_input, projected, expected)
        self.assertEqual(
            projected["settings_window"], original_input["settings_window"]
        )
        self.assertEqual(projected["bounds"], original_input["bounds"])

    def test_only_explicit_targets_may_differ_within_approved_families(self):
        original_input, original_sync = make_original()
        current = make_current((original_input, original_sync))
        unapproved_target = "Synthetic Port B: MIDI Input: Track"
        with self.assertRaisesRegex(ValueError, "outside approved"):
            preview(
                original_input,
                original_sync,
                current,
                pid=PID,
                bundle=BUNDLE,
                input_count=INPUT_COUNT,
                output_count=OUTPUT_COUNT,
                approved_descriptions=(
                    "Synthetic Port A: MIDI Input: Track",
                    "Synthetic Output A: MIDI Output: Sync",
                ),
            )
        self.assertIn(
            unapproved_target,
            {row["description"] for row in current["checkboxes"]},
        )

    def test_partial_restore_lists_only_authorized_target_still_off(self):
        original_input, original_sync = make_original()
        current = make_current((original_input, original_sync))
        by_description = {row["description"]: row for row in current["checkboxes"]}
        by_description["Synthetic Port B: MIDI Input: Track"]["value"] = 1
        by_description["Synthetic Output A: MIDI Output: Sync"]["value"] = 1
        for output in current["outputs"]:
            output["value"] = by_description[output["description"]]["value"]
        report = preview(
            original_input,
            original_sync,
            current,
            pid=PID,
            bundle=BUNDLE,
            input_count=INPUT_COUNT,
            output_count=OUTPUT_COUNT,
            approved_descriptions=APPROVED,
        )
        self.assertEqual(
            [row["description"] for row in report["actions"]],
            ["Synthetic Port A: MIDI Input: Track"],
        )

    def test_rejects_process_description_value_and_structural_drift(self):
        original_input, original_sync = make_original()
        mutations = [
            lambda value: value["target"].update(launch_date="2026-12-03T12:00:00Z"),
            lambda value: value["checkboxes"].pop(),
            lambda value: value["checkboxes"][0].update(
                description="Renamed: MIDI Input: Track"
            ),
            lambda value: value["checkboxes"][0].update(
                description=value["checkboxes"][1]["description"]
            ),
            lambda value: value["checkboxes"][0].update(role="AXButton"),
            lambda value: value["checkboxes"][0].update(enabled=False),
            lambda value: value["bounds"].update(elements_observed=999),
            lambda value: value["settings_window"].update(index=2),
            lambda value: value["checkboxes"][8].update(value=1),
            lambda value: value["checkboxes"][1].update(value=0),
            lambda value: value["checkboxes"][2].update(value=1),
            lambda value: value["checkboxes"][8].update(
                description="Synthetic extra checkbox"
            ),
        ]
        for mutate in mutations:
            with self.subTest(mutation=mutate):
                current = make_current((original_input, original_sync))
                mutate(current)
                try:
                    preview(
                        original_input,
                        original_sync,
                        current,
                        pid=PID,
                        bundle=BUNDLE,
                        input_count=INPUT_COUNT,
                        output_count=OUTPUT_COUNT,
                        approved_descriptions=APPROVED,
                    )
                except ValueError:
                    pass
                else:
                    self.fail("drift fixture unexpectedly produced a restore preview")

    def test_rejects_receipt_path_without_execute_and_cli_keeps_opt_in_explicit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, _, _, paths = self.write_sources(root)
            args = self.cli_args(paths)
            args.extend(["--receipt", str(root / "receipt.json")])
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                self.assertEqual(main(args), 2)


if __name__ == "__main__":
    unittest.main()
