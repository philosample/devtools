import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from codex_devtools import ax_snapshot
from codex_devtools.cli import main


def native_result(pid: int) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        [],
        0,
        json.dumps(
            {
                "format": "codex-devtools-ax-snapshot-v1",
                "status": "observed",
                "target": {"pid": pid},
            }
        ),
        "",
    )


class AxSnapshotTests(unittest.TestCase):
    @unittest.skipUnless(Path("/usr/bin/xcrun").exists(), "Swift toolchain required")
    def test_focused_boolean_parser_preserves_present_missing_and_error_states(self):
        source = (
            Path(ax_snapshot.__file__)
            .with_name("ax_snapshot.swift")
            .read_text(encoding="utf-8")
        )
        helper_start = source.index("func recordBooleanAttribute(")
        helper_end = source.index("\nfunc exactWindowIndexIsInventoried", helper_start)
        helper = source[helper_start:helper_end]
        self.assertIn('("focused", kAXFocusedAttribute as String)', source)
        self.assertIn("recordBooleanAttribute(name, value: value, error: error", source)

        harness = (
            """import ApplicationServices
import Foundation
import CoreFoundation

"""
            + helper
            + """

var trueRecord: [String: Any] = [:]
var trueErrors: [String: Int32] = [:]
recordBooleanAttribute("focused", value: NSNumber(value: true), error: nil,
                       record: &trueRecord, errors: &trueErrors)
precondition(trueRecord["focused"] as? Bool == true && trueErrors.isEmpty)
precondition(trueRecord["focused_state"] as? String == "true")

var falseRecord: [String: Any] = [:]
var falseErrors: [String: Int32] = [:]
recordBooleanAttribute("focused", value: NSNumber(value: false), error: nil,
                       record: &falseRecord, errors: &falseErrors)
precondition(falseRecord["focused"] as? Bool == false && falseErrors.isEmpty)
precondition(falseRecord["focused_state"] as? String == "false")

var absentRecord: [String: Any] = [:]
var absentErrors: [String: Int32] = [:]
recordBooleanAttribute("focused", value: nil, error: nil,
                       record: &absentRecord, errors: &absentErrors)
precondition(absentRecord["focused"] == nil && absentErrors.isEmpty)
precondition(absentRecord["focused_state"] as? String == "absent")

var unsupportedRecord: [String: Any] = [:]
var unsupportedErrors: [String: Int32] = [:]
recordBooleanAttribute("focused", value: nil, error: -25205,
                       record: &unsupportedRecord, errors: &unsupportedErrors)
precondition(unsupportedRecord["focused"] == nil && unsupportedErrors["focused"] == -25205)
precondition(unsupportedRecord["focused_state"] as? String == "unsupported")

var errorRecord: [String: Any] = [:]
var errorErrors: [String: Int32] = [:]
recordBooleanAttribute("focused", value: nil, error: -25200,
                       record: &errorRecord, errors: &errorErrors)
precondition(errorRecord["focused"] == nil && errorErrors["focused"] == -25200)
precondition(errorRecord["focused_state"] as? String == "error")

var noValueRecord: [String: Any] = [:]
var noValueErrors: [String: Int32] = [:]
recordBooleanAttribute("focused", value: nil, error: -25212,
                       record: &noValueRecord, errors: &noValueErrors)
precondition(noValueRecord["focused"] == nil && noValueErrors["focused"] == -25212)
precondition(noValueRecord["focused_state"] as? String == "absent")

var wrongTypeRecord: [String: Any] = [:]
var wrongTypeErrors: [String: Int32] = [:]
recordBooleanAttribute("focused", value: "true", error: nil,
                       record: &wrongTypeRecord, errors: &wrongTypeErrors)
precondition(wrongTypeRecord["focused"] == nil && wrongTypeErrors["focused"] == -1)
precondition(wrongTypeRecord["focused_state"] as? String == "unknown_type")

var numberRecord: [String: Any] = [:]
var numberErrors: [String: Int32] = [:]
recordBooleanAttribute("focused", value: NSNumber(value: 1), error: nil,
                       record: &numberRecord, errors: &numberErrors)
precondition(numberRecord["focused"] == nil && numberErrors["focused"] == -1)
precondition(numberRecord["focused_state"] as? String == "unknown_type")
print("CFBoolean focus states and unavailable/error states preserved")
"""
        )
        with tempfile.TemporaryDirectory() as directory:
            source_path = Path(directory) / "ax-focused-attribute.swift"
            binary_path = Path(directory) / "ax-focused-attribute"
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
            self.assertIn(
                "CFBoolean focus states and unavailable/error states preserved",
                executed.stdout,
            )

    @unittest.skipUnless(Path("/usr/bin/xcrun").exists(), "Swift toolchain required")
    def test_exact_window_outside_inventory_cap_is_refused(self):
        source = (
            Path(ax_snapshot.__file__)
            .with_name("ax_snapshot.swift")
            .read_text(encoding="utf-8")
        )
        helper_start = source.index("func exactWindowIndexIsInventoried(")
        helper_end = source.index("\nfunc isTrackTitleBarCandidate", helper_start)
        helper = source[helper_start:helper_end]
        self.assertIn(
            "guard exactWindowIndexIsInventoried(selected[0].offset) else", source
        )

        harness = (
            """import Foundation
let maximumWindows = 64
"""
            + helper
            + """
precondition(exactWindowIndexIsInventoried(0))
precondition(exactWindowIndexIsInventoried(63))
precondition(!exactWindowIndexIsInventoried(64))
precondition(!exactWindowIndexIsInventoried(-1))
print("exact window beyond inventory cap refused")
"""
        )
        with tempfile.TemporaryDirectory() as directory:
            source_path = Path(directory) / "ax-window-inventory.swift"
            binary_path = Path(directory) / "ax-window-inventory"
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
            self.assertIn("exact window beyond inventory cap refused", executed.stdout)

    @unittest.skipUnless(Path("/usr/bin/xcrun").exists(), "Swift toolchain required")
    def test_hash_bucket_dedup_uses_cfequal_for_colliding_source_elements(self):
        source = (
            Path(ax_snapshot.__file__)
            .with_name("ax_snapshot.swift")
            .read_text(encoding="utf-8")
        )
        helper_start = source.index("func insertUniqueElement<Element>(")
        helper_end = source.index("\nfunc main()", helper_start)
        helper = source[helper_start:helper_end]
        self.assertIn("insertUniqueElement(", source)
        self.assertIn("hash: { CFHash($0 as CFTypeRef) }", source)
        self.assertIn("equal: { CFEqual($0 as CFTypeRef, $1 as CFTypeRef) }", source)

        harness = (
            """import CoreFoundation
import Foundation

"""
            + helper
            + """

final class CollidingElement: NSObject {
    let identifier: Int
    init(_ identifier: Int) { self.identifier = identifier }
    override var hash: Int { 17 }
    override func isEqual(_ object: Any?) -> Bool {
        guard let other = object as? CollidingElement else { return false }
        return identifier == other.identifier
    }
}

let first = CollidingElement(1)
let second = CollidingElement(2)
let equalCopy = CollidingElement(1)
precondition(CFHash(first) == CFHash(second))
precondition(!CFEqual(first as CFTypeRef, second as CFTypeRef))
var buckets = [CFHashCode: [CollidingElement]]()
precondition(insertUniqueElement(first, into: &buckets, hash: { CFHash($0) }, equal: {
    CFEqual($0 as CFTypeRef, $1 as CFTypeRef)
}))
precondition(insertUniqueElement(second, into: &buckets, hash: { CFHash($0) }, equal: {
    CFEqual($0 as CFTypeRef, $1 as CFTypeRef)
}))
precondition(!insertUniqueElement(equalCopy, into: &buckets, hash: { CFHash($0) }, equal: {
    CFEqual($0 as CFTypeRef, $1 as CFTypeRef)
}))
precondition(buckets[17]?.count == 2)
print("distinct collision retained; equal object deduplicated")
"""
        )
        with tempfile.TemporaryDirectory() as directory:
            source_path = Path(directory) / "ax-identity-collision.swift"
            binary_path = Path(directory) / "ax-identity-collision"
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
            self.assertIn(
                "distinct collision retained; equal object deduplicated",
                executed.stdout,
            )

    def test_window_inventory_reads_ax_document_for_exact_set_binding(self):
        source = (
            Path(ax_snapshot.__file__)
            .with_name("ax_snapshot.swift")
            .read_text(encoding="utf-8")
        )
        self.assertIn("axValue(window, kAXDocumentAttribute as String)", source)
        self.assertIn('windowRecord["document"] = bounded', source)

    @unittest.skipUnless(Path("/usr/bin/xcrun").exists(), "Swift toolchain required")
    def test_exact_window_focus_relations_use_cf_equal_and_preserve_unknowns(self):
        source = (
            Path(ax_snapshot.__file__)
            .with_name("ax_snapshot.swift")
            .read_text(encoding="utf-8")
        )
        helper_start = source.index("struct AXElementReferenceRead<Element>")
        helper_end = source.index("\nfunc decodeAXUIElementReference", helper_start)
        helper = source[helper_start:helper_end]
        self.assertIn("equal: sameAXElement", source)
        self.assertIn("func sameAXElement<Element: AnyObject>", source)
        self.assertNotIn("func sameAXUIElement(", source)
        self.assertIn(
            "if let exactWindowTitle = options.windowTitle, selected.count == 1", source
        )
        self.assertIn('result["focus_comparison"] = focusRelationRecord(', source)
        self.assertNotIn("CGEventPost", source)
        self.assertNotIn("AXPress", source)

        harness = (
            """import ApplicationServices
import CoreFoundation
import Foundation

"""
            + helper
            + """

final class Handle: NSObject {
    let name: String
    init(_ name: String) { self.name = name }
    override var hash: Int { 7 }
    override func isEqual(_ object: Any?) -> Bool {
        guard let other = object as? Handle else { return false }
        return name == other.name
    }
}

let selected = Handle("mapper")
let equalCopy = Handle("mapper")
let setWindow = Handle("set")
let equal: (Handle, Handle) -> Bool = sameAXElement
let noValue = AXError.noValue.rawValue
let unsupported = AXError.attributeUnsupported.rawValue
let otherError: Int32 = -25200

func read(_ handle: Handle) -> AXElementReferenceRead<Handle> {
    decodeAXElementReference(value: handle, axError: nil) { $0 as? Handle }
}
func relation(_ read: AXElementReferenceRead<Handle>) -> [String: Any] {
    axElementRelationRecord(read, selectedWindow: selected, equal: equal)
}
func state(_ record: [String: Any]) -> String? { record["state"] as? String }

precondition(CFHash(selected as CFTypeRef) == CFHash(setWindow as CFTypeRef))
precondition(!CFEqual(selected as CFTypeRef, setWindow as CFTypeRef))
let equalRelation = relation(read(equalCopy))
precondition(state(equalRelation) == "present")
precondition(equalRelation["relation_to_selected_window"] as? String == "equal")
let differentRelation = relation(read(setWindow))
precondition(state(differentRelation) == "present")
precondition(differentRelation["relation_to_selected_window"] as? String == "different")

let noValueRead = decodeAXElementReference(value: nil, axError: noValue) { $0 as? Handle }
let unsupportedRead = decodeAXElementReference(value: nil, axError: unsupported) { $0 as? Handle }
let errorRead = decodeAXElementReference(value: nil, axError: otherError) { $0 as? Handle }
let nilRead = decodeAXElementReference(value: nil, axError: nil) { $0 as? Handle }
let wrongTypeRead = decodeAXElementReference(value: "wrong type", axError: nil) { $0 as? Handle }
for (read, expectedState, expectedError) in [
    (noValueRead, "no_value", Optional(noValue)),
    (unsupportedRead, "unsupported", Optional(unsupported)),
    (errorRead, "error", Optional(otherError)),
    (nilRead, "success_nil", nil),
    (wrongTypeRead, "wrong_type", nil)
] {
    let record = relation(read)
    precondition(state(record) == expectedState)
    precondition((record["ax_error"] as? Int32) == expectedError)
    precondition(record["relation_to_selected_window"] == nil)
}

let evidence = focusRelationRecord(
    selectedWindow: selected, selectedWindowIndex: 3, selectedWindowTitle: "[mapper]",
    focusedWindow: read(equalCopy), focusedUIElement: read(setWindow),
    focusedElementWindow: read(setWindow), equal: equal
)
let appWindow = evidence["app_focused_window"] as! [String: Any]
let focusElement = evidence["app_focused_ui_element"] as! [String: Any]
let owner = evidence["focused_ui_element_ax_window"] as! [String: Any]
precondition(appWindow["relation_to_selected_window"] as? String == "equal")
precondition(state(focusElement) == "present")
precondition(owner["relation_to_selected_window"] as? String == "different")

let blockedEvidence = focusRelationRecord(
    selectedWindow: selected, selectedWindowIndex: 3, selectedWindowTitle: "[mapper]",
    focusedWindow: read(equalCopy), focusedUIElement: noValueRead,
    focusedElementWindow: nil, equal: equal
)
let blockedOwner = blockedEvidence["focused_ui_element_ax_window"] as! [String: Any]
precondition(blockedOwner["state"] as? String == "unreadable")
precondition(blockedOwner["blocked_by"] as? String == "focused_ui_element")
print("typed focus ownership relation states preserved")
"""
        )
        with tempfile.TemporaryDirectory() as directory:
            source_path = Path(directory) / "ax-focus-relation-boundary.swift"
            binary_path = Path(directory) / "ax-focus-relation-boundary"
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
            self.assertIn(
                "typed focus ownership relation states preserved", executed.stdout
            )

    @unittest.skipUnless(Path("/usr/bin/xcrun").exists(), "Swift toolchain required")
    def test_axchildren_decoder_preserves_unknowns_and_depth_limits(self):
        source = (
            Path(ax_snapshot.__file__)
            .with_name("ax_snapshot.swift")
            .read_text(encoding="utf-8")
        )
        helper_start = source.index("struct ChildrenRead<Element>")
        reference_start = source.index("\nstruct AXElementReferenceRead", helper_start)
        apply_start = source.index("\nfunc applyChildrenRead", reference_start)
        apply_end = source.index("\nfunc children(_ element", apply_start)
        helper = source[helper_start:reference_start] + source[apply_start:apply_end]
        self.assertIn("return decodeChildren(value: value, error: error)", source)
        self.assertIn("AXUIElementGetAttributeValueCount(", source)
        self.assertIn("countError: countError.rawValue", source)
        self.assertIn('record["children_count_error"]', source)
        self.assertEqual(source.count("applyChildrenRead("), 2)
        self.assertIn('"children_unverified": anyChildrenUnverified', source)

        harness = (
            """import ApplicationServices
import Foundation

"""
            + helper
            + """

let child = NSObject()
let noValue = AXError.noValue.rawValue
let unsupported = AXError.attributeUnsupported.rawValue
let otherError: Int32 = -25200

func check(_ read: ChildrenRead<NSObject>, state: String, error: Int32?,
           depth: Int, maxDepth: Int, unverified: Bool, truncatedExpected: Bool,
           elementCount: Int) {
    var record: [String: Any] = [:]
    var truncated = false
    var childrenUnverified = false
    let elements = applyChildrenRead(read, depth: depth, maxDepth: maxDepth,
                                     to: &record, truncated: &truncated,
                                     childrenUnverified: &childrenUnverified)
    precondition(read.state == state)
    precondition(read.error == error)
    precondition(childrenUnverified == unverified)
    precondition(truncated == truncatedExpected)
    precondition((record["children_state"] as? String) == state)
    precondition((record["children_error"] as? Int32) == error)
    precondition(elements.count == elementCount)
}

check(decodeChildren(value: [child], error: nil, decodeArray: { $0 as? [NSObject] }),
      state: "array", error: nil, depth: 0, maxDepth: 2,
      unverified: false, truncatedExpected: false, elementCount: 1)
check(decodeChildren(value: [], error: nil, decodeArray: { $0 as? [NSObject] }),
      state: "array", error: nil, depth: 2, maxDepth: 2,
      unverified: false, truncatedExpected: false, elementCount: 0)
check(decodeChildren(value: [child], error: nil, decodeArray: { $0 as? [NSObject] }),
      state: "array", error: nil, depth: 2, maxDepth: 2,
      unverified: true, truncatedExpected: true, elementCount: 1)
check(decodeChildren(value: nil, error: nil, decodeArray: { $0 as? [NSObject] }),
      state: "malformed", error: -1, depth: 0, maxDepth: 2,
      unverified: true, truncatedExpected: true, elementCount: 0)
check(decodeChildren(value: "not an AX array", error: nil, decodeArray: { $0 as? [NSObject] }),
      state: "malformed", error: -1, depth: 0, maxDepth: 2,
      unverified: true, truncatedExpected: true, elementCount: 0)
check(decodeChildren(value: nil, error: unsupported, decodeArray: { $0 as? [NSObject] }),
      state: "error", error: unsupported, depth: 0, maxDepth: 2,
      unverified: true, truncatedExpected: true, elementCount: 0)
check(decodeChildren(value: nil, error: otherError, decodeArray: { $0 as? [NSObject] }),
      state: "error", error: otherError, depth: 0, maxDepth: 2,
      unverified: true, truncatedExpected: true, elementCount: 0)
check(decodeChildren(value: nil, error: noValue, decodeArray: { $0 as? [NSObject] }),
      state: "no_value", error: noValue, depth: 2, maxDepth: 2,
      unverified: true, truncatedExpected: false, elementCount: 0)
let countedEmpty = decodeChildren(value: nil, error: noValue,
                                  countError: AXError.success.rawValue, count: 0,
                                  decodeArray: { $0 as? [NSObject] })
check(countedEmpty, state: "counted_empty", error: noValue, depth: 2, maxDepth: 2,
      unverified: false, truncatedExpected: false, elementCount: 0)
precondition(countedEmpty.countError == AXError.success.rawValue)
precondition(countedEmpty.count == 0)
let countedNonEmpty = decodeChildren(value: nil, error: noValue,
                                     countError: AXError.success.rawValue, count: 1,
                                     decodeArray: { $0 as? [NSObject] })
check(countedNonEmpty, state: "no_value", error: noValue, depth: 2, maxDepth: 2,
      unverified: true, truncatedExpected: false, elementCount: 0)
let countReadError = decodeChildren(value: nil, error: noValue,
                                    countError: otherError, count: nil,
                                    decodeArray: { $0 as? [NSObject] })
check(countReadError, state: "no_value", error: noValue, depth: 2, maxDepth: 2,
      unverified: true, truncatedExpected: false, elementCount: 0)
print("AXChildren unverified states and depth limits preserved")
"""
        )
        with tempfile.TemporaryDirectory() as directory:
            source_path = Path(directory) / "ax-children-boundary.swift"
            binary_path = Path(directory) / "ax-children-boundary"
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
            self.assertIn(
                "AXChildren unverified states and depth limits preserved",
                executed.stdout,
            )

    def test_cli_serializes_native_snapshot(self):
        expected = {
            "format": "codex-devtools-ax-snapshot-v1",
            "status": "observed",
            "target": {"pid": 84769},
        }
        output = io.StringIO()
        with (
            patch("codex_devtools.ax_snapshot.snapshot", return_value=expected) as read,
            redirect_stdout(output),
        ):
            self.assertEqual(
                main(
                    [
                        "ax",
                        "snapshot",
                        "--pid",
                        "84769",
                        "--window-title",
                        "Settings",
                    ]
                ),
                0,
            )
        self.assertEqual(json.loads(output.getvalue()), expected)
        read.assert_called_once_with(
            84769,
            window_title="Settings",
            max_elements=500,
            max_depth=10,
        )

    @unittest.skipUnless(Path("/usr/bin/xcrun").exists(), "Swift toolchain required")
    def test_track_selection_attribute_preserves_typed_unavailable_states(self):
        source = (
            Path(ax_snapshot.__file__)
            .with_name("ax_snapshot.swift")
            .read_text(encoding="utf-8")
        )
        helper_start = source.index("func isTrackTitleBarCandidate(")
        helper_end = source.index("\nfunc attributeText", helper_start)
        helper = source[helper_start:helper_end]
        self.assertIn('axValue(element, "AXSelected")', source)
        harness = (
            """import ApplicationServices
import CoreFoundation
import Foundation

"""
            + helper
            + """

func state(_ record: [String: Any]) -> String { record["state"] as? String ?? "" }
let yes = trackSelectionAttributeRecord(value: NSNumber(value: true), error: nil)
let no = trackSelectionAttributeRecord(value: NSNumber(value: false), error: nil)
precondition(state(yes) == "present" && yes["selected"] as? Bool == true)
precondition(state(no) == "present" && no["selected"] as? Bool == false)
let unsupported = trackSelectionAttributeRecord(value: nil, error: AXError.attributeUnsupported.rawValue)
let noValue = trackSelectionAttributeRecord(value: nil, error: AXError.noValue.rawValue)
let failure = trackSelectionAttributeRecord(value: nil, error: AXError.cannotComplete.rawValue)
let malformed = trackSelectionAttributeRecord(value: NSNumber(value: 1), error: nil)
let successfulNil = trackSelectionAttributeRecord(value: nil, error: nil)
precondition(state(unsupported) == "unsupported" && unsupported["ax_error"] as? Int32 == AXError.attributeUnsupported.rawValue)
precondition(state(noValue) == "no_value" && noValue["ax_error"] as? Int32 == AXError.noValue.rawValue)
precondition(state(failure) == "read_error" && failure["ax_error"] as? Int32 == AXError.cannotComplete.rawValue)
precondition(state(malformed) == "malformed" && malformed["selected"] == nil)
precondition(state(successfulNil) == "malformed")
precondition(isTrackTitleBarCandidate("SessionView.Track[24].TitleBar"))
precondition(!isTrackTitleBarCandidate("SessionView.ReturnTrack[0].TitleBar"))
print("AXSelected boolean, unsupported, no_value, error and malformed states preserved")
"""
        )
        with tempfile.TemporaryDirectory() as directory:
            source_path = Path(directory) / "ax-selected-state.swift"
            binary_path = Path(directory) / "ax-selected-state"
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
            self.assertIn("AXSelected boolean, unsupported", executed.stdout)

    def test_snapshot_opt_in_passes_only_read_only_observation_flag(self):
        with (
            patch.object(ax_snapshot.platform, "system", return_value="Darwin"),
            patch.object(
                ax_snapshot.subprocess, "run", return_value=native_result(84769)
            ) as run,
        ):
            ax_snapshot.snapshot(
                84769,
                window_title="Markov Row7 Disconnected",
                capture_metadata=True,
                expected_live_beta_generation=1_797_765_217_701_236,
                observe_track_selection=True,
            )
        args, _ = run.call_args
        self.assertEqual(
            args[0][2:],
            [
                "--pid",
                "84769",
                "--max-elements",
                "500",
                "--max-depth",
                "10",
                "--window-title",
                "Markov Row7 Disconnected",
                "--capture-metadata",
                "--expected-live-beta-generation",
                "1797765217701236",
                "--observe-track-selection",
            ],
        )

    def test_cli_preserves_mapper_focused_descendant_and_ax_error(self):
        expected = {
            "format": "codex-devtools-ax-snapshot-v1",
            "status": "observed",
            "target": {"pid": 12358, "bundle_identifier": "com.ableton.live"},
            "windows": [{"index": 1, "title": "[tr1000_expression_editor]"}],
            "trees": [
                {
                    "window_index": 1,
                    "elements": [
                        {
                            "index": 4,
                            "parent_index": 2,
                            "role": "AXButton",
                            "focused": True,
                        },
                        {
                            "index": 5,
                            "role": "AXGroup",
                            "attribute_errors": {"focused": -25205},
                        },
                    ],
                }
            ],
        }
        output = io.StringIO()
        with (
            patch("codex_devtools.ax_snapshot.snapshot", return_value=expected),
            redirect_stdout(output),
        ):
            self.assertEqual(
                main(
                    [
                        "ax",
                        "snapshot",
                        "--pid",
                        "12358",
                        "--window-title",
                        "[tr1000_expression_editor]",
                    ]
                ),
                0,
            )
        rendered = json.loads(output.getvalue())
        self.assertEqual(rendered["trees"][0]["elements"][0]["focused"], True)
        self.assertEqual(
            rendered["trees"][0]["elements"][1]["attribute_errors"]["focused"], -25205
        )

    def test_exact_pid_and_bounds_are_passed_to_native_reader(self):
        with (
            patch.object(ax_snapshot.platform, "system", return_value="Darwin"),
            patch.object(
                ax_snapshot.subprocess, "run", return_value=native_result(84769)
            ) as run,
        ):
            result = ax_snapshot.snapshot(
                84769,
                window_title="Settings",
                max_elements=120,
                max_depth=6,
            )
        self.assertEqual(result["target"]["pid"], 84769)
        args, kwargs = run.call_args
        self.assertEqual(args[0][0], "/usr/bin/swift")
        self.assertIn("ax_snapshot.swift", args[0][1])
        self.assertEqual(
            args[0][2:],
            [
                "--pid",
                "84769",
                "--max-elements",
                "120",
                "--max-depth",
                "6",
                "--window-title",
                "Settings",
            ],
        )
        self.assertEqual(
            kwargs,
            {"check": False, "capture_output": True, "text": True, "timeout": 30},
        )

    def test_rejects_invalid_pid_or_bounds_before_native_call(self):
        with (
            patch.object(ax_snapshot.platform, "system", return_value="Darwin"),
            patch.object(ax_snapshot.subprocess, "run") as run,
        ):
            for arguments in (
                {"pid": 0},
                {"pid": 2_147_483_648},
                {"pid": 123, "max_elements": 0},
                {"pid": 123, "max_elements": 2049},
                {"pid": 123, "max_depth": -1},
                {"pid": 123, "max_depth": 33},
                {"pid": 123, "window_title": ""},
            ):
                with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                    ax_snapshot.snapshot(**arguments)
        run.assert_not_called()

    def test_non_macos_is_rejected_without_launching_native_reader(self):
        with (
            patch.object(ax_snapshot.platform, "system", return_value="Linux"),
            patch.object(ax_snapshot.subprocess, "run") as run,
            self.assertRaisesRegex(ValueError, "require macOS"),
        ):
            ax_snapshot.snapshot(123)
        run.assert_not_called()

    def test_rejects_native_pid_mismatch_and_invalid_json(self):
        for stdout in (
            json.dumps(
                {
                    "format": "codex-devtools-ax-snapshot-v1",
                    "status": "observed",
                    "target": {"pid": 321},
                }
            ),
            "not json",
        ):
            with (
                patch.object(ax_snapshot.platform, "system", return_value="Darwin"),
                patch.object(
                    ax_snapshot.subprocess,
                    "run",
                    return_value=subprocess.CompletedProcess([], 0, stdout, ""),
                ),
                self.assertRaises(ValueError),
            ):
                ax_snapshot.snapshot(123)


if __name__ == "__main__":
    unittest.main()
