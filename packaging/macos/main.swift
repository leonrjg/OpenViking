import AppKit
import WebKit

// Not "OpenViking": the official desktop app may use that name.
let folder = "io.github.leonrjg.openviking"
let support = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
    .appendingPathComponent(folder)
let config = support.appendingPathComponent("ov.conf")
let logFile = FileManager.default.urls(for: .libraryDirectory, in: .userDomainMask)[0]
    .appendingPathComponent("Logs/\(folder)/server.log")

/// The bundled Python server. It exits when its stdin closes.
final class Server {
    private let process = Process()
    private let stdin = Pipe()
    private let output = Pipe()
    private var pending = Data()
    private(set) var tail: [String] = []
    private(set) var isShared = false
    var onReady: ((URL) -> Void)?
    var onExit: (() -> Void)?
    var isRunning: Bool { process.isRunning }

    func start() throws {
        let fm = FileManager.default
        try fm.createDirectory(at: support, withIntermediateDirectories: true)
        try fm.createDirectory(at: logFile.deletingLastPathComponent(), withIntermediateDirectories: true)
        let previous = logFile.appendingPathExtension("1")
        try? fm.removeItem(at: previous)
        try? fm.moveItem(at: logFile, to: previous)
        fm.createFile(atPath: logFile.path, contents: nil, attributes: [.posixPermissions: 0o600])
        let log = try FileHandle(forWritingTo: logFile)

        let resources = Bundle.main.resourceURL!
        process.executableURL = resources.appendingPathComponent("python/bin/python3.13")
        // -I: ignore the user's Python setup. -B: never write into the signed bundle.
        process.arguments = ["-I", "-B", resources.appendingPathComponent("server.py").path]
        process.currentDirectoryURL = support
        var env = ProcessInfo.processInfo.environment
        env["OPENVIKING_CONFIG_FILE"] = config.path
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONUNBUFFERED"] = "1"
        process.environment = env
        process.standardInput = stdin
        process.standardOutput = output
        process.standardError = output
        output.fileHandleForReading.readabilityHandler = { [weak self] handle in
            let data = handle.availableData
            if data.isEmpty { handle.readabilityHandler = nil; return }
            try? log.write(contentsOf: data)
            DispatchQueue.main.async { self?.consume(data) }
        }
        process.terminationHandler = { [weak self] _ in
            // Let output that is already queued arrive first, so errors are shown.
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { self?.onExit?() }
        }
        try process.run()
    }

    private func consume(_ data: Data) {
        pending.append(data)
        while let end = pending.firstIndex(of: 10) {
            let line = String(decoding: pending[pending.startIndex..<end], as: UTF8.self)
            pending.removeSubrange(pending.startIndex...end)
            // Shown if the server stops, so leave out routine messages.
            if !line.contains(" INFO ") { tail = (tail + [line]).suffix(8) }
            if line.hasPrefix("OPENVIKING_APP_SHARED=") { isShared = line.hasSuffix("=yes") }
            let marker = "OPENVIKING_APP_URL="
            if line.hasPrefix(marker), let url = URL(string: String(line.dropFirst(marker.count))) { onReady?(url) }
        }
    }

    func stop() { try? stdin.fileHandleForWriting.close() }
    func kill() { if process.isRunning { Darwin.kill(process.processIdentifier, SIGKILL) } }
}

final class AppDelegate: NSObject, NSApplicationDelegate, WKUIDelegate, WKNavigationDelegate, WKDownloadDelegate, WKScriptMessageHandler {
    private var window: NSWindow!
    private var web: WKWebView!
    private let status = NSTextField(wrappingLabelWithString: "")
    private let details = NSTextView.scrollableTextView()
    private var errorText: NSTextView { details.documentView as! NSTextView }
    private let menuItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
    private let spinner = NSProgressIndicator()
    private let buttons = NSStackView()
    private let cover = NSStackView()
    private var server: Server?
    private var origin: URL?
    private var quitting = false
    private let claude = ClaudeSetup()

    func applicationDidFinishLaunching(_ notification: Notification) {
        // Without this, writing to a server that just died would end the app.
        signal(SIGPIPE, SIG_IGN)
        buildMenu()
        buildWindow()
        startServer()
        NSApp.activate(ignoringOtherApps: true)
    }

    // MARK: Server

    @objc private func startServer() {
        show("Starting the OpenViking server…", busy: true)
        let server = Server()
        self.server = server
        server.onReady = { [weak self] page in self?.waitUntilReady(page, server) }
        server.onExit = { [weak self] in
            guard let self, self.server === server else { return }
            if self.quitting { NSApp.reply(toApplicationShouldTerminate: true); return }
            self.show("The OpenViking server stopped unexpectedly.\n\n" + server.tail.joined(separator: "\n"), busy: false)
        }
        do { try server.start() } catch {
            show("OpenViking could not start.\n\n\(error.localizedDescription)", busy: false)
        }
    }

    private func waitUntilReady(_ page: URL, _ server: Server) {
        let base = URL(string: "/", relativeTo: page)!.absoluteURL
        var request = URLRequest(url: base.appendingPathComponent("health"))
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.timeoutInterval = 5
        URLSession.shared.dataTask(with: request) { [weak self] _, response, _ in
            DispatchQueue.main.async {
                guard let self, self.server === server, server.isRunning, !self.quitting else { return }
                if (response as? HTTPURLResponse)?.statusCode == 200 {
                    // After a restart on the same port the page reconnects by itself.
                    if self.origin != base || !self.cover.isHidden {
                        self.origin = base
                        self.clearUnreadableStorage {
                            self.signIn(to: base) {
                                guard self.server === server, server.isRunning, !self.quitting else { return }
                                self.web.load(URLRequest(url: page))
                            }
                        }
                    }
                } else {
                    DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { self.waitUntilReady(page, server) }
                }
            }
        }.resume()
    }

    /// Signs Studio in as the server's default user, which is created when missing.
    /// The key in ov.conf only manages accounts: it cannot open anyone's files.
    private func signIn(to base: URL, then done: @escaping () -> Void) {
        web.configuration.userContentController.removeAllUserScripts()
        guard let data = try? Data(contentsOf: config),
              let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let rootKey = (json["server"] as? [String: Any])?["root_api_key"] as? String
        else { return done() }

        func call(_ path: String, body: [String: String]? = nil, _ handle: @escaping (Any?) -> Void) {
            var request = URLRequest(url: URL(string: "/api/v1/admin/accounts/default/users" + path, relativeTo: base)!)
            request.cachePolicy = .reloadIgnoringLocalCacheData
            request.setValue(rootKey, forHTTPHeaderField: "X-API-Key")
            if let body {
                request.httpMethod = "POST"
                request.setValue("application/json", forHTTPHeaderField: "Content-Type")
                request.httpBody = try? JSONEncoder().encode(body)
            }
            URLSession.shared.dataTask(with: request) { data, _, _ in
                let reply = data.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
                DispatchQueue.main.async { handle(reply?["result"]) }
            }.resume()
        }
        func use(_ userKey: String?) {
            // Without a key, as with a sign-in method set by hand, Studio asks for it.
            if let userKey { self.connectStudio(to: base, rootKey: rootKey, userKey: userKey) }
            done()
        }
        call("?name=default") { result in
            if let user = (result as? [[String: Any]])?.first { return use(user["api_key"] as? String) }
            call("", body: ["user_id": "default", "role": "admin"]) { result in
                use((result as? [String: Any])?["user_key"] as? String)
            }
        }
    }

    private func connectStudio(to base: URL, rootKey: String, userKey: String) {
        let connection = [
            "serviceSelection": "opensource", "authMode": "api_key", "baseUrl": base.absoluteString.trimmingCharacters(in: ["/"]),
            "apiKey": userKey, "adminApiKey": rootKey, "accountId": "default", "userId": "default",
        ]
        guard let json = try? JSONEncoder().encode(connection) else { return }
        let source = """
        ((app) => { if (location.origin === app.baseUrl) window.openvikingApp = app; })(\(String(decoding: json, as: UTF8.self)));
        """
        web.configuration.userContentController.addUserScript(
            WKUserScript(source: source, injectionTime: .atDocumentStart, forMainFrameOnly: true))
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        openStudio()
        return true
    }

    @objc private func openStudio() {
        NSApp.activate(ignoringOtherApps: true)
        window.makeKeyAndOrderFront(nil)
    }

    @objc private func settings() {
        openStudio()
        web.evaluateJavaScript("window.dispatchEvent(new Event('openviking-settings'))")
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        let page = message.frameInfo.securityOrigin
        guard message.frameInfo.isMainFrame, let origin, page.host == origin.host,
              page.port == origin.port, let dark = message.body as? Bool else { return }
        window.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
    }

    func applicationShouldTerminate(_ app: NSApplication) -> NSApplication.TerminateReply {
        guard let server, server.isRunning else { return .terminateNow }
        quitting = true
        server.stop()
        DispatchQueue.main.asyncAfter(deadline: .now() + 10) { server.kill() }
        return .terminateLater
    }

    // MARK: Window

    private func buildWindow() {
        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1280, height: 820),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.title = "OpenViking"
        window.minSize = NSSize(width: 720, height: 480)
        window.center()
        window.setFrameAutosaveName("Main")

        let configuration = WKWebViewConfiguration()
        claude.origin = { [weak self] in self?.origin }
        claude.isShared = { [weak self] in self?.server?.isShared ?? false }
        configuration.userContentController.addScriptMessageHandler(claude, contentWorld: .page, name: "claude")
        configuration.userContentController.add(self, name: "appearance")
        web = WKWebView(frame: .zero, configuration: configuration)
        web.uiDelegate = self
        web.navigationDelegate = self
        web.allowsBackForwardNavigationGestures = true

        spinner.style = .spinning
        spinner.controlSize = .small
        let icon = NSImageView(image: NSApp.applicationIconImage)
        icon.imageScaling = .scaleProportionallyUpOrDown
        icon.widthAnchor.constraint(equalToConstant: 76).isActive = true
        icon.heightAnchor.constraint(equalToConstant: 76).isActive = true
        status.font = .systemFont(ofSize: 20, weight: .semibold)
        errorText.isEditable = false
        errorText.font = .monospacedSystemFont(ofSize: 12, weight: .regular)
        errorText.alignment = .left
        errorText.textContainerInset = NSSize(width: 10, height: 10)
        details.borderType = .bezelBorder
        details.widthAnchor.constraint(equalToConstant: 540).isActive = true
        details.heightAnchor.constraint(equalToConstant: 160).isActive = true
        status.alignment = .center
        status.isSelectable = true
        buttons.addArrangedSubview(NSButton(title: "Try Again", target: self, action: #selector(startServer)))
        buttons.addArrangedSubview(NSButton(title: "Show Log", target: self, action: #selector(showLog)))
        buttons.addArrangedSubview(NSButton(title: "Copy Error", target: self, action: #selector(copyError)))
        cover.orientation = .vertical
        cover.spacing = 14
        [icon, status, spinner, details, buttons].forEach(cover.addArrangedSubview)

        let content = window.contentView!
        for view in [web!, cover] {
            view.translatesAutoresizingMaskIntoConstraints = false
            content.addSubview(view)
        }
        NSLayoutConstraint.activate([
            web.topAnchor.constraint(equalTo: content.topAnchor),
            web.bottomAnchor.constraint(equalTo: content.bottomAnchor),
            web.leadingAnchor.constraint(equalTo: content.leadingAnchor),
            web.trailingAnchor.constraint(equalTo: content.trailingAnchor),
            cover.centerXAnchor.constraint(equalTo: content.centerXAnchor),
            cover.centerYAnchor.constraint(equalTo: content.centerYAnchor),
            cover.widthAnchor.constraint(lessThanOrEqualTo: content.widthAnchor, multiplier: 0.8),
        ])
        window.makeKeyAndOrderFront(nil)
    }

    private func show(_ message: String, busy: Bool) {
        let parts = message.components(separatedBy: "\n\n")
        status.stringValue = parts[0]
        errorText.string = parts.dropFirst().joined(separator: "\n\n")
        details.isHidden = busy || errorText.string.isEmpty
        busy ? spinner.startAnimation(nil) : spinner.stopAnimation(nil)
        spinner.isHidden = !busy
        buttons.isHidden = busy
        cover.isHidden = false
        web.isHidden = true
    }

    @objc private func copyError() {
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(status.stringValue + "\n" + errorText.string, forType: .string)
    }
    @objc private func back() { web.goBack() }
    @objc private func forward() { web.goForward() }
    @objc private func showLog() { NSWorkspace.shared.activateFileViewerSelecting([logFile]) }
    @objc private func showData() { NSWorkspace.shared.open(support) }
    @objc private func reload() { if cover.isHidden { web.reload() } }
    @objc private func zoomIn() { web.pageZoom = min(web.pageZoom + 0.1, 3) }
    @objc private func zoomOut() { web.pageZoom = max(web.pageZoom - 0.1, 0.5) }
    @objc private func zoomReset() { web.pageZoom = 1 }

    private func buildMenu() {
        let bar = NSMenu()
        func menu(_ title: String, _ items: [NSMenuItem]) {
            let item = NSMenuItem()
            item.submenu = NSMenu(title: title)
            items.forEach { item.submenu!.addItem($0) }
            bar.addItem(item)
        }
        func item(_ title: String, _ action: Selector, _ key: String = "",
                  _ flags: NSEvent.ModifierFlags = .command) -> NSMenuItem {
            let item = NSMenuItem(title: title, action: action, keyEquivalent: key)
            item.keyEquivalentModifierMask = flags
            return item
        }
        menu("OpenViking", [
            item("About OpenViking", #selector(NSApplication.orderFrontStandardAboutPanel(_:))),
            .separator(),
            item("Settings…", #selector(settings), ","),
            .separator(),
            item("Hide OpenViking", #selector(NSApplication.hide(_:)), "h"),
            item("Hide Others", #selector(NSApplication.hideOtherApplications(_:)), "h", [.command, .option]),
            .separator(),
            item("Quit OpenViking", #selector(NSApplication.terminate(_:)), "q"),
        ])
        menu("Edit", [
            item("Undo", Selector(("undo:")), "z"),
            item("Redo", Selector(("redo:")), "z", [.command, .shift]),
            .separator(),
            item("Cut", #selector(NSText.cut(_:)), "x"),
            item("Copy", #selector(NSText.copy(_:)), "c"),
            item("Paste", #selector(NSText.paste(_:)), "v"),
            item("Select All", #selector(NSText.selectAll(_:)), "a"),
        ])
        menu("View", [
            item("Back", #selector(back), "["),
            item("Forward", #selector(forward), "]"),
            item("Reload", #selector(reload), "r"),
            .separator(),
            item("Actual Size", #selector(zoomReset), "0"),
            item("Zoom In", #selector(zoomIn), "="),
            item("Zoom Out", #selector(zoomOut), "-"),
            .separator(),
            item("Enter Full Screen", #selector(NSWindow.toggleFullScreen(_:)), "f", [.command, .control]),
        ])
        menu("Window", [
            item("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m"),
            item("Close", #selector(NSWindow.performClose(_:)), "w"),
        ])
        menu("Help", [
            item("Show Data Folder", #selector(showData)),
            item("Show Server Log", #selector(showLog)),
        ])
        NSApp.mainMenu = bar
        menuItem.button?.image = NSImage(systemSymbolName: "shippingbox", accessibilityDescription: "OpenViking")
        menuItem.button?.toolTip = "OpenViking"
        let menu = NSMenu()
        let open = item("Open Studio", #selector(openStudio))
        open.target = self
        menu.addItem(open)
        menu.addItem(.separator())
        menu.addItem(item("Quit OpenViking", #selector(NSApplication.terminate(_:)), "q"))
        menuItem.menu = menu
    }

    // MARK: Navigation

    private func isLocal(_ url: URL) -> Bool {
        url.scheme == "blob" || url.scheme == "about"
            || (url.scheme == origin?.scheme && url.host == origin?.host && url.port == origin?.port)
    }

    private func openExternally(_ url: URL) {
        if ["http", "https", "mailto"].contains(url.scheme ?? "") { NSWorkspace.shared.open(url) }
    }

    func webView(_ web: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { return decisionHandler(.cancel) }
        if action.shouldPerformDownload { return decisionHandler(.download) }
        // Embedded frames may show remote pages; only the main page is pinned.
        if isLocal(url) || action.targetFrame?.isMainFrame == false { return decisionHandler(.allow) }
        decisionHandler(.cancel)
        openExternally(url)
    }

    func webView(_ web: WKWebView, decidePolicyFor response: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        let disposition = (response.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Disposition") ?? ""
        let isFile = !response.canShowMIMEType || disposition.lowercased().hasPrefix("attachment")
        decisionHandler(isFile ? .download : .allow)
    }

    func webView(_ web: WKWebView, didFinish navigation: WKNavigation!) {
        spinner.stopAnimation(nil)
        cover.isHidden = true
        web.isHidden = false
        window.makeFirstResponder(web)
    }

    func webView(_ web: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        let code = (error as NSError).code
        // Cancelled, or turned into a download: the current page is still fine.
        if code == NSURLErrorCancelled || code == 102 { return }
        show("The OpenViking page could not be loaded.\n\n\(error.localizedDescription)", busy: false)
    }

    // Studio encrypts its saved connection with a key that WebKit wraps in a master
    // key. By default that lives in the Keychain, which asks for the user's password
    // after every update of an app without a developer certificate, while the page
    // hangs. These private WebKit hooks (old and new form) keep it next to ov.conf,
    // which already holds the server's key.
    @objc(_webCryptoMasterKeyForWebView:)
    func webCryptoMasterKey(for web: WKWebView) -> NSData? { masterKey }

    @objc(_webCryptoMasterKeyForWebView:completionHandler:)
    func webCryptoMasterKey(for web: WKWebView, completionHandler: @escaping (NSData?) -> Void) {
        completionHandler(masterKey)
    }

    private let masterKeyFile = support.appendingPathComponent("webcrypto.key")
    private lazy var masterKey: NSData? = {
        let file = masterKeyFile
        if let key = try? Data(contentsOf: file), key.count == 16 { return key as NSData }
        let key = Data((0..<16).map { _ in UInt8.random(in: .min ... .max) })
        guard FileManager.default.createFile(atPath: file.path, contents: key, attributes: [.posixPermissions: 0o600])
        else { return nil }
        return key as NSData
    }()

    /// Someone who deletes the data folder deletes the key too. Studio cannot read its
    /// saved connection then, and refuses to start, so it begins afresh.
    private func clearUnreadableStorage(then done: @escaping () -> Void) {
        if FileManager.default.fileExists(atPath: masterKeyFile.path) { return done() }
        _ = masterKey
        web.configuration.websiteDataStore.removeData(
            ofTypes: WKWebsiteDataStore.allWebsiteDataTypes(), modifiedSince: .distantPast, completionHandler: done)
    }

    func webViewWebContentProcessDidTerminate(_ web: WKWebView) { web.reload() }

    func webView(_ web: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for action: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = action.request.url { isLocal(url) ? _ = web.load(action.request) : openExternally(url) }
        return nil
    }

    // MARK: Dialogs and files

    func webView(_ web: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = parameters.allowsDirectories
        panel.canChooseFiles = !parameters.allowsDirectories
        panel.beginSheetModal(for: window) { completionHandler($0 == .OK ? panel.urls : nil) }
    }

    private func alert(_ message: String, cancel: Bool) -> NSAlert {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle: "OK")
        if cancel { alert.addButton(withTitle: "Cancel") }
        return alert
    }

    func webView(_ web: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        alert(message, cancel: false).beginSheetModal(for: window) { _ in completionHandler() }
    }

    func webView(_ web: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        alert(message, cancel: true).beginSheetModal(for: window) { completionHandler($0 == .alertFirstButtonReturn) }
    }

    func webView(_ web: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String, defaultText: String?,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (String?) -> Void) {
        let panel = alert(prompt, cancel: true)
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 260, height: 24))
        field.stringValue = defaultText ?? ""
        panel.accessoryView = field
        panel.beginSheetModal(for: window) { completionHandler($0 == .alertFirstButtonReturn ? field.stringValue : nil) }
    }

    func webView(_ web: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ web: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                  completionHandler: @escaping (URL?) -> Void) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = suggestedFilename
        panel.beginSheetModal(for: window) { result in
            guard result == .OK, let url = panel.url else { return completionHandler(nil) }
            // The panel already asked about replacing; WebKit refuses existing files.
            try? FileManager.default.removeItem(at: url)
            completionHandler(url)
        }
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        if (error as NSError).code == NSURLErrorCancelled { return }
        alert("Download failed: \(error.localizedDescription)", cancel: false).beginSheetModal(for: window)
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
