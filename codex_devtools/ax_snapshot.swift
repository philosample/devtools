// Read-only macOS Accessibility snapshot for one caller-selected process.
import ApplicationServices
import AppKit
import Foundation

let maximumWindows = 64
let expectedBetaBundlePath = "/Applications/Ableton Live 12 Beta.app"
let expectedBetaExecutablePath = "/Applications/Ableton Live 12 Beta.app/Contents/MacOS/Live"

struct Options {
    var pid: pid_t = 0
    var maxElements = 500
    var maxDepth = 10
    var windowTitle: String?
    var captureMetadata = false
    var expectedLiveBetaGeneration: Int64?
    var observeTrackSelection = false
}

func fail(_ message: String, code: Int32 = 2) -> Never {
    fputs("\(message)\n", stderr)
    exit(code)
}

func parseOptions() -> Options {
    var options = Options()
    var index = 1
    let args = CommandLine.arguments
    while index < args.count {
        let key = args[index]
        if key == "--capture-metadata" { options.captureMetadata = true; index += 1; continue }
        if key == "--observe-track-selection" { options.observeTrackSelection = true; index += 1; continue }
        if key == "--help" {
            print("Usage: ax_snapshot.swift --pid PID [--window-title EXACT] [--max-elements N] [--max-depth N] [--observe-track-selection]")
            exit(0)
        }
        guard index + 1 < args.count else { fail("missing value for \(key)") }
        let value = args[index + 1]
        switch key {
        case "--pid":
            guard let parsed = Int32(value), parsed > 0 else { fail("PID must be a positive 32-bit integer") }
            options.pid = pid_t(parsed)
        case "--max-elements":
            guard let parsed = Int(value), (1...2048).contains(parsed) else { fail("max elements must be between 1 and 2048") }
            options.maxElements = parsed
        case "--max-depth":
            guard let parsed = Int(value), (0...32).contains(parsed) else { fail("max depth must be between 0 and 32") }
            options.maxDepth = parsed
        case "--window-title":
            guard !value.isEmpty, value.utf8.count <= 256 else { fail("window title must contain 1 to 256 UTF-8 bytes") }
            options.windowTitle = value
        case "--expected-live-beta-generation":
            guard let parsed = Int64(value), parsed > 0 else { fail("expected Live Beta process generation must be positive") }
            options.expectedLiveBetaGeneration = parsed
        default:
            fail("unknown option: \(key)")
        }
        index += 2
    }
    guard options.pid > 0 else { fail("--pid is required") }
    return options
}

func processGeneration(_ app: NSRunningApplication) -> Int64? {
    guard let launchDate = app.launchDate else { return nil }
    return Int64((launchDate.timeIntervalSince1970 * 1_000_000).rounded(.towardZero))
}

func matchesExpectedLiveBeta(_ app: NSRunningApplication, pid: pid_t, generation: Int64) -> Bool {
    app.processIdentifier == pid
        && app.bundleIdentifier == "com.ableton.live"
        && app.bundleURL?.standardizedFileURL.path == expectedBetaBundlePath
        && app.executableURL?.standardizedFileURL.path == expectedBetaExecutablePath
        && processGeneration(app) == generation
}

func requireExpectedLiveBeta(_ pid: pid_t, generation: Int64) {
    guard let app = NSRunningApplication(processIdentifier: pid),
          matchesExpectedLiveBeta(app, pid: pid, generation: generation) else {
        fail("PID is not the pinned Ableton Live 12 Beta process generation")
    }
}

func axValue(_ element: AXUIElement, _ attribute: String) -> (Any?, Int32?) {
    var value: CFTypeRef?
    // Bound each out-of-process accessibility message without showing a prompt.
    AXUIElementSetMessagingTimeout(element, 2.0)
    let result = AXUIElementCopyAttributeValue(element, attribute as CFString, &value)
    guard result == .success else { return (nil, result.rawValue) }
    return (value, nil)
}

func boundedString(_ value: String, limit: Int = 512) -> (String, Bool) {
    guard value.utf8.count > limit else { return (value, false) }
    var result = ""
    for character in value {
        let next = result + String(character)
        if next.utf8.count > limit { break }
        result = next
    }
    return (result, true)
}

func scalar(_ value: Any?) -> Any? {
    guard let value else { return nil }
    if let string = value as? String { return boundedString(string).0 }
    if let number = value as? NSNumber {
        if CFGetTypeID(number) == CFBooleanGetTypeID() { return number.boolValue }
        return number
    }
    return "<non-scalar>"
}

func recordBooleanAttribute(
    _ name: String,
    value: Any?,
    error: Int32?,
    record: inout [String: Any],
    errors: inout [String: Int32]
) {
    let stateKey = "\(name)_state"
    if let error {
        errors[name] = error
        if error == AXError.attributeUnsupported.rawValue {
            record[stateKey] = "unsupported"
        } else if error == AXError.noValue.rawValue {
            record[stateKey] = "absent"
        } else {
            record[stateKey] = "error"
        }
        return
    }
    guard let value else { record[stateKey] = "absent"; return }
    guard let number = value as? NSNumber,
          CFGetTypeID(number) == CFBooleanGetTypeID() else {
        errors[name] = -1
        record[stateKey] = "unknown_type"
        return
    }
    record[name] = number.boolValue
    record[stateKey] = number.boolValue ? "true" : "false"
}

func exactWindowIndexIsInventoried(_ index: Int) -> Bool {
    (0..<maximumWindows).contains(index)
}

func isTrackTitleBarCandidate(_ identifier: String) -> Bool {
    identifier.hasPrefix("SessionView.Track[") && identifier.hasSuffix("].TitleBar")
}

func trackSelectionAttributeRecord(value: Any?, error: Int32?) -> [String: Any] {
    if let error {
        let state: String
        if error == AXError.attributeUnsupported.rawValue {
            state = "unsupported"
        } else if error == AXError.noValue.rawValue {
            state = "no_value"
        } else {
            state = "read_error"
        }
        return ["state": state, "ax_error": error]
    }
    guard let value,
          let number = value as? NSNumber,
          CFGetTypeID(number) == CFBooleanGetTypeID() else {
        return ["state": "malformed"]
    }
    return ["state": "present", "selected": number.boolValue]
}

func attributeText(_ element: AXUIElement, _ attribute: String) -> String? {
    let (value, _) = axValue(element, attribute)
    guard let value else { return nil }
    if let string = value as? String { return boundedString(string).0 }
    return nil
}

func elementRecord(
    _ element: AXUIElement,
    index: Int,
    parent: Int?,
    depth: Int,
    observeTrackSelection: Bool = false
) -> [String: Any] {
    let attributes: [(String, String)] = [
        ("role", kAXRoleAttribute as String),
        ("subrole", kAXSubroleAttribute as String),
        ("title", kAXTitleAttribute as String),
        ("description", kAXDescriptionAttribute as String),
        ("identifier", "AXIdentifier"),
        ("help", kAXHelpAttribute as String),
        ("value", kAXValueAttribute as String),
        ("enabled", kAXEnabledAttribute as String),
        ("focused", kAXFocusedAttribute as String)
    ]
    var record: [String: Any] = ["index": index, "depth": depth, "identity": String(CFHash(element))]
    if let parent { record["parent_index"] = parent }
    var errors: [String: Int32] = [:]
    var truncatedAttributes: [String] = []
    for (name, attribute) in attributes {
        let (value, error) = axValue(element, attribute)
        if name == "focused" {
            recordBooleanAttribute(name, value: value, error: error, record: &record, errors: &errors)
            continue
        }
        if let error { errors[name] = error; continue }
        guard let value else { continue }
        if name == "enabled" {
            if let number = value as? NSNumber { record[name] = number.boolValue }
            else { errors[name] = -1 }
        } else if let string = value as? String {
            let (bounded, wasTruncated) = boundedString(string)
            record[name] = bounded
            if wasTruncated { truncatedAttributes.append(name) }
        } else if name == "value" {
            record[name] = scalar(value)
        }
    }
    if !errors.isEmpty { record["attribute_errors"] = errors }
    if !truncatedAttributes.isEmpty { record["truncated_attributes"] = truncatedAttributes }
    if observeTrackSelection,
       let identifier = record["identifier"] as? String,
       isTrackTitleBarCandidate(identifier) {
        let (value, error) = axValue(element, "AXSelected")
        record["track_selection_attribute"] = trackSelectionAttributeRecord(
            value: value,
            error: error
        )
    }
    return record
}

struct ChildrenRead<Element> {
    let elements: [Element]
    let error: Int32?
    let countError: Int32?
    let count: Int?
    let state: String
    let unverified: Bool
    let truncated: Bool
}

func decodeChildren<Element>(
    value: Any?,
    error: Int32?,
    countError: Int32? = nil,
    count: Int? = nil,
    decodeArray: (Any) -> [Element]?
) -> ChildrenRead<Element> {
    if let error {
        if error == AXError.noValue.rawValue {
            if countError == AXError.success.rawValue && count == 0 {
                return ChildrenRead(elements: [], error: error, countError: countError,
                                    count: count, state: "counted_empty",
                                    unverified: false, truncated: false)
            }
            return ChildrenRead(elements: [], error: error, countError: countError,
                                count: count, state: "no_value",
                                unverified: true, truncated: false)
        }
        return ChildrenRead(elements: [], error: error, countError: nil, count: nil,
                            state: "error", unverified: true, truncated: true)
    }
    guard let value, let elements = decodeArray(value) else {
        return ChildrenRead(elements: [], error: -1, countError: nil, count: nil,
                            state: "malformed", unverified: true, truncated: true)
    }
    return ChildrenRead(elements: elements, error: nil, countError: nil, count: nil,
                        state: "array", unverified: false, truncated: false)
}

struct AXElementReferenceRead<Element> {
    let element: Element?
    let state: String
    let axError: Int32?
}

func decodeAXElementReference<Element>(
    value: Any?,
    axError: Int32?,
    decodeElement: (Any) -> Element?
) -> AXElementReferenceRead<Element> {
    if let axError {
        let state: String
        if axError == AXError.attributeUnsupported.rawValue {
            state = "unsupported"
        } else if axError == AXError.noValue.rawValue {
            state = "no_value"
        } else {
            state = "error"
        }
        return AXElementReferenceRead(element: nil, state: state, axError: axError)
    }
    guard let value else {
        return AXElementReferenceRead(element: nil, state: "success_nil", axError: nil)
    }
    guard let element = decodeElement(value) else {
        return AXElementReferenceRead(element: nil, state: "wrong_type", axError: nil)
    }
    return AXElementReferenceRead(element: element, state: "present", axError: nil)
}

func axElementReadRecord<Element>(_ read: AXElementReferenceRead<Element>) -> [String: Any] {
    var record: [String: Any] = ["state": read.state]
    if let axError = read.axError { record["ax_error"] = axError }
    return record
}

func axElementRelationRecord<Element>(
    _ read: AXElementReferenceRead<Element>,
    selectedWindow: Element,
    equal: (Element, Element) -> Bool
) -> [String: Any] {
    var record = axElementReadRecord(read)
    if let element = read.element {
        record["relation_to_selected_window"] = equal(element, selectedWindow) ? "equal" : "different"
    }
    return record
}

func sameAXElement<Element: AnyObject>(_ lhs: Element, _ rhs: Element) -> Bool {
    CFEqual(lhs as CFTypeRef, rhs as CFTypeRef)
}

func focusRelationRecord<Element>(
    selectedWindow: Element,
    selectedWindowIndex: Int,
    selectedWindowTitle: String,
    focusedWindow: AXElementReferenceRead<Element>,
    focusedUIElement: AXElementReferenceRead<Element>,
    focusedElementWindow: AXElementReferenceRead<Element>?,
    equal: (Element, Element) -> Bool
) -> [String: Any] {
    var ownerRecord: [String: Any]
    if focusedUIElement.element == nil {
        ownerRecord = ["state": "unreadable", "blocked_by": "focused_ui_element"]
    } else if let focusedElementWindow {
        ownerRecord = axElementRelationRecord(focusedElementWindow, selectedWindow: selectedWindow, equal: equal)
    } else {
        ownerRecord = ["state": "unreadable", "reason": "AXWindow owner was not read"]
    }
    return [
        "selected_window": ["index": selectedWindowIndex, "title": selectedWindowTitle],
        "app_focused_window": axElementRelationRecord(focusedWindow, selectedWindow: selectedWindow, equal: equal),
        "app_focused_ui_element": axElementReadRecord(focusedUIElement),
        "focused_ui_element_ax_window": ownerRecord
    ]
}

func decodeAXUIElementReference(_ value: Any) -> AXUIElement? {
    let reference = value as CFTypeRef
    guard CFGetTypeID(reference) == AXUIElementGetTypeID() else { return nil }
    return unsafeBitCast(reference, to: AXUIElement.self)
}

func readAXUIElementReference(_ element: AXUIElement, attribute: String) -> AXElementReferenceRead<AXUIElement> {
    let (value, axError) = axValue(element, attribute)
    return decodeAXElementReference(value: value, axError: axError, decodeElement: decodeAXUIElementReference)
}

func focusRelationRecord(
    app: AXUIElement,
    selectedWindow: AXUIElement,
    selectedWindowIndex: Int,
    selectedWindowTitle: String
) -> [String: Any] {
    let focusedWindow = readAXUIElementReference(app, attribute: kAXFocusedWindowAttribute as String)
    let focusedUIElement = readAXUIElementReference(app, attribute: kAXFocusedUIElementAttribute as String)
    let focusedElementWindow = focusedUIElement.element.map {
        readAXUIElementReference($0, attribute: kAXWindowAttribute as String)
    }
    return focusRelationRecord(
        selectedWindow: selectedWindow,
        selectedWindowIndex: selectedWindowIndex,
        selectedWindowTitle: selectedWindowTitle,
        focusedWindow: focusedWindow,
        focusedUIElement: focusedUIElement,
        focusedElementWindow: focusedElementWindow,
        equal: sameAXElement
    )
}

func applyChildrenRead<Element>(
    _ result: ChildrenRead<Element>,
    depth: Int,
    maxDepth: Int,
    to record: inout [String: Any],
    truncated: inout Bool,
    childrenUnverified: inout Bool
) -> [Element] {
    record["children_state"] = result.state
    if let error = result.error { record["children_error"] = error }
    if let error = result.countError { record["children_count_error"] = error }
    if let count = result.count { record["children_count"] = count }
    if result.truncated { truncated = true }
    if result.unverified { childrenUnverified = true }
    if depth >= maxDepth && !result.elements.isEmpty {
        truncated = true
        childrenUnverified = true
    }
    return result.elements
}

func children(_ element: AXUIElement) -> ChildrenRead<AXUIElement> {
    let (value, error) = axValue(element, kAXChildrenAttribute as String)
    if error == AXError.noValue.rawValue {
        var count: CFIndex = 0
        let countError = AXUIElementGetAttributeValueCount(
            element, kAXChildrenAttribute as CFString, &count
        )
        return decodeChildren(
            value: value,
            error: error,
            countError: countError.rawValue,
            count: countError == .success ? Int(count) : nil
        ) { $0 as? [AXUIElement] }
    }
    return decodeChildren(value: value, error: error) { $0 as? [AXUIElement] }
}

func insertUniqueElement<Element>(
    _ element: Element,
    into buckets: inout [CFHashCode: [Element]],
    hash: (Element) -> CFHashCode,
    equal: (Element, Element) -> Bool
) -> Bool {
    let hashValue = hash(element)
    if buckets[hashValue]?.contains(where: { equal($0, element) }) == true {
        return false
    }
    buckets[hashValue, default: []].append(element)
    return true
}

func main() {
    let options = parseOptions()
    if let generation = options.expectedLiveBetaGeneration {
        requireExpectedLiveBeta(options.pid, generation: generation)
    }
    guard AXIsProcessTrusted() else {
        fail("Accessibility is not trusted for this process; no permission prompt was requested")
    }
    guard let app = NSRunningApplication(processIdentifier: options.pid) else {
        fail("no running application found for PID \(options.pid)")
    }
    if let generation = options.expectedLiveBetaGeneration {
        guard matchesExpectedLiveBeta(app, pid: options.pid, generation: generation) else {
            fail("PID is not the pinned Ableton Live 12 Beta process generation")
        }
    }

    let appElement = AXUIElementCreateApplication(options.pid)
    let (windowValue, windowError) = axValue(appElement, kAXWindowsAttribute as String)
    guard windowError == nil, let windowValue, let windows = windowValue as? [AXUIElement] else {
        fail("could not read target application windows (AX error \(windowError ?? -1))")
    }
    var windowRecords = windows.prefix(maximumWindows).enumerated().map { index, window in
        let title = attributeText(window, kAXTitleAttribute as String)
        var record: [String: Any] = ["index": index, "title": title ?? "",
                                     "identity": String(CFHash(window))]
        if let title, title.isEmpty { record["title_readable"] = true }
        return record
    }
    var selected = Array(windows.enumerated())
    if let exactTitle = options.windowTitle {
        selected = selected.filter { attributeText($0.element, kAXTitleAttribute as String) == exactTitle }
        guard selected.count == 1 else {
            fail("exact window title matched \(selected.count) windows; expected one")
        }
        guard exactWindowIndexIsInventoried(selected[0].offset) else {
            fail("exact window title matched beyond the bounded window inventory")
        }
    } else if selected.count > maximumWindows {
        selected = Array(selected.prefix(maximumWindows))
    }

    var total = 0
    var anyTruncated = windows.count > maximumWindows
    var anyChildrenUnverified = false
    var trees: [[String: Any]] = []
    for (windowIndex, window) in selected {
        if windowIndex < windowRecords.count {
            var windowRecord = windowRecords[windowIndex]
            let (documentValue, documentError) = axValue(window, kAXDocumentAttribute as String)
            if let documentError {
                windowRecord["attribute_errors"] = ["document": documentError]
            } else if let document = documentValue as? String {
                let (bounded, wasTruncated) = boundedString(document)
                windowRecord["document"] = bounded
                if wasTruncated { windowRecord["truncated_attributes"] = ["document"] }
            } else {
                windowRecord["document_error"] = -1
            }
            windowRecords[windowIndex] = windowRecord
        }
        var records: [[String: Any]] = []
        var seen = [CFHashCode: [AXUIElement]]()
        var queue: [(AXUIElement, Int?, Int)] = [(window, nil, 0)]
        while !queue.isEmpty && total < options.maxElements {
            let (element, parent, depth) = queue.removeFirst()
            let inserted = insertUniqueElement(
                element,
                into: &seen,
                hash: { CFHash($0 as CFTypeRef) },
                equal: { CFEqual($0 as CFTypeRef, $1 as CFTypeRef) }
            )
            if !inserted { continue }
            let index = total
            records.append(
                elementRecord(
                    element,
                    index: index,
                    parent: parent,
                    depth: depth,
                    observeTrackSelection: options.observeTrackSelection
                )
            )
            total += 1
            if depth < options.maxDepth {
                let childRead = children(element)
                var nodeRecord = records[records.count - 1]
                let childElements = applyChildrenRead(
                    childRead,
                    depth: depth,
                    maxDepth: options.maxDepth,
                    to: &nodeRecord,
                    truncated: &anyTruncated,
                    childrenUnverified: &anyChildrenUnverified
                )
                records[records.count - 1] = nodeRecord
                for child in childElements {
                    if total + queue.count >= options.maxElements { anyTruncated = true; break }
                    queue.append((child, index, depth + 1))
                }
            } else {
                let childRead = children(element)
                var nodeRecord = records[records.count - 1]
                let childElements = applyChildrenRead(
                    childRead,
                    depth: depth,
                    maxDepth: options.maxDepth,
                    to: &nodeRecord,
                    truncated: &anyTruncated,
                    childrenUnverified: &anyChildrenUnverified
                )
                records[records.count - 1] = nodeRecord
                _ = childElements
            }
        }
        if !queue.isEmpty { anyTruncated = true }
        trees.append(["window_index": windowIndex, "elements": records])
        if total >= options.maxElements && selected.last?.offset != windowIndex { anyTruncated = true; break }
    }

    let formatter = ISO8601DateFormatter()
    formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    let windowTitleFilter: Any = options.windowTitle.map { $0 as Any } ?? (NSNull() as Any)
    var result: [String: Any] = [
        "format": "codex-devtools-ax-snapshot-v1",
        "status": "observed",
        "observed_at_utc": formatter.string(from: Date()),
        "read_only": true,
        "permission": "Accessibility already trusted; no prompt requested",
        "target": ["pid": options.pid, "process_name": app.localizedName ?? "", "bundle_identifier": app.bundleIdentifier ?? "",
                   "launch_date": app.launchDate.map { formatter.string(from: $0) } ?? ""],
        "bounds": ["max_elements": options.maxElements, "max_depth": options.maxDepth, "max_windows": maximumWindows, "windows_observed": windowRecords.count, "window_count": windows.count, "windows_truncated": windows.count > maximumWindows, "elements_observed": total, "truncated": anyTruncated, "children_unverified": anyChildrenUnverified, "window_title_filter": windowTitleFilter],
        "windows": windowRecords,
        "trees": trees
    ]
    if options.captureMetadata {
        guard selected.count == 1, let launchDate = app.launchDate,
              let selectedTitle = options.windowTitle else {
            fail("capture metadata requires one exact selected window and launch date")
        }
        let selectedWindow = selected[0].element
        let (positionValue, positionError) = axValue(selectedWindow, kAXPositionAttribute as String)
        let (sizeValue, sizeError) = axValue(selectedWindow, kAXSizeAttribute as String)
        guard positionError == nil, sizeError == nil,
              let positionValue, let sizeValue else {
            fail("exact AX window position or size is unavailable")
        }
        guard CFGetTypeID(positionValue as CFTypeRef) == AXValueGetTypeID(),
              CFGetTypeID(sizeValue as CFTypeRef) == AXValueGetTypeID() else {
            fail("exact AX window frame has an unexpected CF type")
        }
        let generation = Int64((launchDate.timeIntervalSince1970 * 1_000_000).rounded(.towardZero))
        let positionAX = positionValue as! AXValue
        let sizeAX = sizeValue as! AXValue
        guard
              CFGetTypeID(positionAX) == AXValueGetTypeID(),
              CFGetTypeID(sizeAX) == AXValueGetTypeID(),
              AXValueGetType(positionAX) == .cgPoint,
              AXValueGetType(sizeAX) == .cgSize else {
            fail("exact AX window frame has an unexpected type")
        }
        var origin = CGPoint.zero
        var dimensions = CGSize.zero
        guard AXValueGetValue(positionAX, .cgPoint, &origin),
              AXValueGetValue(sizeAX, .cgSize, &dimensions),
              origin.x.isFinite, origin.y.isFinite,
              dimensions.width.isFinite, dimensions.height.isFinite,
              dimensions.width > 0, dimensions.height > 0 else {
            fail("exact AX window frame is invalid")
        }
        if let generation = options.expectedLiveBetaGeneration {
            requireExpectedLiveBeta(options.pid, generation: generation)
        }
        guard let info = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else {
            fail("could not read visible CG window inventory")
        }
        let matching = info.filter { item in
            guard (item[kCGWindowOwnerPID as String] as? Int) == Int(options.pid),
                  (item[kCGWindowLayer as String] as? Int) == 0,
                  (item[kCGWindowName as String] as? String) == selectedTitle,
                  let rawBounds = item[kCGWindowBounds as String] as? [String: NSNumber],
                  let x = rawBounds["X"]?.doubleValue, let y = rawBounds["Y"]?.doubleValue,
                  let width = rawBounds["Width"]?.doubleValue, let height = rawBounds["Height"]?.doubleValue else { return false }
            return abs(x - origin.x) < 1.0 && abs(y - origin.y) < 1.0
                && abs(width - dimensions.width) < 1.0 && abs(height - dimensions.height) < 1.0
        }
        guard matching.count == 1, let windowID = matching[0][kCGWindowNumber as String] as? Int else {
            fail("exact visible CG window and AX frame did not match uniquely")
        }
        let frontmost = NSWorkspace.shared.frontmostApplication?.processIdentifier == options.pid && app.isActive
        result["target"] = ["pid": options.pid, "process_name": app.localizedName ?? "",
            "bundle_identifier": app.bundleIdentifier ?? "", "bundle_path": app.bundleURL?.path ?? "",
            "executable_path": app.executableURL?.path ?? "",
            "launch_date": app.launchDate.map { formatter.string(from: $0) } ?? "",
            "process_generation": generation, "frontmost": frontmost,
            "window_id": windowID,
            "window_bounds": ["x": origin.x, "y": origin.y,
                              "width": dimensions.width, "height": dimensions.height]]
    }
    if let exactWindowTitle = options.windowTitle, selected.count == 1 {
        let (windowIndex, selectedWindow) = selected[0]
        result["focus_comparison"] = focusRelationRecord(
            app: appElement,
            selectedWindow: selectedWindow,
            selectedWindowIndex: windowIndex,
            selectedWindowTitle: exactWindowTitle
        )
    }
    guard JSONSerialization.isValidJSONObject(result),
          let data = try? JSONSerialization.data(withJSONObject: result, options: [.prettyPrinted, .sortedKeys]),
          let text = String(data: data, encoding: .utf8) else { fail("could not serialize AX snapshot") }
    print(text)
}

main()
