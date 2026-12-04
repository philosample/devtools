import Dispatch
import Foundation

let result: [String: Any] = [
    "clock_id": "devtools.macos.dispatch-time.uptime-ns/v1",
    "uptime_ns": String(DispatchTime.now().uptimeNanoseconds),
]
let data = try JSONSerialization.data(withJSONObject: result, options: [.sortedKeys])
print(String(data: data, encoding: .utf8)!)
