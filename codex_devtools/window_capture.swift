// Exact, read-only current-desktop window capture. Permission is only preflighted.
import AppKit
import CoreGraphics
import Foundation

struct Options {
    var mode = ""
    var pid: pid_t = 0
    var title = ""
    var ownerName = ""
    var windowID = 0
    var output = ""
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
        if key == "--help" {
            print("Usage: window_capture.swift --list --pid PID | --capture --pid PID --window-title EXACT --owner-name NAME --window-id ID --out PNG")
            exit(0)
        }
        if key == "--list" || key == "--capture" {
            guard options.mode.isEmpty else { fail("select one helper mode") }
            options.mode = key == "--list" ? "list" : "capture"
            index += 1
            continue
        }
        guard index + 1 < args.count else { fail("missing value for \(key)") }
        let value = args[index + 1]
        switch key {
        case "--pid":
            guard let parsed = Int32(value), parsed > 0 else { fail("PID must be a positive 32-bit integer") }
            options.pid = pid_t(parsed)
        case "--window-title":
            guard !value.isEmpty, value.utf8.count <= 512, !value.contains("\0") else {
                fail("window title must contain 1 to 512 UTF-8 bytes")
            }
            options.title = value
        case "--owner-name":
            guard !value.isEmpty, value.utf8.count <= 512, !value.contains("\0") else {
                fail("owner name must contain 1 to 512 UTF-8 bytes")
            }
            options.ownerName = value
        case "--window-id":
            guard let parsed = Int(value), parsed > 0 else { fail("window ID must be positive") }
            options.windowID = parsed
        case "--out":
            guard !value.isEmpty, value.hasPrefix("/") else { fail("PNG output path must be absolute") }
            options.output = value
        default:
            fail("unknown option: \(key)")
        }
        index += 2
    }
    guard !options.mode.isEmpty, options.pid > 0 else { fail("mode and --pid are required") }
    if options.mode == "capture" {
        guard !options.title.isEmpty, !options.ownerName.isEmpty,
              options.windowID > 0, !options.output.isEmpty else {
            fail("capture mode requires --window-title, --owner-name, --window-id, and --out")
        }
    }
    return options
}

func screenRecordingIsAvailable() -> Bool {
    CGPreflightScreenCaptureAccess()
}

func visibleWindows(pid: pid_t) throws -> [[String: Any]] {
    let flags: CGWindowListOption = [.optionOnScreenOnly, .excludeDesktopElements]
    guard let entries = CGWindowListCopyWindowInfo(flags, kCGNullWindowID) as? [[String: Any]] else {
        throw NSError(domain: "window-capture", code: 1,
                      userInfo: [NSLocalizedDescriptionKey: "current-desktop window inventory is unavailable"])
    }
    return entries.compactMap { entry in
        guard (entry[kCGWindowOwnerPID as String] as? NSNumber)?.int32Value == pid,
              (entry[kCGWindowLayer as String] as? NSNumber)?.intValue == 0,
              let number = (entry[kCGWindowNumber as String] as? NSNumber)?.intValue,
              number > 0,
              let owner = entry[kCGWindowOwnerName as String] as? String,
              !owner.isEmpty,
              let title = entry[kCGWindowName as String] as? String,
              let rawBounds = entry[kCGWindowBounds as String] as? [String: NSNumber],
              let x = rawBounds["X"]?.doubleValue,
              let y = rawBounds["Y"]?.doubleValue,
              let width = rawBounds["Width"]?.doubleValue,
              let height = rawBounds["Height"]?.doubleValue,
              width > 0, height > 0 else { return nil }
        return [
            "owner_pid": Int(pid), "owner_name": owner, "window_id": number,
            "title": title, "layer": 0, "visible": true,
            "bounds": ["x": x, "y": y, "width": width, "height": height]
        ]
    }
}

func exactWindow(pid: pid_t, title: String, ownerName: String? = nil,
                 windowID: Int? = nil) throws -> [String: Any] {
    let all = try visibleWindows(pid: pid)
    let matches = all.filter { row in
        (row["title"] as? String) == title
    }
    guard matches.count == 1 else {
        throw NSError(domain: "window-capture", code: 2,
                      userInfo: [NSLocalizedDescriptionKey: "exact visible PID/title window matched \(matches.count) windows; expected one"])
    }
    if let windowID, (matches[0]["window_id"] as? Int) != windowID {
        throw NSError(domain: "window-capture", code: 3,
                      userInfo: [NSLocalizedDescriptionKey: "the exact PID/title window ID changed before capture"])
    }
    if let ownerName, (matches[0]["owner_name"] as? String) != ownerName {
        throw NSError(domain: "window-capture", code: 4,
                      userInfo: [NSLocalizedDescriptionKey: "the OS window owner changed before capture"])
    }
    return matches[0]
}

func emit(_ value: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: value, options: [.sortedKeys]),
          let line = String(data: data, encoding: .utf8) else {
        fail("could not serialize window capture report")
    }
    print(line)
}

func main() {
    let options = parseOptions()
    guard screenRecordingIsAvailable() else {
        fail("Screen Recording permission is unavailable; no permission prompt was requested")
    }
    guard let app = NSRunningApplication(processIdentifier: options.pid),
          app.isTerminated == false else {
        fail("no running application found for PID \(options.pid)")
    }
    do {
        if options.mode == "list" {
            emit([
                "format": "codex-devtools-window-inventory-v1",
                "status": "observed",
                "screen_recording_permission": true,
                "target": ["pid": Int(options.pid), "process_name": app.localizedName ?? ""],
                "windows": try visibleWindows(pid: options.pid)
            ])
            return
        }
        let selected = try exactWindow(pid: options.pid, title: options.title,
                                       ownerName: options.ownerName, windowID: options.windowID)
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
        process.arguments = ["-x", "-o", "-l", String(options.windowID), options.output]
        do {
            try process.run()
        } catch {
            fail("could not execute screencapture: \(error.localizedDescription)")
        }
        process.waitUntilExit()
        guard process.terminationStatus == 0 else {
            fail("screencapture exited with status \(process.terminationStatus)")
        }
        // A capture is accepted only if the same OS-owned window remains visible afterward.
        let after = try exactWindow(pid: options.pid, title: options.title,
                                    ownerName: options.ownerName, windowID: options.windowID)
        guard (after["owner_name"] as? String) == (selected["owner_name"] as? String) else {
            fail("window owner changed during capture")
        }
        emit([
            "format": "codex-devtools-window-capture-native-v1",
            "status": "captured",
            "target": [
                "pid": Int(options.pid), "owner_name": selected["owner_name"] ?? "",
                "window_id": options.windowID, "title": options.title,
                "bounds": selected["bounds"] ?? NSNull()
            ],
            "output": options.output
        ])
    } catch {
        fail(error.localizedDescription)
    }
}

main()
