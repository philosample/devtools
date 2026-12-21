// Narrow, fail-closed adapter for one reviewed Finder-to-Live AMXD drag.
// This file has no activation, staging, selection, or host-open path.
import AppKit
import ApplicationServices
import CoreGraphics
import CryptoKit
import Foundation
import ImageIO
import Carbon

struct Pins: Codable, Equatable {
    let live_pid: Int
    let live_generation_us: Int64
    let set_path: String
    let set_sha256: String
    let artifact_path: String
    let package_sha256: String
    let files: [String: String]
    let finder_pid: Int
    let finder_window_id: Int
    let track_ordinal_one_based: Int
    let track_title: String
    let track_count: Int
    let arm_evidence_path: String
    let arm_evidence_sha256: String
}

struct Input: Codable {
    let run: String
    let pins: Pins
    let prepared_digest: String?
}

struct Prepared: Decodable {
    let format: String; let run: String; let pins: Pins; let sample: Observation
    let created_unix_ms: Int64; let created_monotonic_ns: Int64
    let run_device: UInt64; let run_inode: UInt64
    let live_png_sha256: String; let finder_png_sha256: String
}
struct Approval: Decodable {
    let prepared_digest: String; let operator_confirmed: Bool
    let target_footer_reviewed: Bool; let source_label_icon_reviewed: Bool
    let arm_history_reviewed: Bool
}

struct Rect: Codable, Equatable {
    let x: Double; let y: Double; let width: Double; let height: Double
    var cg: CGRect { CGRect(x: x, y: y, width: width, height: height) }
    init(_ r: CGRect) { x = r.minX; y = r.minY; width = r.width; height = r.height }
}

struct Identity: Codable, Equatable {
    let live_pid: Int; let live_generation_us: Int64
    let finder_pid: Int; let finder_generation_us: Int64
    let finder_generation_source: String
    let finder_window_id: Int; let live_window_id: Int
    let track_ordinal_one_based: Int; let track_title: String; let track_count: Int
    let arm_off_current: Bool; let device_detail_empty: Bool
    let source_row_fully_visible: Bool; let focus_idle_clear: Bool
    let stopped: Bool; let sample_rate_hz: Int; let input_routing_verified: Bool
}

struct FinderProcessQuery {
    let status: Int32
    let errno: Int32
    let returnedBytes: Int
}

enum FinderStartFailure: Error, CustomStringConvertible {
    case sysctl(errno: Int32)
    case returnedSize(expected: Int, actual: Int)
    case pidMismatch(expected: Int32, actual: Int32)
    case invalidSeconds(Int64)
    case invalidMicroseconds(Int64)
    case overflow
    case changedDuringObservation
    case sourceMissingOrUnsupported
    case changedSinceApproval
    case applicationIdentity
    case notFrontmost
    case invalidPID

    var description: String {
        switch self {
        case .sysctl(let value): return "Finder KERN_PROC_PID sysctl failed (errno=\(value))"
        case .returnedSize(let expected, let actual): return "Finder KERN_PROC_PID returned \(actual) bytes; expected \(expected)"
        case .pidMismatch(let expected, let actual): return "Finder KERN_PROC_PID returned PID \(actual), expected \(expected)"
        case .invalidSeconds(let value): return "Finder start seconds are nonpositive or invalid: \(value)"
        case .invalidMicroseconds(let value): return "Finder start microseconds are out of range: \(value)"
        case .overflow: return "Finder start time overflows Unix microseconds"
        case .changedDuringObservation: return "Finder start identity changed during observation"
        case .sourceMissingOrUnsupported: return "Finder generation source is missing or unsupported"
        case .changedSinceApproval: return "Finder start identity differs from approved preparation"
        case .applicationIdentity: return "Finder PID, bundle, or executable identity changed"
        case .notFrontmost: return "Finder is no longer the exact foreground application"
        case .invalidPID: return "Finder PID is outside the supported positive pid_t range"
        }
    }
}

let finderStartSource = "sysctl-kern-proc-pid-starttime-v1"

func finderStartMicroseconds(
    pid: Int32,
    query: (Int32, inout kinfo_proc) -> FinderProcessQuery
) throws -> Int64 {
    var info = kinfo_proc()
    let result = query(pid, &info)
    guard result.status == 0 else { throw FinderStartFailure.sysctl(errno: result.errno) }
    let expectedBytes = MemoryLayout<kinfo_proc>.size
    guard result.returnedBytes == expectedBytes else {
        throw FinderStartFailure.returnedSize(expected: expectedBytes, actual: result.returnedBytes)
    }
    let recordPID = info.kp_proc.p_pid
    let start = info.kp_proc.p_un.__p_starttime
    let seconds = Int64(start.tv_sec)
    let microseconds = Int64(start.tv_usec)
    guard recordPID == pid else { throw FinderStartFailure.pidMismatch(expected: pid, actual: recordPID) }
    guard seconds > 0 else { throw FinderStartFailure.invalidSeconds(seconds) }
    guard (0..<1_000_000).contains(microseconds) else {
        throw FinderStartFailure.invalidMicroseconds(microseconds)
    }
    let (secondsUS, multiplyOverflow) = seconds.multipliedReportingOverflow(by: 1_000_000)
    let (resultUS, addOverflow) = secondsUS.addingReportingOverflow(microseconds)
    guard !multiplyOverflow, !addOverflow else { throw FinderStartFailure.overflow }
    return resultUS
}

func requireSameFinderStart(_ before: Int64, _ after: Int64) throws {
    guard before == after else { throw FinderStartFailure.changedDuringObservation }
}

func requireApprovedFinderStart(
    source: String?, prepared: Int64, current: Int64
) throws {
    guard source == finderStartSource else { throw FinderStartFailure.sourceMissingOrUnsupported }
    guard prepared == current else { throw FinderStartFailure.changedSinceApproval }
}

func finderProcessMIB(_ pid: Int32) -> [Int32] {
    [CTL_KERN, KERN_PROC, KERN_PROC_PID, pid]
}

func queryFinderProcessStart(_ pid: Int32, _ info: inout kinfo_proc) -> FinderProcessQuery {
    var length = MemoryLayout<kinfo_proc>.size
    var mib = finderProcessMIB(pid)
    errno = 0
    let result = mib.withUnsafeMutableBufferPointer { buffer in
        sysctl(buffer.baseAddress, u_int(buffer.count), &info, &length, nil, 0)
    }
    let savedErrno = errno
    return FinderProcessQuery(
        status: result,
        errno: savedErrno,
        returnedBytes: length
    )
}

func readFinderProcessStart(
    _ pid: Int32,
    query: (Int32, inout kinfo_proc) -> FinderProcessQuery = queryFinderProcessStart
) throws -> Int64 {
    try finderStartMicroseconds(pid: pid, query: query)
}

struct Geometry: Codable, Equatable {
    let source_row: Rect; let source_label: Rect; let source_viewport: Rect; let source_window: Rect
    let source_display: Rect; let target_detail: Rect; let target_window: Rect
}

struct Observation: Codable, Equatable {
    let status: String; let identity: Identity; let geometry: Geometry
    let live_pixels_sha256: String; let finder_pixels_sha256: String
}

func refuse(_ reason: String) -> Never {
    let data = try? JSONSerialization.data(withJSONObject: ["status": "refused", "reason": reason], options: [.sortedKeys])
    if let data, let line = String(data: data, encoding: .utf8) { print(line) }
    else { print("{\"status\":\"refused\",\"reason\":\"adapter failure\"}") }
    exit(2)
}

func emit(_ value: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: value, options: [.sortedKeys]),
          let line = String(data: data, encoding: .utf8) else { refuse("receipt serialization failed") }
    print(line)
}
func hasKeys(_ value: Any?, _ expected: Set<String>) -> Bool {
    guard let object = value as? [String: Any] else { return false }
    return Set(object.keys) == expected
}
func guardReason(_ error: Error) -> String {
    if let failure = error as? FinderStartFailure { return failure.description }
    let reasons: [Int: String] = [
        1: "pins malformed", 2: "Set or AMXD bytes differ from pins",
        3: "package closure contains a nonregular or hidden entry", 4: "package flat file map differs",
        5: "historical arm evidence hash differs", 6: "exact window absent or capture output already exists",
        7: "exact window capture failed or window changed", 8: "captured PNG invalid",
        9: "captured pixels could not normalize", 10: "Beta/Finder identity, generation, foreground, or idle guard failed",
        11: "saved Set AX and CG window do not identify one nonmodal Live window",
        12: "pinned Finder CG window absent", 13: "Finder AX window, focus, bounds, or modal state mismatch",
        14: "exact selected filename row or full row geometry unavailable",
        15: "target track ordinal/title is missing or ambiguous", 16: "track mixer count differs",
        17: "selected Device Detail is not proven empty", 18: "target input/output routing is not verified",
        19: "transport or sample rate is not exactly verified", 20: "row, target, display, or viewport geometry guard failed",
        21: "front window occludes Finder source row", 22: "front window occludes Live target detail",
        23: "post-capture generation, foreground, idle, or image dimensions changed",
        24: "visible target arm state is not exactly off", 25: "hidden arm state lacks pinned historical evidence",
        26: "target arm identifier is ambiguous", 27: "screen conversion failed",
        28: "Finder no-prompt read permission, front folder, or exact single selection failed",
        29: "exact Finder or Live CG window disappeared", 30: "window z-order snapshot incomplete",
        31: "required AX children read failed", 32: "AX tree exceeded bounded traversal",
        33: "private capture permissions could not be set", 34: "Set or package path contains a symlink",
        35: "Set or package ownership, link count, or file type is unsafe",
        36: "source or target hit test does not resolve to the pinned AX element"
    ]
    let value = error as NSError
    if value.domain == "placement", let reason = reasons[value.code] { return reason }
    return error.localizedDescription
}

func sha(_ data: Data) -> String { SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined() }
func sha(_ url: URL) throws -> String { sha(try Data(contentsOf: url, options: [.mappedIfSafe])) }
func read(_ e: AXUIElement, _ key: String) -> (AXError, CFTypeRef?) { var v: CFTypeRef?; let r = AXUIElementCopyAttributeValue(e, key as CFString, &v); return (r, v) }
func text(_ e: AXUIElement, _ key: String) -> String? { read(e, key).1 as? String }
func bounds(_ e: AXUIElement) -> CGRect? {
    let (pr, pv) = read(e, kAXPositionAttribute as String), (sr, sv) = read(e, kAXSizeAttribute as String)
    guard pr == .success, sr == .success, let pv, let sv,
          CFGetTypeID(pv) == AXValueGetTypeID(), CFGetTypeID(sv) == AXValueGetTypeID() else { return nil }
    var p = CGPoint.zero, s = CGSize.zero
    guard AXValueGetValue(pv as! AXValue, .cgPoint, &p), AXValueGetValue(sv as! AXValue, .cgSize, &s), s.width > 0, s.height > 0 else { return nil }
    return CGRect(origin: p, size: s)
}
func children(_ e: AXUIElement) throws -> [AXUIElement] {
    let result = read(e, kAXChildrenAttribute as String)
    if result.0 == .noValue || result.0 == .attributeUnsupported { return [] }
    guard result.0 == .success, let value = result.1 as? [AXUIElement] else { throw NSError(domain: "placement", code: 31) }
    return value
}
func walk(_ roots: [AXUIElement]) throws -> [AXUIElement] {
    var queue = roots, result = [AXUIElement]()
    while !queue.isEmpty { guard result.count < 10_000 else { throw NSError(domain: "placement", code: 32) }; let item = queue.removeFirst(); if result.contains(where: { CFEqual($0, item) }) { continue }; result.append(item); queue += try children(item) }
    return result
}
func generation(_ app: NSRunningApplication) -> Int64? {
    guard let date = app.launchDate else { return nil }
    return Int64((date.timeIntervalSince1970 * 1_000_000).rounded(.towardZero))
}
func app(_ pid: Int, bundle: String, path: String) -> NSRunningApplication? {
    guard pid <= Int(Int32.max), let a = NSRunningApplication(processIdentifier: pid_t(pid)), !a.isTerminated,
          a.bundleIdentifier == bundle, a.bundleURL?.path == path,
          (bundle == "com.ableton.live" ? a.executableURL?.path == "/Applications/Ableton Live 12 Beta.app/Contents/MacOS/Live" : a.executableURL?.path == "/System/Library/CoreServices/Finder.app/Contents/MacOS/Finder") else { return nil }
    return a
}
func cgWindows() -> [[String: Any]] { CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? [] }
func winPID(_ w: [String: Any]) -> Int { (w[kCGWindowOwnerPID as String] as? NSNumber)?.intValue ?? -1 }
func winID(_ w: [String: Any]) -> Int { (w[kCGWindowNumber as String] as? NSNumber)?.intValue ?? 0 }
func winTitle(_ w: [String: Any]) -> String { w[kCGWindowName as String] as? String ?? "" }
func winRect(_ w: [String: Any]) -> CGRect? { guard let d = w[kCGWindowBounds as String] as? NSDictionary else { return nil }; return CGRect(dictionaryRepresentation: d) }
func exactCG(_ pid: Int, _ id: Int) -> [String: Any]? {
    let found = cgWindows().filter { winPID($0) == pid && winID($0) == id && (($0[kCGWindowLayer as String] as? NSNumber)?.intValue ?? -1) == 0 }
    return found.count == 1 ? found[0] : nil
}
func quartzRect(_ appKitRect: CGRect, screen: NSScreen) -> CGRect? {
    guard let number = screen.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber else { return nil }
    let cg = CGDisplayBounds(CGDirectDisplayID(number.uint32Value)), frame = screen.frame
    return CGRect(x: cg.minX + appKitRect.minX - frame.minX,
                  y: cg.minY + frame.maxY - appKitRect.maxY,
                  width: appKitRect.width, height: appKitRect.height)
}
func idle() -> Bool {
    let modifierMask: CGEventFlags = [.maskShift, .maskControl, .maskAlternate, .maskCommand, .maskSecondaryFn]
    guard CGEventSource.flagsState(.combinedSessionState).intersection(modifierMask).isEmpty,
          !CGEventSource.buttonState(.combinedSessionState, button: .left),
          !CGEventSource.buttonState(.combinedSessionState, button: .right),
          !CGEventSource.buttonState(.combinedSessionState, button: .center) else { return false }
    return [CGEventType.mouseMoved, .leftMouseDown, .leftMouseUp, .leftMouseDragged,
     .rightMouseDown, .rightMouseUp, .rightMouseDragged, .otherMouseDown,
     .otherMouseUp, .otherMouseDragged, .scrollWheel, .keyDown, .keyUp,
     .flagsChanged].allSatisfy { CGEventSource.secondsSinceLastEventType(.combinedSessionState, eventType: $0) > 120 }
}
func foreground(_ pid: Int) -> Bool { NSWorkspace.shared.frontmostApplication?.processIdentifier == pid_t(pid) }
func finderAutomationAllowedWithoutPrompt() -> Bool {
    var target = AEAddressDesc()
    let bytes = Array("com.apple.finder".utf8)
    let status = bytes.withUnsafeBytes { raw in AECreateDesc(DescType(typeApplicationBundleID), raw.baseAddress, raw.count, &target) }
    guard status == noErr else { return false }
    defer { AEDisposeDesc(&target) }
    return AEDeterminePermissionToAutomateTarget(&target, typeWildCard, typeWildCard, false) == noErr
}
func finderRead(_ source: String) -> String? {
    var error: NSDictionary?
    guard let script = NSAppleScript(source: source) else { return nil }
    let result = script.executeAndReturnError(&error)
    return error == nil ? result.stringValue : nil
}
func hit(_ point: CGPoint) -> AXUIElement? {
    var element: AXUIElement?
    let error = AXUIElementCopyElementAtPosition(AXUIElementCreateSystemWide(), Float(point.x), Float(point.y), &element)
    return error == .success ? element : nil
}
func hitDescendsFrom(_ point: CGPoint, _ ancestor: AXUIElement) -> Bool {
    guard var current = hit(point) else { return false }
    for _ in 0..<16 {
        if CFEqual(current, ancestor) { return true }
        guard let parent = read(current, kAXParentAttribute as String).1,
              CFGetTypeID(parent) == AXUIElementGetTypeID() else { return false }
        current = parent as! AXUIElement
    }
    return false
}
func privateRegularFile(_ url: URL) -> Bool {
    var info = stat()
    return lstat(url.path, &info) == 0 && (info.st_mode & S_IFMT) == S_IFREG && info.st_uid == getuid() && (info.st_mode & 0o777) == 0o600 && info.st_nlink == 1
}
func noLinkPath(_ url: URL) -> Bool {
    var current = URL(fileURLWithPath: "/", isDirectory: true)
    for component in url.pathComponents.dropFirst() {
        current.appendPathComponent(component)
        var info = stat()
        guard lstat(current.path, &info) == 0, (info.st_mode & S_IFMT) != S_IFLNK else { return false }
    }
    return true
}

func checkPins(_ p: Pins) throws -> (URL, URL, URL) {
    guard p.live_pid > 0, p.finder_pid > 0, p.finder_window_id > 0, p.track_ordinal_one_based > 0,
          p.track_count >= p.track_ordinal_one_based, !p.track_title.isEmpty,
          p.set_path.hasSuffix(".als"), p.artifact_path.hasSuffix(".amxd"), p.set_path.hasPrefix("/"), p.artifact_path.hasPrefix("/"),
          p.set_sha256.count == 64, p.package_sha256.count == 64, !p.files.isEmpty,
          p.files.keys.allSatisfy({ !$0.isEmpty && !$0.contains("/") && $0 != "." && $0 != ".." }),
          p.files.values.allSatisfy({ $0.count == 64 }) else { throw NSError(domain: "placement", code: 1) }
    let set = URL(fileURLWithPath: p.set_path), artifact = URL(fileURLWithPath: p.artifact_path), folder = artifact.deletingLastPathComponent()
    guard noLinkPath(set), noLinkPath(artifact), noLinkPath(folder) else { throw NSError(domain: "placement", code: 34) }
    var setStat = stat(), artifactStat = stat(), folderStat = stat()
    guard lstat(set.path, &setStat) == 0, (setStat.st_mode & S_IFMT) == S_IFREG, setStat.st_uid == getuid(), setStat.st_nlink == 1,
          lstat(artifact.path, &artifactStat) == 0, (artifactStat.st_mode & S_IFMT) == S_IFREG, artifactStat.st_uid == getuid(), artifactStat.st_nlink == 1,
          lstat(folder.path, &folderStat) == 0, (folderStat.st_mode & S_IFMT) == S_IFDIR, folderStat.st_uid == getuid() else { throw NSError(domain: "placement", code: 35) }
    guard try sha(set) == p.set_sha256, try sha(artifact) == p.package_sha256 else { throw NSError(domain: "placement", code: 2) }
    let entries = try FileManager.default.contentsOfDirectory(at: folder, includingPropertiesForKeys: [.isDirectoryKey], options: [])
    var actual = [String: String]()
    for entry in entries {
        var info = stat()
        guard noLinkPath(entry), lstat(entry.path, &info) == 0, (info.st_mode & S_IFMT) == S_IFREG,
              info.st_uid == getuid(), info.st_nlink == 1, !entry.lastPathComponent.hasPrefix(".") else { throw NSError(domain: "placement", code: 3) }
        actual[entry.lastPathComponent] = try sha(entry)
    }
    guard actual == p.files, actual[artifact.lastPathComponent] == p.package_sha256 else { throw NSError(domain: "placement", code: 4) }
    if !p.arm_evidence_path.isEmpty {
        guard p.arm_evidence_path.hasPrefix("/"), p.arm_evidence_sha256.count == 64,
              try sha(URL(fileURLWithPath: p.arm_evidence_path)) == p.arm_evidence_sha256 else { throw NSError(domain: "placement", code: 5) }
    }
    return (set, artifact, folder)
}

func capture(_ pid: Int, _ id: Int, _ output: URL) throws {
    guard CGPreflightScreenCaptureAccess(), exactCG(pid, id) != nil, !FileManager.default.fileExists(atPath: output.path) else { throw NSError(domain: "placement", code: 6) }
    let process = Process(); process.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
    process.arguments = ["-x", "-o", "-l", String(id), output.path]
    try process.run(); process.waitUntilExit()
    guard process.terminationStatus == 0, exactCG(pid, id) != nil else { throw NSError(domain: "placement", code: 7) }
    guard chmod(output.path, 0o600) == 0 else { throw NSError(domain: "placement", code: 33) }
}
func pixelHash(_ url: URL) throws -> String {
    guard let source = CGImageSourceCreateWithURL(url as CFURL, nil), let image = CGImageSourceCreateImageAtIndex(source, 0, nil), image.width > 0, image.height > 0 else { throw NSError(domain: "placement", code: 8) }
    let stride = image.width * 4
    var bytes = Data(count: stride * image.height)
    let rendered = bytes.withUnsafeMutableBytes { raw -> Bool in
        guard let base = raw.baseAddress, let context = CGContext(data: base, width: image.width, height: image.height, bitsPerComponent: 8, bytesPerRow: stride, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue | CGBitmapInfo.byteOrder32Big.rawValue) else { return false }
        context.draw(image, in: CGRect(x: 0, y: 0, width: image.width, height: image.height)); return true
    }
    guard rendered else { throw NSError(domain: "placement", code: 9) }
    return sha(bytes)
}

func observe(_ input: Input, captureTo dir: URL, prefix: String, captureWindows: Bool = true) throws -> Observation {
    let p = input.pins, (set, artifact, folder) = try checkPins(input.pins)
    guard let finderPID = Int32(exactly: p.finder_pid), finderPID > 0 else { throw FinderStartFailure.invalidPID }
    guard app(p.finder_pid, bundle: "com.apple.finder", path: "/System/Library/CoreServices/Finder.app") != nil else { throw FinderStartFailure.applicationIdentity }
    guard foreground(p.finder_pid) else { throw FinderStartFailure.notFrontmost }
    let finderStartBefore = try readFinderProcessStart(finderPID)
    guard AXIsProcessTrusted(), let live = app(p.live_pid, bundle: "com.ableton.live", path: "/Applications/Ableton Live 12 Beta.app"),
          generation(live) == p.live_generation_us else { throw NSError(domain: "placement", code: 10) }
    guard foreground(p.finder_pid) else { throw FinderStartFailure.notFrontmost }
    guard idle() else { throw NSError(domain: "placement", code: 10) }
    let liveApp = AXUIElementCreateApplication(pid_t(p.live_pid)), finderApp = AXUIElementCreateApplication(pid_t(p.finder_pid))
    let liveWindowsResult = read(liveApp, kAXWindowsAttribute as String), finderWindowsResult = read(finderApp, kAXWindowsAttribute as String)
    guard liveWindowsResult.0 == .success, finderWindowsResult.0 == .success,
          let allLiveWindows = liveWindowsResult.1 as? [AXUIElement], let allFinderWindows = finderWindowsResult.1 as? [AXUIElement] else { throw NSError(domain: "placement", code: 11) }
    let liveWins = allLiveWindows.filter { text($0, kAXDocumentAttribute as String) == set.absoluteString }
    guard allLiveWindows.count == 1, liveWins.count == 1, let modal = read(liveWins[0], kAXModalAttribute as String).1 as? NSNumber, CFGetTypeID(modal) == CFBooleanGetTypeID(), !modal.boolValue,
          let liveRect = bounds(liveWins[0]), let liveTitle = text(liveWins[0], kAXTitleAttribute as String),
          let liveCGs = Optional(cgWindows().filter { winPID($0) == p.live_pid && winTitle($0) == liveTitle && (($0[kCGWindowLayer as String] as? NSNumber)?.intValue ?? -1) == 0 }), liveCGs.count == 1, let liveCG = liveCGs.first,
          let liveCGRect = winRect(liveCG), abs(liveCGRect.minX - liveRect.minX) < 1, abs(liveCGRect.minY - liveRect.minY) < 1,
          abs(liveCGRect.width - liveRect.width) < 1, abs(liveCGRect.height - liveRect.height) < 1,
          let liveID = liveCG[kCGWindowNumber as String] as? NSNumber else { throw NSError(domain: "placement", code: 11) }
    let liveWindowID = liveID.intValue
    guard let fw = exactCG(p.finder_pid, p.finder_window_id), let finderRect = winRect(fw) else { throw NSError(domain: "placement", code: 12) }
    let finderMatches = allFinderWindows.filter { bounds($0) != nil && (text($0, kAXDocumentAttribute as String) == folder.absoluteString || text($0, kAXTitleAttribute as String) == folder.lastPathComponent) }
    guard allFinderWindows.allSatisfy({ let v = read($0, kAXModalAttribute as String); return v.0 == .success && (v.1 as? NSNumber).map({ CFGetTypeID($0) == CFBooleanGetTypeID() && !$0.boolValue }) == true }),
          finderMatches.count == 1, let finderWindow = finderMatches.first, let finderAXRect = bounds(finderWindow),
          abs(finderAXRect.minX - finderRect.minX) < 1, abs(finderAXRect.minY - finderRect.minY) < 1, abs(finderAXRect.width - finderRect.width) < 1, abs(finderAXRect.height - finderRect.height) < 1,
          let focusedValue = read(finderApp, kAXFocusedWindowAttribute as String).1, CFGetTypeID(focusedValue) == AXUIElementGetTypeID(), CFEqual(finderWindow, focusedValue as! AXUIElement),
          let finderModal = read(finderWindow, kAXModalAttribute as String).1 as? NSNumber, CFGetTypeID(finderModal) == CFBooleanGetTypeID(), !finderModal.boolValue else { throw NSError(domain: "placement", code: 13) }
    guard finderAutomationAllowedWithoutPrompt(),
          finderRead("tell application id \"com.apple.finder\" to get POSIX path of (target of front window as alias)") == folder.path + "/",
          finderRead("tell application id \"com.apple.finder\" to get id of front window as text") == String(p.finder_window_id),
          finderRead("tell application id \"com.apple.finder\" to get POSIX path of (selection as alias)") == artifact.path else { throw NSError(domain: "placement", code: 28) }
    let finderAX = try walk(children(finderWindow))
    let sourceRows = finderAX.filter { text($0, kAXRoleAttribute as String) == "AXTextField" && text($0, kAXValueAttribute as String) == artifact.lastPathComponent }
    guard sourceRows.count == 1, let sourceLabelRect = bounds(sourceRows[0]) else { throw NSError(domain: "placement", code: 14) }
    var currentRow = sourceRows[0], sourceEnvelope: CGRect?, foundRow = false
    for _ in 0..<8 {
        guard let parentValue = read(currentRow, kAXParentAttribute as String).1, CFGetTypeID(parentValue) == AXUIElementGetTypeID() else { break }
        let parent = parentValue as! AXUIElement, role = text(parent, kAXRoleAttribute as String) ?? ""
        if role == "AXRow" || role == "AXListItem" { sourceEnvelope = bounds(parent); foundRow = true; currentRow = parent; break }
        currentRow = parent
    }
    guard foundRow, let rowEnvelope = sourceEnvelope, rowEnvelope.contains(sourceLabelRect), rowEnvelope.height > 12 else { throw NSError(domain: "placement", code: 14) }
    let rowChildren = try walk(try children(currentRow))
    let icons = rowChildren.compactMap { node -> CGRect? in
        guard text(node, kAXRoleAttribute as String) == "AXImage", let r = bounds(node),
              rowEnvelope.contains(r), r.maxX <= sourceLabelRect.midX else { return nil }
        return r
    }
    guard icons.count <= 1 else { throw NSError(domain: "placement", code: 14) }
    let cellLeft = icons.first?.minX ?? max(rowEnvelope.minX, sourceLabelRect.minX - 40)
    let cellRight = max(sourceLabelRect.maxX, icons.first?.maxX ?? sourceLabelRect.maxX)
    let sourceRect = CGRect(x: cellLeft, y: rowEnvelope.minY, width: cellRight - cellLeft, height: rowEnvelope.height)
    let liveNodes = try walk(children(liveWins[0]))
    var byIdentifier = [String: [AXUIElement]]()
    for node in liveNodes {
        if let identifier = text(node, kAXIdentifierAttribute as String) {
            byIdentifier[identifier, default: []].append(node)
        }
    }
    let trackID = "SessionView.Track[\(p.track_ordinal_one_based - 1)].Mixer"
    let trackMatches = byIdentifier[trackID] ?? []
    guard trackMatches.count == 1, let track = trackMatches.first,
          text(track, kAXTitleAttribute as String) == p.track_title else { throw NSError(domain: "placement", code: 15) }
    let mixers = byIdentifier.keys.filter { $0.range(of: #"^SessionView\.Track\[\d+\]\.Mixer$"#, options: .regularExpression) != nil }.flatMap { byIdentifier[$0] ?? [] }
    guard mixers.count == p.track_count else { throw NSError(domain: "placement", code: 16) }
    let detail = (byIdentifier["TrackView"] ?? []).filter { text($0, kAXTitleAttribute as String) == "Device Detail" }
    guard detail.count == 1, let targetRect = bounds(detail[0]), liveRect.contains(targetRect), let detailChildren = read(detail[0], kAXChildrenAttribute as String).1 as? [AXUIElement], detailChildren.isEmpty,
          !byIdentifier.keys.contains(where: { $0.hasPrefix("TrackView.Device[") }) else { throw NSError(domain: "placement", code: 17) }
    func uniqueNode(_ identifier: String) -> AXUIElement? {
        let matches = byIdentifier[identifier] ?? []
        return matches.count == 1 ? matches[0] : nil
    }
    guard let inputNode = uniqueNode("\(trackID).InputType"), let outputNode = uniqueNode("\(trackID).OutputType"), text(inputNode, kAXValueAttribute as String) == "No Input", text(outputNode, kAXValueAttribute as String) == "No Output" else { throw NSError(domain: "placement", code: 18) }
    let transportIds = ["Transport.Play", "Transport.GlobalRecord", "Transport.SessionRecord", "Transport.AbletonLink"]
    guard let transport = Optional(transportIds.compactMap(uniqueNode)), transport.count == 4,
          transport.allSatisfy({
              guard let value = read($0, kAXValueAttribute as String).1 as? NSNumber else { return false }
              let type = CFGetTypeID(value)
              if type == CFBooleanGetTypeID() { return !value.boolValue }
              return type == CFNumberGetTypeID() && value.doubleValue == 0.0
          }),
          let rate = uniqueNode("Transport.SampleRateDisplay"), text(rate, kAXDescriptionAttribute as String) == "44.1 kHz, Sample Rate" else { throw NSError(domain: "placement", code: 19) }
    var current = sourceRows[0], viewport: AXUIElement?
    for _ in 0..<12 {
        guard let parentValue = read(current, kAXParentAttribute as String).1, CFGetTypeID(parentValue) == AXUIElementGetTypeID() else { break }
        let parent = parentValue as! AXUIElement
        if text(parent, kAXRoleAttribute as String) == "AXScrollArea" { viewport = parent; break }
        current = parent
    }
    guard targetRect.width > 500, targetRect.height > 80,
          let sourceViewport = viewport.flatMap(bounds), let screen = NSScreen.screens.first(where: { quartzRect($0.frame, screen: $0)?.contains(sourceRect) == true && quartzRect($0.frame, screen: $0)?.contains(targetRect) == true }),
          let displayRect = quartzRect(screen.frame, screen: screen), let visibleRect = quartzRect(screen.visibleFrame, screen: screen), visibleRect.insetBy(dx: 12, dy: 12).contains(sourceRect), visibleRect.insetBy(dx: 12, dy: 12).contains(targetRect),
          finderRect.insetBy(dx: 12, dy: 12).contains(sourceRect), sourceViewport.insetBy(dx: 12, dy: 12).contains(sourceRect) else { throw NSError(domain: "placement", code: 20) }
    let sourcePoint = CGPoint(x: sourceLabelRect.midX, y: sourceLabelRect.midY)
    let targetPoint = CGPoint(x: targetRect.midX, y: targetRect.midY)
    guard hitDescendsFrom(sourcePoint, sourceRows[0]), hitDescendsFrom(targetPoint, detail[0]) else { throw NSError(domain: "placement", code: 36) }
    let orderedWindows = cgWindows()
    guard orderedWindows.contains(where: { winPID($0) == p.finder_pid && winID($0) == p.finder_window_id }), orderedWindows.contains(where: { winPID($0) == p.live_pid && winID($0) == liveWindowID }) else { throw NSError(domain: "placement", code: 29) }
    guard let finderStackIndex = orderedWindows.firstIndex(where: { winPID($0) == p.finder_pid && winID($0) == p.finder_window_id }),
          let liveStackIndex = orderedWindows.firstIndex(where: { winPID($0) == p.live_pid && winID($0) == liveWindowID }) else { throw NSError(domain: "placement", code: 30) }
    for (index, w) in orderedWindows.enumerated() {
        let owner = winPID(w), id = winID(w), alpha = (w[kCGWindowAlpha as String] as? NSNumber)?.doubleValue ?? 1
        if alpha > 0, let r = winRect(w), index < finderStackIndex, (owner != p.finder_pid || id != p.finder_window_id) && r.intersects(sourceRect) { throw NSError(domain: "placement", code: 21) }
        if alpha > 0, let r = winRect(w), index < liveStackIndex, (owner != p.live_pid || id != liveWindowID) && r.intersects(targetRect) { throw NSError(domain: "placement", code: 22) }
    }
    let livePNG = dir.appendingPathComponent(prefix == "reviewed" ? "live.png" : "\(prefix)-live.png"), finderPNG = dir.appendingPathComponent(prefix == "reviewed" ? "finder.png" : "\(prefix)-finder.png")
    if captureWindows { try capture(p.finder_pid, p.finder_window_id, finderPNG); try capture(p.live_pid, liveWindowID, livePNG) }
    guard foreground(p.finder_pid), idle(), generation(live) == p.live_generation_us,
          let liveImageSource = CGImageSourceCreateWithURL(livePNG as CFURL, nil), let liveImage = CGImageSourceCreateImageAtIndex(liveImageSource, 0, nil),
          let finderImageSource = CGImageSourceCreateWithURL(finderPNG as CFURL, nil), let finderImage = CGImageSourceCreateImageAtIndex(finderImageSource, 0, nil),
          abs(Double(liveImage.width) / liveRect.width - Double(finderImage.width) / finderRect.width) < 0.01,
          abs(Double(liveImage.height) / liveRect.height - Double(finderImage.height) / finderRect.height) < 0.01 else { throw NSError(domain: "placement", code: 23) }
    guard app(p.finder_pid, bundle: "com.apple.finder", path: "/System/Library/CoreServices/Finder.app") != nil else { throw FinderStartFailure.applicationIdentity }
    guard foreground(p.finder_pid) else { throw FinderStartFailure.notFrontmost }
    let finderStartAfter = try readFinderProcessStart(finderPID)
    try requireSameFinderStart(finderStartBefore, finderStartAfter)
    let armMatches = byIdentifier["\(trackID).Arm"] ?? []
    var armOff = false
    if armMatches.count == 1 {
        guard let armNumber = read(armMatches[0], kAXValueAttribute as String).1 as? NSNumber,
              CFGetTypeID(armNumber) == CFBooleanGetTypeID() || CFGetTypeID(armNumber) == CFNumberGetTypeID(),
              (CFGetTypeID(armNumber) == CFBooleanGetTypeID() ? !armNumber.boolValue : armNumber.doubleValue == 0.0) else { throw NSError(domain: "placement", code: 24) }
        armOff = true
    } else if armMatches.isEmpty {
        guard !p.arm_evidence_path.isEmpty, !p.arm_evidence_sha256.isEmpty else { throw NSError(domain: "placement", code: 25) }
    } else { throw NSError(domain: "placement", code: 26) }
    let geometry = Geometry(source_row: Rect(sourceRect), source_label: Rect(sourceLabelRect), source_viewport: Rect(sourceViewport), source_window: Rect(finderRect), source_display: Rect(displayRect), target_detail: Rect(targetRect), target_window: Rect(liveRect))
    let identity = Identity(
        live_pid: p.live_pid, live_generation_us: p.live_generation_us,
        finder_pid: p.finder_pid, finder_generation_us: finderStartBefore,
        finder_generation_source: finderStartSource,
        finder_window_id: p.finder_window_id, live_window_id: liveWindowID,
        track_ordinal_one_based: p.track_ordinal_one_based, track_title: p.track_title,
        track_count: p.track_count, arm_off_current: armOff, device_detail_empty: true,
        source_row_fully_visible: true, focus_idle_clear: true, stopped: true,
        sample_rate_hz: 44_100, input_routing_verified: true
    )
    return Observation(status: "ready", identity: identity, geometry: geometry, live_pixels_sha256: try pixelHash(livePNG), finder_pixels_sha256: try pixelHash(finderPNG))
}

func main() {
    guard CommandLine.arguments.count == 2, ["prepare", "dispatch"].contains(CommandLine.arguments[1]) else { refuse("usage: live_amxd_placement.swift prepare|dispatch") }
    guard let data = try? FileHandle.standardInput.readToEnd(),
          let rawObject = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          hasKeys(rawObject, CommandLine.arguments[1] == "prepare" ? ["run", "pins"] : ["run", "pins", "prepared_digest"]),
          hasKeys(rawObject["pins"], ["live_pid", "live_generation_us", "set_path", "set_sha256", "artifact_path", "package_sha256", "files", "finder_pid", "finder_window_id", "track_ordinal_one_based", "track_title", "track_count", "arm_evidence_path", "arm_evidence_sha256"]),
          let input = try? JSONDecoder().decode(Input.self, from: data) else { refuse("invalid closed input schema") }
    let run = URL(fileURLWithPath: input.run, isDirectory: true)
    do {
        let mode = CommandLine.arguments[1]
        let attrs = try FileManager.default.attributesOfItem(atPath: run.path)
        var runStat = stat()
        guard input.run.hasPrefix("/"), URL(fileURLWithPath: input.run).standardizedFileURL.path == input.run,
              lstat(run.path, &runStat) == 0, (runStat.st_mode & S_IFMT) == S_IFDIR, runStat.st_uid == getuid(), (runStat.st_mode & 0o777) == 0o700,
              (attrs[.posixPermissions] as? NSNumber)?.intValue == 0o700,
              (attrs[.ownerAccountID] as? NSNumber)?.intValue == Int(getuid()),
              (attrs[.type] as? FileAttributeType) == .typeDirectory else { refuse("run directory must be an existing canonical private 0700 directory") }
        let fm = FileManager.default
        if mode == "prepare" {
            guard !fm.fileExists(atPath: run.appendingPathComponent("prepared.json").path), !fm.fileExists(atPath: run.appendingPathComponent("intent.json").path), !fm.fileExists(atPath: run.appendingPathComponent("result.json").path) else { refuse("run already contains a decision receipt") }
            let captured = try observe(input, captureTo: run, prefix: "reviewed")
            let observation = try observe(input, captureTo: run, prefix: "reviewed", captureWindows: false)
            try requireSameFinderStart(captured.identity.finder_generation_us, observation.identity.finder_generation_us)
            guard captured == observation else { refuse("AX, CG, geometry, focus, or idle changed across reviewed screenshot pair") }
            let enc = JSONEncoder(); enc.outputFormatting = [.sortedKeys]
            let output = try enc.encode(observation)
            emit(try JSONSerialization.jsonObject(with: output) as! [String: Any])
            return
        }
        guard let digest = input.prepared_digest, digest.count == 64 else { refuse("prepared receipt digest is required") }
        let intentURL = run.appendingPathComponent("intent.json"), claimURL = run.appendingPathComponent("native-claim")
        guard !fm.fileExists(atPath: claimURL.path), let intentData = try? Data(contentsOf: intentURL),
              let intentObject = try? JSONSerialization.jsonObject(with: intentData),
              hasKeys(intentObject, ["prepared_digest", "operator_confirmed", "target_footer_reviewed", "source_label_icon_reviewed", "arm_history_reviewed"]),
              let intent = try? JSONDecoder().decode(Approval.self, from: intentData), intent.prepared_digest == digest,
              intent.operator_confirmed, intent.target_footer_reviewed, intent.source_label_icon_reviewed else { refuse("approval is missing or not bound to this prepared digest") }
        let preparedURL = run.appendingPathComponent("prepared.json")
        guard privateRegularFile(intentURL), privateRegularFile(preparedURL) else { refuse("intent and prepared receipts must be private owned regular files") }
        let preparedData = try Data(contentsOf: preparedURL)
        guard let preparedObject = try? JSONSerialization.jsonObject(with: preparedData),
              let preparedMap = preparedObject as? [String: Any],
              let preparedSample = preparedMap["sample"] as? [String: Any],
              let preparedIdentity = preparedSample["identity"] as? [String: Any] else { refuse("prepared receipt sample identity is missing") }
        guard preparedIdentity["finder_generation_source"] as? String == finderStartSource else {
            refuse(FinderStartFailure.sourceMissingOrUnsupported.description)
        }
        guard hasKeys(preparedObject, ["format", "run", "pins", "sample", "created_unix_ms", "created_monotonic_ns", "run_device", "run_inode", "finder_png_sha256", "live_png_sha256"]),
              hasKeys(preparedSample, ["status", "identity", "geometry", "live_pixels_sha256", "finder_pixels_sha256"]),
              hasKeys(preparedIdentity,
                ["live_pid", "live_generation_us", "finder_pid", "finder_generation_us",
                 "finder_generation_source", "finder_window_id", "live_window_id",
                 "track_ordinal_one_based", "track_title", "track_count", "arm_off_current",
                 "device_detail_empty", "source_row_fully_visible", "focus_idle_clear", "stopped",
                 "sample_rate_hz", "input_routing_verified"]),
              hasKeys(preparedSample["geometry"], ["source_row", "source_label", "source_viewport", "source_window", "source_display", "target_detail", "target_window"]),
              sha(preparedData) == digest, let prepared = try? JSONDecoder().decode(Prepared.self, from: preparedData),
              prepared.format == "codex-devtools-live-amxd-placement-v1", prepared.run == input.run, prepared.pins == input.pins,
              prepared.run_device == UInt64(runStat.st_dev), prepared.run_inode == UInt64(runStat.st_ino) else { refuse("prepared receipt digest, run inode, or pin binding mismatch") }
        let now = Int64(Date().timeIntervalSince1970 * 1000)
        let monotonicNow = Int64(DispatchTime.now().uptimeNanoseconds)
        guard now >= prepared.created_unix_ms, now - prepared.created_unix_ms <= 90_000,
              monotonicNow >= prepared.created_monotonic_ns, monotonicNow - prepared.created_monotonic_ns <= 90_000_000_000,
              privateRegularFile(run.appendingPathComponent("live.png")), privateRegularFile(run.appendingPathComponent("finder.png")),
              try sha(run.appendingPathComponent("live.png")) == prepared.live_png_sha256,
              try sha(run.appendingPathComponent("finder.png")) == prepared.finder_png_sha256,
              try pixelHash(run.appendingPathComponent("live.png")) == prepared.sample.live_pixels_sha256,
              try pixelHash(run.appendingPathComponent("finder.png")) == prepared.sample.finder_pixels_sha256 else { refuse("prepared receipt expired or reviewed PNG bytes/pixels changed") }
        let start = CGPoint(
            x: prepared.sample.geometry.source_label.x + prepared.sample.geometry.source_label.width / 2,
            y: prepared.sample.geometry.source_label.y + prepared.sample.geometry.source_label.height / 2
        )
        let end = CGPoint(
            x: prepared.sample.geometry.target_detail.x + prepared.sample.geometry.target_detail.width / 2,
            y: prepared.sample.geometry.target_detail.y + prepared.sample.geometry.target_detail.height / 2
        )
        var events = [CGEvent]()
        guard let down = CGEvent(mouseEventSource: nil, mouseType: .leftMouseDown, mouseCursorPosition: start, mouseButton: .left) else { refuse("drag event unavailable before dispatch") }
        events.append(down)
        for step in 1...24 {
            let t = Double(step) / 24
            let point = CGPoint(x: start.x + (end.x - start.x) * t, y: start.y + (end.y - start.y) * t)
            guard let event = CGEvent(mouseEventSource: nil, mouseType: .leftMouseDragged, mouseCursorPosition: point, mouseButton: .left) else { refuse("drag event sequence unavailable before dispatch") }
            events.append(event)
        }
        guard let up = CGEvent(mouseEventSource: nil, mouseType: .leftMouseUp, mouseCursorPosition: end, mouseButton: .left) else { refuse("drag release unavailable before dispatch") }
        events.append(up)
        let captured = try observe(input, captureTo: run, prefix: "fresh")
        let before = try observe(input, captureTo: run, prefix: "fresh", captureWindows: false)
        try requireSameFinderStart(captured.identity.finder_generation_us, before.identity.finder_generation_us)
        guard captured == before else { refuse("fresh pre/post capture identity, geometry, or normalized pixels differ from reviewed preparation") }
        try requireApprovedFinderStart(
            source: before.identity.finder_generation_source,
            prepared: prepared.sample.identity.finder_generation_us,
            current: before.identity.finder_generation_us
        )
        guard before == prepared.sample else { refuse("fresh Finder start or other state differs from reviewed preparation") }
        if !before.identity.arm_off_current && !intent.arm_history_reviewed { refuse("hidden arm state lacks explicit review of pinned historical evidence") }
        let finalObservation = before
        guard finalObservation == prepared.sample, Date().timeIntervalSince1970 * 1000 <= Double(prepared.created_unix_ms + 90_000),
              foreground(input.pins.finder_pid), idle() else { refuse("final post-capture identity, approval age, foreground, or idle guard failed") }
        guard !fm.fileExists(atPath: run.appendingPathComponent("result.json").path),
              Set(try fm.contentsOfDirectory(atPath: run.path)) == Set(["prepared.json", "intent.json", "finder.png", "live.png", "fresh-finder.png", "fresh-live.png"]) else { refuse("run contains an unexpected or prior dispatch artifact") }
        var finalRunStat = stat()
        guard lstat(run.path, &finalRunStat) == 0, finalRunStat.st_dev == runStat.st_dev, finalRunStat.st_ino == runStat.st_ino,
              Date().timeIntervalSince1970 * 1000 <= Double(prepared.created_unix_ms + 90_000),
              Int64(DispatchTime.now().uptimeNanoseconds) - prepared.created_monotonic_ns <= 90_000_000_000,
              foreground(input.pins.finder_pid), idle(), try checkPins(input.pins).1 == URL(fileURLWithPath: input.pins.artifact_path),
              try sha(run.appendingPathComponent("live.png")) == prepared.live_png_sha256,
              try sha(run.appendingPathComponent("finder.png")) == prepared.finder_png_sha256,
              !fm.fileExists(atPath: run.appendingPathComponent("result.json").path),
              Set(try fm.contentsOfDirectory(atPath: run.path)) == Set(["prepared.json", "intent.json", "finder.png", "live.png", "fresh-finder.png", "fresh-live.png"]) else { refuse("final foreground, idle, reviewed-image, byte-pin, or run-content guard failed") }
        let claim = Data((digest + "\n").utf8)
        let fd = open(claimURL.path, O_WRONLY | O_CREAT | O_EXCL, mode_t(0o600))
        guard fd >= 0 else { refuse("native one-use claim already exists or could not be created") }
        let wrote = claim.withUnsafeBytes { raw -> Int in write(fd, raw.baseAddress, raw.count) }
        let synced = fsync(fd) == 0; _ = close(fd)
        guard wrote == claim.count, synced else { refuse("native claim could not be durably committed; do not retry") }
        let dirFD = open(run.path, O_RDONLY)
        guard dirFD >= 0 else { refuse("native claim directory could not be synced; do not retry") }
        let dirSynced = fsync(dirFD) == 0; _ = close(dirFD)
        guard dirSynced else { refuse("native claim directory could not be synced; do not retry") }
        let afterClaim = try observe(input, captureTo: run, prefix: "fresh", captureWindows: false)
        try requireSameFinderStart(finalObservation.identity.finder_generation_us, afterClaim.identity.finder_generation_us)
        try requireApprovedFinderStart(
            source: afterClaim.identity.finder_generation_source,
            prepared: prepared.sample.identity.finder_generation_us,
            current: afterClaim.identity.finder_generation_us
        )
        guard afterClaim == finalObservation,
              Date().timeIntervalSince1970 * 1000 <= Double(prepared.created_unix_ms + 90_000),
              Int64(DispatchTime.now().uptimeNanoseconds) - prepared.created_monotonic_ns <= 90_000_000_000,
              foreground(input.pins.finder_pid), idle(), try checkPins(input.pins).1 == URL(fileURLWithPath: input.pins.artifact_path),
              exactCG(input.pins.finder_pid, input.pins.finder_window_id) != nil,
              exactCG(input.pins.live_pid, afterClaim.identity.live_window_id) != nil,
              !fm.fileExists(atPath: run.appendingPathComponent("result.json").path),
              Set(try fm.contentsOfDirectory(atPath: run.path)) == Set(["prepared.json", "intent.json", "finder.png", "live.png", "fresh-finder.png", "fresh-live.png", "native-claim"]) else { refuse("post-claim identity, freshness, foreground, idle, byte-pin, or run-content guard failed; do not retry") }
        for (index, event) in events.enumerated() { event.post(tap: .cghidEventTap); if index == 0 { Thread.sleep(forTimeInterval: 0.1) } else if index < events.count - 1 { Thread.sleep(forTimeInterval: 0.025) } }
        let posted = events.count == 26
        emit(["status": posted ? "posted" : "unknown", "reason": "one fixed drag event sequence posted; independent settled readback required"])
    } catch { refuse(guardReason(error)) }
}

main()
