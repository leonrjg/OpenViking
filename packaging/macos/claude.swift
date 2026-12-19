import AppKit
import SystemConfiguration
import WebKit

/// Connects Claude Code to OpenViking when Studio's "Connect Claude" asks for it.
/// Studio sends the server and key it uses itself, so Claude gets the same memories.
final class ClaudeSetup: NSObject, WKScriptMessageHandlerWithReply {
    /// Where Studio is. Other pages get no answer.
    var origin: () -> URL? = { nil }
    /// Whether our own server answers other computers.
    var isShared: () -> Bool = { false }

    private static let home = URL(fileURLWithPath: ProcessInfo.processInfo.environment["HOME"] ?? NSHomeDirectory())

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage,
                               replyHandler: @escaping (Any?, String?) -> Void) {
        let page = message.frameInfo.securityOrigin
        guard message.frameInfo.isMainFrame, let origin = origin(), page.host == origin.host, page.port == origin.port ?? 0,
              let body = message.body as? [String: String], let key = body["apiKey"], !key.isEmpty,
              let server = URL(string: body["url"] ?? ""), ["http", "https"].contains(server.scheme), server.host != nil
        else { return replyHandler(nil, "Not a connection request") }

        if body["action"] == "connect" {
            connect(server, key) { replyHandler($0, nil) }
        } else {
            var reply: [String: Any] = ["connected": Self.isConnected(server, key)]
            if let address = addressForOtherMacs(server) { reply["command"] = Self.command(address, key) }
            replyHandler(reply, nil)
        }
    }

    private static func isConnected(_ server: URL, _ key: String) -> Bool {
        func read(_ path: String) -> [String: Any]? {
            (try? Data(contentsOf: home.appendingPathComponent(path)))
                .flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any]
        }
        let connection = read(".openviking/ovcli.conf")
        let plugins = read(".claude/plugins/installed_plugins.json")?["plugins"] as? [String: Any]
        return connection?["url"] as? String == server.absoluteString && connection?["api_key"] as? String == key
            && plugins?["openviking-memory@openviking"] != nil
    }

    /// The server as other Macs see it, or nil when it only answers on this one.
    private func addressForOtherMacs(_ server: URL) -> URL? {
        guard ["127.0.0.1", "localhost"].contains(server.host) else { return server }
        guard isShared(), let name = SCDynamicStoreCopyLocalHostName(nil) as String?,
              var parts = URLComponents(url: server, resolvingAgainstBaseURL: false) else { return nil }
        parts.host = name + ".local"
        return parts.url
    }

    private func connect(_ server: URL, _ key: String, _ done: @escaping ([String: Any]) -> Void) {
        let process = Process()
        // The user's own shell setup says where claude and node are.
        process.executableURL = URL(fileURLWithPath: "/bin/zsh")
        process.arguments = ["-ilc", "exec /bin/bash -c \"$OPENVIKING_SETUP\""]
        process.currentDirectoryURL = Self.home
        var env = ProcessInfo.processInfo.environment
        env["OPENVIKING_SETUP"] = Self.script(server, key)
        process.environment = env
        process.standardInput = FileHandle.nullDevice
        // A file, not a pipe: something claude leaves running could keep a pipe open.
        let log = FileManager.default.temporaryDirectory.appendingPathComponent("claude-\(UUID().uuidString).log")
        FileManager.default.createFile(atPath: log.path, contents: nil, attributes: [.posixPermissions: 0o600])
        let output = try? FileHandle(forWritingTo: log)
        process.standardOutput = output ?? FileHandle.nullDevice
        process.standardError = output ?? FileHandle.nullDevice
        process.terminationHandler = { process in
            let text = (try? String(contentsOf: log, encoding: .utf8)) ?? ""
            try? FileManager.default.removeItem(at: log)
            let lines = text.split(separator: "\n").suffix(6).joined(separator: "\n")
            DispatchQueue.main.async {
                let status = process.terminationReason == .exit ? Int(process.terminationStatus) : -1
                done(status == 0 ? ["connected": true] : ["connected": false, "status": status, "detail": lines])
            }
        }
        do { try process.run() } catch {
            return done(["connected": false, "status": -1, "detail": error.localizedDescription])
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 180) { if process.isRunning { process.terminate() } }
    }

    /// What to paste into Terminal on another Mac.
    static func command(_ server: URL, _ key: String) -> String {
        "/bin/bash <<'OPENVIKING'\n\(script(server, key))\nOPENVIKING"
    }

    private static func quoted(_ text: String) -> String {
        "'" + text.replacingOccurrences(of: "'", with: "'\\''") + "'"
    }

    /// Installs our plugin and writes the connection file that it and Codex's read.
    /// The plugin saves under the project it runs in, and looks in all of them.
    static func script(_ server: URL, _ key: String) -> String {
        #"""
        export OV_URL=\#(quoted(server.absoluteString)) OV_KEY=\#(quoted(key))
        PATH="$PATH:$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin"
        need() { echo "$2"; exit "$1"; }
        claude=$(command -v claude || ls -t "$HOME/Library/Application Support/Claude/claude-code"/*/*/claude.app/Contents/MacOS/claude 2>/dev/null | head -1)
        [ -n "$claude" ] || need 10 "Claude Code is not installed on this Mac."
        command -v node >/dev/null || need 11 "Node.js is not installed on this Mac. Claude's OpenViking plugin needs it."
        git --version >/dev/null 2>&1 || need 12 "Apple's command line tools are not installed on this Mac."
        "$claude" plugin marketplace remove openviking </dev/null >/dev/null 2>&1
        "$claude" plugin marketplace add https://raw.githubusercontent.com/leonrjg/OpenViking/main/.claude-plugin/marketplace.json </dev/null || exit 1
        "$claude" plugin install openviking-memory@openviking </dev/null || exit 1
        "$claude" mcp remove --scope user openviking </dev/null >/dev/null 2>&1
        node - <<'SAVE' || exit 1
        const fs = require("fs"), folder = process.env.HOME + "/.openviking", file = folder + "/ovcli.conf"
        fs.mkdirSync(folder, { recursive: true, mode: 0o700 })
        let config = {}
        if (fs.existsSync(file)) {
          config = JSON.parse(fs.readFileSync(file, "utf8"))
          fs.copyFileSync(file, file + ".bak")
          fs.chmodSync(file + ".bak", 0o600)
        }
        for (const old of ["account", "account_id", "user", "user_id", "actor_peer_id"]) delete config[old]
        Object.assign(config, { url: process.env.OV_URL, api_key: process.env.OV_KEY })
        // Our first version chose one memory for all projects.
        if (JSON.stringify(config.plugin) === '{"peerSource":"none"}') delete config.plugin
        fs.writeFileSync(file, JSON.stringify(config, null, 2) + "\n", { mode: 0o600 })
        fs.chmodSync(file, 0o600)
        const failed = (why) => { console.log("Claude is set up, but " + why); process.exit(1) }
        const headers = { Authorization: "Bearer " + config.api_key }
        fetch(config.url + "/api/v1/system/status", { headers, signal: AbortSignal.timeout(15000) }).then(
          (reply) => reply.ok || failed("OpenViking refused the key (" + reply.status + ")."),
          () => failed("this Mac cannot reach OpenViking at " + config.url + ". Check that it is open there."))
        SAVE
        echo "Claude is connected to OpenViking. Start a new Claude session to use it."
        """#
    }
}
