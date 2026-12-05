import subprocess
import tempfile
import unittest
from pathlib import Path


@unittest.skipUnless(Path("/usr/bin/xcrun").exists(), "Swift toolchain required")
class LiveTransportIdentityBoundsTests(unittest.TestCase):
    def test_actual_swift_tree_and_control_identity_functions(self):
        source = (
            Path(__file__).resolve().parents[1]
            / "codex_devtools"
            / "live_transport.swift"
        ).read_text(encoding="utf-8")
        helpers_start = source.index("func axValue(")
        helpers_end = source.index("\nfunc actionNames(", helpers_start)
        controls_start = source.index("func exactControls(")
        controls_end = source.index("\nfunc validateControlIdentity(", controls_start)
        self.assertIn(
            "initialTransportControls(setWindow, action: options.action)",
            source,
        )
        harness = f"""
import Foundation
typealias AXUIElement = FakeAXElement
typealias CFTypeRef = Any
typealias CFHashCode = Int
let maxElements = 1500
let maxDepth = 12
let maxObservationElements = 2048
let maxObservationDepth = 32
let kAXRoleAttribute = "AXRole"
let kAXSubroleAttribute = "AXSubrole"
let kAXDescriptionAttribute = "AXDescription"
let kAXChildrenAttribute = "AXChildren"
let kAXValueAttribute = "AXValue"
let kAXEnabledAttribute = "AXEnabled"
let kAXButtonRole = "AXButton"
let kAXCheckBoxRole = "AXCheckBox"
var phase = "identity"
struct TransportFailure: Error {{ let phase: String; let message: String }}
struct Control {{ let name: String; let element: AXUIElement; let value: Int? }}
enum AXError: Int32 {{
    case success = 0
    case failure = -25200
    case invalidUIElement = -25202
    case cannotComplete = -25204
    case attributeUnsupported = -25205
    case noValue = -25212
}}
func CFHash(_ element: AXUIElement) -> CFHashCode {{ element.identity }}
func require(_ condition: @autoclosure () throws -> Bool, _ message: String) throws {{
    if try !condition() {{ throw TransportFailure(phase: phase, message: message) }}
}}
final class FakeAXElement {{
    let identity: Int
    var attributes: [String: Any]
    var children: [FakeAXElement] = []
    var failingAttributes: Set<String> = []
    var attributeErrors: [String: AXError] = [:]
    init(_ identity: Int, role: String, description: String? = nil, identifier: String? = nil,
         value: Any? = nil, enabled: Any? = nil) {{
        self.identity = identity
        self.attributes = ["AXRole": role]
        if let description {{ attributes["AXDescription"] = description }}
        if let identifier {{ attributes["AXIdentifier"] = identifier }}
        if let value {{ attributes["AXValue"] = value }}
        if let enabled {{ attributes["AXEnabled"] = enabled }}
    }}
}}
func AXUIElementSetMessagingTimeout(_ element: AXUIElement, _ timeout: Double) {{}}
func AXUIElementCopyAttributeValue(
    _ element: AXUIElement,
    _ attribute: CFString,
    _ output: inout CFTypeRef?
) -> AXError {{
    let name = attribute as String
    if element.failingAttributes.contains(name) {{ return .cannotComplete }}
    if let error = element.attributeErrors[name] {{ return error }}
    if name == kAXChildrenAttribute {{ output = element.children; return .success }}
    guard let value = element.attributes[name] else {{ return .noValue }}
    output = value
    return .success
}}
{source[helpers_start:helpers_end]}
{source[controls_start:controls_end]}
func makeTree(_ total: Int, duplicatePlay: Bool = false) -> AXUIElement {{
    let root = FakeAXElement(1, role: "AXWindow")
    var next = 2
    var remaining = max(0, total - 6)
    var sizes: [Int] = []
    for capacity in [4, 16, 64, 256, 1024, 2048] {{
        let size = min(capacity, remaining)
        sizes.append(size)
        remaining -= size
    }}
    precondition(remaining == 0)
    var parents = [root]
    var finalGroups: [FakeAXElement] = []
    for size in sizes where size > 0 {{
        var level: [FakeAXElement] = []
        for index in 0..<size {{
            let group = FakeAXElement(next, role: "AXGroup")
            parents[index % parents.count].children.append(group)
            level.append(group)
            next += 1
        }}
        parents = level
        finalGroups = level
    }}
    let specs: [(String, String, String, Any?)] = [
        ("Play", "AXCheckBox", "Transport.Play", NSNumber(value: 0)),
        ("Stop", "AXButton", "Transport.Stop", nil),
        ("Link", "AXCheckBox", "Transport.AbletonLink", NSNumber(value: 0)),
        ("Arrangement Record", "AXCheckBox", "Transport.GlobalRecord", NSNumber(value: 0)),
        ("Session Record", "AXCheckBox", "Transport.SessionRecord", NSNumber(value: 0)),
    ]
    for (index, (name, role, identifier, value)) in specs.enumerated() {{
        finalGroups[index % finalGroups.count].children.append(
            FakeAXElement(next, role: role, description: name, identifier: identifier,
                          value: value, enabled: NSNumber(value: 1))
        )
        next += 1
    }}
    if duplicatePlay {{
        finalGroups[0].children.append(FakeAXElement(next, role: "AXCheckBox", description: "Play",
                                                     identifier: "Transport.Play", value: NSNumber(value: 0),
                                                     enabled: NSNumber(value: 1)))
        next += 1
    }}
    return root
}}
func expectRefusal(_ message: String, _ work: () throws -> Void, label: String = "refusal") throws {{
    do {{ try work(); throw TransportFailure(phase: "test", message: "expected refusal: \\(label)") }}
    catch let error as TransportFailure {{
        if error.phase == "test" || !error.message.contains(message) {{ throw error }}
    }}
}}
func findElement(_ root: AXUIElement, identifier: String) -> AXUIElement? {{
    if root.attributes["AXIdentifier"] as? String == identifier {{ return root }}
    for child in root.children {{
        if let found = findElement(child, identifier: identifier) {{ return found }}
    }}
    return nil
}}
let observed = try inspectTransportControls(makeTree(1810))
precondition(observed.controls.count == 5)
precondition(observed.observedElementCount == 1810)
precondition(observed.observedMaximumDepth == 7)
precondition(!observed.actionGuardWithinBounds)
let inspectSelection = try initialTransportControls(makeTree(1810), action: "inspect")
precondition(inspectSelection.controls.count == 5)
precondition(inspectSelection.guardedActionEligible == false)
try expectRefusal("element bound") {{
    _ = try initialTransportControls(makeTree(1810), action: "play")
}}
let smallObserved = try inspectTransportControls(makeTree(1500))
precondition(smallObserved.actionGuardWithinBounds)
let smallAction = try exactControls(makeTree(1500))
precondition(smallAction.count == 5)
let overActionBound = try inspectTransportControls(makeTree(1501))
precondition(!overActionBound.actionGuardWithinBounds)
try expectRefusal("element bound") {{ _ = try exactControls(makeTree(1501)) }}
let readOnlyDeep = makeTree(20)
var readOnlyDeepParent = readOnlyDeep.children[0]
for index in 8000...8012 {{
    let child = FakeAXElement(index, role: "AXGroup")
    readOnlyDeepParent.children.append(child)
    readOnlyDeepParent = child
}}
let inspectedDeep = try inspectTransportControls(readOnlyDeep)
precondition(!inspectedDeep.actionGuardWithinBounds)
try expectRefusal("depth bound") {{ _ = try exactControls(readOnlyDeep) }}
let knownTitleBar = makeTree(20)
let closeButton = FakeAXElement(6000, role: "AXButton")
closeButton.attributes[kAXSubroleAttribute] = "AXCloseButton"
closeButton.failingAttributes.insert(kAXDescriptionAttribute)
knownTitleBar.children.append(closeButton)
let controlsWithKnownTitleBar = try inspectTransportControls(knownTitleBar)
precondition(controlsWithKnownTitleBar.controls.count == 5)
let unrelatedGroup = makeTree(20)
unrelatedGroup.children.append(
    FakeAXElement(6100, role: "AXGroup", description: "Mixer", identifier: "Live.Group[0]")
)
let opaqueGroup = FakeAXElement(6101, role: "AXGroup")
opaqueGroup.attributes["AXIdentifier"] = "ignored.Unsupported"
opaqueGroup.attributes[kAXDescriptionAttribute] = "ignored.Unsupported"
opaqueGroup.attributeErrors["AXIdentifier"] = .attributeUnsupported
opaqueGroup.attributeErrors[kAXDescriptionAttribute] = .noValue
unrelatedGroup.children.append(opaqueGroup)
let noValueGroup = FakeAXElement(6102, role: "AXGroup")
noValueGroup.attributeErrors["AXIdentifier"] = .noValue
noValueGroup.attributeErrors[kAXDescriptionAttribute] = .attributeUnsupported
unrelatedGroup.children.append(noValueGroup)
let controlsWithUnrelatedGroup = try inspectTransportControls(unrelatedGroup)
precondition(controlsWithUnrelatedGroup.controls.count == 5)
let wrongRoleIdentifier = makeTree(20)
wrongRoleIdentifier.children.append(
    FakeAXElement(6200, role: "AXGroup", identifier: "Transport.Play")
)
try expectRefusal("role or identity mismatch", {{ _ = try inspectTransportControls(wrongRoleIdentifier) }}, label: "wrong-role ID-only")
let wrongRoleDescription = makeTree(20)
wrongRoleDescription.children.append(
    FakeAXElement(6300, role: "AXGroup", description: "Play")
)
try expectRefusal("role or identity mismatch", {{ _ = try inspectTransportControls(wrongRoleDescription) }}, label: "wrong-role description-only")
let wrongRolePair = makeTree(20)
wrongRolePair.children.append(
    FakeAXElement(6400, role: "AXGroup", description: "Play", identifier: "Transport.Play")
)
try expectRefusal("role or identity mismatch", {{ _ = try inspectTransportControls(wrongRolePair) }}, label: "wrong-role paired claim")
let transientIdentifierClaim = makeTree(20)
let transientID = FakeAXElement(6500, role: "AXGroup", description: "Mixer", identifier: "Transport.Play")
transientID.attributeErrors["AXIdentifier"] = .cannotComplete
transientIdentifierClaim.children.append(transientID)
try expectRefusal("AX read AXIdentifier failed (-25204)", {{ _ = try inspectTransportControls(transientIdentifierClaim) }}, label: "transient ID read")
let transientDescriptionClaim = makeTree(20)
let transientDescription = FakeAXElement(6501, role: "AXGroup", description: "Play", identifier: "Live.Group[1]")
transientDescription.attributeErrors[kAXDescriptionAttribute] = .cannotComplete
transientDescriptionClaim.children.append(transientDescription)
try expectRefusal("AX read AXDescription failed (-25204)", {{ _ = try inspectTransportControls(transientDescriptionClaim) }}, label: "transient description read")
let staleIdentifierClaim = makeTree(20)
let staleID = FakeAXElement(6502, role: "AXGroup", description: "Mixer", identifier: "Transport.Play")
staleID.attributeErrors["AXIdentifier"] = .invalidUIElement
staleIdentifierClaim.children.append(staleID)
try expectRefusal("AX read AXIdentifier failed (-25202)", {{ _ = try inspectTransportControls(staleIdentifierClaim) }}, label: "stale ID read")
let unknownDescriptionClaim = makeTree(20)
let unknownDescription = FakeAXElement(6503, role: "AXGroup", description: "Play", identifier: "Live.Group[3]")
unknownDescription.attributeErrors[kAXDescriptionAttribute] = .failure
unknownDescriptionClaim.children.append(unknownDescription)
try expectRefusal("AX read AXDescription failed (-25200)", {{ _ = try inspectTransportControls(unknownDescriptionClaim) }}, label: "unknown description read")
let doublyUnreadableClaim = makeTree(20)
let unreadable = FakeAXElement(6504, role: "AXGroup", description: "Play", identifier: "Transport.Play")
unreadable.attributeErrors["AXIdentifier"] = .cannotComplete
unreadable.attributeErrors[kAXDescriptionAttribute] = .invalidUIElement
doublyUnreadableClaim.children.append(unreadable)
try expectRefusal("AX read AXIdentifier failed (-25204)", {{ _ = try inspectTransportControls(doublyUnreadableClaim) }}, label: "reserved but unreadable claim")
try expectRefusal("element bound") {{ _ = try exactControls(makeTree(1810)) }}
try expectRefusal("element bound") {{ _ = try elementTree([makeTree(1810)]) }}
try expectRefusal("element bound") {{ _ = try exactControls(makeTree(2049)) }}
try expectRefusal("element bound") {{ _ = try inspectTransportControls(makeTree(2049)) }}
try expectRefusal("bounds are invalid") {{ _ = try elementTree([makeTree(20)], maximumElements: 0, maximumDepth: 32) }}
try expectRefusal("duplicate exact transport control") {{ _ = try exactControls(makeTree(20, duplicatePlay: true)) }}
let incompleteTree = makeTree(20)
incompleteTree.failingAttributes.insert(kAXChildrenAttribute)
try expectRefusal("AX read AXChildren failed") {{ _ = try exactControls(incompleteTree) }}
let unidentifiedCandidate = makeTree(20)
let unclearButton = FakeAXElement(7000, role: "AXButton")
unclearButton.failingAttributes.insert(kAXDescriptionAttribute)
unidentifiedCandidate.children.append(unclearButton)
try expectRefusal("AX read AXDescription failed") {{ _ = try inspectTransportControls(unidentifiedCandidate) }}
let incomplete = makeTree(20)
findElement(incomplete, identifier: "Transport.Play")!.failingAttributes.insert("AXDescription")
try expectRefusal("AX read AXDescription failed") {{ _ = try inspectTransportControls(incomplete) }}
let missingIdentity = makeTree(20)
findElement(missingIdentity, identifier: "Transport.Play")!.attributes.removeValue(forKey: "AXIdentifier")
try expectRefusal("role or identity mismatch") {{ _ = try exactControls(missingIdentity) }}
let deepRoot = makeTree(20)
var parent = deepRoot.children[0]
for index in 5000...5032 {{
    let child = FakeAXElement(index, role: "AXGroup")
    parent.children.append(child)
    parent = child
}}
try expectRefusal("depth bound") {{ _ = try exactControls(deepRoot) }}
try expectRefusal("depth bound") {{ _ = try inspectTransportControls(deepRoot) }}
"""
        with tempfile.TemporaryDirectory(dir="/private/tmp") as temporary:
            root = Path(temporary)
            source_path = root / "identity-bounds.swift"
            binary = root / "identity-bounds"
            source_path.write_text(harness, encoding="utf-8")
            compiled = subprocess.run(
                ["/usr/bin/xcrun", "swiftc", str(source_path), "-o", str(binary)],
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            self.assertEqual(compiled.returncode, 0, compiled.stderr)
            result = subprocess.run(
                [str(binary)], capture_output=True, text=True, check=False, timeout=5
            )
        self.assertEqual(result.returncode, 0, result.stderr)
