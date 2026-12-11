// Exact-name TR Expression mapper launcher and one-PID paired Tab observer.
import ApplicationServices
import AppKit
import CoreGraphics
import CryptoKit
import Foundation

let receiptFormat = "codex-devtools-live-mapper-gesture-v2"
let liveBundleID = "com.ableton.live"
let deviceIdentifier = "TrackView.Device[0]"
let controlDescription = "tr1000_expression_open_editor"
let mapperWindowTitle = "[tr1000_expression_editor]"
let maximumElements = 1500

struct Options {
    var action = ""
    var pid: pid_t = 0
    var setURL = ""
    var setSHA256 = ""
    var processLaunchDate = ""
    var deviceTitle = ""
    var mapperTitle = ""
    var execute = false
}

struct AXNode<Element> {
    let element: Element
    let parentChain: [Element]
}

struct MapperObservation {
    let record: [String: Any]
    let mapper: AXUIElement
    let focusedWindow: AXUIElement
    let focusedElementOwner: AXUIElement
}

func newlyAddedHandles<Handle>(before: [Handle], after: [Handle], equal: (Handle, Handle) -> Bool) -> [Handle] {
    after.filter { candidate in !before.contains(where: { equal($0, candidate) }) }
}

func uniqueNewMapper<Handle>(before: [Handle], after: [Handle], title: (Handle) -> String?, equal: (Handle, Handle) -> Bool) -> Handle? {
    let added = newlyAddedHandles(before: before, after: after, equal: equal)
    guard added.count == 1, let candidate = added.first, title(candidate) == mapperWindowTitle else { return nil }
    return candidate
}

func mapperLocalFocus<Handle>(focusedWindow: Handle?, focusedElementOwner: Handle?, mapper: Handle, equal: (Handle, Handle) -> Bool) -> Bool {
    guard let focusedWindow, let focusedElementOwner else { return false }
    return equal(focusedWindow, mapper) && equal(focusedElementOwner, mapper)
}

func cfHandleEqual(_ lhs: AnyObject, _ rhs: AnyObject) -> Bool {
    CFEqual(lhs as CFTypeRef, rhs as CFTypeRef)
}

func sameElement(_ lhs: SyntheticHandle, _ rhs: SyntheticHandle) -> Bool {
    cfHandleEqual(lhs, rhs)
}

func mapperHandlePreserved<Handle: AnyObject>(before: Handle, after: Handle) -> Bool {
    cfHandleEqual(before, after)
}

final class SyntheticHandle: NSObject {
    let name: String
    let title: String?
    init(_ name: String, _ title: String? = nil) { self.name = name; self.title = title }
    override var hash: Int { 7 }
    override func isEqual(_ object: Any?) -> Bool {
        guard let other = object as? SyntheticHandle else { return false }
        return name == other.name
    }
}

func runSyntheticIdentityContractTests() -> Never {
    let oldSet = SyntheticHandle("set", "Project")
    let newMapper = SyntheticHandle("mapper", mapperWindowTitle)
    let duplicate = SyntheticHandle("duplicate", mapperWindowTitle)
    let unrelated = SyntheticHandle("other", "Settings")
    let equal: (SyntheticHandle, SyntheticHandle) -> Bool = sameElement
    let sameTitleReplacement = SyntheticHandle("replacement", mapperWindowTitle)
    let sameMapperCopy = SyntheticHandle("mapper", mapperWindowTitle)
    guard newlyAddedHandles(before: [oldSet], after: [SyntheticHandle("set", "Project"), newMapper], equal: equal).count == 1,
          uniqueNewMapper(before: [oldSet], after: [SyntheticHandle("set", "Project"), newMapper], title: { $0.title }, equal: equal)?.name == "mapper",
          uniqueNewMapper(before: [oldSet], after: [oldSet, newMapper, duplicate], title: { $0.title }, equal: equal) == nil,
          uniqueNewMapper(before: [oldSet], after: [oldSet, newMapper, unrelated], title: { $0.title }, equal: equal) == nil,
          CFHash(oldSet as CFTypeRef) == CFHash(newMapper as CFTypeRef),
          !cfHandleEqual(oldSet, newMapper),
          mapperHandlePreserved(before: newMapper, after: sameMapperCopy),
          !mapperHandlePreserved(before: newMapper, after: sameTitleReplacement),
          mapperLocalFocus(focusedWindow: newMapper, focusedElementOwner: newMapper, mapper: newMapper, equal: equal),
          !mapperLocalFocus(focusedWindow: newMapper, focusedElementOwner: oldSet, mapper: newMapper, equal: equal),
          !mapperLocalFocus(focusedWindow: newMapper, focusedElementOwner: nil, mapper: newMapper, equal: equal),
          !mapperLocalFocus(focusedWindow: nil, focusedElementOwner: newMapper, mapper: newMapper, equal: equal) else {
        fail("synthetic CFEqual identity contract regression", code: 30)
    }
    emit(["status": "passed", "cases": 12, "synthetic_only": true, "native_ax_calls": 0,
          "cfhash_equal_cfequal_distinct": true, "same_title_replacement_refused": true,
          "evidence_limit": "bridged NSObject exercises CoreFoundation CFHash/CFEqual and production predicates; no native AX qualification"])
    exit(0)
}

func fail(_ message: String, code: Int32 = 2) -> Never {
    fputs("\(message)\n", stderr)
    exit(code)
}

func parseOptions() -> Options {
    var result = Options()
    let args = CommandLine.arguments
    guard args.count >= 2 else { fail("Usage: live_mapper_gesture.swift launch|observe-tab ...") }
    result.action = args[1]
    guard ["launch", "observe-tab"].contains(result.action) else { fail("unknown mapper action") }
    var i = 2
    while i < args.count {
        let key = args[i]
        if key == "--execute" {
            result.execute = true
            i += 1
            continue
        }
        guard i + 1 < args.count else { fail("missing value for \(key)") }
        let value = args[i + 1]
        switch key {
        case "--pid":
            guard let raw = Int32(value), raw > 0 else { fail("PID must be positive") }
            result.pid = pid_t(raw)
        case "--set-url": result.setURL = value
        case "--set-sha256": result.setSHA256 = value
        case "--process-launch-date": result.processLaunchDate = value
        case "--device-title": result.deviceTitle = value
        case "--mapper-window-title": result.mapperTitle = value
        default: fail("unknown option: \(key)")
        }
        i += 2
    }
    guard result.pid > 0, result.setURL.hasPrefix("file:///"),
          result.setSHA256.count == 64,
          result.setSHA256.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }),
          !result.processLaunchDate.isEmpty else {
        fail("positive PID, process launch date, exact local file:// Set URL, and lowercase Set SHA-256 are required")
    }
    if result.action == "observe-tab" && result.mapperTitle != mapperWindowTitle {
        fail("observe-tab requires the exact mapper title from the launch receipt")
    }
    if result.action == "launch" && result.deviceTitle.isEmpty {
        fail("launch requires the exact first-device title")
    }
    return result
}

func axValue(_ element: AXUIElement, _ name: String) -> Any? {
    AXUIElementSetMessagingTimeout(element, 2.0)
    var value: CFTypeRef?
    guard AXUIElementCopyAttributeValue(element, name as CFString, &value) == .success else { return nil }
    return value
}

func decodeAXUIElementReference(_ value: Any?) -> AXUIElement? {
    guard let value else { return nil }
    let reference = value as CFTypeRef
    guard CFGetTypeID(reference) == AXUIElementGetTypeID() else { return nil }
    return unsafeBitCast(reference, to: AXUIElement.self)
}

typealias AXAttributeValueReader = (AXUIElement, String) -> Any?

func text(_ element: AXUIElement, _ name: String) -> String? {
    axValue(element, name) as? String
}

func role(_ element: AXUIElement) -> String? { text(element, kAXRoleAttribute as String) }
func identifier(_ element: AXUIElement) -> String? { text(element, "AXIdentifier") }
func sameElement(_ lhs: AXUIElement, _ rhs: AXUIElement) -> Bool { cfHandleEqual(lhs, rhs) }
func identity(_ element: AXUIElement) -> String { String(CFHash(element)) } // display only; never equality proof
func noValueChildrenCountProvesEmpty(countError: Int32, count: Int) -> Bool {
    countError == AXError.success.rawValue && count == 0
}

func verifiedNoValueChildren<Element>(countError: Int32, count: Int) throws -> [Element] {
    guard noValueChildrenCountProvesEmpty(countError: countError, count: count) else {
        throw NSError(domain: "Mapper", code: 19, userInfo: [NSLocalizedDescriptionKey: "AXChildren noValue is unverified (count error \(countError), count \(count)); refusing incomplete mapper ancestry"])
    }
    return []
}

func children(_ element: AXUIElement) throws -> [AXUIElement] {
    AXUIElementSetMessagingTimeout(element, 2.0)
    var value: CFTypeRef?
    let result = AXUIElementCopyAttributeValue(element, kAXChildrenAttribute as CFString, &value)
    if result == .success, let elements = value as? [AXUIElement] { return elements }
    if result == .noValue {
        var count: CFIndex = 0
        let countResult = AXUIElementGetAttributeValueCount(
            element, kAXChildrenAttribute as CFString, &count
        )
        return try verifiedNoValueChildren(
            countError: countResult.rawValue,
            count: Int(count)
        )
    }
    throw NSError(domain: "Mapper", code: 19, userInfo: [NSLocalizedDescriptionKey: "cannot fully inspect AX ancestry; child read returned \(result.rawValue)"])
}

func actionNames(_ element: AXUIElement) -> [String] {
    var names: CFArray?
    guard AXUIElementCopyActionNames(element, &names) == .success,
          let names else { return [] }
    return names as? [String] ?? []
}

func descendantNodes<Element>(
    root: Element,
    children: (Element) throws -> [Element],
    equal: (Element, Element) -> Bool,
    maximumElements: Int
) throws -> [AXNode<Element>] {
    var result: [AXNode<Element>] = []
    var queue: [AXNode<Element>] = [AXNode(element: root, parentChain: [])]
    var seen: [Element] = []
    while !queue.isEmpty {
        let node = queue.removeFirst()
        guard !seen.contains(where: { equal($0, node.element) }) else { continue }
        seen.append(node.element)
        result.append(node)
        guard result.count <= maximumElements else { throw NSError(domain: "Mapper", code: 1, userInfo: [NSLocalizedDescriptionKey: "AX tree exceeds the 1,500 element cap"]) }
        let nextChain = node.parentChain + [node.element]
        for child in try children(node.element) {
            queue.append(AXNode(element: child, parentChain: nextChain))
        }
    }
    return result
}

func descendants(_ root: AXUIElement) throws -> [AXNode<AXUIElement>] {
    try descendantNodes(
        root: root,
        children: children,
        equal: sameElement,
        maximumElements: maximumElements
    )
}

func resolveMapperControl<Element>(
    nodes: [AXNode<Element>],
    controlDescription: String,
    deviceIdentifier: String,
    deviceTitle: String,
    checkboxRole: String,
    groupRole: String,
    description: (Element) -> String?,
    role: (Element) -> String?,
    enabled: (Element) -> Bool,
    identifier: (Element) -> String?,
    title: (Element) -> String?,
    supportsPress: (Element) -> Bool
) throws -> Element {
    let named = nodes.filter { description($0.element) == controlDescription }
    guard named.count == 1, let target = named.first else {
        throw NSError(domain: "Mapper", code: 9, userInfo: [NSLocalizedDescriptionKey: "named mapper checkbox must occur exactly once in the exact Set"])
    }
    guard role(target.element) == checkboxRole, enabled(target.element) else {
        throw NSError(domain: "Mapper", code: 10, userInfo: [NSLocalizedDescriptionKey: "named mapper control is not an enabled AXCheckBox"])
    }
    guard target.parentChain.contains(where: {
        role($0) == groupRole
            && identifier($0) == deviceIdentifier
            && title($0) == deviceTitle
    }) else {
        throw NSError(domain: "Mapper", code: 11, userInfo: [NSLocalizedDescriptionKey: "checkbox is not descended from the exact first device"])
    }
    guard supportsPress(target.element) else {
        throw NSError(domain: "Mapper", code: 12, userInfo: [NSLocalizedDescriptionKey: "named mapper checkbox does not support AXPress"])
    }
    return target.element
}

func requireExplicitNumericZero(_ value: Any?) throws {
    guard let number = value as? NSNumber,
          CFGetTypeID(number) == CFNumberGetTypeID(),
          number.doubleValue.isFinite,
          number.doubleValue == 0 else {
        throw NSError(domain: "Mapper", code: 27, userInfo: [NSLocalizedDescriptionKey: "named mapper checkbox value must be a readable numeric zero before AXPress"])
    }
}

func resolveBeforeDispatch<Target, Result>(
    resolve: () throws -> Target,
    preDispatch: (Target) throws -> Void,
    execute: Bool,
    dispatch: (Target) throws -> Result
) rethrows -> (Target, Result?) {
    let target = try resolve()
    try preDispatch(target)
    guard execute else { return (target, nil) }
    return (target, try dispatch(target))
}

func setURL(_ element: AXUIElement) -> String? {
    guard let raw = text(element, "AXDocument"), let url = URL(string: raw), url.isFileURL else { return nil }
    return url.standardizedFileURL.absoluteString
}

func expectedURL(_ raw: String) -> String? {
    guard let url = URL(string: raw), url.isFileURL, url.path.hasPrefix("/") else { return nil }
    return url.standardizedFileURL.absoluteString
}

func fileSHA256(_ url: URL) -> String? {
    guard let data = try? Data(contentsOf: url, options: [.mappedIfSafe]) else { return nil }
    return SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
}

func appAndSet(_ options: Options) throws -> (NSRunningApplication, AXUIElement, AXUIElement) {
    guard AXIsProcessTrusted() else { throw NSError(domain: "Mapper", code: 2, userInfo: [NSLocalizedDescriptionKey: "Accessibility is not already trusted; no permission prompt was requested"]) }
    let formatter = ISO8601DateFormatter()
    formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    guard let process = NSRunningApplication(processIdentifier: options.pid),
          process.bundleIdentifier == liveBundleID,
          let launchDate = process.launchDate,
          formatter.string(from: launchDate) == options.processLaunchDate else {
        throw NSError(domain: "Mapper", code: 3, userInfo: [NSLocalizedDescriptionKey: "target PID is not the expected fresh Ableton Live process generation"])
    }
    let app = AXUIElementCreateApplication(options.pid)
    guard let rawWindows = axValue(app, kAXWindowsAttribute as String) as? [AXUIElement] else {
        throw NSError(domain: "Mapper", code: 4, userInfo: [NSLocalizedDescriptionKey: "could not read Live windows"])
    }
    guard let wantedURL = expectedURL(options.setURL) else {
        throw NSError(domain: "Mapper", code: 5, userInfo: [NSLocalizedDescriptionKey: "Set URL is not a valid absolute file URL"])
    }
    guard let selectedURL = URL(string: wantedURL), fileSHA256(selectedURL) == options.setSHA256 else {
        throw NSError(domain: "Mapper", code: 22, userInfo: [NSLocalizedDescriptionKey: "selected Set bytes differ from the expected SHA-256 before dispatch"])
    }
    let matches = rawWindows.filter { role($0) == (kAXWindowRole as String) && setURL($0) == wantedURL }
    guard matches.count == 1, let setWindow = matches.first else {
        throw NSError(domain: "Mapper", code: 6, userInfo: [NSLocalizedDescriptionKey: "exact selected Set URL must identify one Live window before dispatch"])
    }
    return (process, app, setWindow)
}

func appWindows(_ app: AXUIElement) throws -> [AXUIElement] {
    guard let raw = axValue(app, kAXWindowsAttribute as String) as? [AXUIElement], !raw.isEmpty else {
        throw NSError(domain: "Mapper", code: 7, userInfo: [NSLocalizedDescriptionKey: "could not read complete nonempty Live window set"])
    }
    guard raw.allSatisfy({ role($0) == (kAXWindowRole as String) }) else {
        throw NSError(domain: "Mapper", code: 23, userInfo: [NSLocalizedDescriptionKey: "Live window set contains an unreadable or non-window entry"])
    }
    return raw
}

func mapperWindow(_ app: AXUIElement, title expectedTitle: String) throws -> AXUIElement {
    let matches = try appWindows(app).filter { text($0, kAXTitleAttribute as String) == expectedTitle }
    guard matches.count == 1, let match = matches.first else {
        throw NSError(domain: "Mapper", code: 8, userInfo: [NSLocalizedDescriptionKey: "exact mapper title must identify one Live window"])
    }
    return match
}

func focusedElementOwner(
    _ app: AXUIElement,
    readAttribute: AXAttributeValueReader = axValue
) -> AXUIElement? {
    guard let rawElement = readAttribute(app, kAXFocusedUIElementAttribute as String),
          let element = decodeAXUIElementReference(rawElement),
          let rawOwner = readAttribute(element, kAXWindowAttribute as String) else { return nil }
    return decodeAXUIElementReference(rawOwner)
}

func windowNumberRecord(_ element: AXUIElement) -> [String: Any] {
    var value: CFTypeRef?
    let result = AXUIElementCopyAttributeValue(element, "AXWindowNumber" as CFString, &value)
    if result == .success, let number = value as? NSNumber { return ["status": "present", "value": number.intValue] }
    if result == .noValue { return ["status": "no_value"] }
    if result == .attributeUnsupported { return ["status": "unsupported"] }
    return ["status": "read_error", "ax_error": result.rawValue]
}

func mapperControl(in setWindow: AXUIElement, deviceTitle: String) throws -> AXUIElement {
    let nodes = try descendants(setWindow)
    return try resolveMapperControl(
        nodes: nodes,
        controlDescription: controlDescription,
        deviceIdentifier: deviceIdentifier,
        deviceTitle: deviceTitle,
        checkboxRole: kAXCheckBoxRole as String,
        groupRole: kAXGroupRole as String,
        description: { text($0, kAXDescriptionAttribute as String) },
        role: role,
        enabled: { (axValue($0, kAXEnabledAttribute as String) as? NSNumber)?.boolValue == true },
        identifier: identifier,
        title: { text($0, kAXTitleAttribute as String) },
        supportsPress: { actionNames($0).contains(kAXPressAction as String) }
    )
}

func viewRecord(_ setWindow: AXUIElement) throws -> [String: Any] {
    let rows = try descendants(setWindow).map(\.element).filter {
        role($0) == (kAXGroupRole as String)
            && ["SessionView", "ArrangementView"].contains(identifier($0) ?? "")
    }
    guard rows.count == 1, let view = rows.first, let id = identifier(view) else {
        throw NSError(domain: "Mapper", code: 13, userInfo: [NSLocalizedDescriptionKey: "exact Set must expose exactly one SessionView or ArrangementView group"])
    }
    return ["role": "AXGroup", "identifier": id, "identity": identity(view)]
}

func focusedWindow(
    _ app: AXUIElement,
    readAttribute: AXAttributeValueReader = axValue
) -> AXUIElement? {
    decodeAXUIElementReference(readAttribute(app, "AXFocusedWindow"))
}

func runAXReferenceDecodeContractTests() -> Never {
    let app = AXUIElementCreateApplication(pid_t(ProcessInfo.processInfo.processIdentifier))
    let focused = AXUIElementCreateApplication(pid_t(ProcessInfo.processInfo.processIdentifier))
    let owner = AXUIElementCreateApplication(pid_t(ProcessInfo.processInfo.processIdentifier))
    let focusedReference = focused as CFTypeRef
    let ownerReference = owner as CFTypeRef
    var cases = 0

    guard let decoded = decodeAXUIElementReference(focusedReference as Any),
          CFEqual(decoded as CFTypeRef, focusedReference) else {
        fail("AX reference decoder rejected a real CF AXUIElement", code: 31)
    }
    cases += 1
    guard decodeAXUIElementReference(nil) == nil else {
        fail("AX reference decoder accepted nil", code: 31)
    }
    cases += 1
    guard decodeAXUIElementReference("not an AXUIElement") == nil else {
        fail("AX reference decoder accepted a CFString", code: 31)
    }
    cases += 1
    guard decodeAXUIElementReference(NSNumber(value: 7)) == nil else {
        fail("AX reference decoder accepted a CFNumber", code: 31)
    }
    cases += 1

    let validWindow = focusedWindow(app) { _, attribute in
        attribute == "AXFocusedWindow" ? focusedReference as Any : nil
    }
    guard let validWindow, CFEqual(validWindow as CFTypeRef, focusedReference) else {
        fail("focused-window reader did not decode the real CF AXUIElement", code: 31)
    }
    cases += 1
    guard focusedWindow(app, readAttribute: { _, _ in nil }) == nil else {
        fail("focused-window reader accepted an AX read error", code: 31)
    }
    cases += 1
    guard focusedWindow(app, readAttribute: { _, _ in "wrong CF type" }) == nil else {
        fail("focused-window reader accepted a wrong CF type", code: 31)
    }
    cases += 1

    var ownerReadCount = 0
    let validOwner = focusedElementOwner(app) { element, attribute in
        ownerReadCount += 1
        if attribute == (kAXFocusedUIElementAttribute as String) {
            return focusedReference as Any
        }
        if attribute == (kAXWindowAttribute as String),
           CFEqual(element as CFTypeRef, focusedReference) {
            return ownerReference as Any
        }
        return nil
    }
    guard let validOwner, CFEqual(validOwner as CFTypeRef, ownerReference), ownerReadCount == 2 else {
        fail("focused-element owner reader did not decode valid AX references", code: 31)
    }
    cases += 1
    var ownerReadAfterBadElement = false
    let badFocusedElement = focusedElementOwner(app) { _, attribute in
        if attribute == (kAXFocusedUIElementAttribute as String) { return NSNumber(value: 3) }
        ownerReadAfterBadElement = true
        return ownerReference as Any
    }
    guard badFocusedElement == nil, !ownerReadAfterBadElement else {
        fail("focused-element owner reader continued after a wrong-type focused element", code: 31)
    }
    cases += 1
    let missingFocusedElement = focusedElementOwner(app) { _, _ in nil }
    guard missingFocusedElement == nil else {
        fail("focused-element owner reader accepted a focused-element AX read error", code: 31)
    }
    cases += 1
    let missingOwner = focusedElementOwner(app) { _, attribute in
        attribute == (kAXFocusedUIElementAttribute as String) ? focusedReference as Any : nil
    }
    guard missingOwner == nil else {
        fail("focused-element owner reader accepted an AXWindow read error", code: 31)
    }
    cases += 1
    let wrongOwner = focusedElementOwner(app) { _, attribute in
        attribute == (kAXFocusedUIElementAttribute as String) ? focusedReference as Any : "wrong owner type"
    }
    guard wrongOwner == nil else {
        fail("focused-element owner reader accepted a wrong-type AXWindow", code: 31)
    }
    cases += 1

    emit(["status": "passed", "cases": cases, "compiled_or_interpreted_helper": true,
          "live_process_interaction": false, "ax_attribute_messages": 0])
    exit(0)
}

func now() -> String {
    let formatter = ISO8601DateFormatter()
    formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    return formatter.string(from: Date())
}

func observation(_ options: Options, requireMapperFocus: Bool = true) throws -> MapperObservation {
    let (_, app, setWindow) = try appAndSet(options)
    let mapper = try mapperWindow(app, title: options.mapperTitle)
    guard let focus = focusedWindow(app) else {
        throw NSError(domain: "Mapper", code: 14, userInfo: [NSLocalizedDescriptionKey: "Live did not expose its focused window"])
    }
    let owner = focusedElementOwner(app)
    if requireMapperFocus && !mapperLocalFocus(focusedWindow: focus, focusedElementOwner: owner, mapper: mapper, equal: sameElement) {
        throw NSError(domain: "Mapper", code: 25, userInfo: [NSLocalizedDescriptionKey: "focused window and focused UI element owner must both be CFEqual to the exact mapper window; no Tab event was posted"])
    }
    guard let owner else {
        throw NSError(domain: "Mapper", code: 25, userInfo: [NSLocalizedDescriptionKey: "focused UI element has no readable AXWindow owner; no Tab event was posted"])
    }
    if requireMapperFocus && !sameElement(owner, mapper) {
        throw NSError(domain: "Mapper", code: 25, userInfo: [NSLocalizedDescriptionKey: "focused UI element is not owned by the exact mapper window; no Tab event was posted"])
    }
    guard let exact = expectedURL(options.setURL), setURL(setWindow) == exact else {
        throw NSError(domain: "Mapper", code: 15, userInfo: [NSLocalizedDescriptionKey: "Set document changed before observation"])
    }
    let record: [String: Any] = [
        "observed_at_utc": now(),
        "mapper_window": ["title": text(mapper, kAXTitleAttribute as String) ?? "", "window_number": windowNumberRecord(mapper)],
        "focused_window": ["title": text(focus, kAXTitleAttribute as String) ?? "", "same_mapper_cf_equal": sameElement(focus, mapper)],
        "focused_element_owner": ["same_mapper_cf_equal": sameElement(owner, mapper), "window_number": windowNumberRecord(owner)],
        "set_window": ["document_url": exact, "identity": identity(setWindow), "sha256": options.setSHA256],
        "main_view": try viewRecord(setWindow)
    ]
    return MapperObservation(record: record, mapper: mapper, focusedWindow: focus, focusedElementOwner: owner)
}

func emit(_ value: [String: Any]) {
    guard JSONSerialization.isValidJSONObject(value),
          let data = try? JSONSerialization.data(withJSONObject: value, options: [.prettyPrinted, .sortedKeys]),
          let string = String(data: data, encoding: .utf8) else { fail("could not serialize mapper receipt") }
    print(string)
}

func main() {
    let options = parseOptions()
    do {
        if options.action == "launch" {
            let (_, app, setWindow) = try appAndSet(options)
            var windowsBefore: [AXUIElement] = []
            let (target, actionResult) = try resolveBeforeDispatch(
                resolve: { try mapperControl(in: setWindow, deviceTitle: options.deviceTitle) },
                preDispatch: { target in
                    windowsBefore = try appWindows(app)
                    guard !windowsBefore.contains(where: { text($0, kAXTitleAttribute as String) == mapperWindowTitle }) else {
                        throw NSError(domain: "Mapper", code: 21, userInfo: [NSLocalizedDescriptionKey: "a mapper with the exact title already exists before launch"])
                    }
                    try requireExplicitNumericZero(axValue(target, kAXValueAttribute as String))
                },
                execute: options.execute,
                dispatch: { AXUIElementPerformAction($0, kAXPressAction as CFString) }
            )
            if !options.execute {
                emit(["format": receiptFormat, "status": "preflight_ready", "read_only": true, "dispatch_count": 0,
                      "target": ["role": "AXCheckBox", "description": controlDescription, "identity": identity(target),
                                 "device_identifier": deviceIdentifier, "device_title": options.deviceTitle],
                      "set_url": expectedURL(options.setURL) ?? ""])
                return
            }
            guard let result = actionResult else {
                throw NSError(domain: "Mapper", code: 26, userInfo: [NSLocalizedDescriptionKey: "launch dispatch was not performed"])
            }
            guard result == .success else {
                emit(["format": receiptFormat, "status": "outcome_unknown", "read_only": false, "dispatch_count": 1,
                      "action": "AXPress", "target_identity": identity(target),
                      "target": ["role": "AXCheckBox", "description": controlDescription, "identity": identity(target),
                                 "device_identifier": deviceIdentifier, "device_title": options.deviceTitle],
                      "target_process": ["pid": options.pid, "bundle_identifier": liveBundleID, "launch_date": options.processLaunchDate],
                      "set_url": expectedURL(options.setURL) ?? "",
                      "error": "AXPress was attempted once and returned \(result.rawValue); inspect Live before retry"])
                return
            }
            var newWindows: [AXUIElement] = []
            var currentWindows: [AXUIElement] = []
            do {
                for _ in 0..<30 {
                    currentWindows = try appWindows(app)
                    newWindows = newlyAddedHandles(before: windowsBefore, after: currentWindows, equal: sameElement)
                    if uniqueNewMapper(before: windowsBefore, after: currentWindows, title: { text($0, kAXTitleAttribute as String) }, equal: sameElement) != nil { break }
                    RunLoop.current.run(until: Date().addingTimeInterval(0.1))
                }
                guard let mapper = uniqueNewMapper(before: windowsBefore, after: currentWindows, title: { text($0, kAXTitleAttribute as String) }, equal: sameElement),
                      newWindows.count == 1 else {
                    emit(["format": receiptFormat, "status": "outcome_unknown", "read_only": false, "dispatch_count": 1,
                          "action": "AXPress", "target_identity": identity(target),
                          "target": ["role": "AXCheckBox", "description": controlDescription, "identity": identity(target)],
                          "target_process": ["pid": options.pid, "bundle_identifier": liveBundleID, "launch_date": options.processLaunchDate],
                          "set_url": expectedURL(options.setURL) ?? "",
                          "error": "exactly one newly added window with the expected mapper title was not observed after the single launch press; inspect Live before retry"])
                    return
                }
                guard let focusWindow = focusedWindow(app), sameElement(focusWindow, mapper) else {
                    emit(["format": receiptFormat, "status": "outcome_unknown", "read_only": false, "dispatch_count": 1,
                          "action": "AXPress", "target_identity": identity(target),
                          "target": ["role": "AXCheckBox", "description": controlDescription, "identity": identity(target)],
                          "mapper_window": ["title": text(mapper, kAXTitleAttribute as String) ?? "", "window_number": windowNumberRecord(mapper)],
                          "target_process": ["pid": options.pid, "bundle_identifier": liveBundleID, "launch_date": options.processLaunchDate],
                          "set_url": expectedURL(options.setURL) ?? "",
                          "error": "new floating mapper exists but focus did not move to it; inspect Live before retry"])
                    return
                }
                emit(["format": receiptFormat, "status": "launched", "read_only": false, "dispatch_count": 1,
                      "action": "AXPress", "target_identity": identity(target),
                      "target": ["role": "AXCheckBox", "description": controlDescription,
                                 "identity": identity(target), "device_identifier": deviceIdentifier,
                                 "device_title": options.deviceTitle],
                      "mapper_window": ["title": text(mapper, kAXTitleAttribute as String) ?? "", "window_number": windowNumberRecord(mapper)],
                      "target_process": ["pid": options.pid, "bundle_identifier": liveBundleID, "launch_date": options.processLaunchDate],
                      "set_url": expectedURL(options.setURL) ?? ""])
            } catch {
                emit(["format": receiptFormat, "status": "outcome_unknown", "read_only": false, "dispatch_count": 1,
                      "action": "AXPress", "target_identity": identity(target),
                      "target": ["role": "AXCheckBox", "description": controlDescription, "identity": identity(target)],
                      "target_process": ["pid": options.pid, "bundle_identifier": liveBundleID, "launch_date": options.processLaunchDate],
                      "set_url": expectedURL(options.setURL) ?? "",
                      "error": "AXPress was attempted once; post-action observation failed: \((error as NSError).localizedDescription). Inspect Live before retry"])
            }
            return
        }

        let (_, _, _) = try appAndSet(options)
        let beforeObservation = try observation(options)
        let before = beforeObservation.record
        guard options.execute else {
            emit(["format": receiptFormat, "status": "preflight_ready", "read_only": true,
                  "target": ["pid": options.pid, "bundle_identifier": liveBundleID, "launch_date": options.processLaunchDate],
                  "tab_dispatch_count": 0, "before": before])
            return
        }
        guard let keyDown = CGEvent(keyboardEventSource: nil, virtualKey: 48, keyDown: true),
              let keyUp = CGEvent(keyboardEventSource: nil, virtualKey: 48, keyDown: false) else {
            throw NSError(domain: "Mapper", code: 17, userInfo: [NSLocalizedDescriptionKey: "could not construct a Tab event; no key event was posted"])
        }
        keyDown.postToPid(options.pid)
        keyUp.postToPid(options.pid)
        RunLoop.current.run(until: Date().addingTimeInterval(0.12))
        let afterObservation: MapperObservation
        do {
            afterObservation = try observation(options, requireMapperFocus: false)
        } catch {
            emit(["format": receiptFormat, "status": "outcome_unknown", "read_only_observation": true,
                  "tab": ["key": "Tab", "count": 1, "destination": "same Live PID", "down_posted": true, "up_posted": true],
                  "target": ["pid": options.pid, "bundle_identifier": liveBundleID, "launch_date": options.processLaunchDate],
                  "before": before, "after": NSNull(),
                  "focus_preserved": NSNull(), "mapper_preserved": NSNull(), "mapper_preserved_cf_equal": NSNull(),
                  "error": "Tab was posted once; post-action observation failed: \((error as NSError).localizedDescription). Do not repeat without inspection"])
            return
        }
        let after = afterObservation.record
        let mapperStayed = mapperHandlePreserved(before: beforeObservation.mapper, after: afterObservation.mapper)
        let focusStayed = mapperStayed
            && sameElement(beforeObservation.focusedWindow, beforeObservation.mapper)
            && sameElement(afterObservation.focusedWindow, afterObservation.mapper)
            && sameElement(beforeObservation.focusedElementOwner, beforeObservation.mapper)
            && sameElement(afterObservation.focusedElementOwner, afterObservation.mapper)
        let beforeView = (before["main_view"] as? [String: Any])?["identifier"] as? String
        let afterView = (after["main_view"] as? [String: Any])?["identifier"] as? String
        emit(["format": receiptFormat, "status": focusStayed && mapperStayed ? "paired" : "focus_changed",
              "read_only_observation": true, "tab": ["key": "Tab", "count": 1, "destination": "same Live PID",
                                                       "down_posted": true, "up_posted": true],
              "target": ["pid": options.pid, "bundle_identifier": liveBundleID, "launch_date": options.processLaunchDate],
              "before": before, "after": after,
              "focus_preserved": focusStayed, "mapper_preserved": mapperStayed,
              "mapper_preserved_cf_equal": mapperStayed,
              "view_switched": beforeView != afterView,
              "evidence_limit": "same-helper-invocation AX observations; cross-invocation AX handle continuity, screenshots, and hardware output are not claimed"])
    } catch {
        fail((error as NSError).localizedDescription)
    }
}

if CommandLine.arguments.count == 2 && CommandLine.arguments[1] == "--identity-contract-test" {
    runSyntheticIdentityContractTests()
}
if CommandLine.arguments.count == 2 && CommandLine.arguments[1] == "--ax-reference-contract-test" {
    runAXReferenceDecodeContractTests()
}
main()
