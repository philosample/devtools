"""Policy and native-command boundary tests; no Live or AX actions are run."""

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from codex_devtools.cli import main
from codex_devtools.live_settings_tab import (
    BETA_FORMAT,
    FORMAT,
    LIVE_BETA_APP_PATH,
    LIVE_BETA_EXECUTABLE_PATH,
    LIVE_BUNDLE_ID,
    run_live_settings_tab,
)

PID = 12345
WINDOW_TITLE = "Owned Test Set"
GENERATION = "1700000000123456"
BETA_APP_PATH = LIVE_BETA_APP_PATH
BETA_EXECUTABLE_PATH = LIVE_BETA_EXECUTABLE_PATH
SET_URL = "file:///Users/operator/Markov%20Row7%20Disconnected.als"
SET_SHA256 = "a" * 64


def beta_args():
    return {
        "beta_target": True,
        "expected_app_bundle_path": BETA_APP_PATH,
        "expected_executable_path": BETA_EXECUTABLE_PATH,
        "expected_document_url": SET_URL,
        "expected_set_sha256": SET_SHA256,
    }


def report(*, execute=False, status=None, beta_identity=None, verified=True):
    actions = {
        "activate": "not_attempted",
        "raise_source_window": "not_attempted",
        "settings_menu": "not_attempted",
        "tempo_midi_tab": "not_attempted",
    }
    if execute:
        actions.update(
            activate="frontmost_verified",
            settings_menu="AXPress_succeeded",
            tempo_midi_tab="AXPress_succeeded",
        )
    state_read = execute
    selected = True if execute else None
    if not state_read:
        selection_evidence = "Tempo & MIDI radio-button selection state was not read"
    elif selected:
        selection_evidence = "Tempo & MIDI radio-button AXValue was read back selected"
    else:
        selection_evidence = (
            "Tempo & MIDI radio-button AXValue was read back not selected"
        )
    value = {
        "format": BETA_FORMAT if beta_identity is not None else FORMAT,
        "status": status or ("selected" if execute else "ready"),
        "phase": "complete" if execute else "preflight",
        "read_only": not execute,
        "target": {
            "pid": PID,
            "bundle_identifier": LIVE_BUNDLE_ID,
            "process_generation": GENERATION,
        },
        "expected_generation": GENERATION if execute else None,
        "source_window": {
            "title": WINDOW_TITLE,
            "on_current_desktop": True,
            "window_number": 381,
        },
        "settings": {
            "window_title": "Settings",
            "window_observed": execute,
            "tab_identifier": "midiTabButton",
            "tab_control_observed": execute,
            "tab_selected_state_read": state_read,
            "tab_selected": selected,
        },
        "actions": actions,
        "midi_preference_values_read": False,
        "midi_preference_values_changed": False,
        "manual_inspection_required": execute,
        "error": None,
        "evidence_limit": f"{selection_evidence}; MIDI preference checkbox values were neither read nor changed",
    }
    if beta_identity is not None:
        value["target_identity"] = {**beta_identity, "verified": verified}
        value["expected_generation"] = GENERATION
    return value


class LiveSettingsTabPolicyTests(unittest.TestCase):
    def call_native(self, *, execute=False, native_report=None, **changes):
        beta_target = changes.get("beta_target", False)
        beta_identity = None
        if beta_target:
            beta_identity = {
                "mode": "beta_exact",
                "app_bundle_path": changes.get("expected_app_bundle_path"),
                "executable_path": changes.get("expected_executable_path"),
                "document_url": changes.get("expected_document_url"),
                "set_sha256": changes.get("expected_set_sha256"),
            }
        result_report = native_report or report(
            execute=execute, beta_identity=beta_identity
        )

        def completed(command, **kwargs):
            return subprocess.CompletedProcess(
                command,
                0 if result_report["status"] != "stopped" else 2,
                json.dumps(result_report),
                "",
            )

        with (
            patch(
                "codex_devtools.live_settings_tab.platform.system",
                return_value="Darwin",
            ),
            patch(
                "codex_devtools.live_settings_tab.subprocess.run", side_effect=completed
            ) as native,
        ):
            result = run_live_settings_tab(
                PID,
                expected_bundle_id=LIVE_BUNDLE_ID,
                window_title=WINDOW_TITLE,
                expected_generation=GENERATION if execute or beta_target else None,
                execute=execute,
                **changes,
            )
        self.native = native
        return result

    def test_default_inspection_is_read_only_and_does_not_pin_or_execute(self):
        result = self.call_native()
        command = self.native.call_args.args[0]
        self.assertEqual(result["status"], "ready")
        self.assertTrue(result["read_only"])
        self.assertEqual(result["target"]["process_generation"], GENERATION)
        self.assertNotIn("--execute", command)
        self.assertNotIn("--expected-generation", command)
        self.assertEqual(self.native.call_args.kwargs["timeout"], 30)

    def test_beta_target_requires_complete_identity_pins_and_explicit_opt_in(self):
        with (
            patch(
                "codex_devtools.live_settings_tab.platform.system",
                return_value="Darwin",
            ),
            patch("codex_devtools.live_settings_tab.subprocess.run") as native,
        ):
            with self.assertRaisesRegex(ValueError, "requires generation"):
                run_live_settings_tab(
                    PID,
                    expected_bundle_id=LIVE_BUNDLE_ID,
                    window_title=WINDOW_TITLE,
                    beta_target=True,
                    **{
                        key: value
                        for key, value in beta_args().items()
                        if key != "beta_target"
                    },
                )
            with self.assertRaisesRegex(ValueError, "explicit --beta-target"):
                run_live_settings_tab(
                    PID,
                    expected_bundle_id=LIVE_BUNDLE_ID,
                    window_title=WINDOW_TITLE,
                    expected_app_bundle_path=BETA_APP_PATH,
                )
            with self.assertRaisesRegex(ValueError, "canonical Live binary"):
                run_live_settings_tab(
                    PID,
                    expected_bundle_id=LIVE_BUNDLE_ID,
                    window_title=WINDOW_TITLE,
                    expected_generation=GENERATION,
                    **(beta_args() | {"expected_executable_path": "/tmp/Live"}),
                )
            with self.assertRaisesRegex(ValueError, "canonical .app path"):
                run_live_settings_tab(
                    PID,
                    expected_bundle_id=LIVE_BUNDLE_ID,
                    window_title=WINDOW_TITLE,
                    expected_generation=GENERATION,
                    **(
                        beta_args()
                        | {
                            "expected_app_bundle_path": "/Applications/Ableton Live 12 Suite.app"
                        }
                    ),
                )
            with self.assertRaisesRegex(
                ValueError, "canonical absolute local file URL"
            ):
                run_live_settings_tab(
                    PID,
                    expected_bundle_id=LIVE_BUNDLE_ID,
                    window_title=WINDOW_TITLE,
                    expected_generation=GENERATION,
                    **(
                        beta_args()
                        | {
                            "expected_document_url": "file:///Users/operator/Markov%20Row7%20Disconnected%2eals"
                        }
                    ),
                )
            native.assert_not_called()

    def test_beta_target_calls_real_cli_adapter_with_all_exact_pins(self):
        result = self.call_native(**beta_args())
        executed = self.call_native(execute=True, **beta_args())
        command = self.native.call_args.args[0]
        self.assertEqual(result["format"], BETA_FORMAT)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["target_identity"]["mode"], "beta_exact")
        self.assertTrue(result["target_identity"]["verified"])
        self.assertEqual(executed["status"], "selected")
        self.assertIn("--execute", command)
        self.assertIn("--beta-target", command)
        for flag, expected in (
            ("--expected-app-bundle-path", BETA_APP_PATH),
            ("--expected-executable-path", BETA_EXECUTABLE_PATH),
            ("--expected-document-url", SET_URL),
            ("--expected-set-sha256", SET_SHA256),
        ):
            self.assertEqual(command[command.index(flag) + 1], expected)

    def test_beta_target_rejects_unverified_or_substituted_helper_identity(self):
        identity = {
            "mode": "beta_exact",
            "app_bundle_path": BETA_APP_PATH,
            "executable_path": BETA_EXECUTABLE_PATH,
            "document_url": SET_URL,
            "set_sha256": SET_SHA256,
        }
        for change in (
            {"verified": False},
            {"app_bundle_path": "/Applications/Ableton Live 12 Suite.app"},
            {"document_url": "file:///tmp/other.als"},
            {"set_sha256": "b" * 64},
        ):
            with self.subTest(change=change):
                wrong = report(execute=True, beta_identity=identity)
                wrong["target_identity"].update(change)
                result = self.call_native(
                    execute=True, native_report=wrong, **beta_args()
                )
                self.assertEqual(result["status"], "stopped")
                self.assertEqual(result["phase"], "native-helper-invalid-receipt")

    def test_execute_requires_and_passes_the_read_only_generation_token(self):
        result = self.call_native(execute=True)
        command = self.native.call_args.args[0]
        self.assertEqual(result["status"], "selected")
        self.assertEqual(
            command[command.index("--expected-generation") + 1], GENERATION
        )
        self.assertIn("--execute", command)
        self.assertEqual(result["midi_preference_values_read"], False)
        self.assertEqual(result["midi_preference_values_changed"], False)
        self.assertTrue(result["manual_inspection_required"])

    def test_execute_without_generation_and_non_live_bundle_fail_before_native(self):
        with (
            patch(
                "codex_devtools.live_settings_tab.platform.system",
                return_value="Darwin",
            ),
            patch("codex_devtools.live_settings_tab.subprocess.run") as native,
        ):
            with self.assertRaisesRegex(ValueError, "requires --expected-generation"):
                run_live_settings_tab(
                    PID,
                    expected_bundle_id=LIVE_BUNDLE_ID,
                    window_title=WINDOW_TITLE,
                    execute=True,
                )
            with self.assertRaisesRegex(ValueError, "must be com.ableton.live"):
                run_live_settings_tab(
                    PID,
                    expected_bundle_id="other.bundle",
                    window_title=WINDOW_TITLE,
                )
            native.assert_not_called()

    def test_wrong_generation_or_target_receipt_is_never_accepted(self):
        stale = report(execute=True)
        stale["target"]["process_generation"] = "1700000000123457"
        result = self.call_native(execute=True, native_report=stale)
        self.assertEqual(result["status"], "stopped")
        self.assertTrue(result["manual_inspection_required"])
        self.assertIn("inspect Live before any retry", result["error"])

    def test_stale_generation_rejection_before_actions_is_not_misreported_unknown(self):
        stale = report(execute=True, status="stopped")
        stale["target"]["process_generation"] = None
        stale["actions"] = {
            "activate": "not_attempted",
            "raise_source_window": "not_attempted",
            "settings_menu": "not_attempted",
            "tempo_midi_tab": "not_attempted",
        }
        stale["manual_inspection_required"] = False
        stale["error"] = (
            "target process generation differs from the read-only inspection"
        )
        result = self.call_native(execute=True, native_report=stale)
        self.assertEqual(result["status"], "stopped")
        self.assertFalse(result["manual_inspection_required"])
        self.assertIsNone(result["target"]["process_generation"])

    def test_receipt_rejects_selected_claim_when_state_is_unobserved_or_false(self):
        cases = (
            (False, None, "Tempo & MIDI radio-button AXValue was read back selected"),
            (True, False, "Tempo & MIDI radio-button AXValue was read back selected"),
        )
        for state_read, selected, inaccurate_claim in cases:
            with self.subTest(state_read=state_read, selected=selected):
                stopped = report(execute=True, status="stopped")
                stopped["settings"]["tab_selected_state_read"] = state_read
                stopped["settings"]["tab_selected"] = selected
                stopped["error"] = "helper stopped after a partial observation"
                stopped["evidence_limit"] = (
                    inaccurate_claim
                    + "; MIDI preference checkbox values were neither read nor changed"
                )
                result = self.call_native(execute=True, native_report=stopped)
                self.assertEqual(result["phase"], "native-helper-invalid-receipt")
                self.assertIn("selection state was not read", result["evidence_limit"])
                self.assertTrue(result["manual_inspection_required"])

                if state_read and selected is False:
                    stopped["evidence_limit"] = (
                        "Tempo & MIDI radio-button AXValue was read back not selected"
                        "; MIDI preference checkbox values were neither read nor changed"
                    )
                    result = self.call_native(execute=True, native_report=stopped)
                    self.assertEqual(result["status"], "stopped")
                    self.assertIn("not selected", result["evidence_limit"])

    def test_existing_settings_off_desktop_stops_before_any_action(self):
        stopped = report(execute=True, status="stopped")
        stopped["settings"].update(
            window_observed=True,
            tab_control_observed=False,
            tab_selected_state_read=False,
            tab_selected=None,
        )
        stopped["evidence_limit"] = (
            "Tempo & MIDI radio-button selection state was not read; "
            "MIDI preference checkbox values were neither read nor changed"
        )
        stopped["actions"] = {
            "activate": "not_attempted",
            "raise_source_window": "not_attempted",
            "settings_menu": "not_attempted",
            "tempo_midi_tab": "not_attempted",
        }
        stopped["manual_inspection_required"] = False
        stopped["error"] = (
            "exact PID/window title is not uniquely visible on the current Desktop"
        )
        result = self.call_native(execute=True, native_report=stopped)
        self.assertEqual(result["status"], "stopped")
        self.assertTrue(result["settings"]["window_observed"])
        self.assertEqual(set(result["actions"].values()), {"not_attempted"})
        self.assertFalse(result["manual_inspection_required"])

    def test_settings_menu_press_rechecks_desktop_windows_after_fresh_target_validation(
        self,
    ):
        source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools/live_settings_tab.swift"
        )
        text = source.read_text(encoding="utf-8")
        press_function = text[
            text.index("func press(") : text.index("struct ScreenWindow")
        ]
        self.assertLess(
            press_function.index("enabled(element)"),
            press_function.index("actionNames(element)"),
        )
        self.assertLess(
            press_function.index("actionNames(element)"),
            press_function.index("beforePress?()"),
        )
        self.assertLess(
            press_function.index("beforePress?()"),
            press_function.index("AXUIElementPerformAction(element"),
        )

        menu_press = text.index('try press(freshMenuItem, action: "settings_menu") {')
        callback_end = text.index("\n    }\n    _ = try targetProcess()", menu_press)
        callback = text[menu_press:callback_end]
        self.assertIn(
            "currentDesktopWindow(pid: options.pid, expectedTitle: options.windowTitle)",
            callback,
        )
        self.assertIn("existingSettingsWindow(app, pid: options.pid)", callback)

    def test_timeout_is_outcome_unknown_and_never_retried(self):
        with (
            patch(
                "codex_devtools.live_settings_tab.platform.system",
                return_value="Darwin",
            ),
            patch(
                "codex_devtools.live_settings_tab.subprocess.run",
                side_effect=subprocess.TimeoutExpired("swift", 30),
            ) as native,
        ):
            result = run_live_settings_tab(
                PID,
                expected_bundle_id=LIVE_BUNDLE_ID,
                window_title=WINDOW_TITLE,
                expected_generation=GENERATION,
                execute=True,
            )
        self.assertEqual(result["phase"], "native-helper-timeout")
        self.assertTrue(result["manual_inspection_required"])
        self.assertIn("selection state was not read", result["evidence_limit"])
        self.assertEqual(set(result["actions"].values()), {"outcome_unknown"})
        self.assertEqual(native.call_count, 1)

    def test_cli_routes_only_the_explicit_execute_flag(self):
        output = io.StringIO()
        with (
            patch(
                "codex_devtools.live_settings_tab.platform.system",
                return_value="Darwin",
            ),
            patch("codex_devtools.live_settings_tab.subprocess.run") as native,
            redirect_stdout(output),
        ):
            native.return_value = subprocess.CompletedProcess(
                [], 0, json.dumps(report()), ""
            )
            status = main(
                [
                    "ax",
                    "live-settings-tab",
                    "--pid",
                    str(PID),
                    "--expected-bundle-id",
                    LIVE_BUNDLE_ID,
                    "--window-title",
                    WINDOW_TITLE,
                ]
            )
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output.getvalue())["status"], "ready")
        self.assertNotIn("--execute", native.call_args.args[0])

    def test_cli_dispatches_explicit_beta_target_pins(self):
        output = io.StringIO()
        identity = {
            "mode": "beta_exact",
            "app_bundle_path": BETA_APP_PATH,
            "executable_path": BETA_EXECUTABLE_PATH,
            "document_url": SET_URL,
            "set_sha256": SET_SHA256,
        }
        with (
            patch(
                "codex_devtools.live_settings_tab.platform.system",
                return_value="Darwin",
            ),
            patch("codex_devtools.live_settings_tab.subprocess.run") as native,
            redirect_stdout(output),
        ):
            native.return_value = subprocess.CompletedProcess(
                [], 0, json.dumps(report(beta_identity=identity)), ""
            )
            status = main(
                [
                    "ax",
                    "live-settings-tab",
                    "--pid",
                    str(PID),
                    "--expected-bundle-id",
                    LIVE_BUNDLE_ID,
                    "--window-title",
                    WINDOW_TITLE,
                    "--expected-generation",
                    GENERATION,
                    "--beta-target",
                    "--expected-app-bundle-path",
                    BETA_APP_PATH,
                    "--expected-executable-path",
                    BETA_EXECUTABLE_PATH,
                    "--expected-document-url",
                    SET_URL,
                    "--expected-set-sha256",
                    SET_SHA256,
                ]
            )
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(output.getvalue())["format"], BETA_FORMAT)
        self.assertIn("--beta-target", native.call_args.args[0])
        self.assertEqual(
            native.call_args.args[0][
                native.call_args.args[0].index("--expected-document-url") + 1
            ],
            SET_URL,
        )

    def test_native_adapter_uses_current_desktop_and_exact_ax_targets_only(self):
        source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools/live_settings_tab.swift"
        )
        text = source.read_text(encoding="utf-8")
        self.assertIn("CGWindowListCopyWindowInfo", text)
        self.assertIn(".optionOnScreenOnly, .excludeDesktopElements", text)
        self.assertIn('let settingsMenuTitle = "Settings..."', text)
        self.assertIn('let tempoMidiTabIdentifier = "midiTabButton"', text)
        self.assertIn("kAXRadioButtonRole", text)
        self.assertIn("Tempo & MIDI radio-button selection state was not read", text)
        self.assertIn(
            "Tempo & MIDI radio-button AXValue was read back not selected", text
        )
        self.assertLess(
            text.index("let selectedValue = try radioValue(matches[0])"),
            text.index(
                "tabSelectedStateRead = true",
                text.index("let selectedValue = try radioValue(matches[0])"),
            ),
        )
        self.assertIn(
            "currentDesktopWindow(pid: options.pid, expectedTitle: options.windowTitle)",
            text,
        )
        self.assertIn("currentProcess.activate()", text)
        preflight = text.index('phase = "preflight-existing-settings-window"')
        self.assertLess(preflight, text.index("currentProcess.activate()"))
        menu_phase = text.index('phase = "open-settings-menu"')
        menu_recheck = text.index(
            "existingSettingsWindow(app, pid: options.pid)", menu_phase
        )
        menu_press = text.index('action: "settings_menu"', menu_phase)
        self.assertLess(menu_recheck, menu_press)
        before_activate = text.index(
            "currentDesktopWindow(pid: options.pid, expectedTitle: options.windowTitle)",
            text.index('phase = "activate-target"'),
        )
        beta_identity_recheck = text.index(
            "freshBetaIdentity(app, selectedWindow: sourceWindow)", before_activate
        )
        self.assertLess(before_activate, beta_identity_recheck)
        self.assertLess(beta_identity_recheck, text.index("currentProcess.activate()"))
        self.assertNotIn("AXUIElementSetAttributeValue", text)
        self.assertNotIn("CGEvent", text)
        self.assertNotIn("NSAppleScript", text)
        self.assertNotIn("osascript", text)

    @unittest.skipUnless(
        sys.platform == "darwin" and shutil.which("swiftc"),
        "macOS Swift compiler required",
    )
    def test_swift_adapter_compiles_without_running_live(self):
        source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools/live_settings_tab.swift"
        )
        with tempfile.TemporaryDirectory(prefix="live-settings-tab-build-") as temp:
            binary = Path(temp) / "live-settings-tab-check"
            result = subprocess.run(
                [
                    "swiftc",
                    "-framework",
                    "ApplicationServices",
                    "-framework",
                    "AppKit",
                    "-framework",
                    "CoreGraphics",
                    str(source),
                    "-o",
                    str(binary),
                ],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(binary.is_file())

    @unittest.skipUnless(
        sys.platform == "darwin" and shutil.which("swiftc"),
        "macOS Swift compiler required",
    )
    def test_beta_identity_functions_reject_peer_and_all_mismatches(self):
        source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools/live_settings_tab.swift"
        ).read_text(encoding="utf-8")
        start = source.index("struct BetaProcessEvidence")
        end = source.index("\nstruct SettingsFailure", start)
        functions = source[start:end]
        hash_start = source.index("func exactSetSHA256(")
        hash_end = source.index("\nfunc betaWindowEvidence", hash_start)
        set_hash_function = source[hash_start:hash_end]
        harness = f"""
import CryptoKit
import Darwin
import Foundation
let kAXWindowRole = "AXWindow"
{functions}
struct SettingsFailure: Error {{ let message: String }}
func require(_ condition: @autoclosure () -> Bool, _ message: String) throws {{
    if !condition() {{ throw SettingsFailure(message: message) }}
}}
{set_hash_function}
struct ProcessFake {{ let evidence: BetaProcessEvidence }}
struct WindowFake {{ let evidence: BetaWindowEvidence }}
let pin = BetaProcessEvidence(pid: 7691, bundleID: "com.ableton.live", generation: 1796828034468835,
                              appBundlePath: "/Applications/Ableton Live 12 Beta.app",
                              executablePath: "/Applications/Ableton Live 12 Beta.app/Contents/MacOS/Live")
let suite = BetaProcessEvidence(pid: 8020, bundleID: "com.ableton.live", generation: 1796828034468836,
                                appBundlePath: "/Applications/Ableton Live 12 Suite.app",
                                executablePath: "/Applications/Ableton Live 12 Suite.app/Contents/MacOS/Live")
let beta = ProcessFake(evidence: pin)
let suiteFake = ProcessFake(evidence: suite)
guard uniqueBetaProcess([suiteFake, beta], expected: pin, evidence: {{ $0.evidence }})?.evidence == pin else {{ exit(1) }}
guard uniqueBetaProcess([beta, ProcessFake(evidence: pin)], expected: pin, evidence: {{ $0.evidence }}) == nil else {{ exit(2) }}
for mismatch in [
    BetaProcessEvidence(pid: 7692, bundleID: pin.bundleID, generation: pin.generation, appBundlePath: pin.appBundlePath, executablePath: pin.executablePath),
    BetaProcessEvidence(pid: pin.pid, bundleID: pin.bundleID, generation: pin.generation + 1, appBundlePath: pin.appBundlePath, executablePath: pin.executablePath),
    BetaProcessEvidence(pid: pin.pid, bundleID: pin.bundleID, generation: pin.generation, appBundlePath: "/Applications/Ableton Live 12 Suite.app", executablePath: pin.executablePath),
    BetaProcessEvidence(pid: pin.pid, bundleID: pin.bundleID, generation: pin.generation, appBundlePath: pin.appBundlePath, executablePath: "/tmp/Live"),
] {{ guard uniqueBetaProcess([ProcessFake(evidence: mismatch)], expected: pin, evidence: {{ $0.evidence }}) == nil else {{ exit(3) }} }}
let doc = "file:///Users/operator/Markov%20Row7.als"
let goodWindow = WindowFake(evidence: BetaWindowEvidence(role: "AXWindow", title: "Markov Row7", documentURL: doc))
guard uniqueBetaWindow([goodWindow], expectedTitle: "Markov Row7", expectedDocumentURL: doc, evidence: {{ $0.evidence }}) != nil else {{ exit(4) }}
guard uniqueBetaWindow([goodWindow, goodWindow], expectedTitle: "Markov Row7", expectedDocumentURL: doc, evidence: {{ $0.evidence }}) == nil else {{ exit(5) }}
let wrongDoc = WindowFake(evidence: BetaWindowEvidence(role: "AXWindow", title: "Markov Row7", documentURL: "file:///Users/operator/Other.als"))
guard uniqueBetaWindow([wrongDoc], expectedTitle: "Markov Row7", expectedDocumentURL: doc, evidence: {{ $0.evidence }}) == nil else {{ exit(6) }}
let windowIdentity = goodWindow.evidence
guard betaIdentityMatches(process: pin, expectedProcess: pin, window: windowIdentity, expectedTitle: "Markov Row7", expectedDocumentURL: doc, expectedSetSHA256: "a", observedSetSHA256: "a") else {{ exit(7) }}
guard !betaIdentityMatches(process: pin, expectedProcess: pin, window: windowIdentity, expectedTitle: "Markov Row7", expectedDocumentURL: doc, expectedSetSHA256: "a", observedSetSHA256: "b") else {{ exit(8) }}
guard betaActionBarrierMatches(process: pin, expectedProcess: pin, window: windowIdentity, expectedTitle: "Markov Row7", expectedDocumentURL: doc, expectedSetSHA256: "a", observedSetSHA256: "a", frontmost: true, focused: true) else {{ exit(9) }}
guard !betaActionBarrierMatches(process: pin, expectedProcess: pin, window: windowIdentity, expectedTitle: "Markov Row7", expectedDocumentURL: doc, expectedSetSHA256: "a", observedSetSHA256: "a", frontmost: false, focused: true) else {{ exit(10) }}
guard !betaActionBarrierMatches(process: pin, expectedProcess: pin, window: windowIdentity, expectedTitle: "Markov Row7", expectedDocumentURL: doc, expectedSetSHA256: "a", observedSetSHA256: "a", frontmost: true, focused: false) else {{ exit(11) }}
if CommandLine.arguments.count > 1 {{
    let suppliedPath = CommandLine.arguments[1]
        if CommandLine.arguments.count == 2 {{
            let canonicalString = URL(fileURLWithPath: suppliedPath).absoluteString
            if (try? canonicalBetaDocumentURL(canonicalString))?.path != suppliedPath {{ exit(13) }}
            let overEncoded = canonicalString.replacingOccurrences(of: ".als", with: "%2eals")
            if (try? canonicalBetaDocumentURL(overEncoded)) != nil {{ exit(14) }}
        }}
        do {{ print(try exactSetSHA256(URL(fileURLWithPath: suppliedPath))) }}
        catch {{ print("HASH_ERROR: \\(error)"); exit(12) }}
}}
"""
        with tempfile.TemporaryDirectory(
            prefix="live-settings-beta-identity-", dir=Path.home()
        ) as temp:
            # Keep the positive fixture under the user's canonical home path;
            # /tmp is a symlink on macOS and is intentionally refused.
            fixture_dir = Path(temp)
            program = fixture_dir / "identity.swift"
            binary = fixture_dir / "identity"
            set_file = fixture_dir / "owned.als"
            set_alias = fixture_dir / "alias.als"
            set_fifo = fixture_dir / "fifo.als"
            set_bytes = b"pinned beta test set"
            set_file.write_bytes(set_bytes)
            set_alias.symlink_to(set_file)
            os.mkfifo(set_fifo, 0o600)
            program.write_text(harness, encoding="utf-8")
            compiled = subprocess.run(
                ["swiftc", str(program), "-o", str(binary)],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            result = subprocess.run(
                [str(binary)], capture_output=True, text=True, timeout=10, check=False
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            hashed = subprocess.run(
                [str(binary), str(set_file)],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(hashed.returncode, 0, hashed.stdout + hashed.stderr)
            self.assertEqual(
                hashed.stdout.strip(), hashlib.sha256(set_bytes).hexdigest()
            )
            alias = subprocess.run(
                [str(binary), str(set_alias), "--hash-direct"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(alias.returncode, 12)
            fifo = subprocess.run(
                [str(binary), str(set_fifo), "--hash-direct"],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            )
            self.assertEqual(fifo.returncode, 12, fifo.stdout + fifo.stderr)


if __name__ == "__main__":
    unittest.main()
