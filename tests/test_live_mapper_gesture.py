import copy
import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from codex_devtools.cli import main
from codex_devtools.live_mapper_gesture import (
    CONTROL_DESCRIPTION,
    FORMAT,
    launch_mapper,
    resolve_launcher_target,
    resolve_paired_observation,
    validate_launcher_receipt,
    validate_tab_receipt,
)

PID = 84769
SET_URL = "file:///tmp/row3-probe.als"
DEVICE_TITLE = "TR-1000 Expression Row3 V8UI Tab Probe"
MAPPER_ID = "[tr1000_expression_editor]"
MAPPER_TITLE = MAPPER_ID
LAUNCH_DATE = "2026-12-03T12:00:00.000Z"
SET_SHA256 = "a" * 64


def launcher_snapshot(
    *,
    url=SET_URL,
    role="AXCheckBox",
    enabled=True,
    device_title=DEVICE_TITLE,
    value=0,
):
    elements = [
        {
            "index": 0,
            "depth": 0,
            "role": "AXWindow",
            "identity": "set-window-id",
        },
        {
            "index": 1,
            "parent_index": 0,
            "depth": 1,
            "role": "AXGroup",
            "identifier": "TrackView.Device[0]",
            "title": device_title,
            "identity": "first-device-id",
        },
        {
            "index": 2,
            "parent_index": 1,
            "depth": 2,
            "role": role,
            "description": CONTROL_DESCRIPTION,
            "enabled": enabled,
            "value": value,
            "identity": "mapper-checkbox-id",
        },
    ]
    return {
        "format": "codex-devtools-ax-snapshot-v1",
        "status": "observed",
        "read_only": True,
        "target": {
            "pid": PID,
            "bundle_identifier": "com.ableton.live",
            "launch_date": LAUNCH_DATE,
        },
        "bounds": {
            "truncated": False,
            "children_unverified": False,
            "windows_truncated": False,
            "window_count": 1,
            "windows_observed": 1,
        },
        "windows": [
            {
                "index": 0,
                "title": "row3-probe",
                "identity": "set-window-id",
                "document": url,
            }
        ],
        "trees": [{"window_index": 0, "elements": elements}],
    }


def paired_snapshot(*, view, focus=True, owner=True, url=SET_URL):
    return {
        "format": "codex-devtools-ax-snapshot-v1",
        "status": "observed",
        "read_only": True,
        "observed_at_utc": "2026-12-03T20:00:00.000Z",
        "target": {
            "pid": PID,
            "bundle_identifier": "com.ableton.live",
            "launch_date": LAUNCH_DATE,
        },
        "bounds": {"truncated": False},
        "trees": [{"elements": [{"depth": 0, "role": "AXWindow"}]}],
        "paired_observation": {
            "focused_window": {"same_mapper_cf_equal": focus, "title": MAPPER_TITLE},
            "focused_element_owner": {"same_mapper_cf_equal": owner},
            "mapper_window": {"title": MAPPER_TITLE},
            "set_window": {"identity": "set-id", "document_url": url},
            "main_view": {
                "role": "AXGroup",
                "identifier": view,
                "identity": f"{view}-accessibility-id",
            },
        },
    }


def successful_launcher_receipt(set_path: Path, set_bytes: bytes) -> dict:
    return {
        "format": FORMAT,
        "status": "launched",
        "read_only": False,
        "dispatch_count": 1,
        "action": "AXPress",
        "set_url": set_path.resolve().as_uri(),
        "set_sha256": hashlib.sha256(set_bytes).hexdigest(),
        "target_process": {
            "pid": PID,
            "bundle_identifier": "com.ableton.live",
            "launch_date": LAUNCH_DATE,
        },
        "target": {"role": "AXCheckBox", "description": CONTROL_DESCRIPTION},
        "mapper_window": {"title": MAPPER_TITLE},
    }


def successful_tab_receipt(set_url: str, set_sha256: str) -> dict:
    def observation():
        return {
            "mapper_window": {"title": MAPPER_TITLE},
            "focused_window": {"same_mapper_cf_equal": True},
            "focused_element_owner": {"same_mapper_cf_equal": True},
            "set_window": {"document_url": set_url, "sha256": set_sha256},
            "main_view": {"role": "AXGroup", "identifier": "SessionView"},
        }

    return {
        "format": FORMAT,
        "status": "paired",
        "read_only_observation": True,
        "target": {
            "pid": PID,
            "bundle_identifier": "com.ableton.live",
            "launch_date": LAUNCH_DATE,
        },
        "set_sha256": set_sha256,
        "tab": {
            "key": "Tab",
            "count": 1,
            "destination": "same Live PID",
            "down_posted": True,
            "up_posted": True,
        },
        "before": observation(),
        "after": observation(),
        "focus_preserved": True,
        "mapper_preserved": True,
        "mapper_preserved_cf_equal": True,
        "view_switched": False,
    }


class LiveMapperGestureTests(unittest.TestCase):
    def test_resolves_enabled_checkbox_under_first_device_in_exact_set(self):
        result = resolve_launcher_target(
            launcher_snapshot(), pid=PID, set_url=SET_URL, device_title=DEVICE_TITLE
        )
        self.assertEqual(result["set_url"], SET_URL)
        self.assertEqual(result["device"]["identifier"], "TrackView.Device[0]")
        self.assertEqual(result["control"]["description"], CONTROL_DESCRIPTION)
        self.assertTrue(result["control"]["enabled"])
        self.assertEqual(
            resolve_launcher_target(
                launcher_snapshot(value=0.0),
                pid=PID,
                set_url=SET_URL,
                device_title=DEVICE_TITLE,
            )["control"]["description"],
            CONTROL_DESCRIPTION,
        )

    def test_actual_launcher_refuses_missing_or_unverified_children_before_native(self):
        for children_unverified in (True, None):
            value = launcher_snapshot()
            if children_unverified is None:
                value["bounds"].pop("children_unverified")
            else:
                value["bounds"]["children_unverified"] = children_unverified
            with (
                self.subTest(children_unverified=children_unverified),
                patch(
                    "codex_devtools.live_mapper_gesture.snapshot", return_value=value
                ),
                patch("codex_devtools.live_mapper_gesture._run_native") as dispatch,
                self.assertRaisesRegex(ValueError, "children must be verified"),
            ):
                launch_mapper(
                    PID,
                    set_url=SET_URL,
                    expected_set_sha256=SET_SHA256,
                    device_title=DEVICE_TITLE,
                    execute=True,
                )
            dispatch.assert_not_called()

    def test_actual_launcher_requires_explicit_numeric_zero_before_native(self):
        for invalid_value in (True, False, 1, -1, "0", "off"):
            value = launcher_snapshot(value=invalid_value)
            with (
                self.subTest(invalid_value=invalid_value),
                patch(
                    "codex_devtools.live_mapper_gesture.snapshot", return_value=value
                ),
                patch("codex_devtools.live_mapper_gesture._run_native") as dispatch,
                self.assertRaisesRegex(ValueError, "explicitly numeric zero"),
            ):
                launch_mapper(
                    PID,
                    set_url=SET_URL,
                    expected_set_sha256=SET_SHA256,
                    device_title=DEVICE_TITLE,
                    execute=True,
                )
            dispatch.assert_not_called()

        for unreadable in ("missing", "reported_error", "error_with_value"):
            value = launcher_snapshot()
            control = value["trees"][0]["elements"][2]
            if unreadable != "error_with_value":
                del control["value"]
            if unreadable != "missing":
                control["attribute_errors"] = {"value": -25205}
            with (
                self.subTest(unreadable=unreadable),
                patch(
                    "codex_devtools.live_mapper_gesture.snapshot", return_value=value
                ),
                patch("codex_devtools.live_mapper_gesture._run_native") as dispatch,
                self.assertRaisesRegex(ValueError, "explicitly numeric zero"),
            ):
                launch_mapper(
                    PID,
                    set_url=SET_URL,
                    expected_set_sha256=SET_SHA256,
                    device_title=DEVICE_TITLE,
                    execute=True,
                )
            dispatch.assert_not_called()

    def test_paired_observation_does_not_require_launcher_tree_completeness(self):
        before = paired_snapshot(view="SessionView")
        after = paired_snapshot(view="ArrangementView")
        before["bounds"]["children_unverified"] = True
        after["bounds"]["children_unverified"] = True
        result = resolve_paired_observation(
            before,
            after,
            pid=PID,
            set_url=SET_URL,
            mapper_window_title=MAPPER_TITLE,
        )
        self.assertTrue(result["view_switched"])

    def test_wrong_document_refuses_before_native_dispatch(self):
        with (
            patch(
                "codex_devtools.live_mapper_gesture.snapshot",
                return_value=launcher_snapshot(url="file:///tmp/other.als"),
            ),
            patch("codex_devtools.live_mapper_gesture._run_native") as dispatch,
            self.assertRaisesRegex(ValueError, "exact Set URL"),
        ):
            launch_mapper(
                PID,
                set_url=SET_URL,
                expected_set_sha256=SET_SHA256,
                device_title=DEVICE_TITLE,
                execute=True,
            )
        dispatch.assert_not_called()

    def test_current_main_window_table_refuses_missing_duplicate_and_conflicting_set_records(
        self,
    ):
        missing_document = launcher_snapshot()
        del missing_document["windows"][0]["document"]

        duplicate_document = launcher_snapshot()
        duplicate_tree = copy.deepcopy(duplicate_document["trees"][0])
        duplicate_tree["window_index"] = 1
        duplicate_tree["elements"][0]["identity"] = "second-set-window-id"
        duplicate_document["trees"].append(duplicate_tree)
        duplicate_document["windows"].append(
            {
                "index": 1,
                "title": "duplicate Set window",
                "identity": "second-set-window-id",
                "document": SET_URL,
            }
        )
        duplicate_document["bounds"].update(window_count=2, windows_observed=2)

        conflicting_identity = launcher_snapshot()
        conflicting_identity["windows"][0]["identity"] = "different-window-id"

        incomplete_table = launcher_snapshot()
        incomplete_table["bounds"]["window_count"] = 2

        missing_tree = launcher_snapshot()
        missing_tree["trees"][0]["elements"] = []

        for value in (
            missing_document,
            duplicate_document,
            conflicting_identity,
            incomplete_table,
            missing_tree,
        ):
            with (
                self.subTest(value=value),
                patch(
                    "codex_devtools.live_mapper_gesture.snapshot", return_value=value
                ),
                patch("codex_devtools.live_mapper_gesture._run_native") as dispatch,
                self.assertRaises(ValueError),
            ):
                launch_mapper(
                    PID,
                    set_url=SET_URL,
                    expected_set_sha256=SET_SHA256,
                    device_title=DEVICE_TITLE,
                    execute=True,
                )
            dispatch.assert_not_called()

    def test_ambiguous_name_refuses_before_native_dispatch(self):
        value = launcher_snapshot()
        extra = copy.deepcopy(value["trees"][0]["elements"][2])
        extra.update(index=3, parent_index=1, identity="duplicate-control")
        value["trees"][0]["elements"].append(extra)
        with (
            patch("codex_devtools.live_mapper_gesture.snapshot", return_value=value),
            patch("codex_devtools.live_mapper_gesture._run_native") as dispatch,
            self.assertRaisesRegex(ValueError, "exactly once"),
        ):
            launch_mapper(
                PID,
                set_url=SET_URL,
                expected_set_sha256=SET_SHA256,
                device_title=DEVICE_TITLE,
                execute=True,
            )
        dispatch.assert_not_called()

    def test_authoring_edit_role_refuses_before_native_dispatch(self):
        with (
            patch(
                "codex_devtools.live_mapper_gesture.snapshot",
                return_value=launcher_snapshot(role="AXButton"),
            ),
            patch("codex_devtools.live_mapper_gesture._run_native") as dispatch,
            self.assertRaisesRegex(ValueError, "not an enabled AXCheckBox"),
        ):
            launch_mapper(
                PID,
                set_url=SET_URL,
                expected_set_sha256=SET_SHA256,
                device_title=DEVICE_TITLE,
                execute=True,
            )
        dispatch.assert_not_called()

    def test_max_authoring_process_refuses_before_native_dispatch(self):
        value = launcher_snapshot()
        value["target"]["bundle_identifier"] = "com.cycling74.Max"
        with (
            patch("codex_devtools.live_mapper_gesture.snapshot", return_value=value),
            patch("codex_devtools.live_mapper_gesture._run_native") as dispatch,
            self.assertRaisesRegex(ValueError, "exact Live PID"),
        ):
            launch_mapper(
                PID,
                set_url=SET_URL,
                expected_set_sha256=SET_SHA256,
                device_title=DEVICE_TITLE,
                execute=True,
            )
        dispatch.assert_not_called()

    def test_wrong_ancestry_or_disabled_checkbox_refuses(self):
        second_device = launcher_snapshot()
        second_device["trees"][0]["elements"][1]["identifier"] = "TrackView.Device[1]"
        for value in (
            launcher_snapshot(device_title="Different first device"),
            second_device,
            launcher_snapshot(enabled=False),
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                resolve_launcher_target(
                    value, pid=PID, set_url=SET_URL, device_title=DEVICE_TITLE
                )

    def test_pair_distinguishes_main_view_switch_while_focus_stays_on_mapper(self):
        result = resolve_paired_observation(
            paired_snapshot(view="SessionView"),
            paired_snapshot(view="ArrangementView"),
            pid=PID,
            set_url=SET_URL,
            mapper_window_title=MAPPER_TITLE,
        )
        self.assertEqual(result["format"], FORMAT)
        self.assertTrue(result["view_switched"])
        self.assertEqual(result["tab"]["count"], 1)
        self.assertEqual(
            result["before"]["focused_window"]["same_mapper_cf_equal"],
            result["after"]["focused_window"]["same_mapper_cf_equal"],
        )

    def test_pair_reports_no_switch_for_unchanged_main_view(self):
        result = resolve_paired_observation(
            paired_snapshot(view="SessionView"),
            paired_snapshot(view="SessionView"),
            pid=PID,
            set_url=SET_URL,
            mapper_window_title=MAPPER_TITLE,
        )
        self.assertFalse(result["view_switched"])

    def test_pair_refuses_when_focused_element_is_owned_by_the_set(self):
        with self.assertRaisesRegex(ValueError, "not owned by the exact mapper"):
            resolve_paired_observation(
                paired_snapshot(view="SessionView", owner=False),
                paired_snapshot(view="SessionView", owner=False),
                pid=PID,
                set_url=SET_URL,
                mapper_window_title=MAPPER_TITLE,
            )

    def test_pair_refuses_when_focused_element_owner_is_unreadable(self):
        before = paired_snapshot(view="SessionView")
        del before["paired_observation"]["focused_element_owner"]
        with self.assertRaisesRegex(ValueError, "not owned by the exact mapper"):
            resolve_paired_observation(
                before,
                paired_snapshot(view="SessionView"),
                pid=PID,
                set_url=SET_URL,
                mapper_window_title=MAPPER_TITLE,
            )

    def test_pair_refuses_process_generation_drift(self):
        after = paired_snapshot(view="SessionView")
        after["target"]["launch_date"] = "2026-12-03T12:00:01.000Z"
        with self.assertRaisesRegex(ValueError, "process generation changed"):
            resolve_paired_observation(
                paired_snapshot(view="SessionView"),
                after,
                pid=PID,
                set_url=SET_URL,
                mapper_window_title=MAPPER_TITLE,
            )

    def test_actual_launcher_caller_accepts_unsupported_number_receipt(self):
        receipt = {
            "format": FORMAT,
            "status": "launched",
            "read_only": False,
            "dispatch_count": 1,
            "action": "AXPress",
            "set_url": SET_URL,
            "set_sha256": SET_SHA256,
            "target_process": {
                "pid": PID,
                "bundle_identifier": "com.ableton.live",
                "launch_date": LAUNCH_DATE,
            },
            "target": {"role": "AXCheckBox", "description": CONTROL_DESCRIPTION},
            "mapper_window": {
                "title": MAPPER_TITLE,
                "window_number": {"status": "unsupported"},
            },
        }
        with (
            patch(
                "codex_devtools.live_mapper_gesture.snapshot",
                return_value=launcher_snapshot(),
            ),
            patch(
                "codex_devtools.live_mapper_gesture._run_native", return_value=receipt
            ) as dispatch,
        ):
            result = launch_mapper(
                PID,
                set_url=SET_URL,
                expected_set_sha256=SET_SHA256,
                device_title=DEVICE_TITLE,
                execute=True,
            )
        self.assertEqual(
            result["mapper_window"]["window_number"]["status"], "unsupported"
        )
        self.assertIn("--process-launch-date", dispatch.call_args.args[0])
        self.assertIn(LAUNCH_DATE, dispatch.call_args.args[0])

    def test_swift_identity_and_owner_gates_precede_tab_dispatch(self):
        source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools/live_mapper_gesture.swift"
        ).read_text(encoding="utf-8")
        self.assertIn("CFEqual(lhs as CFTypeRef, rhs as CFTypeRef)", source)
        self.assertIn("equal($0, candidate)", source)
        self.assertIn(
            "raw.allSatisfy({ role($0) == (kAXWindowRole as String) })", source
        )
        self.assertIn("matches.count == 1", source)
        self.assertIn(
            "windowsBefore.contains(where: { text($0, kAXTitleAttribute as String) == mapperWindowTitle })",
            source,
        )
        self.assertIn("newWindows.count == 1", source)
        self.assertIn("uniqueNewMapper(before: windowsBefore", source)
        self.assertIn(
            'if result == .attributeUnsupported { return ["status": "unsupported"] }',
            source,
        )
        self.assertNotIn("windowsBefore.contains(number)", source)
        owner_gate = source.index(
            "focused UI element is not owned by the exact mapper window"
        )
        tab_dispatch = source.index("keyDown.postToPid(options.pid)")
        self.assertLess(owner_gate, tab_dispatch)
        self.assertNotIn("CFHash(focus)", source)

    @unittest.skipUnless(
        sys.platform == "darwin" and Path("/usr/bin/xcrun").exists(),
        "macOS Swift toolchain required",
    )
    def test_compiled_and_interpreted_swift_ax_reference_decoder_refuses_bad_values(
        self,
    ):
        script = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools/live_mapper_gesture.swift"
        )
        interpreted = subprocess.run(
            ["/usr/bin/swift", str(script), "--ax-reference-contract-test"],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(interpreted.returncode, 0, interpreted.stderr)
        self.assertEqual(json.loads(interpreted.stdout)["status"], "passed")

        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / "live-mapper-ax-reference-check"
            compiled = subprocess.run(
                [
                    "/usr/bin/xcrun",
                    "swiftc",
                    "-framework",
                    "ApplicationServices",
                    "-framework",
                    "AppKit",
                    "-framework",
                    "CoreGraphics",
                    "-framework",
                    "CryptoKit",
                    str(script),
                    "-o",
                    str(binary),
                ],
                check=False,
                capture_output=True,
                text=True,
                timeout=60,
            )
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            executed = subprocess.run(
                [str(binary), "--ax-reference-contract-test"],
                check=False,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(executed.returncode, 0, executed.stderr)
            receipt = json.loads(executed.stdout)
            self.assertEqual(receipt["status"], "passed")
            self.assertGreaterEqual(receipt["cases"], 10)
            self.assertEqual(receipt["ax_attribute_messages"], 0)

    def test_public_launcher_cli_does_not_retry_after_native_helper_crash(self):
        diagnostic = "Fatal error: Can't unsafeBitCast between types of different sizes"
        with tempfile.TemporaryDirectory() as directory:
            set_path = Path(directory) / "row3-probe.als"
            set_bytes = b"pinned test Set bytes"
            set_path.write_bytes(set_bytes)
            set_hash = hashlib.sha256(set_bytes).hexdigest()
            native_helper = Mock(side_effect=ValueError(diagnostic))
            error = io.StringIO()
            with (
                patch(
                    "codex_devtools.live_mapper_gesture.snapshot",
                    return_value=launcher_snapshot(url=set_path.resolve().as_uri()),
                ),
                patch(
                    "codex_devtools.live_mapper_gesture._run_native",
                    native_helper,
                ),
                patch("sys.stderr", error),
            ):
                result = main(
                    [
                        "ax",
                        "live-mapper",
                        "--pid",
                        str(PID),
                        "--set",
                        str(set_path),
                        "--set-sha256",
                        set_hash,
                        "--device-title",
                        DEVICE_TITLE,
                        "--execute",
                    ]
                )
            self.assertEqual(result, 2)
            self.assertEqual(native_helper.call_count, 1)
            self.assertIn(diagnostic, error.getvalue())

    @unittest.skipUnless(Path("/usr/bin/xcrun").exists(), "Swift toolchain required")
    def test_swift_no_value_children_accepts_only_successful_zero_count(self):
        source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools/live_mapper_gesture.swift"
        ).read_text(encoding="utf-8")
        helper_start = source.index("func noValueChildrenCountProvesEmpty(")
        helper_end = source.index("\nfunc children(", helper_start)
        helper = source[helper_start:helper_end]
        children_start = source.index("func children(")
        children_end = source.index("\nfunc actionNames(", children_start)
        children = source[children_start:children_end]
        traversal_start = source.index("func descendantNodes<Element>(")
        traversal_end = source.index("\nfunc descendants(", traversal_start)
        descendants = source[traversal_start:traversal_end]
        self.assertIn("AXUIElementGetAttributeValueCount(", children)
        self.assertIn("verifiedNoValueChildren(", children)
        self.assertIn("seen.contains(where: { equal($0, node.element) })", descendants)
        self.assertIn("for child in try children(node.element)", descendants)

        harness = (
            "import ApplicationServices\nimport Foundation\n"
            + helper
            + """
precondition(noValueChildrenCountProvesEmpty(countError: AXError.success.rawValue, count: 0))
precondition(!noValueChildrenCountProvesEmpty(countError: AXError.success.rawValue, count: 1))
precondition(!noValueChildrenCountProvesEmpty(countError: AXError.success.rawValue, count: -1))
precondition(!noValueChildrenCountProvesEmpty(countError: AXError.noValue.rawValue, count: 0))
precondition(!noValueChildrenCountProvesEmpty(countError: AXError.cannotComplete.rawValue, count: 0))
print("AXChildren noValue leaf requires successful zero count")
"""
        )
        with tempfile.TemporaryDirectory() as directory:
            source_path = Path(directory) / "mapper-counted-leaf.swift"
            binary_path = Path(directory) / "mapper-counted-leaf"
            source_path.write_text(harness, encoding="utf-8")
            compiled = subprocess.run(
                ["/usr/bin/xcrun", "swiftc", str(source_path), "-o", str(binary_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            executed = subprocess.run(
                [str(binary_path)], capture_output=True, text=True, check=False
            )
            self.assertEqual(executed.returncode, 0, executed.stderr)
            self.assertIn("successful zero count", executed.stdout)

    @unittest.skipUnless(Path("/usr/bin/xcrun").exists(), "Swift toolchain required")
    def test_swift_mapper_tree_refuses_incomplete_or_duplicate_before_dispatch(self):
        source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools/live_mapper_gesture.swift"
        ).read_text(encoding="utf-8")

        def extract(start, end):
            return source[source.index(start) : source.index(end, source.index(start))]

        node_type = extract("struct AXNode<Element>", "\nstruct MapperObservation")
        counted_leaf = extract(
            "func noValueChildrenCountProvesEmpty(", "\nfunc children("
        )
        traversal = extract("func descendantNodes<Element>(", "\nfunc descendants(")
        resolution = extract("func resolveMapperControl<Element>(", "\nfunc setURL(")
        launch = extract(
            'if options.action == "launch" {',
            "\n        let (_, _, _) = try appAndSet(options)",
        )
        self.assertIn("equal: sameElement", source)
        self.assertIn(
            "dispatch: { AXUIElementPerformAction($0, kAXPressAction as CFString) }",
            launch,
        )
        self.assertIn("resolveBeforeDispatch(", launch)
        self.assertIn(
            "try requireExplicitNumericZero(axValue(target, kAXValueAttribute as String))",
            launch,
        )

        harness = (
            "import ApplicationServices\nimport Foundation\n"
            + node_type
            + counted_leaf
            + traversal
            + resolution
            + """
final class FakeNode {
    let name: String
    let role: String
    let description: String?
    let enabled: Bool
    var value: Any?
    let identifier: String?
    let title: String?
    let press: Bool
    var children: [FakeNode] = []
    var noValueCount: (error: Int32, count: Int)?

    init(_ name: String, role: String, description: String? = nil,
         enabled: Bool = true, value: Any? = NSNumber(value: Int32(0)),
         identifier: String? = nil,
         title: String? = nil, press: Bool = true) {
        self.name = name
        self.role = role
        self.description = description
        self.enabled = enabled
        self.value = value
        self.identifier = identifier
        self.title = title
        self.press = press
    }
}

func resolve(_ root: FakeNode) throws -> FakeNode {
    let nodes = try descendantNodes(
        root: root,
        children: { node in
            guard let count = node.noValueCount else { return node.children }
            return try verifiedNoValueChildren(countError: count.error, count: count.count)
        },
        equal: { $0 === $1 },
        maximumElements: 1500
    )
    return try resolveMapperControl(
        nodes: nodes,
        controlDescription: "launch_mapper",
        deviceIdentifier: "TrackView.Device[0]",
        deviceTitle: "Fixture Device",
        checkboxRole: "AXCheckBox",
        groupRole: "AXGroup",
        description: { $0.description },
        role: { $0.role },
        enabled: { $0.enabled },
        identifier: { $0.identifier },
        title: { $0.title },
        supportsPress: { $0.press }
    )
}

final class CallCounts {
    var preflights = 0
    var dispatches = 0
}

func launch(_ root: FakeNode, execute: Bool = true,
            calls: CallCounts = CallCounts()) throws -> (FakeNode, String?, CallCounts) {
    let (target, result) = try resolveBeforeDispatch(
        resolve: { try resolve(root) },
        preDispatch: { target in
            calls.preflights += 1
            try requireExplicitNumericZero(target.value)
        },
        execute: execute,
        dispatch: { target in calls.dispatches += 1; return target.name }
    )
    return (target, result, calls)
}

func validTree(_ suffix: String = "") -> (FakeNode, FakeNode) {
    let root = FakeNode("set" + suffix, role: "AXWindow")
    let device = FakeNode("device" + suffix, role: "AXGroup",
                          identifier: "TrackView.Device[0]", title: "Fixture Device")
    let target = FakeNode("target" + suffix, role: "AXCheckBox",
                          description: "launch_mapper")
    target.noValueCount = (AXError.success.rawValue, 0)
    root.children = [device, device]
    device.children = [target, target]
    return (root, target)
}

let (valid, validTarget) = validTree()
let (resolved, result, successfulCalls) = try launch(valid)
precondition(resolved === validTarget && result == "target")
precondition(successfulCalls.preflights == 1 && successfulCalls.dispatches == 1)
let (_, preflightResult, preflightCalls) = try launch(valid, execute: false)
precondition(preflightResult == nil && preflightCalls.preflights == 1 && preflightCalls.dispatches == 0)

for countResult in [(AXError.success.rawValue, 1),
                    (AXError.success.rawValue, -1),
                    (AXError.cannotComplete.rawValue, 0)] {
    let (root, target) = validTree()
    target.noValueCount = (countResult.0, countResult.1)
    let calls = CallCounts()
    do {
        _ = try launch(root, calls: calls)
        fatalError("unverified noValue children unexpectedly resolved")
    } catch {
        precondition(error is NSError)
        precondition(calls.preflights == 0 && calls.dispatches == 0)
    }
}

for invalidValue: Any? in [nil, NSNumber(value: Int32(1)), NSNumber(value: false), "0"] {
    let (root, target) = validTree()
    target.value = invalidValue
    let calls = CallCounts()
    do {
        _ = try launch(root, calls: calls)
        fatalError("nonzero, Boolean, string, or missing AX value unexpectedly dispatched")
    } catch {
        precondition(error is NSError)
        precondition(calls.preflights == 1 && calls.dispatches == 0)
    }
}

let (duplicateRoot, _) = validTree("one")
let (secondDeviceRoot, _) = validTree("two")
duplicateRoot.children.append(contentsOf: secondDeviceRoot.children)
let duplicateCalls = CallCounts()
do {
    _ = try launch(duplicateRoot, calls: duplicateCalls)
    fatalError("hidden duplicate control unexpectedly resolved")
} catch {
    precondition(error is NSError)
    precondition(duplicateCalls.preflights == 0 && duplicateCalls.dispatches == 0)
}
print("production mapper traversal resolves only complete unique targets before dispatch")
"""
        )
        with tempfile.TemporaryDirectory() as directory:
            source_path = Path(directory) / "mapper-tree-dispatch.swift"
            binary_path = Path(directory) / "mapper-tree-dispatch"
            source_path.write_text(harness, encoding="utf-8")
            compiled = subprocess.run(
                ["/usr/bin/xcrun", "swiftc", str(source_path), "-o", str(binary_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            executed = subprocess.run(
                [str(binary_path)], capture_output=True, text=True, check=False
            )
            self.assertEqual(executed.returncode, 0, executed.stderr)
            self.assertIn("unique targets before dispatch", executed.stdout)

    @unittest.skipUnless(
        sys.platform == "darwin",
        "AppKit identity contract requires macOS",
    )
    def test_swift_shared_identity_predicates_with_colliding_hashes(self):
        script = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools/live_mapper_gesture.swift"
        )
        result = subprocess.run(
            ["/usr/bin/swift", str(script), "--identity-contract-test"],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        receipt = json.loads(result.stdout)
        self.assertEqual(receipt["status"], "passed")
        self.assertEqual(receipt["cases"], 12)
        self.assertTrue(receipt["cfhash_equal_cfequal_distinct"])
        self.assertTrue(receipt["same_title_replacement_refused"])
        self.assertEqual(receipt["native_ax_calls"], 0)

    def test_native_tab_receipt_allows_distinguishing_view_change(self):
        def observation(view):
            return {
                "mapper_window": {"title": MAPPER_TITLE},
                "focused_window": {"same_mapper_cf_equal": True, "title": MAPPER_TITLE},
                "focused_element_owner": {"same_mapper_cf_equal": True},
                "set_window": {
                    "identity": "set",
                    "document_url": SET_URL,
                    "sha256": SET_SHA256,
                },
                "main_view": {"role": "AXGroup", "identifier": view, "identity": view},
            }

        receipt = {
            "format": FORMAT,
            "status": "paired",
            "read_only_observation": True,
            "target": {
                "pid": PID,
                "bundle_identifier": "com.ableton.live",
                "launch_date": LAUNCH_DATE,
            },
            "set_sha256": SET_SHA256,
            "tab": {
                "key": "Tab",
                "count": 1,
                "destination": "same Live PID",
                "down_posted": True,
                "up_posted": True,
            },
            "before": observation("SessionView"),
            "after": observation("ArrangementView"),
            "focus_preserved": True,
            "mapper_preserved": True,
            "mapper_preserved_cf_equal": True,
            "view_switched": True,
        }
        self.assertIs(
            validate_tab_receipt(
                receipt,
                pid=PID,
                set_url=SET_URL,
                expected_set_sha256=SET_SHA256,
                mapper_window_title=MAPPER_TITLE,
                process_launch_date=LAUNCH_DATE,
            ),
            receipt,
        )
        legacy_shape = dict(receipt)
        legacy_shape.pop("mapper_preserved_cf_equal")
        with self.assertRaisesRegex(ValueError, "requested Live PID"):
            validate_tab_receipt(
                legacy_shape,
                pid=PID,
                set_url=SET_URL,
                expected_set_sha256=SET_SHA256,
                mapper_window_title=MAPPER_TITLE,
                process_launch_date=LAUNCH_DATE,
            )

    def test_native_tab_receipt_rejects_focus_identity_contradicting_flag(self):
        def observation(view, focus=True):
            return {
                "mapper_window": {"title": MAPPER_TITLE},
                "focused_window": {
                    "same_mapper_cf_equal": focus,
                    "title": MAPPER_TITLE,
                },
                "focused_element_owner": {"same_mapper_cf_equal": focus},
                "set_window": {
                    "identity": "set",
                    "document_url": SET_URL,
                    "sha256": SET_SHA256,
                },
                "main_view": {"role": "AXGroup", "identifier": view, "identity": view},
            }

        receipt = {
            "format": FORMAT,
            "status": "paired",
            "read_only_observation": True,
            "target": {
                "pid": PID,
                "bundle_identifier": "com.ableton.live",
                "launch_date": LAUNCH_DATE,
            },
            "set_sha256": SET_SHA256,
            "tab": {
                "key": "Tab",
                "count": 1,
                "destination": "same Live PID",
                "down_posted": True,
                "up_posted": True,
            },
            "before": observation("SessionView"),
            "after": observation("ArrangementView", focus="another-window"),
            "focus_preserved": True,
            "mapper_preserved": True,
            "mapper_preserved_cf_equal": True,
            "view_switched": True,
        }
        cases = (
            (
                "after focus contradicts flag",
                receipt,
                "focus_preserved flag contradicts",
            ),
            (
                "both focus IDs miss mapper",
                {
                    **receipt,
                    "before": observation("SessionView", focus="another-window"),
                    "after": observation("ArrangementView", focus="another-window"),
                },
                "pre-gesture focused window is not CFEqual",
            ),
        )
        for label, contradictory, message in cases:
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, message):
                validate_tab_receipt(
                    contradictory,
                    pid=PID,
                    set_url=SET_URL,
                    expected_set_sha256=SET_SHA256,
                    mapper_window_title=MAPPER_TITLE,
                    process_launch_date=LAUNCH_DATE,
                )

    def test_launcher_receipt_carries_exact_press_and_new_mapper_id(self):
        receipt = {
            "format": FORMAT,
            "status": "launched",
            "read_only": False,
            "dispatch_count": 1,
            "action": "AXPress",
            "set_url": SET_URL,
            "set_sha256": SET_SHA256,
            "target_process": {
                "pid": PID,
                "bundle_identifier": "com.ableton.live",
                "launch_date": LAUNCH_DATE,
            },
            "target": {"role": "AXCheckBox", "description": CONTROL_DESCRIPTION},
            "mapper_window": {"title": MAPPER_TITLE},
        }
        self.assertIs(
            validate_launcher_receipt(
                receipt,
                pid=PID,
                set_url=SET_URL,
                expected_set_sha256=SET_SHA256,
                process_launch_date=LAUNCH_DATE,
            ),
            receipt,
        )

    def test_same_title_distinct_handle_receipt_reports_replacement(self):
        def observation(view):
            return {
                "mapper_window": {"title": MAPPER_TITLE},
                "focused_window": {"same_mapper_cf_equal": True},
                "focused_element_owner": {"same_mapper_cf_equal": True},
                "set_window": {
                    "document_url": SET_URL,
                    "sha256": SET_SHA256,
                },
                "main_view": {"role": "AXGroup", "identifier": view},
            }

        receipt = {
            "format": FORMAT,
            "status": "focus_changed",
            "read_only_observation": True,
            "target": {
                "pid": PID,
                "bundle_identifier": "com.ableton.live",
                "launch_date": LAUNCH_DATE,
            },
            "set_sha256": SET_SHA256,
            "tab": {
                "key": "Tab",
                "count": 1,
                "destination": "same Live PID",
                "down_posted": True,
                "up_posted": True,
            },
            "before": observation("SessionView"),
            "after": observation("SessionView"),
            "focus_preserved": False,
            "mapper_preserved": False,
            "mapper_preserved_cf_equal": False,
            "view_switched": False,
        }
        self.assertIs(
            validate_tab_receipt(
                receipt,
                pid=PID,
                set_url=SET_URL,
                expected_set_sha256=SET_SHA256,
                mapper_window_title=MAPPER_TITLE,
                process_launch_date=LAUNCH_DATE,
            ),
            receipt,
        )

    def test_v1_receipt_marker_is_rejected_after_v2_schema_change(self):
        receipt = {
            "format": "codex-devtools-live-mapper-gesture-v1",
            "status": "launched",
            "read_only": False,
            "dispatch_count": 1,
            "action": "AXPress",
            "set_url": SET_URL,
            "set_sha256": SET_SHA256,
            "target_process": {
                "pid": PID,
                "bundle_identifier": "com.ableton.live",
                "launch_date": LAUNCH_DATE,
            },
            "target": {"role": "AXCheckBox", "description": CONTROL_DESCRIPTION},
            "mapper_window": {"title": MAPPER_TITLE},
        }
        with self.assertRaisesRegex(ValueError, "does not bind one AXPress"):
            validate_launcher_receipt(
                receipt,
                pid=PID,
                set_url=SET_URL,
                expected_set_sha256=SET_SHA256,
                process_launch_date=LAUNCH_DATE,
            )

    def test_native_tab_source_posts_one_tab_after_pre_observation_without_activation(
        self,
    ):
        source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools/live_mapper_gesture.swift"
        ).read_text(encoding="utf-8")
        before = source.index("let beforeObservation = try observation(options)")
        tab_down = source.index("keyDown.postToPid(options.pid)")
        tab_up = source.index("keyUp.postToPid(options.pid)")
        after = source.index(
            "afterObservation = try observation(options, requireMapperFocus: false)"
        )
        mapper_compare = source.index(
            "mapperHandlePreserved(before: beforeObservation.mapper, after: afterObservation.mapper)"
        )
        self.assertLess(before, tab_down)
        self.assertLess(tab_down, tab_up)
        self.assertLess(tab_up, after)
        self.assertLess(after, mapper_compare)
        self.assertNotIn(".activate()", source)
        self.assertNotIn("AXRaise", source)

    def test_snapshot_reader_exposes_set_document_in_window_table(self):
        source = (
            Path(__file__).resolve().parents[1] / "codex_devtools/ax_snapshot.swift"
        ).read_text(encoding="utf-8")
        self.assertIn('windowRecord["document"] = bounded', source)
        self.assertIn("axValue(window, kAXDocumentAttribute as String)", source)

    def test_cli_rejects_set_hash_mismatch_before_snapshot_or_native_dispatch(self):
        with tempfile.TemporaryDirectory() as directory:
            set_path = Path(directory) / "row3-probe.als"
            set_path.write_bytes(b"a different Set")
            error = io.StringIO()
            with (
                patch("codex_devtools.live_mapper_gesture.snapshot") as read,
                patch("codex_devtools.live_mapper_gesture._run_native") as dispatch,
                patch("sys.stderr", error),
            ):
                result = main(
                    [
                        "ax",
                        "live-mapper",
                        "--pid",
                        str(PID),
                        "--set",
                        str(set_path),
                        "--set-sha256",
                        SET_SHA256,
                        "--device-title",
                        DEVICE_TITLE,
                        "--execute",
                    ]
                )
            self.assertEqual(result, 2)
            self.assertIn("differ from the expected SHA-256", error.getvalue())
            read.assert_not_called()
            dispatch.assert_not_called()

    def test_pair_rejects_focus_change_or_wrong_document(self):
        cases = (
            paired_snapshot(view="SessionView", focus="other-window"),
            paired_snapshot(view="SessionView", url="file:///tmp/wrong.als"),
        )
        for after in cases:
            with self.subTest(after=after), self.assertRaises(ValueError):
                resolve_paired_observation(
                    paired_snapshot(view="SessionView"),
                    after,
                    pid=PID,
                    set_url=SET_URL,
                    mapper_window_title=MAPPER_TITLE,
                )

    def test_cli_uses_current_main_window_table_shape_and_defaults_to_preflight(self):
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            set_path = Path(directory) / "row3-probe.als"
            set_path.touch()
            with (
                patch(
                    "codex_devtools.live_mapper_gesture.snapshot",
                    return_value=launcher_snapshot(url=set_path.resolve().as_uri()),
                ),
                patch("codex_devtools.live_mapper_gesture._run_native") as dispatch,
                patch("sys.stdout", output),
            ):
                self.assertEqual(
                    main(
                        [
                            "ax",
                            "live-mapper",
                            "--pid",
                            str(PID),
                            "--set",
                            str(set_path),
                            "--set-sha256",
                            hashlib.sha256(b"").hexdigest(),
                            "--device-title",
                            DEVICE_TITLE,
                        ]
                    ),
                    0,
                )
        self.assertEqual(json.loads(output.getvalue())["dispatch_count"], 0)
        dispatch.assert_not_called()

    def test_cli_tab_carries_pins_from_successful_launcher_receipt(self):
        set_bytes = b"exact selected Set bytes"
        with tempfile.TemporaryDirectory() as directory:
            set_path = Path(directory) / "row3-probe.als"
            set_path.write_bytes(set_bytes)
            receipt_path = Path(directory) / "launcher-receipt.json"
            launch = successful_launcher_receipt(set_path, set_bytes)
            receipt_path.write_text(json.dumps(launch), encoding="utf-8")
            output = io.StringIO()
            native_receipt = successful_tab_receipt(
                set_path.resolve().as_uri(), launch["set_sha256"]
            )
            with (
                patch(
                    "codex_devtools.live_mapper_gesture._run_native",
                    return_value=native_receipt,
                ) as dispatch,
                patch("sys.stdout", output),
            ):
                self.assertEqual(
                    main(
                        [
                            "ax",
                            "live-mapper-tab",
                            "--set",
                            str(set_path),
                            "--launcher-receipt",
                            str(receipt_path),
                            "--execute",
                        ]
                    ),
                    0,
                )
            argv = dispatch.call_args.args[0]
            for expected in (
                str(PID),
                set_path.resolve().as_uri(),
                launch["set_sha256"],
                LAUNCH_DATE,
                MAPPER_TITLE,
            ):
                self.assertIn(expected, argv)
            self.assertEqual(json.loads(output.getvalue())["status"], "paired")

    def test_cli_tab_manual_pin_form_remains_supported(self):
        set_bytes = b"exact selected Set bytes"
        with tempfile.TemporaryDirectory() as directory:
            set_path = Path(directory) / "row3-probe.als"
            set_path.write_bytes(set_bytes)
            output = io.StringIO()
            native_receipt = successful_tab_receipt(
                set_path.resolve().as_uri(), hashlib.sha256(set_bytes).hexdigest()
            )
            with (
                patch(
                    "codex_devtools.live_mapper_gesture._run_native",
                    return_value=native_receipt,
                ) as dispatch,
                patch("sys.stdout", output),
            ):
                self.assertEqual(
                    main(
                        [
                            "ax",
                            "live-mapper-tab",
                            "--pid",
                            str(PID),
                            "--set",
                            str(set_path),
                            "--set-sha256",
                            hashlib.sha256(set_bytes).hexdigest(),
                            "--mapper-window-title",
                            MAPPER_TITLE,
                            "--process-launch-date",
                            LAUNCH_DATE,
                            "--execute",
                        ]
                    ),
                    0,
                )
            self.assertIn(LAUNCH_DATE, dispatch.call_args.args[0])
            self.assertEqual(json.loads(output.getvalue())["status"], "paired")

    def test_cli_tab_receipt_mismatches_and_malformed_inputs_refuse_before_native(
        self,
    ):
        set_bytes = b"exact selected Set bytes"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            set_path = root / "row3-probe.als"
            set_path.write_bytes(set_bytes)
            receipt_path = root / "launcher-receipt.json"
            base_receipt = successful_launcher_receipt(set_path, set_bytes)
            cases = []

            for label, field, value in (
                ("schema", "format", "codex-devtools-live-mapper-gesture-v1"),
                ("uncertain launch", "status", "outcome_unknown"),
                ("wrong PID type", "pid", str(PID)),
                ("missing generation", "launch_date", ""),
                ("wrong Set hash", "set_sha256", "b" * 64),
            ):
                receipt = copy.deepcopy(base_receipt)
                if field in {"pid", "launch_date"}:
                    receipt["target_process"][field] = value
                else:
                    receipt[field] = value
                cases.append((label, set_path, receipt, []))

            other_set = root / "another-set.als"
            other_set.write_bytes(set_bytes)
            cases.append(("different Set URL", other_set, base_receipt, []))
            missing_mapper = copy.deepcopy(base_receipt)
            missing_mapper.pop("mapper_window")
            cases.append(("missing mapper", set_path, missing_mapper, []))
            cases.append(("non-object receipt", set_path, "not a receipt object", []))
            for label, override in (
                ("manual PID", ["--pid", str(PID + 1)]),
                ("manual Set hash", ["--set-sha256", "c" * 64]),
                ("manual launch date", ["--process-launch-date", "other"]),
                ("manual mapper title", ["--mapper-window-title", "other"]),
            ):
                complete = [
                    "--pid",
                    str(PID),
                    "--set-sha256",
                    base_receipt["set_sha256"],
                    "--process-launch-date",
                    LAUNCH_DATE,
                    "--mapper-window-title",
                    MAPPER_TITLE,
                ]
                complete[complete.index(override[0]) + 1] = override[1]
                cases.append((label, set_path, base_receipt, complete))

            for label, selected_set, receipt, overrides in cases:
                with self.subTest(case=label):
                    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
                    error = io.StringIO()
                    args = [
                        "ax",
                        "live-mapper-tab",
                        "--set",
                        str(selected_set),
                        "--launcher-receipt",
                        str(receipt_path),
                        *overrides,
                        "--execute",
                    ]
                    with (
                        patch(
                            "codex_devtools.live_mapper_gesture._run_native"
                        ) as dispatch,
                        patch("sys.stderr", error),
                    ):
                        self.assertEqual(main(args), 2)
                    self.assertIn("error:", error.getvalue())
                    dispatch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
