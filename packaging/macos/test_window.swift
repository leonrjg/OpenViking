import AppKit
import WebKit

/// Compiled only into the copy of the app that test_window.py makes. Runs the JavaScript
/// it finds in command.js in the app's page, and leaves the answer and a picture.
func startDriver() {
    guard let path = ProcessInfo.processInfo.environment["OPENVIKING_TEST_FOLDER"] else { return }
    let folder = URL(fileURLWithPath: path)
    let command = folder.appendingPathComponent("command.js")
    let awake = ProcessInfo.processInfo.beginActivity(options: .userInitiated, reason: "test")
    Timer.scheduledTimer(withTimeInterval: 0.05, repeats: true) { _ in
        _ = awake
        guard let web = NSApp.windows.lazy.compactMap({ window in
            window.contentView?.subviews.lazy.compactMap { $0 as? WKWebView }.first
        }).first, let source = try? String(contentsOf: command, encoding: .utf8) else { return }
        try? FileManager.default.removeItem(at: command)
        if source == "QUIT" { return NSApp.terminate(nil) }
        if source == "REOPEN", let window = web.window {
            window.performClose(nil)
            let closed = !window.isVisible
            _ = NSApp.delegate?.applicationShouldHandleReopen?(NSApp, hasVisibleWindows: false)
            let answer = ["value": closed && window.isVisible && web.window === window]
            try? JSONSerialization.data(withJSONObject: answer)
                .write(to: folder.appendingPathComponent("answer.json"), options: .atomic)
            return
        }
        // Keeps the page running at full speed behind other windows.
        if web.responds(to: Selector(("_setWindowOcclusionDetectionEnabled:"))) {
            web.setValue(false, forKey: "windowOcclusionDetectionEnabled")
        }
        web.callAsyncJavaScript(source, arguments: [:], in: nil, in: .page) { result in
            var answer: [String: Any] = [:]
            switch result {
            case .success(let value): answer["value"] = value
            case .failure(let error): answer["error"] = "\((error as NSError).userInfo)"
            }
            let picture = WKSnapshotConfiguration()
            picture.afterScreenUpdates = false
            web.takeSnapshot(with: picture) { image, _ in
                if let data = image?.tiffRepresentation, let bitmap = NSBitmapImageRep(data: data) {
                    try? bitmap.representation(using: .png, properties: [:])?
                        .write(to: folder.appendingPathComponent("page.png"))
                }
                let data = try? JSONSerialization.data(withJSONObject: answer)
                try? data?.write(to: folder.appendingPathComponent("answer.json"), options: .atomic)
            }
        }
    }
}
