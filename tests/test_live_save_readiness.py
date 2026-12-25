"""Read-only contract tests for exact Live Save menu readiness inspection."""

import hashlib
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from codex_devtools.cli import main
from codex_devtools.live_save_readiness import FORMAT, inspect_live_save_readiness
from codex_devtools.live_set_open import _read_set


class LiveSaveReadinessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "Owned.als"
        self.source.write_bytes(b"exact owned saved set")
        self.app = self.root / "Live.app"
        self.app.mkdir()
        self.pid = 83172
        self.bundle = "com.ableton.live"

    def report(self, *, save_enabled=False, **mutations):
        _, source_pin = _read_set(
            self.source, hashlib.sha256(self.source.read_bytes()).hexdigest()
        )
        report = {
            "format": FORMAT,
            "status": "observed",
            "read_only": False,
            "target": {
                "pid": self.pid,
                "bundle_identifier": self.bundle,
                "process_generation": 123456,
            },
            "source_set_url": self.source.as_uri(),
            "source_file": source_pin,
            "save_enabled": save_enabled,
            "file_menu": {
                "role": "AXMenuBarItem",
                "title": "File",
                "selected_at_inspection": True,
                "selected_after": False,
                "cancel_action": "AXCancel_succeeded",
            },
            "actions": {
                "focus": "verified",
                "file_menu": "AXCancel_succeeded",
                "save": "not_attempted",
                "open": "not_attempted",
            },
        }
        report.update(mutations)
        return report

    def invoke(self, report):
        def native(command, **_kwargs):
            return subprocess.CompletedProcess(command, 0, json.dumps(report), "")

        with (
            patch(
                "codex_devtools.live_save_readiness.platform.system",
                return_value="Darwin",
            ),
            patch(
                "codex_devtools.live_save_readiness.subprocess.run", side_effect=native
            ) as runner,
        ):
            result = inspect_live_save_readiness(
                self.pid,
                expected_bundle_id=self.bundle,
                set_path=self.source,
                set_sha256=self.report()["source_file"]["sha256"],
                app_bundle=self.app,
                allow_ui_activation=True,
            )
        self.runner = runner
        return result

    def test_clean_and_dirty_readback_are_bound_and_never_save_or_open(self):
        for dirty in (False, True):
            with self.subTest(dirty=dirty):
                report = self.invoke(self.report(save_enabled=dirty))
                self.assertEqual(report["save_enabled"], dirty)
                command = self.runner.call_args.args[0]
                self.assertIn("--probe-save-readiness", command)
                self.assertIn(str(self.pid), command)
                self.assertIn(str(self.source), command)
                self.assertNotIn("--execute", command)
                self.assertNotIn("--save-owned-source", command)
                self.assertNotIn("--destination-set", command)
                self.assertNotIn("--open-existing", command)

    def test_mismatched_target_or_unverified_menu_cancel_fails_closed(self):
        for mutations in (
            {
                "target": {
                    "pid": self.pid + 1,
                    "bundle_identifier": self.bundle,
                    "process_generation": 123456,
                }
            },
            {
                "file_menu": {
                    "role": "AXMenuBarItem",
                    "title": "File",
                    "selected_at_inspection": True,
                    "selected_after": True,
                    "cancel_action": "AXCancel_succeeded",
                }
            },
            {
                "actions": {
                    "focus": "verified",
                    "file_menu": "AXCancel_succeeded",
                    "save": "attempted",
                    "open": "not_attempted",
                }
            },
        ):
            with (
                self.subTest(mutations=mutations),
                self.assertRaisesRegex(ValueError, "does not bind"),
            ):
                self.invoke(self.report(**mutations))

    def test_receipt_claiming_read_only_true_is_refused(self):
        with self.assertRaisesRegex(ValueError, "does not bind"):
            self.invoke(self.report(read_only=True))

    def test_readiness_refuses_ui_activation_without_explicit_opt_in(self):
        with (
            patch(
                "codex_devtools.live_save_readiness.platform.system",
                return_value="Darwin",
            ),
            patch("codex_devtools.live_save_readiness.subprocess.run") as runner,
            self.assertRaisesRegex(ValueError, "--allow-ui-activation"),
        ):
            inspect_live_save_readiness(
                self.pid,
                expected_bundle_id=self.bundle,
                set_path=self.source,
                set_sha256=self.report()["source_file"]["sha256"],
                app_bundle=self.app,
            )
        runner.assert_not_called()

    def test_changed_set_pin_fails_before_native_ui(self):
        with (
            patch(
                "codex_devtools.live_save_readiness.platform.system",
                return_value="Darwin",
            ),
            patch("codex_devtools.live_save_readiness.subprocess.run") as runner,
            self.assertRaisesRegex(ValueError, "reviewed Set hash"),
        ):
            inspect_live_save_readiness(
                self.pid,
                expected_bundle_id=self.bundle,
                set_path=self.source,
                set_sha256="0" * 64,
                app_bundle=self.app,
                allow_ui_activation=True,
            )
        runner.assert_not_called()

    def test_native_probe_reads_save_enabled_cancels_file_menu_and_never_saves(self):
        source = (
            Path(__file__).parents[1] / "codex_devtools" / "live_set_lifecycle.swift"
        )
        text = source.read_text()
        start = text.index("func runSaveReadinessProbe")
        end = text.index("\nstruct ExistingOpenCallback {", start)
        probe = text[start:end]
        self.assertTrue(probe.rstrip().endswith("}"))
        self.assertNotIn("func runExistingOpenAttempt", probe)
        self.assertIn('title($0) == "Save Live Set"', probe)
        self.assertIn(
            "attributeBool(candidates[0], kAXEnabledAttribute as String)", probe
        )
        self.assertIn("AXUIElementPerformAction(fileMenu, kAXCancelAction", probe)
        self.assertIn('after.2 == 0 && after.1["selected"] as? Bool == false', probe)
        self.assertNotIn("try press(candidates[0])", probe)
        self.assertNotIn("saveAttempted = true", probe)
        self.assertNotIn("NSWorkspace.shared.open", probe)

    def test_native_receipt_does_not_claim_read_only_after_ui_activation(self):
        source = (
            Path(__file__).parents[1] / "codex_devtools" / "live_set_lifecycle.swift"
        )
        text = source.read_text()
        marker = "codex-devtools-live-save-readiness-v1"
        starts = []
        index = text.find(marker)
        while index != -1:
            starts.append(index)
            index = text.find(marker, index + 1)
        # Every observed and stopped receipt follows Live activation and menu opening.
        self.assertEqual(len(starts), 2)
        for start in starts:
            window = text[start : start + 160]
            self.assertNotIn('"read_only": true', window)

    def test_failure_cleanup_requires_fresh_exact_foreground_source_and_menu(self):
        source = (
            Path(__file__).parents[1] / "codex_devtools" / "live_set_lifecycle.swift"
        )
        text = source.read_text()
        start = text.index("func runSaveReadinessProbe")
        end = text.index("\nstruct ExistingOpenCallback {", start)
        probe = text[start:end]
        self.assertTrue(probe.rstrip().endswith("}"))
        self.assertNotIn("func runExistingOpenAttempt", probe)
        cleanup = probe[probe.index("} catch {") :]
        self.assertIn("if menuOpenedByProbe && !cancelAttempted", cleanup)
        self.assertIn(
            "processGenerationValue(currentLaunchDate) == generation", cleanup
        )
        self.assertIn("focusedWindowIs(app, sourceWindow)", cleanup)
        self.assertIn(
            "NSWorkspace.shared.frontmostApplication?.processIdentifier == options.pid",
            cleanup,
        )
        self.assertIn("let current = try? exactFileMenuSnapshot(app)", cleanup)
        self.assertIn("CFEqual(current.0, fileMenu)", cleanup)
        self.assertIn("AXUIElementPerformAction(current.0, kAXCancelAction", cleanup)

    def cli_args(self, *extra):
        return [
            "ax",
            "live-save-readiness",
            "--pid",
            str(self.pid),
            "--expected-bundle-id",
            self.bundle,
            "--set",
            str(self.source),
            "--sha256",
            hashlib.sha256(self.source.read_bytes()).hexdigest(),
            "--app",
            str(self.app),
            *extra,
        ]

    def test_cli_without_allow_ui_activation_refuses_before_any_probe(self):
        stderr = io.StringIO()
        with (
            patch(
                "codex_devtools.live_save_readiness.platform.system",
                return_value="Darwin",
            ),
            patch(
                "codex_devtools.live_save_readiness.subprocess.run",
                return_value=subprocess.CompletedProcess([], 0, "{}", ""),
            ) as runner,
            redirect_stdout(io.StringIO()),
            redirect_stderr(stderr),
        ):
            self.assertEqual(main(self.cli_args()), 2)
        self.assertIn("--allow-ui-activation", stderr.getvalue())
        runner.assert_not_called()

    def test_cli_allow_ui_activation_flag_reaches_the_function_as_true(self):
        observed = {"status": "observed"}
        with (
            patch(
                "codex_devtools.live_save_readiness.inspect_live_save_readiness",
                return_value=observed,
            ) as call,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(main(self.cli_args("--allow-ui-activation")), 0)
        self.assertIs(call.call_args.kwargs["allow_ui_activation"], True)


if __name__ == "__main__":
    unittest.main()
