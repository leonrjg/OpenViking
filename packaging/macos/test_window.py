#!/usr/bin/env python3
"""Uses the built app through its window, as a person would. Usage: test_window.py

It sets up Wilkes and Claude in both of Studio's interfaces. The app keeps its data in one place, so
this refuses to run where OpenViking has been used. Pictures of each step are left in
build/macos/window-test/.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from harness import APP, REPO, Wilkes, until  # noqa: E402

HERE = Path(__file__).parent
ID = "io.github.leonrjg.openviking"
LIBRARY = Path.home() / "Library"
DATA = LIBRARY / "Application Support" / ID
LOG = LIBRARY / "Logs" / ID
LEFTOVERS = [DATA, LOG, *(LIBRARY / part / ID for part in ("WebKit", "Caches", "HTTPStorages"))]
PICTURES = REPO / "build/macos/window-test"

# The page's controls react to a pointer, not only to click().
HELPERS = """
const until = async (check, ms = 25000) => {
  const end = Date.now() + ms
  for (;;) {
    const value = check()
    if (value) return value
    if (Date.now() > end) {
      // A page that macOS no longer draws does not open lists or dialogs.
      let frames = 0
      const count = () => { frames += 1; requestAnimationFrame(count) }
      requestAnimationFrame(count)
      await new Promise((done) => setTimeout(done, 500))
      const open = [...document.querySelectorAll("[aria-expanded=true], [role=listbox]")]
      throw new Error("waited for " + check + "\\n" + document.visibilityState + ", " + frames
        + " frames in 0.5 s, open: " + open.map((e) => e.id + " " + e.innerText.slice(0, 80))
        + "\\n" + document.body.innerText.slice(-900))
    }
    await new Promise((done) => setTimeout(done, 50))
  }
}
const point = (element, types) => {
  for (const type of types) {
    const Kind = type.startsWith("pointer") ? PointerEvent : MouseEvent
    element.dispatchEvent(new Kind(type, { bubbles: true, cancelable: true, composed: true,
      button: 0, detail: 1, pointerType: "mouse", pointerId: 1, isPrimary: true }))
  }
}
const press = (element) => {
  element.focus?.()
  point(element, ["pointerdown", "mousedown", "pointerup", "mouseup", "click"])
}
const dialog = () => document.querySelector("[role=dialog]")
const buttons = (root = document) => [...root.querySelectorAll("button")].filter((b) => !b.disabled)
const fill = (input, value) => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(input, value)
  input.dispatchEvent(new Event("input", { bubbles: true }))
}
const choose = async (id, text) => {
  const select = await until(() => buttons().find((b) => b.id === id))
  const options = () =>
    [...(document.getElementById(select.getAttribute("aria-controls"))
      ?.querySelectorAll("[role=option]") ?? [])]
  const matches = (element) => element.innerText.toLowerCase().includes(text)
  // A busy page can miss the first press.
  let pressed = 0
  const option = await until(() => {
    if (select.getAttribute("aria-expanded") !== "true" && Date.now() > pressed + 1000) {
      pressed = Date.now()
      press(select)
    }
    return options().find(matches)
  })
  // Until the list has opened fully, it ignores the pointer.
  await until(() => {
    point(option, ["pointerover", "pointermove", "mouseover", "mousemove"])
    return option.hasAttribute("data-highlighted")
  })
  press(option)
  await until(() => select.getAttribute("aria-expanded") !== "true" && matches(select))
}
"""


# Stands in for Claude Code: notes what it was asked, and "installs" the plugin.
CLAUDE = """#!/bin/bash
echo "$*" >> "$HOME/asked"
[ "$*" != "$(cat "$HOME/fails" 2>/dev/null)" ] || { echo "no network"; exit 1; }
if [ "$1 $2" = "plugin install" ]; then
  mkdir -p "$HOME/.claude/plugins"
  echo "{\\"plugins\\": {\\"$3\\": []}}" > "$HOME/.claude/plugins/installed_plugins.json"
fi
"""


class WindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        used = [str(path) for path in LEFTOVERS if path.exists()]
        if used:
            raise SystemExit(f"OpenViking has been used here, so this test will not run: {used}")
        cls.folder = Path(tempfile.mkdtemp(prefix="openviking-window-"))
        cls.addClassCleanup(shutil.rmtree, cls.folder)
        cls.app = cls.folder / "OpenViking.app"
        subprocess.run(["cp", "-Rc", APP, cls.app], check=True)
        main = (HERE / "main.swift").read_text()
        launched = "func applicationDidFinishLaunching(_ notification: Notification) {"
        assert main.count(launched) == 1
        (cls.folder / "main.swift").write_text(main.replace(launched, launched + " startDriver()"))
        target = ["-target", "arm64-apple-macos13.0"]
        sources = [cls.folder / "main.swift", HERE / "claude.swift", HERE / "test_window.swift"]
        program = cls.app / "Contents/MacOS/OpenViking"
        subprocess.run(["swiftc", "-O", *target, "-o", program, *sources], check=True)
        subprocess.run(["codesign", "--force", "--sign", "-", cls.app], check=True)
        shutil.rmtree(PICTURES, ignore_errors=True)
        PICTURES.mkdir(parents=True)

    def setUp(self):
        # Not the real home folder, where Claude's settings are.
        self.home = self.folder / "home"
        shutil.rmtree(self.home, ignore_errors=True)
        (self.home / "programs").mkdir(parents=True)
        (self.home / ".zshrc").write_text('PATH="$HOME/programs:$PATH"\n')
        (self.home / "programs/claude").write_text(CLAUDE)
        (self.home / "programs/claude").chmod(0o755)
        (self.home / "programs/node").symlink_to(shutil.which("node"))
        self.wilkes = Wilkes()
        self.addCleanup(self.wilkes.close)
        self.addCleanup(lambda: [shutil.rmtree(path, ignore_errors=True) for path in LEFTOVERS])
        self.launch()
        self.addCleanup(self.quit)

    def starts(self) -> list[str]:
        log = LOG / "server.log"
        text = log.read_text(errors="replace") if log.exists() else ""
        return re.findall(r"^OPENVIKING_APP_URL=(http://127\.0\.0\.1:\d+)/", text, re.M)

    def call(self, path, key=None, body=None):
        request = urllib.request.Request(
            self.starts()[-1] + path,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Content-Type": "application/json", **({"X-API-Key": key} if key else {})},
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.load(response)
        except OSError:
            return None

    def launch(self) -> None:
        env = ["--env", f"OPENVIKING_TEST_FOLDER={self.folder}", "--env", f"HOME={self.home}"]
        subprocess.run(["open", "-g", "-n", *env, self.app], check=True)
        self.assertTrue(until(lambda: self.starts() and self.call("/ready"), 90), "did not start")

    def quit(self) -> None:
        # The driver consumes and unlinks commands as soon as they appear.
        new = self.folder / "command.new"
        new.write_text("QUIT")
        os.replace(new, self.folder / "command.js")
        running = ["pgrep", "-f", f"{self.folder}/OpenViking.app/Contents"]
        stopped = until(lambda: subprocess.run(running, capture_output=True).returncode, 25)
        if not stopped:
            remaining = subprocess.run(["pgrep", "-fl", running[-1]], capture_output=True, text=True)
            subprocess.run(["pkill", "-9", "-f", running[-1]])
            self.fail(f"the app did not quit: {remaining.stdout}")

    def run_js(self, step: str, script: str):
        answer, picture = self.folder / "answer.json", self.folder / "page.png"
        answer.unlink(missing_ok=True)
        new = self.folder / "command.new"
        new.write_text(
            script
            if script == "REOPEN"
            else HELPERS + "try {" + script + "\n} catch (e) { return { failed: String(e.message) } }"
        )
        os.replace(new, self.folder / "command.js")
        self.assertTrue(until(answer.exists, 70), f"{step}: no answer from the window")
        if picture.exists():
            shutil.move(picture, PICTURES / f"{self.id().rpartition('.')[2]}-{step}.png")
        reply = json.loads(answer.read_text())
        value = reply.get("value")
        self.assertNotIn("error", reply, f"{step}: {reply}")
        if isinstance(value, dict) and "failed" in value:
            self.fail(f"{step}: {value['failed']}")
        return value

    def wait_for_workspace(self):
        self.assertTrue(
            until(lambda: self.run_js("home", "return location.pathname") == "/studio/next/filesystem"),
            "the app does not open in the filesystem",
        )

    def set_up_wilkes(self, studio: str) -> None:
        self.wait_for_workspace()
        if studio == "/studio/":
            self.run_js("legacy", "location.assign('/studio/home'); return 1")
            self.assertTrue(
                until(lambda: self.run_js("legacy-home", "return location.pathname") == "/studio/home")
            )
        self.run_js(
            "open",
            """
            const setup = await until(() => document.querySelector('aside[aria-label="Getting started"]'))
            press(setup.querySelector('a[href$="/admin/configuration/server"]'))
            return 1""",
        )
        until(lambda: self.run_js("arrive", "return document.readyState") == "complete")
        shown = self.run_js(
            "models",
            """
            const section = await until(() => [...document.querySelectorAll("section")]
              .find((s) => /^embedding/i.test((s.ariaLabel || s.innerText).trim())))
            const text = section.innerText
            press(await until(() => buttons(section)
              .find((b) => /add/i.test(b.ariaLabel || b.title || b.innerText))))
            await until(dialog)
            return text""",
        )
        self.assertIn("No model settings", shown)
        self.assertNotIn("undefined", shown)
        self.wilkes.close()
        self.run_js(
            "closed",
            f"""
            await choose("model-provider", "wilkes")
            fill(document.getElementById("model-api_base"), "{self.wilkes.address}")
            await until(() => dialog().innerText.includes("does not answer"))""",
        )
        self.wilkes.open()
        self.run_js(
            "chosen",
            """
            press(await until(() => buttons(dialog()).find((b) => b.innerText === "Try again")))
            await choose("model-model", "small")
            press(buttons(dialog()).find((b) => b.innerText.trim() === "Test connection"))
            await until(() => dialog().innerText.includes("Connected:"))""",
        )
        self.run_js(
            "applied",
            """
            press(dialog().querySelector("button[type=submit]"))
            await until(() => !dialog())
            await until(() => document.body.innerText.includes("Dimensions: 256"))
            await until(() => document.body.innerText.includes("Save only"))
            await until(() => /Healthy|Connected:/.test(document.body.innerText))
            const row = document.querySelector('[data-model-row]')
            // Legacy puts Delete in its overflow menu.
            if (location.pathname.startsWith("/studio/next/")) {
              const remove = [...row.querySelectorAll("button")].find(b => b.innerText === "Delete")
              if (!remove || remove.getBoundingClientRect().right > row.getBoundingClientRect().right)
                throw new Error("Delete is clipped")
            }""",
        )
        self.run_js(
            "saved",
            """
            press(await until(() => buttons().find((b) => /save and restart/i.test(b.innerText))))
            return 1""",
        )
        self.assertTrue(until(lambda: len(self.starts()) > 1 and self.call("/ready"), 90))
        server = json.loads((DATA / "ov.conf").read_text())
        self.assertEqual(server["embedding"]["dense"]["dimension"], 256)

        root = server["server"]["root_api_key"]
        users = self.call("/api/v1/admin/accounts/default/users", root)["result"]
        key = next(user["api_key"] for user in users if user["user_id"] == "default")
        note = {
            "uri": "viking://resources/bread.md",
            "content": "# Sourdough\n\nFeed the starter twice, then bake the bread.\n",
            "mode": "create",
        }
        self.assertTrue(until(lambda: self.call("/api/v1/content/write", key, note)))
        query = {"query": "bake bread with a starter", "limit": 3}
        find = lambda: "bread.md" in str(self.call("/api/v1/search/find", key, query))  # noqa: E731
        self.assertTrue(until(find), "the file is not found")

    def test_set_up_wilkes(self):
        self.set_up_wilkes("/studio/")

    def test_set_up_wilkes_in_the_new_interface(self):
        self.set_up_wilkes("/studio/next/")

    def open_claude(self, step: str, studio: str) -> None:
        self.run_js(f"{step}-go", f"location.assign('{studio}home'); return 1")
        until(lambda: self.run_js(f"{step}-load", "return document.readyState") == "complete")
        self.run_js(
            step,
            """
            press(await until(() => buttons().find((b) => b.innerText.trim() === "Connect Claude")))
            await until(() => dialog()?.innerText.includes("Another Mac"))
            await until(() => dialog().querySelector('a[href$="/admin/configuration/server"]'))
            const preview = dialog().querySelector("details")
            if (!preview || preview.open) throw new Error("Expected a collapsed command preview")
            return 1""",
        )

    def test_desktop(self):
        self.wait_for_workspace()
        self.run_js(
            "workspace",
            """
            const setup = await until(() => document.querySelector('aside[aria-label="Getting started"]'))
            await until(() => document.body.innerText.includes("Import data"))
            if (/Connect Agent|enable bot mode|Try New UI/.test(document.body.innerText))
              throw new Error("Unavailable actions in workspace")
            return 1""",
        )
        self.run_js(
            "browse",
            """
            const setup = document.querySelector('aside[aria-label="Getting started"]')
            press([...setup.querySelectorAll("a")].find(a => a.innerText.includes("Browse memories")))
            await until(() => setup.querySelector('a [aria-label="Completed"]'))
            return 1""",
        )
        self.run_js(
            "dismiss",
            """
            const setup = document.querySelector('aside[aria-label="Getting started"]')
            press(setup.querySelector('button[aria-label="Dismiss getting started"]'))
            await until(() => !document.body.contains(setup))
            return 1""",
        )
        self.assertTrue(self.run_js("reopen", "REOPEN"))
        self.assertTrue(self.call("/ready"))
        self.assertEqual(len(self.starts()), 1)
        self.run_js("reload", "window.beforeReload = true; location.reload(); return 1")
        self.assertTrue(until(lambda: self.run_js("loaded", "return !window.beforeReload && document.readyState === 'complete'")))
        self.run_js(
            "remember-dismissal",
            """
            await until(() => buttons().some(b => b.innerText.trim() === "Connect Claude"))
            if (document.querySelector('aside[aria-label="Getting started"]'))
              throw new Error("Checklist returned")
            return 1""",
        )

    def test_connect_claude(self):
        self.wait_for_workspace()
        self.open_claude("offered", "/studio/")
        install = "plugin install openviking-memory@openviking"
        (self.home / "fails").write_text(install)
        connect = """
            press(await until(() => buttons(dialog()).find((b) => b.innerText.trim() === "Connect")))
            """
        self.run_js(
            "refused", connect + 'await until(() => dialog().innerText.includes("no network"))'
        )
        saved = self.home / ".openviking/ovcli.conf"
        self.assertFalse(saved.exists())
        (self.home / "fails").unlink()
        self.run_js(
            "connected", connect + 'await until(() => dialog().innerText.includes("Connected."))'
        )
        self.assertIn(install, (self.home / "asked").read_text().splitlines())

        root = json.loads((DATA / "ov.conf").read_text())["server"]["root_api_key"]
        key = self.call("/api/v1/admin/accounts/default/users", root)["result"][0]["api_key"]
        address = self.starts()[-1]
        self.assertEqual(
            json.loads(saved.read_text()),
            {"url": address, "api_key": key},
        )
        self.assertEqual(saved.stat().st_mode & 0o777, 0o600)

        self.open_claude("remembered", "/studio/next/")
        self.run_js("still", 'await until(() => dialog().innerText.includes("Connected."))')
        status = {"action": "status", "url": address, "apiKey": key}
        reply = self.run_js(
            "command",
            f"return await webkit.messageHandlers.claude.postMessage({json.dumps(status)})",
        )
        self.assertTrue(reply["connected"])
        self.assertRegex(reply["command"], r"OV_URL='http://[^']+\.local:\d+' OV_KEY=")


if __name__ == "__main__":
    unittest.main(verbosity=2)
