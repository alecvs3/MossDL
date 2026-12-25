// Waits until the process with the given id shows its main window.
import Foundation
import CoreGraphics

let pid = Int32(CommandLine.arguments[1])!
let deadline = Date().addingTimeInterval(30)
while Date() < deadline {
    guard kill(pid, 0) == 0 else { exit(1) }
    let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? []
    for window in windows {
        let owner = window[kCGWindowOwnerPID as String] as? NSNumber
        let layer = window[kCGWindowLayer as String] as? NSNumber
        let bounds = window[kCGWindowBounds as String] as? [String: NSNumber]
        if owner?.int32Value == pid && layer?.intValue == 0 && (bounds?["Width"]?.doubleValue ?? 0) >= 700 && (bounds?["Height"]?.doubleValue ?? 0) >= 500 {
            print("MossDL opened a window on macOS")
            exit(0)
        }
    }
    Thread.sleep(forTimeInterval: 0.5)
}
exit(1)
