import hashlib
import io
import json
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from codex_devtools import live_set_lifecycle as lifecycle
from codex_devtools.cli import main
from codex_devtools.live_set_lifecycle import FORMAT, run_cold_reopen, run_lifecycle

PID = 84769
BUNDLE = "com.ableton.live"


def ready(source: Path, destination: Path | None) -> dict:
    return {
        "format": FORMAT,
        "status": "ready",
        "target": {"pid": PID, "bundle_identifier": BUNDLE, "process_name": "Live"},
        "source_set_url": source.as_uri(),
        "destination_set_url": destination.as_uri() if destination else None,
        "read_only": True,
        "actions": {
            "focus": "not_attempted",
            "menu_navigation": "not_attempted",
            "save_as_menu": "not_attempted",
            "save": "not_attempted",
            "quit": "not_attempted",
            "open": "not_attempted",
        },
    }


def reopened(source: Path, destination: Path) -> dict:
    return {
        "format": FORMAT,
        "status": "reopened",
        "target": {"pid": PID, "bundle_identifier": BUNDLE, "process_name": "Live"},
        "reopened_target": {
            "pid": PID + 1,
            "bundle_identifier": BUNDLE,
            "process_name": "Live",
        },
        "source_set_url": source.as_uri(),
        "destination_set_url": destination.as_uri(),
        "read_only": False,
        "actions": {
            "focus": "verified",
            "menu_navigation": "verified",
            "save_as_menu": "verified_panel",
            "save": "destination_observed",
            "quit": "terminated",
            "open": "exact_set_window_observed",
        },
    }


class LiveSetLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.source_dir = self.root / "Set Project"
        self.source_dir.mkdir()
        self.source = self.source_dir / "Source.als"
        self.source.write_bytes(b"disposable-set")
        self.destination = self.source_dir / "Recall-copy.als"
        self.app = self.root / "Ableton Live.app"
        self.app.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def call(self, result: subprocess.CompletedProcess, **kwargs) -> dict:
        with (
            patch(
                "codex_devtools.live_set_lifecycle.platform.system",
                return_value="Darwin",
            ),
            patch(
                "codex_devtools.live_set_lifecycle.subprocess.run", return_value=result
            ) as run,
        ):
            report = run_lifecycle(
                PID,
                expected_bundle_id=BUNDLE,
                source_set=self.source,
                **kwargs,
            )
        self.native_run = run
        return report

    def test_stopped_menu_diagnostics_are_bounded_and_schema_checked(self):
        def element(**overrides):
            value = {
                "role": "AXWindow",
                "title": "Source.als",
                "identifier": None,
                "document_url": self.source.as_uri(),
                "modal": False,
                "enabled": None,
                "selected": None,
                "expanded": None,
                "press_action": False,
                "actions": [],
                "blocking": False,
            }
            value.update(overrides)
            return value

        diagnostics = {
            "phase": "save-as-menu",
            "observed_at_utc": "2026-11-03T06:45:08.431Z",
            "expected_pid": PID,
            "frontmost_pid": PID,
            "focused_window": element(),
            "owned_window": element(),
            "focused_window_matches_owned": True,
            "blocking_windows": [
                element(
                    role="AXWindow",
                    title="Open",
                    identifier="open-panel",
                    modal=True,
                    blocking=True,
                )
            ],
            "windows_complete": True,
            "file_menu": element(
                role="AXMenuBarItem",
                title="File",
                expanded=True,
                selected=True,
            ),
            "save_as_item": element(
                role="AXMenuItem",
                title="Save Live Set As...",
                enabled=False,
                press_action=True,
                actions=["AXPress"],
            ),
        }
        receipt = {
            "format": FORMAT,
            "status": "stopped",
            "target": {"pid": PID, "bundle_identifier": BUNDLE},
            "phase": "save-as-menu",
            "error": "Save As is disabled",
            "actions": {
                "focus": "verified",
                "menu_navigation": "verified",
                "save_as_menu": "not_attempted",
                "save": "not_attempted",
                "quit": "not_attempted",
                "open": "not_attempted",
            },
            "manual_inspection_required": True,
            "diagnostics": diagnostics,
        }
        report = self.call(
            subprocess.CompletedProcess([], 1, json.dumps(receipt), ""),
            destination_set=self.destination,
            app_bundle=self.app,
            execute=True,
        )
        self.assertEqual(report["diagnostics"], diagnostics)

        oversized = json.loads(json.dumps(receipt))
        oversized["diagnostics"]["blocking_windows"] *= 33
        with self.assertRaisesRegex(ValueError, "unbounded modal diagnostics"):
            self.call(
                subprocess.CompletedProcess([], 1, json.dumps(oversized), ""),
                destination_set=self.destination,
                app_bundle=self.app,
                execute=True,
            )

    def test_menu_classifier_and_wait_contract_are_guarded_without_ui_calls(self):
        native_source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools"
            / "live_set_lifecycle.swift"
        ).read_text()
        classifier = native_source[
            native_source.index("func isBlockingWindow(") : native_source.index(
                "func elementSummary("
            )
        ]
        self.assertIn('attributeBool(element, "AXModal") == true', classifier)
        self.assertIn('elementIdentifier == "open-panel"', classifier)
        self.assertNotIn('elementTitle == "Open"', classifier)
        self.assertNotIn("AXSubrole", classifier)
        self.assertNotIn('elementTitle == "Settings"', classifier)

        # Model the reported AX shape: descendants remain populated while the
        # menu item's authoritative state attributes say it is collapsed.
        collapsed_static_tree = {
            "expanded": False,
            "selected": False,
            "children": ["AXMenu", "Save Live Set As..."],
        }
        self.assertTrue(collapsed_static_tree["children"])
        self.assertFalse(
            collapsed_static_tree["expanded"] is True
            or collapsed_static_tree["selected"] is True
        )
        unsupported_state = {"expanded": None, "selected": None}
        self.assertFalse(
            unsupported_state["expanded"] is True
            or unsupported_state["selected"] is True
        )

        presentation = native_source[
            native_source.index("func menuIsPresented(") : native_source.index(
                "func requireFreshMenuFocus("
            )
        ]
        self.assertIn("kAXExpandedAttribute as String) == true", presentation)
        self.assertIn("kAXSelectedAttribute as String) == true", presentation)
        self.assertNotIn("descendants", presentation)
        self.assertNotIn("children", presentation)

        menu = native_source[
            native_source.index("func findMenuItem(") : native_source.index(
                "func stringValue("
            )
        ]
        self.assertIn(
            "let deadline = Date().addingTimeInterval(menuReadinessTimeout)", menu
        )
        self.assertIn("while Date() < deadline", menu)
        self.assertIn("menuIsPresented(menu", menu)
        self.assertEqual(menu.count("try press(menu)"), 1)
        self.assertLess(menu.index("if !presented"), menu.index("try press(menu)"))
        self.assertIn(
            "attributeBool(item, kAXEnabledAttribute as String) == true", menu
        )
        self.assertIn("kAXPressAction as String", menu)
        self.assertIn("RunLoop.current.run", menu)
        self.assertIn("try requireFreshMenuFocus", menu)
        self.assertGreaterEqual(menu.count("try requireFreshMenuFocus"), 3)

        focus = native_source[
            native_source.index("func requireFreshMenuFocus(") : native_source.index(
                "func findMenuItem("
            )
        ]
        self.assertIn("frontmostApplication?.processIdentifier == pid", focus)
        self.assertIn("focusedWindowIs(app, sourceWindow)", focus)

    def test_save_enabled_wait_refreshes_exact_panel_and_guards_every_poll(self):
        native_source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools"
            / "live_set_lifecycle.swift"
        ).read_text()
        start = native_source.index("func waitForSaveButtonEnabled(")
        readiness = native_source[start : native_source.index("\nfunc ", start + 1)]
        self.assertIn("seconds: TimeInterval = 5", readiness)
        self.assertIn(
            "let deadline = ProcessInfo.processInfo.systemUptime + seconds", readiness
        )
        self.assertIn(
            "while ProcessInfo.processInfo.systemUptime < deadline", readiness
        )
        for guard in (
            "!process.isTerminated",
            "NSRunningApplication(processIdentifier: pid)",
            "currentProcess.bundleIdentifier == bundleID",
            "running.count == 1 && running[0].processIdentifier == pid",
            "frontmostApplication?.processIdentifier == pid",
            'ensureNoDialogs(app, except: "Save")',
            "let panels = try windows(app)",
            "CFEqual(panels[0], saveWindow)",
            'identifier(panels[0]) == "save-panel"',
            "focusedWindowIs(app, currentPanel)",
            "savePanelElements([currentPanel])",
            "pathFields.isEmpty && sheets.isEmpty",
            "stringValue(finalName) == destination.lastPathComponent",
            "stringValue(finalWhere) == destination.deletingLastPathComponent().lastPathComponent",
            "buttons.count == 1",
            "ensureNoSymlinkChain(destination, mustExist: false, outsideGit: true)",
            "sameFileIdentity(originalSourceIdentity, sourceBeforeSaveIdentity)",
            "exactDocumentWindow(app, url: source)",
        ):
            self.assertIn(guard, readiness)
        positive = readiness.index(
            "if attributeBool(buttons[0], kAXEnabledAttribute as String) == true"
        )
        self.assertIn(
            "ProcessInfo.processInfo.systemUptime < deadline", readiness[positive:]
        )
        self.assertLess(positive, readiness.index("return buttons[0]"))
        self.assertIn("RunLoop.current.run", readiness)
        self.assertIn("bounded readiness deadline", readiness)
        for mutation in ("try press(", "postChord(", "setString(", "saveAttempted ="):
            self.assertNotIn(mutation, readiness)

    def test_save_wait_precedes_the_only_attempt_and_timeout_preserves_outcomes(self):
        native_source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools"
            / "live_set_lifecycle.swift"
        ).read_text()
        run_start = native_source.index("func run(_ options:")
        run_end = native_source.index("func reopenLifecycleSet(", run_start)
        run_source = native_source[run_start:run_end]
        dismissed = run_source.index("try waitForGoToSheetDismissed(refreshedWindow)")
        readiness = run_source.index("try waitForSaveButtonEnabled(")
        attempted = run_source.index("saveAttempted = true")
        save = run_source.index("try press(saveButton)")
        self.assertLess(dismissed, readiness)
        self.assertLess(readiness, attempted)
        self.assertLess(attempted, save)
        self.assertEqual(run_source.count("try press(saveButton)"), 1)
        self.assertEqual(run_source.count("try press(saveItem)"), 1)
        receipt = {
            "format": FORMAT,
            "status": "stopped",
            "target": {"pid": PID, "bundle_identifier": BUNDLE},
            "phase": "verify-save-dialog",
            "error": "Save panel did not expose an enabled Save/OKButton before the bounded readiness deadline",
            "actions": {
                "focus": "verified",
                "menu_navigation": "verified",
                "save_as_menu": "outcome_unknown",
                "save": "not_attempted",
                "quit": "not_attempted",
                "open": "not_attempted",
            },
            "manual_inspection_required": True,
        }
        report = self.call(
            subprocess.CompletedProcess([], 1, json.dumps(receipt), ""),
            destination_set=self.destination,
            app_bundle=self.app,
            execute=True,
        )
        self.assertEqual(report["phase"], "verify-save-dialog")
        self.assertEqual(report["actions"], receipt["actions"])
        self.assertEqual(self.native_run.call_args.kwargs["timeout"], 240)

    def test_default_is_read_only_and_execute_is_explicit(self):
        report = self.call(
            subprocess.CompletedProcess(
                [], 0, json.dumps(ready(self.source, self.destination)), ""
            ),
            destination_set=self.destination,
        )
        self.assertEqual(report["status"], "ready")
        args = self.native_run.call_args.args[0]
        self.assertNotIn("--execute", args)
        self.assertIn("--destination-set", args)

    def test_execute_requires_destination_and_exact_app_path(self):
        for kwargs, message in (
            ({"execute": True}, "destination .als path"),
            (
                {"execute": True, "destination_set": self.destination},
                "Live.app bundle path",
            ),
        ):
            with (
                self.subTest(kwargs=kwargs),
                patch(
                    "codex_devtools.live_set_lifecycle.platform.system",
                    return_value="Darwin",
                ),
                self.assertRaisesRegex(ValueError, message),
            ):
                run_lifecycle(
                    PID,
                    expected_bundle_id=BUNDLE,
                    source_set=self.source,
                    **kwargs,
                )

    def test_existing_destination_and_git_ancestor_are_refused_before_native_call(self):
        self.destination.touch()
        with (
            patch(
                "codex_devtools.live_set_lifecycle.platform.system",
                return_value="Darwin",
            ),
            patch("codex_devtools.live_set_lifecycle.subprocess.run") as run,
            self.assertRaisesRegex(ValueError, "must not already exist"),
        ):
            run_lifecycle(
                PID,
                expected_bundle_id=BUNDLE,
                source_set=self.source,
                destination_set=self.destination,
            )
        run.assert_not_called()
        self.destination.unlink()
        git_parent = self.root / "repo"
        git_parent.mkdir()
        (git_parent / ".git").mkdir()
        with (
            patch(
                "codex_devtools.live_set_lifecycle.platform.system",
                return_value="Darwin",
            ),
            patch("codex_devtools.live_set_lifecycle.subprocess.run") as run,
            self.assertRaisesRegex(ValueError, "outside Git"),
        ):
            run_lifecycle(
                PID,
                expected_bundle_id=BUNDLE,
                source_set=self.source,
                destination_set=git_parent / "Copy.als",
            )
        run.assert_not_called()

    def test_dangling_destination_symlink_is_refused_before_native_call(self):
        self.destination.symlink_to(self.source_dir / "missing-target.als")
        with (
            patch(
                "codex_devtools.live_set_lifecycle.platform.system",
                return_value="Darwin",
            ),
            patch("codex_devtools.live_set_lifecycle.subprocess.run") as run,
            self.assertRaisesRegex(ValueError, "symbolic links"),
        ):
            run_lifecycle(
                PID,
                expected_bundle_id=BUNDLE,
                source_set=self.source,
                destination_set=self.destination,
            )
        run.assert_not_called()

    def test_swift_rechecks_destination_leaf_with_lstat_at_save_boundary(self):
        native_source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools"
            / "live_set_lifecycle.swift"
        ).read_text()
        self.assertIn("path.withCString { lstat($0, &info) }", native_source)
        self.assertIn("guard errno == ENOENT", native_source)
        save_boundary = native_source.index(
            "try ensureNoSymlinkChain(destination, mustExist: false, outsideGit: true)"
        )
        save_attempt = native_source.index("saveAttempted = true", save_boundary)
        self.assertLess(save_boundary, save_attempt)

    def test_swift_activates_exact_live_and_verifies_focus_before_shortcut(self):
        native_source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools"
            / "live_set_lifecycle.swift"
        ).read_text()
        activation = native_source.index("process.activate()")
        menu = native_source.index("findMenuItem(app: appElement, pid: options.pid")
        save_window_focus = native_source.index(
            "focusWindow(appElement, pid: options.pid, window: saveWindow)"
        )
        field_focus = native_source.index(
            "try focusSaveNameField(nameField, app: appElement)", save_window_focus
        )
        field_check = native_source.index(
            "focusedIs(appElement, nameField)", field_focus
        )
        shortcut = native_source.index(
            "postChord(pid: options.pid, key: 5)", field_check
        )
        self.assertLess(activation, menu)
        self.assertLess(save_window_focus, field_focus)
        self.assertLess(field_focus, field_check)
        self.assertLess(field_check, shortcut)
        focus_helper = native_source[
            native_source.index("func focusSaveNameField(") : native_source.index(
                "func focusedIs("
            )
        ]
        self.assertIn("AXUIElementIsAttributeSettable", focus_helper)
        self.assertIn(
            "AXUIElementSetAttributeValue(element, kAXFocusedAttribute", focus_helper
        )
        self.assertIn("kCFBooleanTrue", focus_helper)
        self.assertIn("kAXFocusedAttribute as String", focus_helper)
        self.assertNotIn("press(", focus_helper)
        return_key = native_source.index(
            "try postKeyStroke(pid: options.pid, code: 36)"
        )
        path_focus = native_source.rindex(
            "focusedIs(appElement, pathField)", 0, return_key
        )
        path_window = native_source.rindex(
            "focusedWindowIs(appElement, goToSheet)", 0, return_key
        )
        path_frontmost = native_source.rindex(
            "waitForFrontmost(pid: options.pid)", 0, return_key
        )
        self.assertLess(path_frontmost, return_key)
        self.assertLess(path_window, return_key)
        self.assertLess(path_focus, return_key)

    @unittest.skipUnless(shutil.which("swiftc"), "Swift compiler")
    def test_swift_activation_fallback_policy_requires_the_same_pinned_process_and_app(
        self,
    ):
        native_source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools"
            / "live_set_lifecycle.swift"
        ).read_text()
        start = native_source.index("struct LifecycleActivationEvidence")
        end = native_source.index("struct FileMenuCancelPreflightEvidence", start)
        policy = native_source[start:end]
        with tempfile.TemporaryDirectory() as temp:
            program = Path(temp) / "activation-policy.swift"
            executable = Path(temp) / "activation-policy"
            program.write_text(
                policy
                + """
                let waiting = LifecycleActivationEvidence(
                    withinDeadline: true, exactPID: true, expectedGeneration: true,
                    exactBundle: true, exactExecutable: true, exactAppIdentity: true,
                    uniqueRunningTarget: true, returnedApplicationIsPinned: true, frontmost: false)
                precondition(lifecycleActivationFallbackAllows(waiting))
                precondition(!lifecycleActivationComplete(waiting))
                precondition(lifecycleActivationComplete(LifecycleActivationEvidence(
                    withinDeadline: true, exactPID: true, expectedGeneration: true,
                    exactBundle: true, exactExecutable: true, exactAppIdentity: true,
                    uniqueRunningTarget: true, returnedApplicationIsPinned: true, frontmost: true)))
                let refusals = [
                    LifecycleActivationEvidence(withinDeadline: true, exactPID: false, expectedGeneration: true,
                        exactBundle: true, exactExecutable: true, exactAppIdentity: true, uniqueRunningTarget: true,
                        returnedApplicationIsPinned: true, frontmost: false),
                    LifecycleActivationEvidence(withinDeadline: true, exactPID: true, expectedGeneration: false,
                        exactBundle: true, exactExecutable: true, exactAppIdentity: true, uniqueRunningTarget: true,
                        returnedApplicationIsPinned: true, frontmost: false),
                    LifecycleActivationEvidence(withinDeadline: true, exactPID: true, expectedGeneration: true,
                        exactBundle: false, exactExecutable: true, exactAppIdentity: true, uniqueRunningTarget: true,
                        returnedApplicationIsPinned: true, frontmost: false),
                    LifecycleActivationEvidence(withinDeadline: true, exactPID: true, expectedGeneration: true,
                        exactBundle: true, exactExecutable: false, exactAppIdentity: true, uniqueRunningTarget: true,
                        returnedApplicationIsPinned: true, frontmost: false),
                    LifecycleActivationEvidence(withinDeadline: true, exactPID: true, expectedGeneration: true,
                        exactBundle: true, exactExecutable: true, exactAppIdentity: false, uniqueRunningTarget: true,
                        returnedApplicationIsPinned: true, frontmost: false),
                    LifecycleActivationEvidence(withinDeadline: true, exactPID: true, expectedGeneration: true,
                        exactBundle: true, exactExecutable: true, exactAppIdentity: true, uniqueRunningTarget: false,
                        returnedApplicationIsPinned: true, frontmost: false),
                    LifecycleActivationEvidence(withinDeadline: true, exactPID: true, expectedGeneration: true,
                        exactBundle: true, exactExecutable: true, exactAppIdentity: true, uniqueRunningTarget: true,
                        returnedApplicationIsPinned: false, frontmost: false),
                    LifecycleActivationEvidence(withinDeadline: false, exactPID: true, expectedGeneration: true,
                        exactBundle: true, exactExecutable: true, exactAppIdentity: true, uniqueRunningTarget: true,
                        returnedApplicationIsPinned: true, frontmost: false)
                ]
                precondition(refusals.allSatisfy { !lifecycleActivationFallbackAllows($0) })
                precondition(refusals.allSatisfy { !lifecycleActivationComplete($0) })
                precondition(!lifecycleActivationFallbackAllows(LifecycleActivationEvidence(
                    withinDeadline: true, exactPID: true, expectedGeneration: true, exactBundle: true,
                    exactExecutable: true, exactAppIdentity: true, uniqueRunningTarget: true,
                    returnedApplicationIsPinned: true, frontmost: true)))
                """
            )
            compiled = subprocess.run(
                ["swiftc", str(program), "-o", str(executable)],
                check=False,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            result = subprocess.run(
                [str(executable)],
                check=False,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_launchservices_fallback_is_one_exact_app_activation_before_save(self):
        native_source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools"
            / "live_set_lifecycle.swift"
        ).read_text()
        activation = native_source[
            native_source.index(
                "func activatePinnedApplicationViaLaunchServices("
            ) : native_source.index(
                "func makeKeyEvent(",
                native_source.index("func activatePinnedApplicationViaLaunchServices("),
            )
        ]
        self.assertEqual(activation.count("openApplication(at: appURL"), 1)
        self.assertIn(
            "configuration.allowsRunningApplicationSubstitution = false", activation
        )
        self.assertIn("configuration.createsNewApplicationInstance = false", activation)
        self.assertIn("configuration.addsToRecentItems = false", activation)
        self.assertIn("lifecycleActivationFallbackAllows(before)", activation)
        self.assertIn("returnedApplication: opened", activation)
        self.assertIn("LaunchServices activation outcome unknown; no retry", activation)
        self.assertIn("if let openError", activation)
        self.assertIn("guard let opened", activation)
        self.assertIn("LaunchServices activation failed:", activation)
        self.assertIn("LaunchServices returned no Live application", activation)
        self.assertLess(
            activation.index("if let openError"), activation.index("return opened")
        )
        self.assertLess(
            activation.index("guard let opened"), activation.index("return opened")
        )
        self.assertNotIn("NSWorkspace.shared.open([", activation)

        target = native_source[
            native_source.index("func activateExactTarget(") : native_source.index(
                "func makeKeyEvent(", native_source.index("func activateExactTarget(")
            )
        ]
        self.assertLess(
            target.index("process.activate()"), target.index("waitForFrontmost")
        )
        self.assertLess(
            target.index("waitForFrontmost"),
            target.index("activatePinnedApplicationViaLaunchServices"),
        )
        self.assertIn(
            'catch let error as LifecycleFailure where error.message == "exact Live PID did not become the frontmost application"',
            target,
        )
        self.assertLess(
            target.index("try require(activated"),
            target.index("activatePinnedApplicationViaLaunchServices"),
        )
        self.assertLess(
            target.index("lifecycleActivationFallbackAllows(afterDirectActivation)"),
            target.index("activatePinnedApplicationViaLaunchServices"),
        )
        self.assertIn("lifecycleActivationComplete(frontmostEvidence)", target)
        self.assertIn("lifecycleActivationComplete(focusedEvidence)", target)

        run_source = native_source[
            native_source.index("func run(_ options:") : native_source.index(
                "func reopenLifecycleSet("
            )
        ]
        self.assertLess(
            run_source.index("try activateExactTarget("),
            run_source.index("findMenuItem(app: appElement"),
        )
        self.assertLess(
            run_source.index("try activateExactTarget("),
            run_source.index("saveAttempted = true"),
        )
        self.assertLess(
            run_source.index("try activateExactTarget("), run_source.index("try press(")
        )

    def test_go_to_path_focus_must_be_the_observed_sheet_child(self):
        native_source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools"
            / "live_set_lifecycle.swift"
        ).read_text()
        wait_sheet = native_source[
            native_source.index("func waitForGoToPathField(") : native_source.index(
                "func waitForGoToSheetDismissed("
            )
        ]
        self.assertIn("savePanelAttribute(saveWindow, kAXChildrenAttribute", wait_sheet)
        self.assertIn('identifier: "GoToWindow"', wait_sheet)
        self.assertIn("savePanelElements([sheet])", wait_sheet)
        self.assertIn('identifier: "PathTextField"', wait_sheet)

        run_source = native_source[native_source.index("func run(_ options:") :]
        go_to = run_source.index(
            "let (goToSheet, pathField) = try waitForGoToPathField(saveWindow)"
        )
        focus_check = run_source.index("focusedWindowIs(appElement, goToSheet)", go_to)
        return_key = run_source.index(
            "try postKeyStroke(pid: options.pid, code: 36)", focus_check
        )
        dismissed = run_source.index(
            "try waitForGoToSheetDismissed(refreshedWindow)", return_key
        )
        self.assertLess(go_to, focus_check)
        self.assertLess(focus_check, return_key)
        self.assertLess(return_key, dismissed)

    def test_go_to_folder_uses_one_frontmost_session_chord_and_releases_modifiers(self):
        native_source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools"
            / "live_set_lifecycle.swift"
        ).read_text()
        event_stroke = native_source[
            native_source.index("func postKeyStroke(") : native_source.index(
                "func waitForWindow("
            )
        ]
        self.assertIn("frontmostApplication?.processIdentifier == pid", event_stroke)
        self.assertIn("keyDown.post(tap: .cgSessionEventTap)", event_stroke)
        self.assertIn("defer { keyUp.post(tap: .cgSessionEventTap) }", event_stroke)
        self.assertNotIn("postToPid", event_stroke)
        down = event_stroke.index("keyDown.post(tap: .cgSessionEventTap)")
        release = event_stroke.index("defer { keyUp.post(tap: .cgSessionEventTap) }")
        foreground_check = event_stroke.index(
            'try require(NSWorkspace.shared.frontmostApplication?.processIdentifier == pid, "foreground changed during keyboard stroke'
        )
        self.assertLess(release, down)
        self.assertLess(down, foreground_check)
        chord = event_stroke[event_stroke.index("func postChord(") :]
        self.assertIn("let modifiers: CGEventFlags = [.maskCommand, .maskShift]", chord)
        self.assertIn("CGEventSource.flagsState(.hidSystemState)", chord)
        self.assertIn("event.type = .flagsChanged", chord)
        command_release = chord.index(
            "defer { commandUp.post(tap: .cgSessionEventTap) }"
        )
        command_down = chord.index("commandDown.post(tap: .cgSessionEventTap)")
        shift_release = chord.index("defer { shiftUp.post(tap: .cgSessionEventTap) }")
        shift_down = chord.index("shiftDown.post(tap: .cgSessionEventTap)")
        stroke = chord.index("postKeyStroke(pid: pid, code: key, flags: modifiers)")
        self.assertLess(command_release, command_down)
        self.assertLess(command_down, shift_release)
        self.assertLess(shift_release, shift_down)
        self.assertLess(shift_down, stroke)

    def test_swift_skips_stale_save_panel_rows_but_keeps_exact_control_uniqueness(self):
        native_source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools"
            / "live_set_lifecycle.swift"
        ).read_text()
        self.assertIn("error == .noValue || error == .invalidUIElement", native_source)
        self.assertIn(
            'try require(matches.count == 1, "expected exactly one Save panel AX',
            native_source,
        )
        self.assertIn(
            "let saveRows = try savePanelElements([saveWindow])", native_source
        )
        self.assertIn(
            'savePanelMatches(refreshed, role: kAXButtonRole as String, title: "Save"',
            native_source,
        )

    def test_unsupported_optional_save_panel_identity_attributes_are_nonmatches(self):
        # Reduced from the complete r6 Save-panel receipt: real rows omit
        # optional AXTitle or AXIdentifier while required controls are present.
        observed_rows = [
            {
                "role": "AXTextField",
                "identifier": "saveAsNameTextField",
                "value": "TR1000-tooling-recall-r71.als",
                "attribute_errors": {"title": -25205},
            },
            {
                "role": "AXButton",
                "attribute_errors": {"identifier": -25212, "title": -25205},
            },
            {
                "role": "AXButton",
                "identifier": "OKButton",
                "title": "Save",
                "enabled": True,
            },
        ]
        self.assertEqual(observed_rows[0]["attribute_errors"]["title"], -25205)
        self.assertEqual(observed_rows[1]["attribute_errors"]["identifier"], -25212)
        self.assertEqual(observed_rows[2]["title"], "Save")

        native_source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools"
            / "live_set_lifecycle.swift"
        ).read_text()
        attribute_reader = native_source[
            native_source.index("func savePanelAttribute(") : native_source.index(
                "func savePanelElements("
            )
        ]
        self.assertIn("error == .attributeUnsupported", attribute_reader)
        self.assertIn("name == (kAXTitleAttribute as String)", attribute_reader)
        self.assertIn('name == "AXIdentifier"', attribute_reader)
        self.assertIn(
            "if error == .attributeUnsupported && optionalIdentityAttribute { return nil }",
            attribute_reader,
        )
        self.assertIn(
            'throw LifecycleFailure(phase: phase, message: "Save panel AX read',
            attribute_reader,
        )

        exact_matcher = native_source[
            native_source.index("func uniqueSavePanelElement(") : native_source.index(
                "func waitForGoToPathField("
            )
        ]
        self.assertIn("try require(matches.count == 1", exact_matcher)
        self.assertIn("is disabled", exact_matcher)

    def test_stale_save_panel_rows_count_toward_element_bound(self):
        native_source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools"
            / "live_set_lifecycle.swift"
        ).read_text()
        scanner = native_source[
            native_source.index("func savePanelElements(") : native_source.index(
                "func savePanelMatches("
            )
        ]
        increment = scanner.index("visitedCount += 1")
        bound = scanner.index("visitedCount <= maxElements")
        stale_skip = scanner.index("guard let rawRole = try savePanelAttribute")
        self.assertLess(increment, bound)
        self.assertLess(bound, stale_skip)

    def test_save_panel_prunes_browser_rows_but_keeps_required_chrome_strict(self):
        native_source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools"
            / "live_set_lifecycle.swift"
        ).read_text()
        browser_filter = native_source[
            native_source.index(
                "func isIrrelevantSavePanelBrowserElement("
            ) : native_source.index("func savePanelElements(")
        ]
        for role in ("AXScrollArea", "AXTable", "AXOutline", "AXRow", "AXColumn"):
            self.assertIn(role, browser_filter)

        scanner = native_source[
            native_source.index("func savePanelElements(") : native_source.index(
                "func savePanelMatches("
            )
        ]
        browser_prune = scanner.index(
            "if isIrrelevantSavePanelBrowserElement(elementRole) { continue }"
        )
        append_element = scanner.index("output.append(element)")
        read_children = scanner.index("kAXChildrenAttribute as String")
        self.assertLess(browser_prune, append_element)
        self.assertLess(browser_prune, read_children)
        self.assertIn("savePanelElementDiagnostic(element)", scanner)
        diagnostic = native_source[
            native_source.index(
                "func savePanelElementDiagnostic("
            ) : native_source.index("func isIrrelevantSavePanelBrowserElement(")
        ]
        for field in ("role", "subrole", "identifier"):
            self.assertIn(field, diagnostic)
        self.assertIn("prefix(128)", diagnostic)

        matcher = native_source[
            native_source.index("func uniqueSavePanelElement(") : native_source.index(
                "func waitForGoToPathField("
            )
        ]
        self.assertIn("try require(matches.count == 1", matcher)
        self.assertIn('identifier: "saveAsNameTextField"', native_source)
        self.assertIn('identifier: "where popup"', native_source)
        self.assertIn('identifier: "OKButton"', native_source)
        self.assertIn('identifier: "PathTextField"', native_source)

    def test_outer_timeout_preserves_unknown_execute_outcomes(self):
        with (
            patch(
                "codex_devtools.live_set_lifecycle.platform.system",
                return_value="Darwin",
            ),
            patch(
                "codex_devtools.live_set_lifecycle.subprocess.run",
                side_effect=subprocess.TimeoutExpired("swift", 240),
            ) as run,
        ):
            report = run_lifecycle(
                PID,
                expected_bundle_id=BUNDLE,
                source_set=self.source,
                destination_set=self.destination,
                app_bundle=self.app,
                execute=True,
            )
        self.assertEqual(run.call_args.kwargs["timeout"], 240)
        self.assertEqual(report["phase"], "outer-timeout")
        self.assertTrue(report["manual_inspection_required"])
        self.assertTrue(report["read_only"] is False)
        self.assertEqual(set(report["actions"].values()), {"outcome_unknown"})

    def test_stopped_save_panel_ambiguity_is_reported_without_retry(self):
        receipt = {
            "format": FORMAT,
            "status": "stopped",
            "target": {"pid": PID, "bundle_identifier": BUNDLE},
            "phase": "save-dialog",
            "error": "expected exactly one AXTextField saveAsNameTextField",
            "actions": {
                "focus": "verified",
                "menu_navigation": "outcome_unknown",
                "save_as_menu": "outcome_unknown",
                "save": "not_attempted",
                "quit": "not_attempted",
                "open": "not_attempted",
            },
            "manual_inspection_required": True,
        }
        report = self.call(
            subprocess.CompletedProcess([], 1, json.dumps(receipt), ""),
            destination_set=self.destination,
            app_bundle=self.app,
            execute=True,
        )
        self.assertEqual(report["phase"], "save-dialog")
        self.assertTrue(report["manual_inspection_required"])
        self.assertEqual(self.native_run.call_count, 1)
        self.assertIn("--execute", self.native_run.call_args.args[0])

    def test_save_attempt_uncertainty_is_preserved_as_stop_receipt(self):
        receipt = {
            "format": FORMAT,
            "status": "stopped",
            "target": {"pid": PID, "bundle_identifier": BUNDLE},
            "phase": "verify-saved-set",
            "error": "Save outcome unknown",
            "actions": {
                "focus": "verified",
                "menu_navigation": "outcome_unknown",
                "save_as_menu": "outcome_unknown",
                "save": "outcome_unknown",
                "quit": "not_attempted",
                "open": "not_attempted",
            },
            "manual_inspection_required": True,
        }
        report = self.call(
            subprocess.CompletedProcess([], 1, json.dumps(receipt), ""),
            destination_set=self.destination,
            app_bundle=self.app,
            execute=True,
        )
        self.assertEqual(report["actions"]["save"], "outcome_unknown")
        self.assertFalse(
            any(value == "terminated" for value in report["actions"].values())
        )

    def test_ready_and_reopened_process_identity_are_bound(self):
        report = self.call(
            subprocess.CompletedProcess(
                [], 0, json.dumps(reopened(self.source, self.destination)), ""
            ),
            destination_set=self.destination,
            app_bundle=self.app,
            execute=True,
        )
        self.assertEqual(report["reopened_target"]["pid"], PID + 1)

        wrong = reopened(self.source, self.destination)
        wrong["reopened_target"]["bundle_identifier"] = "other.app"
        with (
            patch(
                "codex_devtools.live_set_lifecycle.platform.system",
                return_value="Darwin",
            ),
            patch(
                "codex_devtools.live_set_lifecycle.subprocess.run",
                return_value=subprocess.CompletedProcess([], 0, json.dumps(wrong), ""),
            ),
            self.assertRaisesRegex(ValueError, "identity or action receipt"),
        ):
            run_lifecycle(
                PID,
                expected_bundle_id=BUNDLE,
                source_set=self.source,
                destination_set=self.destination,
                app_bundle=self.app,
                execute=True,
            )

    def test_cli_returns_nonzero_for_stopped_receipt(self):
        receipt = {
            "format": FORMAT,
            "status": "stopped",
            "phase": "save-dialog",
            "error": "ambiguous dialog",
            "actions": {
                "focus": "not_attempted",
                "menu_navigation": "not_attempted",
                "save_as_menu": "not_attempted",
                "save": "not_attempted",
                "quit": "not_attempted",
                "open": "not_attempted",
            },
            "manual_inspection_required": False,
        }
        with (
            patch(
                "codex_devtools.live_set_lifecycle.platform.system",
                return_value="Darwin",
            ),
            patch(
                "codex_devtools.live_set_lifecycle.subprocess.run",
                return_value=subprocess.CompletedProcess(
                    [], 1, json.dumps(receipt), ""
                ),
            ),
            redirect_stdout(io.StringIO()),
        ):
            status = main(
                [
                    "ax",
                    "live-set-lifecycle",
                    "--pid",
                    str(PID),
                    "--expected-bundle-id",
                    BUNDLE,
                    "--source-set",
                    str(self.source),
                ]
            )
        self.assertEqual(status, 1)


class PausedLifecycleTests(unittest.TestCase):
    """Real CLI dispatch with disposable files and mocked native process/UI boundary."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "Source.als"
        self.destination = self.root / "Saved.als"
        self.source.write_bytes(b"source")
        self.destination.write_bytes(b"saved Set bytes")
        self.app = self.root / "Live.app"
        (self.app / "Contents/MacOS").mkdir(parents=True)
        (self.app / "Contents/Info.plist").write_bytes(
            plistlib.dumps(
                {
                    "CFBundleIdentifier": BUNDLE,
                    "CFBundleExecutable": "Live",
                    "CFBundlePackageType": "APPL",
                }
            )
        )
        (self.app / "Contents/MacOS/Live").write_bytes(b"fixture executable")
        (self.app / "Contents/MacOS/Live").chmod(0o700)
        self.path = self.root / "paused.json"
        self.receipt = self.paused()
        self.digest = self.write_receipt(self.receipt)

    def paused(self):
        return {
            "format": lifecycle.PAUSED_FORMAT,
            "mode": "stop-before-reopen",
            "status": "saved-and-quit",
            "read_only": False,
            "target": {"pid": PID, "bundle_identifier": BUNDLE},
            "source_set_url": self.source.as_uri(),
            "destination_set_url": self.destination.as_uri(),
            "saved_set": lifecycle._pin_file(self.destination),
            "app": lifecycle._app_pin(self.app, BUNDLE),
            "actions": dict(lifecycle.PAUSED_ACTIONS),
            "paused_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "evidence_limit": lifecycle.EVIDENCE_LIMIT,
        }

    def write_receipt(self, receipt):
        data = json.dumps(receipt).encode()
        self.path.write_bytes(data)
        return hashlib.sha256(data).hexdigest()

    def resume_report(self, execute=False):
        report = {
            "format": lifecycle.RESUME_FORMAT,
            "mode": "resume",
            "status": "reopened" if execute else "ready",
            "read_only": not execute,
            "target": self.receipt["target"],
            "resumed_from": {"path": str(self.path), "sha256": self.digest},
            "saved_set": self.receipt["saved_set"],
            "app": self.receipt["app"],
            "actions": dict(lifecycle.NO_ACTIONS),
            "evidence_limit": lifecycle.EVIDENCE_LIMIT,
        }
        if execute:
            report["actions"]["open"] = "exact_set_window_observed"
            report["reopened_target"] = {
                "pid": PID + 1,
                "bundle_identifier": BUNDLE,
                "process_name": "Live",
            }
        return report

    def cli(self, arguments, native):
        output, errors = io.StringIO(), io.StringIO()
        with (
            patch(
                "codex_devtools.live_set_lifecycle.platform.system",
                return_value="Darwin",
            ),
            patch(
                "codex_devtools.live_set_lifecycle.subprocess.run", side_effect=native
            ) as run,
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            status = main(["ax", "live-set-lifecycle", *arguments])
        return status, output.getvalue(), errors.getvalue(), run

    def resume_args(self, execute=False):
        return ["--resume-receipt", str(self.path), "--receipt-sha256", self.digest] + (
            ["--execute"] if execute else []
        )

    @staticmethod
    def completed(report, status=0):
        return subprocess.CompletedProcess([], status, json.dumps(report), "")

    def test_cli_pause_stops_with_saved_set_and_no_open(self):
        self.destination.unlink()

        def native(command, **kwargs):
            self.assertIn("--stop-before-reopen", command)
            self.assertIn("--execute", command)
            self.assertNotIn("--resume-receipt", command)
            self.destination.write_bytes(b"saved Set bytes")
            return self.completed(self.paused())

        status, output, _, run = self.cli(
            [
                "--pid",
                str(PID),
                "--expected-bundle-id",
                BUNDLE,
                "--source-set",
                str(self.source),
                "--destination-set",
                str(self.destination),
                "--app",
                str(self.app),
                "--stop-before-reopen",
                "--execute",
            ],
            native,
        )
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output)["status"], "saved-and-quit")
        self.assertEqual(json.loads(output)["actions"]["open"], "not_attempted")
        self.assertEqual(run.call_count, 1)

    def test_pause_timeout_and_invalid_native_receipts_remain_stopped(self):
        for result in (
            subprocess.TimeoutExpired("swift", 240),
            subprocess.CompletedProcess([], 0, "not JSON", ""),
            self.completed({**self.receipt, "unexpected": 1}),
        ):
            with self.subTest(result=result):
                self.destination.unlink()

                def native(*args, result=result, **kwargs):
                    self.destination.write_bytes(b"saved Set bytes")
                    if isinstance(result, Exception):
                        raise result
                    return result

                status, output, _, run = self.cli(
                    [
                        "--pid",
                        str(PID),
                        "--expected-bundle-id",
                        BUNDLE,
                        "--source-set",
                        str(self.source),
                        "--destination-set",
                        str(self.destination),
                        "--app",
                        str(self.app),
                        "--stop-before-reopen",
                        "--execute",
                    ],
                    native,
                )
                report = json.loads(output)
                self.assertEqual(status, 1)
                self.assertEqual(report["status"], "stopped")
                self.assertEqual(report["actions"]["quit"], "outcome_unknown")
                self.assertEqual(report["actions"]["open"], "not_attempted")
                self.assertEqual(run.call_count, 1)

    def test_cli_resume_preflight_and_execute_only_request_open(self):
        for execute in (False, True):
            with self.subTest(execute=execute):
                status, output, _, run = self.cli(
                    self.resume_args(execute),
                    lambda *a, execute=execute, **k: self.completed(
                        self.resume_report(execute)
                    ),
                )
                self.assertEqual(status, 0)
                self.assertEqual(json.loads(output)["actions"]["save"], "not_attempted")
                command = run.call_args.args[0]
                self.assertEqual("--execute" in command, execute)
                self.assertEqual(command[2:], self.resume_args(execute))
                self.assertNotIn("--source-set", command)
                self.assertNotIn("--pid", command)
                self.assertEqual(run.call_count, 1)

    def test_cli_rejects_mixed_or_unpinned_resume_without_native_call(self):
        for arguments in (
            ["--resume-receipt", str(self.path)],
            self.resume_args() + ["--pid", str(PID)],
            self.resume_args() + ["--stop-before-reopen"],
            ["--receipt-sha256", self.digest],
        ):
            with self.subTest(arguments=arguments):
                status, _, _, run = self.cli(arguments, None)
                self.assertEqual(status, 2)
                run.assert_not_called()

    def test_tampered_hash_schema_modes_actions_and_invalid_dates_fail_closed(self):
        invalids = []
        for key, value in (
            ("mode", "save-quit-reopen"),
            ("status", "reopened"),
            ("format", FORMAT),
            ("read_only", 0),
            ("extra", True),
            ("paused_at_utc", "invalid timestamp"),
            ("paused_at_utc", "2000-01-01T00:00:00"),
            ("actions", {**lifecycle.PAUSED_ACTIONS, "open": "outcome_unknown"}),
            ("target", {"pid": True, "bundle_identifier": BUNDLE}),
            ("saved_set", {**self.receipt["saved_set"], "unexpected": 1}),
        ):
            invalids.append({**self.receipt, key: value})
        for receipt in invalids:
            with self.subTest(receipt=receipt):
                self.digest = self.write_receipt(receipt)
                status, _, _, run = self.cli(self.resume_args(True), None)
                self.assertEqual(status, 2)
                run.assert_not_called()
        self.digest = self.write_receipt(self.receipt)
        self.path.write_bytes(self.path.read_bytes() + b" ")
        status, _, errors, run = self.cli(self.resume_args(True), None)
        self.assertEqual(status, 2)
        self.assertIn("SHA-256 mismatch", errors)
        run.assert_not_called()

    def test_unchanged_paused_state_has_no_arbitrary_age_expiry(self):
        self.receipt["paused_at_utc"] = "2000-01-01T00:00:00Z"
        self.digest = self.write_receipt(self.receipt)
        status, _, _, run = self.cli(
            self.resume_args(), lambda *a, **k: self.completed(self.resume_report())
        )
        self.assertEqual(status, 0)
        self.assertEqual(run.call_count, 1)

    def test_duplicate_keys_and_symlink_receipts_are_refused(self):
        data = self.path.read_bytes().replace(b"{", b'{"mode":"resume",', 1)
        self.path.write_bytes(data)
        self.digest = hashlib.sha256(data).hexdigest()
        status, _, errors, run = self.cli(self.resume_args(True), None)
        self.assertEqual(status, 2)
        self.assertIn("duplicate", errors)
        run.assert_not_called()
        self.path.unlink()
        other = self.root / "other.json"
        other.write_bytes(data)
        self.path.symlink_to(other)
        status, _, _, run = self.cli(self.resume_args(True), None)
        self.assertEqual(status, 2)
        run.assert_not_called()

    def test_changed_set_app_and_replaced_identity_fail_before_native(self):
        for path in (
            self.destination,
            self.app / "Contents/MacOS/Live",
            self.app / "Contents/Info.plist",
        ):
            with self.subTest(path=path):
                old = path.read_bytes()
                path.write_bytes(old + b"changed")
                status, _, _, run = self.cli(self.resume_args(True), None)
                self.assertEqual(status, 2)
                run.assert_not_called()
                path.write_bytes(old)
                self.receipt = self.paused()
                self.digest = self.write_receipt(self.receipt)
        original = self.destination.read_bytes()
        self.destination.unlink()
        self.destination.write_bytes(original)
        status, _, _, run = self.cli(self.resume_args(True), None)
        self.assertEqual(status, 2)
        run.assert_not_called()

    def test_native_process_conflict_and_uncertain_open_receipts_are_preserved(self):
        for attempted, reason in (
            (False, "old PID reused"),
            (False, "Live already running"),
            (True, "LaunchServices callback timeout"),
            (True, "exact AXDocument not observed"),
        ):
            with self.subTest(reason=reason):
                report = {
                    "format": lifecycle.RESUME_FORMAT,
                    "mode": "resume",
                    "status": "stopped",
                    "read_only": False,
                    "target": self.receipt["target"],
                    "resumed_from": {"path": str(self.path), "sha256": self.digest},
                    "phase": "launchservices-open" if attempted else "resume-preflight",
                    "error": reason,
                    "actions": {
                        **lifecycle.NO_ACTIONS,
                        "open": "outcome_unknown" if attempted else "not_attempted",
                    },
                    "manual_inspection_required": attempted,
                }
                status, output, _, run = self.cli(
                    self.resume_args(True),
                    lambda *a, report=report, **k: self.completed(report, 1),
                )
                self.assertEqual(status, 1)
                self.assertEqual(json.loads(output), report)
                self.assertEqual(run.call_count, 1)

    def test_timeout_malformed_and_wrong_process_never_claim_reopen(self):
        cases = [
            subprocess.TimeoutExpired("swift", 240),
            subprocess.CompletedProcess([], 0, "not JSON", ""),
        ]
        for target in (
            {"pid": PID, "bundle_identifier": BUNDLE, "process_name": "Live"},
            {"pid": PID + 1, "bundle_identifier": "other", "process_name": "Live"},
        ):
            report = self.resume_report(True)
            report["reopened_target"] = target
            cases.append(self.completed(report))
        report = self.resume_report(True)
        report["actions"]["save"] = "destination_observed"
        cases.append(self.completed(report))
        for result in cases:
            with self.subTest(result=result):

                def native(*args, result=result, **kwargs):
                    if isinstance(result, Exception):
                        raise result
                    return result

                status, output, _, run = self.cli(self.resume_args(True), native)
                receipt = json.loads(output)
                self.assertEqual(status, 1)
                self.assertEqual(receipt["actions"]["open"], "outcome_unknown")
                self.assertEqual(receipt["actions"]["save"], "not_attempted")
                self.assertTrue(receipt["manual_inspection_required"])
                self.assertEqual(run.call_count, 1)

    def test_post_open_byte_drift_preserves_unknown_outcome(self):
        def native(*args, **kwargs):
            self.destination.write_bytes(b"changed while opening")
            return self.completed(self.resume_report(True))

        status, output, _, _ = self.cli(self.resume_args(True), native)
        self.assertEqual(status, 1)
        self.assertEqual(json.loads(output)["actions"]["open"], "outcome_unknown")

    @unittest.skipUnless(
        sys.platform == "darwin", "AppKit compile fixture requires macOS"
    )
    def test_compiled_native_receipt_and_resume_guards_with_disposable_fixtures(self):
        # Compile production validation/state-machine code, substituting only the
        # trust/process/launch interfaces. This never inspects or launches Live.
        source = Path(lifecycle.__file__).with_suffix(".swift").read_text()
        library = source[: source.index("let options = parseOptions()")]
        library = library.replace("AXIsProcessTrusted()", "fixtureTrust()")
        library = library.replace(
            "func requirePausedProcessAbsent(", "func unusedProcessGuard("
        )
        library = library.replace("func reopenLifecycleSet(", "func unusedReopen(")
        harness = r"""
let fixtureScenario = CommandLine.arguments[3]
var fixtureProcessChecks = 0
var fixtureOpenCalls = 0
func fixtureTrust() -> Bool { true }
func requirePausedProcessAbsent(pid: pid_t, bundleID: String) throws {
    fixtureProcessChecks += 1
    if (fixtureScenario == "conflict-first" && fixtureProcessChecks == 1) ||
       (fixtureScenario == "conflict-final" && fixtureProcessChecks == 2) {
        throw LifecycleFailure(phase: phase, message: "fixture process conflict")
    }
    if fixtureProcessChecks == 1 {
        if fixtureScenario == "receipt-drift" {
            let handle = try FileHandle(forWritingTo: URL(fileURLWithPath: CommandLine.arguments[1]))
            try handle.seekToEnd(); try handle.write(contentsOf: Data(" ".utf8)); try handle.close()
        }
        if fixtureScenario == "set-drift" || fixtureScenario == "app-drift" {
            let receipt = try lifecycleReceipt(fixtureOptions)
            let saved = receipt["saved_set"] as! [String: Any]
            let app = receipt["app"] as! [String: Any]
            let executable = app["executable_file"] as! [String: Any]
            let path = (fixtureScenario == "set-drift" ? saved["path"] : executable["path"]) as! String
            try Data("changed bytes".utf8).write(to: URL(fileURLWithPath: path))
        }
    }
}
func reopenLifecycleSet(destination: URL, appURL: URL, oldPID: pid_t, bundleID: String,
                        processName: String, source: URL) throws -> [String: Any] {
    fixtureOpenCalls += 1; openAttempted = true
    if fixtureScenario == "open-timeout" { throw LifecycleFailure(phase: "launchservices-open", message: "fixture callback timeout") }
    return ["reopened_target": ["pid": oldPID + 1, "bundle_identifier": bundleID, "process_name": "Live"]]
}
var fixtureOptions = Options()
fixtureOptions.resumeReceipt = CommandLine.arguments[1]
fixtureOptions.receiptSHA256 = CommandLine.arguments[2]
fixtureOptions.execute = fixtureScenario != "inspect"
var fixtureReport: [String: Any]
do { fixtureReport = try runResumeLifecycle(fixtureOptions) }
catch { fixtureReport = stoppedResumeLifecycle(fixtureOptions, error: String(describing: error)) }
let fixtureOutput: [String: Any] = ["report": fixtureReport, "process_checks": fixtureProcessChecks, "open_calls": fixtureOpenCalls]
let fixtureData = try JSONSerialization.data(withJSONObject: fixtureOutput, options: [.sortedKeys])
print(String(data: fixtureData, encoding: .utf8)!)
"""
        swift = self.root / "fixture.swift"
        binary = self.root / "fixture"
        swift.write_text(library + harness)
        build = subprocess.run(
            [
                "/usr/bin/swiftc",
                "-framework",
                "ApplicationServices",
                "-framework",
                "AppKit",
                "-framework",
                "CoreGraphics",
                str(swift),
                "-o",
                str(binary),
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(build.returncode, 0, build.stderr)
        for scenario, checks, opens in (
            ("inspect", 1, 0),
            ("execute", 2, 1),
            ("conflict-first", 1, 0),
            ("conflict-final", 2, 0),
            ("receipt-drift", 1, 0),
            ("set-drift", 1, 0),
            ("app-drift", 1, 0),
            ("open-timeout", 2, 1),
        ):
            with self.subTest(scenario=scenario):
                self.destination.write_bytes(b"saved Set bytes")
                (self.app / "Contents/MacOS/Live").write_bytes(b"fixture executable")
                self.receipt = self.paused()
                self.digest = self.write_receipt(self.receipt)
                result = subprocess.run(
                    [str(binary), str(self.path), self.digest, scenario],
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                observed = json.loads(result.stdout)
                self.assertEqual(observed["process_checks"], checks, observed)
                self.assertEqual(observed["open_calls"], opens)
                report = observed["report"]
                expected = {"inspect": "ready", "execute": "reopened"}.get(
                    scenario, "stopped"
                )
                self.assertEqual(report["status"], expected, report)
                self.assertEqual(report["actions"]["save"], "not_attempted")
                self.assertEqual(report["actions"]["quit"], "not_attempted")
                if scenario == "open-timeout":
                    self.assertEqual(report["actions"]["open"], "outcome_unknown")
                    self.assertTrue(report["manual_inspection_required"])
                elif expected == "stopped":
                    self.assertEqual(report["actions"]["open"], "not_attempted")
                    self.assertFalse(report["manual_inspection_required"])

    def test_native_resume_guard_order_and_pause_boundary_have_no_save_replay(self):
        source = (Path(lifecycle.__file__).with_suffix(".swift")).read_text()
        resume = source[
            source.index("func runResumeLifecycle(") : source.index(
                "func stoppedResumeLifecycle("
            )
        ]
        self.assertEqual(resume.count("try lifecycleReceipt(options)"), 2)
        self.assertEqual(resume.count("try requirePausedProcessAbsent("), 2)
        self.assertLess(
            resume.index("if !options.execute { return report }"),
            resume.rindex("try lifecycleReceipt(options)"),
        )
        self.assertLess(
            resume.rindex("try requirePausedProcessAbsent("),
            resume.index("try reopenLifecycleSet("),
        )
        self.assertNotIn("try press(", resume)
        self.assertNotIn("activateExactTarget", resume)
        self.assertNotIn("saveAttempted =", resume)
        absent = source[
            source.index("func requirePausedProcessAbsent(") : source.index(
                "func runResumeLifecycle("
            )
        ]
        self.assertIn("kill(pid, 0)", absent)
        self.assertIn("errno == ESRCH", absent)
        self.assertIn("NSRunningApplication(processIdentifier: pid) == nil", absent)
        self.assertIn(".isEmpty", absent)
        pause = source[
            source.index('phase = "verify-exit"') : source.index(
                "func reopenLifecycleSet("
            )
        ]
        self.assertLess(
            pause.index("process.isTerminated && NSRunningApplication"),
            pause.index("if options.stopBeforeReopen"),
        )
        self.assertLess(
            pause.index('"status": "saved-and-quit"'),
            pause.index("return try reopenLifecycleSet("),
        )
        self.assertNotIn("NSWorkspace.shared.open", pause)


class LiveSetColdReopenTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / "Owned.als"
        self.source.write_bytes(b"saved fixture")
        self.app = self.root / "Ableton Live 12 Beta.app"
        self.app.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def test_preflight_invokes_shared_native_helper_with_exact_pins(self):
        def file_pin(path, data):
            return {
                "path": str(path),
                "sha256": hashlib.sha256(data).hexdigest(),
                "bytes": len(data),
                "device": "1",
                "inode": "2",
                "mtime_seconds": 1,
                "mtime_nanoseconds": 2,
                "ctime_seconds": 1,
                "ctime_nanoseconds": 3,
            }

        report = {
            "format": "codex-devtools-live-set-cold-reopen-v1",
            "status": "ready",
            "read_only": True,
            "app_path": str(self.app),
            "set_url": self.source.as_uri(),
            "target": {"pid": 77, "bundle_identifier": BUNDLE, "generation": 1234},
            "set_pin": file_pin(self.source, self.source.read_bytes()),
            "app": {
                "path": str(self.app),
                "bundle_identifier": BUNDLE,
                "info_file": file_pin(self.app / "Contents/Info.plist", b"plist"),
                "executable_file": file_pin(
                    self.app / "Contents/MacOS/Live", b"binary"
                ),
            },
            "edited": False,
            "save_evidence_used": False,
            "save_evidence": None,
            "transport": {
                "play": 0,
                "link": 0,
                "arrangement_record": 0,
                "session_record": 0,
            },
        }
        digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        with (
            patch(
                "codex_devtools.live_set_lifecycle.platform.system",
                return_value="Darwin",
            ),
            patch(
                "codex_devtools.live_set_lifecycle.subprocess.run",
                return_value=subprocess.CompletedProcess([], 0, json.dumps(report), ""),
            ) as run,
        ):
            result = run_cold_reopen(
                77,
                expected_bundle_id=BUNDLE,
                source_set=self.source,
                app_bundle=self.app,
                source_sha256=digest,
                expected_generation=1234,
                execute=False,
            )
        self.assertEqual(result["status"], "ready")
        command = run.call_args.args[0]
        self.assertEqual(
            command[1],
            str(Path(lifecycle.__file__).with_name("live_set_lifecycle.swift")),
        )
        self.assertIn("--cold-reopen", command)
        self.assertEqual(command[command.index("--expected-generation") + 1], "1234")
        self.assertNotIn("--execute", command)

    def test_execute_is_explicit_and_stopped_receipt_survives(self):
        report = {
            "format": "codex-devtools-live-set-cold-reopen-v1",
            "status": "stopped",
            "phase": "cold-reopen-quit",
            "manual_inspection_required": True,
        }
        digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        with (
            patch(
                "codex_devtools.live_set_lifecycle.platform.system",
                return_value="Darwin",
            ),
            patch(
                "codex_devtools.live_set_lifecycle.subprocess.run",
                return_value=subprocess.CompletedProcess([], 1, json.dumps(report), ""),
            ) as run,
        ):
            result = run_cold_reopen(
                77,
                expected_bundle_id=BUNDLE,
                source_set=self.source,
                app_bundle=self.app,
                source_sha256=digest,
                expected_generation=1234,
                execute=True,
            )
        self.assertEqual(result["status"], "stopped")
        self.assertIn("--execute", run.call_args.args[0])
        self.assertTrue(result["manual_inspection_required"])

    def test_reopened_receipt_rejects_wrong_identity_hash_and_transport(self):
        digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        pin = {
            "path": str(self.source),
            "sha256": digest,
            "bytes": self.source.stat().st_size,
            "device": str(self.source.stat().st_dev),
            "inode": str(self.source.stat().st_ino),
            "mtime_seconds": int(self.source.stat().st_mtime),
            "mtime_nanoseconds": self.source.stat().st_mtime_ns % 1_000_000_000,
            "ctime_seconds": int(self.source.stat().st_ctime),
            "ctime_nanoseconds": self.source.stat().st_ctime_ns % 1_000_000_000,
        }
        transport = {"play": 0, "link": 0, "arrangement_record": 0, "session_record": 0}
        base = {
            "format": "codex-devtools-live-set-cold-reopen-v1",
            "status": "reopened",
            "read_only": False,
            "app_path": str(self.app),
            "set_url": self.source.as_uri(),
            "target": {"pid": 77, "bundle_identifier": BUNDLE, "generation": 1234},
            "reopened_target": {
                "pid": 78,
                "bundle_identifier": BUNDLE,
                "generation": 1235,
            },
            "reopened_generation": 1235,
            "set_pin": pin,
            "edited": False,
            "save_evidence_used": False,
            "save_evidence": None,
            "actions": {
                "quit": "terminated",
                "open": "exact_same_path_window_observed",
            },
            "reopened_transport": transport,
        }

        def call(report):
            with (
                patch(
                    "codex_devtools.live_set_lifecycle.platform.system",
                    return_value="Darwin",
                ),
                patch(
                    "codex_devtools.live_set_lifecycle.subprocess.run",
                    return_value=subprocess.CompletedProcess(
                        [], 0, json.dumps(report), ""
                    ),
                ),
            ):
                return run_cold_reopen(
                    77,
                    expected_bundle_id=BUNDLE,
                    source_set=self.source,
                    app_bundle=self.app,
                    source_sha256=digest,
                    expected_generation=1234,
                    execute=True,
                )

        self.assertEqual(call(base)["status"], "reopened")
        for mutate in (
            lambda r: r["reopened_target"].update(pid=0),
            lambda r: r["target"].update(generation=1233),
            lambda r: r["reopened_target"].update(generation=1234),
            lambda r: r["set_pin"].update(sha256="0" * 64),
            lambda r: r["reopened_transport"].pop("link"),
        ):
            bad = json.loads(json.dumps(base))
            mutate(bad)
            with self.assertRaises(ValueError):
                call(bad)

    def test_requires_exact_hash_and_generation(self):
        with patch(
            "codex_devtools.live_set_lifecycle.platform.system", return_value="Darwin"
        ):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                run_cold_reopen(
                    77,
                    expected_bundle_id=BUNDLE,
                    source_set=self.source,
                    app_bundle=self.app,
                    source_sha256="bad",
                    expected_generation=1234,
                )
            with self.assertRaisesRegex(ValueError, "generation"):
                run_cold_reopen(
                    77,
                    expected_bundle_id=BUNDLE,
                    source_set=self.source,
                    app_bundle=self.app,
                    source_sha256="a" * 64,
                    expected_generation=0,
                )

    def test_real_cli_dispatches_cold_mode_and_rejects_mixed_modes(self):
        digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        report = {"format": "codex-devtools-live-set-cold-reopen-v1", "status": "ready"}
        output = io.StringIO()
        with (
            patch(
                "codex_devtools.live_set_lifecycle.run_cold_reopen", return_value=report
            ) as route,
            redirect_stdout(output),
        ):
            status = main(
                [
                    "ax",
                    "live-set-lifecycle",
                    "--cold-reopen",
                    "--pid",
                    "77",
                    "--expected-bundle-id",
                    BUNDLE,
                    "--source-set",
                    str(self.source),
                    "--source-sha256",
                    digest,
                    "--expected-generation",
                    "1234",
                    "--app",
                    str(self.app),
                ]
            )
        self.assertEqual(status, 0)
        route.assert_called_once()
        self.assertEqual(json.loads(output.getvalue()), report)
        with redirect_stderr(io.StringIO()):
            self.assertEqual(
                main(
                    [
                        "ax",
                        "live-set-lifecycle",
                        "--cold-reopen",
                        "--pid",
                        "77",
                        "--expected-bundle-id",
                        BUNDLE,
                        "--source-set",
                        str(self.source),
                        "--source-sha256",
                        digest,
                        "--expected-generation",
                        "1234",
                        "--app",
                        str(self.app),
                        "--destination-set",
                        str(self.root / "copy.als"),
                    ]
                ),
                2,
            )

    @unittest.skipUnless(
        sys.platform == "darwin" and shutil.which("swiftc"),
        "offline Swift driver requires macOS Swift",
    )
    def test_swift_effect_sequence_stops_at_each_failed_boundary(self):
        swift = Path(lifecycle.__file__).with_suffix(".swift").read_text()
        start = swift.index("func coldReopenEffectSequence<Receipt>")
        brace = swift.index("{", start)
        depth, end = 0, brace
        while end < len(swift):
            if swift[end] == "{":
                depth += 1
            elif swift[end] == "}":
                depth -= 1
                if depth == 0:
                    end += 1
                    break
            end += 1
        function = swift[start:end]
        driver = (
            """import Foundation
enum Fault: Error { case injected }
"""
            + function
            + """
func run(_ failure: String?) throws -> [String] {
  var events: [String] = []
  do {
    _ = try coldReopenEffectSequence(preQuit: { events.append("preQuit"); if failure == "preQuit" { throw Fault.injected } },
      quit: { events.append("quit"); if failure == "quit" { throw Fault.injected } },
      verifyExit: { events.append("exit"); if failure == "exit" { throw Fault.injected } },
      open: { events.append("open"); if failure == "open" { throw Fault.injected }; return "receipt" },
      verifyOpen: { _ in events.append("verify"); if failure == "verify" { throw Fault.injected } })
  } catch { if failure == nil { throw error } }
  return events
}
let cases: [(String?, [String])] = [(nil,["preQuit","quit","exit","open","verify"]),("preQuit",["preQuit"]),("quit",["preQuit","quit"]),("exit",["preQuit","quit","exit"]),("open",["preQuit","quit","exit","open"]),("verify",["preQuit","quit","exit","open","verify"])]
for (failure, expected) in cases { if try run(failure) != expected { fatalError("action sequence crossed a failed boundary") } }
"""
        )
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "cold-sequence.swift"
            binary = Path(directory) / "cold-sequence"
            source.write_text(driver)
            subprocess.run(
                ["swiftc", str(source), "-o", str(binary)],
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
            subprocess.run(
                [str(binary)], check=True, capture_output=True, text=True, timeout=10
            )

    @unittest.skipUnless(
        sys.platform == "darwin" and shutil.which("swiftc"),
        "offline Swift driver requires macOS Swift",
    )
    def test_swift_bounded_cold_quit_observer_is_injectable(self):
        swift = Path(lifecycle.__file__).with_suffix(".swift").read_text()

        def extract(signature):
            begin = swift.index(signature)
            brace = swift.index("{", begin)
            depth, cursor = 0, brace
            while cursor < len(swift):
                if swift[cursor] == "{":
                    depth += 1
                elif swift[cursor] == "}":
                    depth -= 1
                    if depth == 0:
                        return swift[begin : cursor + 1]
                cursor += 1
            raise AssertionError(f"unterminated Swift helper {signature}")

        snippets = "\n".join(
            extract(signature)
            for signature in (
                "struct LifecycleFailure",
                "enum ColdQuitProcessState",
                "func coldQuitProbeDiagnostic",
                "func coldQuitProcessObservation",
                "enum ColdQuitWindowState",
                "struct ColdQuitWindowScan",
                "enum ColdQuitAttributeState",
                "enum ColdQuitObservationResult",
                "func isRetryableColdQuitAXError",
                "func coldQuitWindowState(role:",
                "func coldQuitDialogSubroleIsBlocking",
                "func observeColdQuitWindow",
                "func scanColdQuitWindows<",
                "func observeColdQuitUntilExit",
                "func coldReopenEffectSequence<Receipt>",
            )
        )
        driver = (
            """import ApplicationServices
import Darwin
import Foundation
var phase = "offline-quit-observer"
"""
            + snippets
            + """
func observe(
  _ processes: [ColdQuitProcessState],
  _ scans: [[ColdQuitWindowState]],
  deadline: Double = 0.15,
  scanDelay: Double = 0
) throws -> (ColdQuitObservationResult, Int, Int, Double) {
  var clock = 0.0
  var processIndex = 0
  var scanIndex = 0
  let result = try observeColdQuitUntilExit(deadline: deadline, processState: {
    let state = processIndex < processes.count ? processes[processIndex] : (processes.last ?? .running("default exact live"))
    processIndex += 1
    if case .exited = state, scanDelay > 0 { clock += scanDelay }
    return state
  }, windows: {
    let states = scanIndex < scans.count ? scans[scanIndex] : []
    scanIndex += 1
    clock += scanDelay
    return ColdQuitWindowScan(states: states, complete: true)
  }, now: { clock }, wait: { clock += $0 })
  return (result, processIndex, scanIndex, clock)
}
func mustFail(_ body: () throws -> Void, _ fragment: String) throws {
  do { try body(); fatalError("observer unexpectedly succeeded") }
  catch let failure as LifecycleFailure {
    if !failure.message.contains(fragment) { fatalError("wrong failure: \\(failure.message)") }
  }
}
for scan in [
  [ColdQuitWindowState.blocker, .failed("cannot read later window")],
  [.transient(.cannotComplete), .blocker],
  [.failed("cannot read first window"), .blocker]
] {
  let (result, polls, scans, _) = try observe([.running("exact live")], [scan])
  if result != .blockerObserved || polls != 1 || scans != 1 { fatalError("known blocker lost in mixed scan") }
}
if !isRetryableColdQuitAXError(.cannotComplete) || !isRetryableColdQuitAXError(.invalidUIElement) || isRetryableColdQuitAXError(.attributeUnsupported) || isRetryableColdQuitAXError(.apiDisabled) { fatalError("retryable AX error classification mismatch") }
if !coldQuitDialogSubroleIsBlocking("AXDialog") || !coldQuitDialogSubroleIsBlocking("AXSheet") || !coldQuitDialogSubroleIsBlocking("AXAlert") || !coldQuitDialogSubroleIsBlocking("AXSystemDialog") || coldQuitDialogSubroleIsBlocking("AXStandardWindow") || coldQuitDialogSubroleIsBlocking(nil) { fatalError("dialog subrole classification mismatch") }
func value(_ value: CFTypeRef) -> ColdQuitAttributeState { .value(value) }
let normalRole=value("AXWindow" as CFString), none=ColdQuitAttributeState.noValue
let alert=coldQuitWindowState(role:value("AXAlert" as CFString),identifier:.failed("other read"),modal:none,subrole:none)
if alert != .blocker { fatalError("AXAlert role did not dominate read failure") }
let modalPrompt=coldQuitWindowState(role:normalRole,identifier:none,modal:value(kCFBooleanTrue),subrole:none)
let subrolePrompt=coldQuitWindowState(role:normalRole,identifier:none,modal:none,subrole:value("AXSystemDialog" as CFString))
if modalPrompt != .blocker || subrolePrompt != .blocker { fatalError("modal or system-dialog subrole was not blocked") }
if coldQuitWindowState(role:normalRole,identifier:value(NSNumber(value:1)),modal:none,subrole:none) != .failed("AXIdentifier is not a string") || coldQuitWindowState(role:normalRole,identifier:none,modal:value(NSNumber(value:1)),subrole:none) != .failed("AXModal state is not boolean") || coldQuitWindowState(role:normalRole,identifier:none,modal:none,subrole:value(NSNumber(value:1))) != .failed("AXSubrole is not a string") || coldQuitWindowState(role:none,identifier:none,modal:none,subrole:none) != .failed("AXRole has no value") { fatalError("malformed or missing AX attribute was not rejected") }
if coldQuitWindowState(role:value("AXOther" as CFString),identifier:none,modal:none,subrole:none) != .failed("unrecognized AXRole: AXOther") { fatalError("unknown role was accepted") }
if coldQuitWindowState(role:normalRole,identifier:.transient(.cannotComplete),modal:none,subrole:none) != .transient(.cannotComplete) { fatalError("typed transient attribute was not preserved") }
var reads: [String] = []
let promptRead = observeColdQuitWindow(deadline:1,now:{0},read:{ name in reads.append(name); return name == (kAXRoleAttribute as String) ? value("AXAlert" as CFString) : .failed("must not read sibling") })
if promptRead != .blocker || reads != [kAXRoleAttribute as String] { fatalError("known alert did not stop attribute reads immediately") }
let exitedProbe = coldQuitProcessObservation(instanceTerminated:true,pidProbeResult:-1,pidProbeErrno:ESRCH,lookupPresent:false,lookupTerminated:nil,exactPinMatches:false,liveProcessCount:0,soleWorkspacePIDMatches:false)
if case .exited = exitedProbe {} else { fatalError("positive exact process exit was not recognized") }
let staleLookup = coldQuitProcessObservation(instanceTerminated:true,pidProbeResult:-1,pidProbeErrno:ESRCH,lookupPresent:true,lookupTerminated:true,exactPinMatches:true,liveProcessCount:1,soleWorkspacePIDMatches:true)
if case .pending = staleLookup {} else { fatalError("stale exact app lookup did not remain pending") }
let livePinned = coldQuitProcessObservation(instanceTerminated:true,pidProbeResult:0,pidProbeErrno:0,lookupPresent:true,lookupTerminated:false,exactPinMatches:true,liveProcessCount:1,soleWorkspacePIDMatches:true)
if case .pendingLive = livePinned {} else { fatalError("terminating exact live PID lookup was not retained for prompt scan") }
let normalLive = coldQuitProcessObservation(instanceTerminated:false,pidProbeResult:0,pidProbeErrno:0,lookupPresent:true,lookupTerminated:false,exactPinMatches:true,liveProcessCount:1,soleWorkspacePIDMatches:true)
if case .running = normalLive {} else { fatalError("exact live PID lookup was not retained for prompt scan") }
let terminatingLookup = coldQuitProcessObservation(instanceTerminated:true,pidProbeResult:0,pidProbeErrno:0,lookupPresent:true,lookupTerminated:true,exactPinMatches:true,liveProcessCount:1,soleWorkspacePIDMatches:true)
if case .pending = terminatingLookup {} else { fatalError("terminating exact app lookup should remain pending without AX") }
for probe in [
  coldQuitProcessObservation(instanceTerminated:true,pidProbeResult:0,pidProbeErrno:0,lookupPresent:false,lookupTerminated:nil,exactPinMatches:false,liveProcessCount:0,soleWorkspacePIDMatches:false),
  coldQuitProcessObservation(instanceTerminated:true,pidProbeResult:-1,pidProbeErrno:EPERM,lookupPresent:false,lookupTerminated:nil,exactPinMatches:false,liveProcessCount:0,soleWorkspacePIDMatches:false),
  coldQuitProcessObservation(instanceTerminated:true,pidProbeResult:-1,pidProbeErrno:ESRCH,lookupPresent:true,lookupTerminated:true,exactPinMatches:false,liveProcessCount:1,soleWorkspacePIDMatches:false),
  coldQuitProcessObservation(instanceTerminated:true,pidProbeResult:-1,pidProbeErrno:ESRCH,lookupPresent:true,lookupTerminated:nil,exactPinMatches:true,liveProcessCount:1,soleWorkspacePIDMatches:true),
  coldQuitProcessObservation(instanceTerminated:false,pidProbeResult:-1,pidProbeErrno:ESRCH,lookupPresent:true,lookupTerminated:false,exactPinMatches:true,liveProcessCount:1,soleWorkspacePIDMatches:true),
  coldQuitProcessObservation(instanceTerminated:true,pidProbeResult:-1,pidProbeErrno:ESRCH,lookupPresent:true,lookupTerminated:true,exactPinMatches:true,liveProcessCount:1,soleWorkspacePIDMatches:false),
  coldQuitProcessObservation(instanceTerminated:true,pidProbeResult:-1,pidProbeErrno:ESRCH,lookupPresent:true,lookupTerminated:true,exactPinMatches:true,liveProcessCount:2,soleWorkspacePIDMatches:false)
] {
  if case .ambiguous(let message) = probe {
    if !message.contains("killResult=") || !message.contains("errno=") || !message.contains("appLookup=") || !message.contains("exactPin=") || !message.contains("liveProcessCount=") || !message.contains("soleWorkspacePIDMatches=") { fatalError("ambiguous probe omitted diagnostics") }
  } else { fatalError("uncertain, mismatched or competing process was accepted") }
}
let (transientExit, transientPolls, transientScans, _) = try observe([.running("exact live"), .exited], [[.transient(.cannotComplete)]])
if transientExit != .exited || transientPolls != 2 || transientScans != 1 { fatalError("transient observation did not re-poll to confirmed exit") }
let (emptyExit, emptyPolls, emptyScans, _) = try observe([.running("exact live"), .exited], [[]])
if emptyExit != .exited || emptyPolls != 2 || emptyScans != 1 { fatalError("empty window list was treated as process exit") }
let (staleLookupExit, stalePolls, staleScans, _) = try observe([staleLookup, exitedProbe], [[]])
if staleLookupExit != .exited || stalePolls != 2 || staleScans != 0 { fatalError("ESRCH with stale exact lookup should re-poll without AX") }
let (terminatingLookupExit, terminatingPolls, terminatingScans, _) = try observe([terminatingLookup, exitedProbe], [[]])
if terminatingLookupExit != .exited || terminatingPolls != 2 || terminatingScans != 0 { fatalError("kill=0 with terminated exact lookup should re-poll without AX") }
let (pendingLiveExit, pendingLivePolls, pendingLiveScans, _) = try observe([livePinned, exitedProbe], [[.clear]])
if pendingLiveExit != .exited || pendingLivePolls != 2 || pendingLiveScans != 1 { fatalError("exact live lookup during termination did not retain window scan") }
let (promptDuringPendingLive, _, promptScans, _) = try observe([livePinned], [[.blocker]])
if promptDuringPendingLive != .blockerObserved || promptScans != 1 { fatalError("live exact process did not scan prompt during pending-live state") }
var reappearanceClock = 0.0
var reappearancePolls = 0
var reappearanceWindowReads = 0
try mustFail({
  _ = try observeColdQuitUntilExit(deadline:0.2,processState:{
    defer { reappearancePolls += 1 }
    return reappearancePolls == 0 ? staleLookup : livePinned
  },windows:{reappearanceWindowReads += 1;return ColdQuitWindowScan(states:[.blocker],complete:true)},now:{reappearanceClock},wait:{reappearanceClock += $0})
},"PID probe returned present after prior ESRCH")
if reappearancePolls != 2 || reappearanceWindowReads != 0 { fatalError("PID reappearance after ESRCH was not stopped before AX") }
var terminatedReappearancePolls = 0
var terminatedReappearanceWindowReads = 0
try mustFail({
  _ = try observeColdQuitUntilExit(deadline:0.2,processState:{
    defer { terminatedReappearancePolls += 1 }
    return [staleLookup, terminatingLookup, exitedProbe][min(terminatedReappearancePolls, 2)]
  },windows:{terminatedReappearanceWindowReads += 1;return ColdQuitWindowScan(states:[.blocker],complete:true)},now:{0},wait:{_ in})
},"current probe:")
if terminatedReappearancePolls != 2 || terminatedReappearanceWindowReads != 0 { fatalError("terminated lookup after ESRCH was not stopped before AX") }
try mustFail({ _ = try observe([staleLookup], [], deadline: 0.1) }, "last pending probe: originalTerminated=true")
try mustFail({ _ = try observe([livePinned], [], deadline: 0.1) }, "last pending probe: originalTerminated=true")
try mustFail({ _ = try observe([.ambiguous("changed PID/process pin")], []) }, "changed PID/process pin")
try mustFail({ _ = try observe([.running("exact live")], [[.failed("unsupported AX role")]]) }, "unsupported AX role")
try mustFail({ _ = try observe([.running("exact live")], [[]], deadline: 0.1) }, "deadline")
try mustFail({ _ = try observe([.exited], [], deadline: 0.1, scanDelay: 0.11) }, "after deadline")
let (lateBlocker, _, _, _) = try observe([.running("exact live")], [[.clear, .blocker]], deadline: 0.1, scanDelay: 0.11)
if lateBlocker != .blockerObserved { fatalError("late blocker was lost to elapsed deadline") }
var scanClock = 0.0
let boundedScan = scanColdQuitWindows([0, 1, 2], deadline: 0.1, now: { scanClock }, inspect: { item in
  if item == 0 { scanClock = 0.11; return .clear }
  return .blocker
})
if boundedScan.complete || boundedScan.states.count != 1 { fatalError("window scan continued after deadline") }
var scanWithLateBlockerClock = 0.0
let lateRead = scanColdQuitWindows([0], deadline: 0.1, now: { scanWithLateBlockerClock }, inspect: { _ in
  scanWithLateBlockerClock = 0.11
  return .blocker
})
if lateRead.complete || lateRead.states.first != .blocker { fatalError("slow blocking read was discarded") }
var sequenceEvents: [String] = []
func sequence(_ processState: ColdQuitProcessState, _ scan: [ColdQuitWindowState], pinsStable: Bool) throws -> [String] {
  sequenceEvents = []
  _ = try coldReopenEffectSequence(preQuit:{sequenceEvents.append("preQuit")},quit:{sequenceEvents.append("quit")},verifyExit:{
    sequenceEvents.append("verifyExit")
    let result = try observe([processState],[scan])
    if result.0 != .exited { throw LifecycleFailure(phase:phase,message:"blocker stopped observer") }
    sequenceEvents.append("pinChecks")
    if !pinsStable { throw LifecycleFailure(phase:phase,message:"Set or app pins changed") }
  },open:{sequenceEvents.append("open"); return "opened"},verifyOpen:{_ in sequenceEvents.append("verifyOpen")})
  return sequenceEvents
}
try mustFail({ _ = try sequence(.running("exact live"),[.blocker],pinsStable:true) },"blocker stopped observer")
if sequenceEvents.contains("open") { fatalError("blocker allowed Open") }
try mustFail({ _ = try sequence(.ambiguous("changed process"),[],pinsStable:true) },"changed process")
if sequenceEvents.contains("open") { fatalError("ambiguous exit allowed Open") }
try mustFail({ _ = try sequence(staleLookup,[],pinsStable:true) },"last pending probe")
if sequenceEvents.filter({ $0 == "quit" }).count != 1 || sequenceEvents.contains("open") { fatalError("pending exit retried Quit or allowed Open") }
try mustFail({ _ = try sequence(livePinned,[],pinsStable:true) },"last pending probe")
if sequenceEvents.filter({ $0 == "quit" }).count != 1 || sequenceEvents.contains("open") { fatalError("pending-live exit retried Quit or allowed Open") }
try mustFail({ _ = try sequence(.exited,[],pinsStable:false) },"Set or app pins changed")
if sequenceEvents.contains("open") { fatalError("changed Set/app pin allowed Open") }
if try sequence(.exited,[],pinsStable:true) != ["preQuit","quit","verifyExit","pinChecks","open","verifyOpen"] { fatalError("successful cold sequence did not dispatch each boundary once") }
"""
        )
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "cold-quit-observer.swift"
            binary = Path(directory) / "cold-quit-observer"
            source.write_text(driver)
            subprocess.run(
                ["swiftc", str(source), "-o", str(binary)],
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
            subprocess.run(
                [str(binary)], check=True, capture_output=True, text=True, timeout=10
            )

    @unittest.skipUnless(
        sys.platform == "darwin" and shutil.which("swiftc"),
        "offline Swift driver requires macOS Swift",
    )
    def test_swift_save_evidence_and_typed_ax_reader_are_injectable_offline(self):
        swift = Path(lifecycle.__file__).with_suffix(".swift").read_text()

        def extract(signature):
            begin = swift.index(signature)
            brace = swift.index("{", begin)
            depth, cursor = 0, brace
            while cursor < len(swift):
                if swift[cursor] == "{":
                    depth += 1
                elif swift[cursor] == "}":
                    depth -= 1
                    if depth == 0:
                        return swift[begin : cursor + 1]
                cursor += 1
            raise AssertionError(f"unterminated Swift helper {signature}")

        snippets = "\n".join(
            extract(signature)
            for signature in (
                "enum ColdEditedState",
                "func coldEditedState(error:",
                "func coldEditedAllowsQuit",
                "func strictReceiptInteger",
                "func strictReceiptBoolean",
                "func validReceiptSHA256",
                "func exactReceiptKeys",
                "func canonicalGenerationText",
                "func validateJointSaveCapture",
                "func validateJointRawEdited",
                "func validateJointSaveProvenance",
                "func validateColdSaveEvidence",
            )
        )
        driver = (
            """
import ApplicationServices
import CryptoKit
import Foundation
struct LifecycleFailure: Error { let phase: String; let message: String }
var phase = "offline-test"
func require(_ condition: @autoclosure () -> Bool, _ message: String) throws { if !condition() { throw LifecycleFailure(phase: phase, message: message) } }
func processGenerationValue(_ date: Date) -> Int64? { Int64((date.timeIntervalSince1970 * 1_000_000).rounded(.towardZero)) }
func readPinnedJSONReceipt(_ path: String, expectedSHA256: String, expectedBytes: Int? = nil) throws -> [String: Any] {
 let data = try Data(contentsOf: URL(fileURLWithPath:path)); let digest = SHA256.hash(data:data).map { String(format:"%02x",$0) }.joined()
 try require(data.count > 0 && data.count <= 65536 && (expectedBytes == nil || expectedBytes == data.count), "receipt size mismatch")
 try require(digest == expectedSHA256, "digest mismatch")
 return try JSONSerialization.jsonObject(with:data) as! [String:Any]
}
struct Options { let coldSaveIntent:String?; let coldSaveIntentSHA256:String?; let coldSaveResult:String?; let coldSaveResultSHA256:String?; let confirmNoEditsSinceSave:Bool; let pid:Int32; let expectedGeneration:Int64? }
"""
            + snippets
            + """
let clean = try coldEditedState(error:.success,value:kCFBooleanFalse)
let dirty = try coldEditedState(error:.success,value:kCFBooleanTrue)
let noValue = try coldEditedState(error:.noValue,value:nil)
let unsupported = try coldEditedState(error:.attributeUnsupported,value:nil)
let successNil = try coldEditedState(error:.success,value:nil)
let malformed = try coldEditedState(error:.success,value:NSNumber(value:1))
if clean != .clean || dirty != .edited || noValue != .noValue || unsupported != .unsupported || successNil != .successNil || malformed != .malformed { fatalError("AX Edited state mapping mismatch") }
if !coldEditedAllowsQuit(clean,verifiedSave:false) || !coldEditedAllowsQuit(clean,verifiedSave:true) || coldEditedAllowsQuit(dirty,verifiedSave:true) || !coldEditedAllowsQuit(noValue,verifiedSave:true) || !coldEditedAllowsQuit(unsupported,verifiedSave:true) || coldEditedAllowsQuit(noValue,verifiedSave:false) || coldEditedAllowsQuit(unsupported,verifiedSave:false) || coldEditedAllowsQuit(successNil,verifiedSave:true) || coldEditedAllowsQuit(malformed,verifiedSave:true) { fatalError("AX Edited quit policy mismatch") }
do { _ = try coldEditedState(error:.cannotComplete,value:nil); fatalError("AX error was accepted") } catch is LifecycleFailure { }
let f=ISO8601DateFormatter(); f.formatOptions=[.withInternetDateTime,.withFractionalSeconds]
let date=f.date(from:"2026-12-19T16:51:12.829Z")!
let defaultExpected:Int64=1797699072829422
if processGenerationValue(date)! / 1000 != defaultExpected / 1000 { fatalError("millisecond intent generation comparison mismatch") }
let o=CommandLine.arguments
let joint = o.count > 7 && o[7] == "joint"
let expected = joint ? Int64(o[8])! : defaultExpected
let pid = joint ? Int32(o[9])! : Int32(97733)
let bytes = joint ? Int64(o[10])! : Int64(67820)
let opts=Options(coldSaveIntent:o[1],coldSaveIntentSHA256:o[2],coldSaveResult:o[3],coldSaveResultSHA256:o[4],confirmNoEditsSinceSave:!o.contains("no-attestation"),pid:pid,expectedGeneration:expected)
let current:[String:Any] = ["sha256":o[5],"bytes":bytes]
let expectRejected = o.contains("reject")
do {
  if try validateColdSaveEvidence(opts,source:URL(fileURLWithPath:o[6]),currentPin:current) != true { fatalError("valid paired Save evidence rejected") }
  if expectRejected { fatalError("invalid Save evidence accepted") }
} catch let failure as LifecycleFailure {
  if !expectRejected { throw failure }
  print(failure.message)
}
func rejects(_ candidate: Options, _ pin: [String:Any]) throws {
  do { _ = try validateColdSaveEvidence(candidate,source:URL(fileURLWithPath:o[6]),currentPin:pin); fatalError("invalid Save evidence accepted") }
  catch is LifecycleFailure { }
}
try rejects(Options(coldSaveIntent:o[1],coldSaveIntentSHA256:o[2],coldSaveResult:o[3],coldSaveResultSHA256:o[4],confirmNoEditsSinceSave:true,pid:pid + 1,expectedGeneration:expected),current)
try rejects(Options(coldSaveIntent:o[1],coldSaveIntentSHA256:o[2],coldSaveResult:o[3],coldSaveResultSHA256:o[4],confirmNoEditsSinceSave:true,pid:pid,expectedGeneration:expected + 1000),current)
try rejects(Options(coldSaveIntent:o[1],coldSaveIntentSHA256:o[2],coldSaveResult:o[3],coldSaveResultSHA256:o[4],confirmNoEditsSinceSave:false,pid:pid,expectedGeneration:expected),current)
try rejects(opts,["sha256":String(repeating:"0",count:64),"bytes":67820])
"""
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source_path = str(root / "Owned.als")
            before = "5e69e3b586cac8b3b5be6a07475038952651ccc7d7d25609b17f6d0e9468ecc3"
            after = "46715149c2ae184246ba19bf9e112cb5e6cad97f5cf7f602f1bbd348f1a747a6"
            intent = {
                "action": "one standard Command-S to exact active Row7; no Save As, reload, or close",
                "ax_sha256": "a" * 64,
                "backup_path": str(root / "backup.als"),
                "backup_sha256": before,
                "format": "row7-single-normal-save/v1",
                "generation": "2026-12-19T16:51:12.829Z",
                "notification_sha256": "b" * 64,
                "pid": 97733,
                "sdk_sha256": "c" * 64,
                "set_path": source_path,
                "set_sha256_before": before,
                "status": "dispatching_no_retry_if_uncertain",
                "transport_sha256": "d" * 64,
            }
            intent_bytes = json.dumps(intent, separators=(",", ":")).encode()
            intent_sha = hashlib.sha256(intent_bytes).hexdigest()
            result = {
                "backup_path": intent["backup_path"],
                "backup_sha256": before,
                "bytes_after": 67820,
                "format": "row7-single-normal-save/v1",
                "hash_changed": True,
                "intent_sha256": intent_sha,
                "interpretation": "one guarded Command-S was posted to the exact active Set; archive changes or unchanged bytes require offline content comparison; do not retry",
                "recorded_at_utc": "2026-12-19T21:03:59.243Z",
                "set_path": source_path,
                "set_sha256_after": after,
                "set_sha256_before": before,
                "status": "command_dispatched",
            }
            result_bytes = json.dumps(result, separators=(",", ":")).encode()
            intent_path, result_path = root / "intent.json", root / "result.json"
            intent_path.write_bytes(intent_bytes)
            result_path.write_bytes(result_bytes)
            driver_path, binary = root / "fallback.swift", root / "fallback"
            driver_path.write_text(driver)
            subprocess.run(
                ["swiftc", str(driver_path), "-o", str(binary)],
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
            subprocess.run(
                [
                    str(binary),
                    str(intent_path),
                    intent_sha,
                    str(result_path),
                    hashlib.sha256(result_bytes).hexdigest(),
                    after,
                    source_path,
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=10,
            )

            def run_pair(expect_rejected=False):
                return subprocess.run(
                    [
                        str(binary),
                        str(intent_path),
                        intent_sha,
                        str(result_path),
                        hashlib.sha256(result_bytes).hexdigest(),
                        after,
                        source_path,
                        *(["reject"] if expect_rejected else []),
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )

            result["format"] = "tr41-row7-normal-save-once/v1"
            result_bytes = json.dumps(result, separators=(",", ":")).encode()
            result_path.write_bytes(result_bytes)
            rejected_pair = run_pair(expect_rejected=True)
            self.assertIn("normal Save evidence format mismatch", rejected_pair.stdout)
            intent["format"] = "tr41-row7-normal-save-once/v1"
            intent_bytes = json.dumps(intent, separators=(",", ":")).encode()
            intent_path.write_bytes(intent_bytes)
            intent_sha = hashlib.sha256(intent_bytes).hexdigest()
            result["format"] = "tr41-row7-normal-save-once/v1"
            result["intent_sha256"] = intent_sha
            result_bytes = json.dumps(result, separators=(",", ":")).encode()
            result_path.write_bytes(result_bytes)
            subprocess.run(
                [
                    str(binary),
                    str(intent_path),
                    intent_sha,
                    str(result_path),
                    hashlib.sha256(result_bytes).hexdigest(),
                    after,
                    source_path,
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=10,
            )
            result["format"] = "row7-single-normal-save/v1"
            result_bytes = json.dumps(result, separators=(",", ":")).encode()
            result_path.write_bytes(result_bytes)
            mixed_pair = run_pair(expect_rejected=True)
            self.assertIn("normal Save evidence format mismatch", mixed_pair.stdout)
            intent["format"] = "forged-row7-save/v1"
            result["format"] = "forged-row7-save/v1"
            intent_bytes = json.dumps(intent, separators=(",", ":")).encode()
            intent_path.write_bytes(intent_bytes)
            intent_sha = hashlib.sha256(intent_bytes).hexdigest()
            result["intent_sha256"] = intent_sha
            result_bytes = json.dumps(result, separators=(",", ":")).encode()
            result_path.write_bytes(result_bytes)
            forged_pair = run_pair(expect_rejected=True)
            self.assertIn("normal Save evidence format mismatch", forged_pair.stdout)

            joint_root = root / "joint"
            capture = joint_root / "capture"
            joint_root.mkdir()
            capture.mkdir()
            joint_source = str(joint_root / "Row7.als")
            joint_generation = 1797742214808619
            joint_generation_text = "2026-12-20T04:50:14.809Z"
            joint_before = "3" * 64
            joint_after = "9" * 64
            stage_sha = "f" * 64
            ax_payload = b'{"synthetic":"capture member only"}'
            ax_after = capture / "ax-after.json"
            ax_after.write_bytes(ax_payload)
            transport = {
                "action": "inspect",
                "actions": {},
                "clock_id": "devtools.macos.dispatch-time.uptime-ns/v1",
                "format": "codex-devtools-live-transport-receipt-v1",
                "guarded_action_eligible": True,
                "manual_inspection_required": False,
                "phase": "complete",
                "read_only": True,
                "set_url": Path(joint_source).as_uri(),
                "set_window_title": "Markov Row7 Disconnected",
                "status": "observed",
                "target": {
                    "bundle_identifier": "com.ableton.live",
                    "pid": 51733,
                    "process_name": "Live",
                },
                "transport": {
                    "arrangement_record": 0,
                    "link": 0,
                    "play": 0,
                    "session_record": 0,
                },
            }
            transport_path = capture / "transport-after.json"
            transport_bytes = json.dumps(transport, separators=(",", ":")).encode()
            transport_path.write_bytes(transport_bytes)
            transport_sha = hashlib.sha256(transport_bytes).hexdigest()
            manifest = {
                "format": "codex-devtools-live-document-capture-v1",
                "status": "captured",
                "read_only": True,
                "pid": 51733,
                "process_generation": joint_generation,
                "launch_date": joint_generation_text,
                "set_path": joint_source,
                "set_sha256": joint_before,
                "bundle_path": "/Applications/Ableton Live 12 Beta.app",
                "executable_path": "/Applications/Ableton Live 12 Beta.app/Contents/MacOS/Live",
                "window_id": 7386,
                "window_title": "Markov Row7 Disconnected",
                "focus_comparison": {
                    "selected_window": {
                        "index": 1,
                        "title": "Markov Row7 Disconnected",
                    },
                    "app_focused_window": {
                        "state": "present",
                        "relation_to_selected_window": "equal",
                    },
                    "focused_ui_element_ax_window": {
                        "state": "present",
                        "relation_to_selected_window": "equal",
                    },
                },
                "after_observation_interval": {
                    "ax_end_utc": "2026-12-20T10:39:20.078096+00:00",
                },
                "members": {
                    "ax-after.json": {
                        "bytes": len(ax_payload),
                        "path": "ax-after.json",
                        "sha256": hashlib.sha256(ax_payload).hexdigest(),
                    },
                    "transport-after.json": {
                        "bytes": len(transport_bytes),
                        "path": "transport-after.json",
                        "sha256": transport_sha,
                    },
                },
            }
            manifest_path = capture / "manifest.json"
            manifest_bytes = json.dumps(manifest, separators=(",", ":")).encode()
            manifest_path.write_bytes(manifest_bytes)
            raw_path = joint_root / "save-raw-ax-edited.json"
            raw_pre = {
                "attribute": "kAXEditedAttribute",
                "ax_error": -25205,
                "ax_error_name": "kAXErrorAttributeUnsupported",
                "boolean_value": None,
                "bundle_id": "com.ableton.live",
                "cf_type_id": None,
                "format": "row7-raw-ax-edited/v1",
                "frontmost_pid": 51733,
                "generation_microseconds": joint_generation,
                "pid": 51733,
                "recorded_at_utc": "2026-12-20T10:39:50.402Z",
                "set_path": joint_source,
                "set_sha256": joint_before,
                "set_url": Path(joint_source).as_uri(),
                "status": "observed",
            }
            raw_bytes = json.dumps(raw_pre, separators=(",", ":")).encode()
            raw_path.write_bytes(raw_bytes)
            raw_sha = hashlib.sha256(raw_bytes).hexdigest()
            joint_intent = {
                "action": "one standard Command-S to the exact active focused Row7 Set; no Save As, reload, or close",
                "ax_sha256": manifest["members"]["ax-after.json"]["sha256"],
                "backup_path": str(joint_root / "unused-backup.als"),
                "backup_sha256": joint_before,
                "format": "row7-single-normal-save/v1",
                "generation": joint_generation_text,
                "generation_microseconds": joint_generation,
                "main_capture_manifest_path": str(manifest_path),
                "main_capture_manifest_sha256": hashlib.sha256(
                    manifest_bytes
                ).hexdigest(),
                "no_edits_since_save_attestation": "not applicable before dispatch; no host actions after this dispatch are authorized pending review",
                "pid": 51733,
                "raw_ax_edited_path": str(raw_path),
                "raw_ax_edited_sha256": raw_sha,
                "set_path": joint_source,
                "set_sha256_before": joint_before,
                "stage_path": str(joint_root / "unused-stage.amxd"),
                "stage_sha256": stage_sha,
                "status": "dispatching_no_retry_if_uncertain",
                "transport_sha256": transport_sha,
            }
            joint_intent_path = joint_root / "save-intent.json"
            joint_result_path = joint_root / "save-result.json"

            def write_joint_pair(result_format="row7-single-normal-save/v1"):
                intent_blob = json.dumps(joint_intent, separators=(",", ":")).encode()
                joint_intent_path.write_bytes(intent_blob)
                intent_digest = hashlib.sha256(intent_blob).hexdigest()
                joint_result = {
                    "backup_path": joint_intent["backup_path"],
                    "backup_sha256": joint_before,
                    "bytes_after": 95047,
                    "format": result_format,
                    "hash_changed": True,
                    "intent_sha256": intent_digest,
                    "interpretation": "one guarded Command-S was posted to the exact active Set; this records dispatch, not completed Save; compare the saved archive and do not retry",
                    "post_dispatch_windows": [
                        {
                            "modal": False,
                            "role": "AXWindow",
                            "subrole": "AXDialog",
                            "title": "Window",
                        },
                        {
                            "modal": False,
                            "role": "AXWindow",
                            "subrole": "AXStandardWindow",
                            "title": "Markov Row7 Disconnected",
                        },
                    ],
                    "post_save_raw_ax_edited": {
                        "attribute": "kAXEditedAttribute",
                        "ax_error": -25205,
                        "ax_error_name": "kAXErrorAttributeUnsupported",
                        "boolean_value": None,
                        "cf_type_id": None,
                        "format": "row7-raw-ax-edited-post-save/v1",
                        "generation_microseconds": joint_generation,
                        "pid": 51733,
                        "recorded_at_utc": "2026-12-20T10:39:51.453Z",
                        "set_path": joint_source,
                        "set_sha256": joint_after,
                        "set_url": Path(joint_source).as_uri(),
                        "status": "observed_after_dispatch",
                    },
                    "pre_save_raw_ax_edited_path": str(raw_path),
                    "pre_save_raw_ax_edited_sha256": raw_sha,
                    "recorded_at_utc": "2026-12-20T10:39:51.460Z",
                    "set_path": joint_source,
                    "set_sha256_after": joint_after,
                    "set_sha256_before": joint_before,
                    "stage_path": joint_intent["stage_path"],
                    "stage_sha256": stage_sha,
                    "status": "command_dispatched",
                }
                result_blob = json.dumps(joint_result, separators=(",", ":")).encode()
                joint_result_path.write_bytes(result_blob)
                return hashlib.sha256(intent_blob).hexdigest(), hashlib.sha256(
                    result_blob
                ).hexdigest()

            def invoke_joint(
                intent_digest, result_digest, current_hash=joint_after, *flags
            ):
                return subprocess.run(
                    [
                        str(binary),
                        str(joint_intent_path),
                        intent_digest,
                        str(joint_result_path),
                        result_digest,
                        current_hash,
                        joint_source,
                        "joint",
                        str(joint_generation),
                        "51733",
                        "95047",
                        *flags,
                    ],
                    check=False,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )

            joint_intent_digest, joint_result_digest = write_joint_pair()
            valid_joint = invoke_joint(joint_intent_digest, joint_result_digest)
            self.assertEqual(valid_joint.returncode, 0, valid_joint.stderr)
            mixed_intent_digest, mixed_result_digest = write_joint_pair(
                "tr41-row7-normal-save-once/v1"
            )
            mixed_joint = invoke_joint(
                mixed_intent_digest, mixed_result_digest, joint_after, "reject"
            )
            self.assertEqual(mixed_joint.returncode, 0)
            self.assertIn("normal Save evidence format mismatch", mixed_joint.stdout)
            current_intent_bytes = joint_intent_path.read_bytes()
            current_intent_sha = hashlib.sha256(current_intent_bytes).hexdigest()
            legacy_shaped_result = {
                "backup_path": joint_intent["backup_path"],
                "backup_sha256": joint_before,
                "bytes_after": 95047,
                "format": "row7-single-normal-save/v1",
                "hash_changed": True,
                "intent_sha256": current_intent_sha,
                "interpretation": "one guarded Command-S was posted to the exact active Set; archive changes or unchanged bytes require offline content comparison; do not retry",
                "recorded_at_utc": "2026-12-20T10:39:51.460Z",
                "set_path": joint_source,
                "set_sha256_after": joint_after,
                "set_sha256_before": joint_before,
                "status": "command_dispatched",
            }
            hybrid_bytes = json.dumps(
                legacy_shaped_result, separators=(",", ":")
            ).encode()
            joint_result_path.write_bytes(hybrid_bytes)
            same_label_hybrid = invoke_joint(
                current_intent_sha,
                hashlib.sha256(hybrid_bytes).hexdigest(),
                joint_after,
                "reject",
            )
            self.assertEqual(same_label_hybrid.returncode, 0)
            self.assertIn(
                "joint normal Save evidence schema mismatch", same_label_hybrid.stdout
            )
            joint_intent["generation_microseconds"] += 1
            drift_intent, drift_result = write_joint_pair()
            drifted_generation = invoke_joint(
                drift_intent, drift_result, joint_after, "reject"
            )
            self.assertEqual(drifted_generation.returncode, 0)
            self.assertIn(
                "exact process generation mismatch", drifted_generation.stdout
            )
            joint_intent["generation_microseconds"] -= 1
            valid_intent_digest, valid_result_digest = write_joint_pair()
            stale_current = invoke_joint(
                valid_intent_digest, valid_result_digest, "8" * 64, "reject"
            )
            self.assertEqual(stale_current.returncode, 0)
            self.assertIn("current Set bytes/hash", stale_current.stdout)
            no_attestation = invoke_joint(
                valid_intent_digest,
                valid_result_digest,
                joint_after,
                "no-attestation",
                "reject",
            )
            self.assertEqual(no_attestation.returncode, 0)
            self.assertIn(
                "explicit no-edits-since-save operator attestation required",
                no_attestation.stdout,
            )
            raw_path.write_text(
                json.dumps({**raw_pre, "set_sha256": "0" * 64}, separators=(",", ":"))
            )
            raw_drift = invoke_joint(
                valid_intent_digest, valid_result_digest, joint_after, "reject"
            )
            self.assertEqual(raw_drift.returncode, 0)
            self.assertIn("digest mismatch", raw_drift.stdout)


if __name__ == "__main__":
    unittest.main()
