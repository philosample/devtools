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
        helpers_start = source.index("func stringAttribute(")
        helpers_end = source.index("\nfunc actionNames(", helpers_start)
        controls_start = source.index("func exactControls(")
        controls_end = source.index("\nfunc validateControlIdentity(", controls_start)
        harness = f"""
import Foundation
typealias AXUIElement = FakeAXElement
typealias CFHashCode = Int
let maxElements = 1500
let maxDepth = 12
let maxTransportIdentityElements = 2048
let maxTransportIdentityDepth = 32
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
func CFHash(_ element: AXUIElement) -> CFHashCode {{ element.identity }}
func require(_ condition: @autoclosure () throws -> Bool, _ message: String) throws {{
    if try !condition() {{ throw TransportFailure(phase: phase, message: message) }}
}}
final class FakeAXElement {{
    let identity: Int
    var attributes: [String: Any]
    var children: [FakeAXElement] = []
    var failingAttributes: Set<String> = []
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
func axValue(_ element: AXUIElement, _ attribute: String) throws -> Any? {{
    if element.failingAttributes.contains(attribute) {{
        throw TransportFailure(phase: phase, message: "AX read \\(attribute) failed")
    }}
    if attribute == kAXChildrenAttribute {{ return element.children }}
    return element.attributes[attribute]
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
let observed = try exactControls(makeTree(1810))
precondition(observed.count == 5)
let knownTitleBar = makeTree(20)
let closeButton = FakeAXElement(6000, role: "AXButton")
closeButton.attributes[kAXSubroleAttribute] = "AXCloseButton"
closeButton.failingAttributes.insert(kAXDescriptionAttribute)
knownTitleBar.children.append(closeButton)
let controlsWithKnownTitleBar = try exactControls(knownTitleBar)
precondition(controlsWithKnownTitleBar.count == 5)
let unrelatedGroup = makeTree(20)
unrelatedGroup.children.append(
    FakeAXElement(6100, role: "AXGroup", description: "Mixer", identifier: "Live.Group[0]")
)
let opaqueGroup = FakeAXElement(6101, role: "AXGroup")
opaqueGroup.failingAttributes.insert("AXIdentifier")
opaqueGroup.failingAttributes.insert(kAXDescriptionAttribute)
unrelatedGroup.children.append(opaqueGroup)
let controlsWithUnrelatedGroup = try exactControls(unrelatedGroup)
precondition(controlsWithUnrelatedGroup.count == 5)
let wrongRoleIdentifier = makeTree(20)
wrongRoleIdentifier.children.append(
    FakeAXElement(6200, role: "AXGroup", identifier: "Transport.Play")
)
try expectRefusal("role or identity mismatch", {{ _ = try exactControls(wrongRoleIdentifier) }}, label: "wrong-role ID-only")
let wrongRoleDescription = makeTree(20)
wrongRoleDescription.children.append(
    FakeAXElement(6300, role: "AXGroup", description: "Play")
)
try expectRefusal("role or identity mismatch", {{ _ = try exactControls(wrongRoleDescription) }}, label: "wrong-role description-only")
let wrongRolePair = makeTree(20)
wrongRolePair.children.append(
    FakeAXElement(6400, role: "AXGroup", description: "Play", identifier: "Transport.Play")
)
try expectRefusal("role or identity mismatch", {{ _ = try exactControls(wrongRolePair) }}, label: "wrong-role paired claim")
try expectRefusal("element bound") {{ _ = try elementTree([makeTree(1810)]) }}
try expectRefusal("element bound") {{ _ = try exactControls(makeTree(2049)) }}
try expectRefusal("bounds are invalid") {{ _ = try elementTree([makeTree(20)], maximumElements: 0, maximumDepth: 32) }}
try expectRefusal("duplicate exact transport control") {{ _ = try exactControls(makeTree(1810, duplicatePlay: true)) }}
let incompleteTree = makeTree(20)
incompleteTree.failingAttributes.insert(kAXChildrenAttribute)
try expectRefusal("AX read AXChildren failed") {{ _ = try exactControls(incompleteTree) }}
let unidentifiedCandidate = makeTree(20)
let unclearButton = FakeAXElement(7000, role: "AXButton")
unclearButton.failingAttributes.insert(kAXDescriptionAttribute)
unidentifiedCandidate.children.append(unclearButton)
try expectRefusal("AX read AXDescription failed") {{ _ = try exactControls(unidentifiedCandidate) }}
let incomplete = makeTree(20)
findElement(incomplete, identifier: "Transport.Play")!.failingAttributes.insert("AXDescription")
try expectRefusal("AX read AXDescription failed") {{ _ = try exactControls(incomplete) }}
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
