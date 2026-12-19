#!/usr/bin/env python3
"""Checks the server inside the built app. Usage: test_app.py [parts of test names...]

Needs only Python 3.11+ and the app from build.sh. Models are stand-ins; nothing leaves
this computer, and the data of an installed OpenViking is not touched. Every test has a
server of its own, so they run side by side.
"""

import hashlib
import json
import re
import shutil
import socket
import subprocess
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from harness import OpenAI, Server, Wilkes, until  # noqa: E402

ROOT = "test-root-key"
ADMIN = "/api/v1/admin"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("0.0.0.0", 0))
        return s.getsockname()[1]


def network_address() -> str | None:
    route = subprocess.run(["route", "-n", "get", "default"], capture_output=True, text=True)
    interface = re.search(r"interface: (\S+)", route.stdout)
    if not interface:
        return None
    address = subprocess.run(
        ["ipconfig", "getifaddr", interface[1]], capture_output=True, text=True
    )
    return address.stdout.strip() or None


class AppTest(unittest.TestCase):
    def serve(self, **config) -> Server:
        server = {"port": free_port(), "auth_mode": "api_key", "root_api_key": ROOT}
        self.server = Server({"server": {**server, **config.pop("server", {})}, **config})
        self.addCleanup(self.clean_up)
        self.assertTrue(self.server.start(), self.server.text()[-1500:])
        return self.server

    def clean_up(self) -> None:
        if self.server.process.poll() is None:
            self.server.stop()
        shutil.rmtree(self.server.folder)

    def ok(self, reply):
        self.assertEqual(reply[0], 200, reply)
        return reply[1].get("result") if isinstance(reply[1], dict) else reply[1]

    def sign_in(self, account="default") -> str:
        """As the app does, without any model."""
        body = {"user_id": "default", "role": "admin"}
        self.key = self.ok(
            self.server.call("POST", f"{ADMIN}/accounts/{account}/users", ROOT, body)
        )["user_key"]
        return self.key

    def write(self, name: str, text: str) -> None:
        body = {"uri": f"viking://resources/{name}", "content": text, "mode": "create"}
        # 409: the folder is being indexed at this moment.
        reply = until(
            lambda: (
                (r := self.server.call("POST", "/api/v1/content/write", self.key, body))[0] != 409
                and r
            )
        )
        self.ok(reply)

    def first(self, query: str) -> str | None:
        body = {"query": query, "limit": 5}
        status, reply = self.server.call("POST", "/api/v1/search/find", self.key, body)
        found = (reply["result"] or {}).get("resources") if status == 200 else None
        return found[0]["uri"].rpartition("/")[2] if found else None

    def assert_found(self, query: str, name: str) -> None:
        found = until(lambda: self.first(query) == name)
        self.assertTrue(found, f"{query}: {self.first(query)}\n{self.server.text()[-1500:]}")

    def form(self, binding: dict):
        """What Studio sends when a model is applied; nothing is saved yet."""
        settings = {"embedding": {"dense": {"credentials": [binding]}}}
        body = {"content": self.server.conf.read_text(), "settings": settings}
        path = f"{ADMIN}/configuration"
        return self.server.call("PATCH", path, ROOT, body, source="file", dry_run="true")

    def save(self, content: str) -> None:
        """Save and restart."""
        revision = hashlib.sha256(self.server.conf.read_bytes()).hexdigest()
        body = {"content": content, "revision": revision, "settings": {}}
        path = f"{ADMIN}/configuration"
        revision = self.ok(self.server.call("PATCH", path, ROOT, body, source="file"))["revision"]
        reply = self.server.call("POST", f"{ADMIN}/restart", ROOT, {"revision": revision})
        self.assertEqual(reply[0], 202, reply)
        self.assertTrue(self.server.ready(), self.server.text()[-1500:])
        self.assertEqual(self.server.conf.read_text(), content, "the settings were rolled back")

    def left_to_index(self) -> list[str]:
        return [p.name for p in (self.server.folder / "data").glob("files-*")]

    # --- Everyday use

    def test_files_before_and_after_models_are_set_up(self):
        models = OpenAI()
        server = self.serve()
        key = self.sign_in()
        self.ok(server.call("GET", "/api/v1/fs/ls", key, uri="viking://"))
        self.write("penguin.md", "# Penguin\n\nEmperor penguins huddle through the polar night.\n")
        self.assertEqual(self.left_to_index(), [])

        config = json.loads(server.conf.read_text())
        config["vlm"] = models.model()
        config["embedding"] = {"dense": {**models.model(), "dimension": 256}}
        self.save(json.dumps(config))
        self.assert_found("emperor penguins huddle polar night", "penguin.md")
        self.assertTrue(until(lambda: not self.left_to_index()), server.text()[-3000:])
        self.write("walrus.md", "# Walrus\n\nThe walrus migration crosses the Bering strait.\n")
        self.assert_found("walrus migration bering strait", "walrus.md")

        server.stop()
        self.assertTrue(server.start())
        uri = "viking://resources/walrus.md"
        self.assertIn("Bering", self.ok(server.call("GET", "/api/v1/content/read", key, uri=uri)))

    def test_mcp(self):
        models = OpenAI()
        server = self.serve(
            vlm=models.model(), embedding={"dense": {**models.model(), "dimension": 256}}
        )
        key = self.sign_in()
        self.write("walrus.md", "# Walrus\n\nThe walrus migration crosses the Bering strait.\n")
        self.assert_found("walrus migration bering strait", "walrus.md")

        def mcp(method, params, key):
            headers = {
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-06-18",
                **({"Authorization": f"Bearer {key}"} if key else {}),
            }
            body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
            status, reply = server.call("POST", "/mcp", body=body, headers=headers)
            events = re.findall(r"^data: (.+)$", reply, re.M) if isinstance(reply, str) else []
            return status, json.loads(events[-1]) if events else reply

        status, tools = mcp("tools/list", {}, key)
        self.assertEqual(status, 200, tools)
        for tool in ("find", "read", "remember", "add_resource"):
            self.assertIn(f'"{tool}"', json.dumps(tools))
        read = {"name": "read", "arguments": {"uri": "viking://resources/walrus.md"}}
        self.assertIn("Bering", str(mcp("tools/call", read, key)))
        find = {"name": "find", "arguments": {"query": "walrus migration"}}
        self.assertIn("walrus.md", str(mcp("tools/call", find, key)))
        self.assertEqual(mcp("tools/list", {}, None)[0], 401)
        self.assertNotIn("Bering", str(mcp("tools/call", read, ROOT)))

    # --- Wilkes

    def use(self, wilkes: Wilkes, model: str) -> dict:
        return {"provider": "wilkes", "model": model, "api_base": wilkes.address}

    def test_wilkes_alone_is_enough_to_search(self):
        wilkes = Wilkes()
        server = self.serve()
        key = self.sign_in()
        self.write("early.md", "# Penguins\n\nPenguins huddle through the polar night.\n")

        path = f"{ADMIN}/configuration/wilkes-models"
        address = {"api_base": wilkes.address}
        listed = self.ok(server.call("POST", path, ROOT, address))["models"]
        self.assertEqual([m["id"] for m in listed], ["Fastembed/small", "SBERT/org/large"])
        self.assertIn(server.call("POST", path, key, address)[0], (401, 403))
        probe = {"kind": "embedding", "config": self.use(wilkes, "Fastembed/small")}
        probed = self.ok(server.call("POST", f"{ADMIN}/configuration/test-model", ROOT, probe))
        self.assertTrue(probed["ok"], probed)
        wilkes.close()
        self.assertIn("does not answer", str(self.form(self.use(wilkes, "Fastembed/small"))))
        wilkes.open()
        self.assertIn("not installed", str(self.form(self.use(wilkes, "SBERT/org/missing"))))

        self.save(self.ok(self.form(self.use(wilkes, "Fastembed/small")))["content"])
        self.assert_found("penguins huddle polar night", "early.md")
        self.write("bread.md", "# Sourdough\n\nFeed the starter twice, then bake the bread.\n")
        self.assert_found("bake bread with a starter", "bread.md")
        self.assertLessEqual({"/api/embed/text", "/api/embed/query"}, set(wilkes.asked))

        # While Wilkes is closed, work waits. It also survives a restart.
        wilkes.close()
        self.assertIsNone(self.first("bake bread with a starter"))
        self.write("late.md", "# Volcano\n\nLava cools into black basalt columns.\n")
        self.assertTrue(until(lambda: "re-enqueueing" in server.text()))
        server.stop()
        self.assertTrue(server.start(), server.text()[-1500:])
        wilkes.open()
        self.assert_found("lava cools basalt", "late.md")

        # Another model gives vectors of another size, so the index is made again.
        self.save(self.ok(self.form(self.use(wilkes, "SBERT/org/large")))["content"])
        for query, name in {
            "penguins huddle polar night": "early.md",
            "bake bread with a starter": "bread.md",
            "lava cools basalt": "late.md",
        }.items():
            self.assert_found(query, name)
        self.assertTrue(until(lambda: "files-without-vectors" not in self.left_to_index()))

    def test_a_paid_index_is_not_thrown_away(self):
        models, config = OpenAI(), {}
        config["embedding"] = {"dense": {**models.model(), "dimension": 256}}
        config["vlm"] = models.model()
        server = self.serve(**config)
        self.sign_in()
        self.write("walrus.md", "# Walrus\n\nThe walrus migration crosses the strait.\n")
        self.assert_found("walrus migration", "walrus.md")
        server.stop()
        changed = json.loads(server.conf.read_text())
        changed["embedding"]["dense"]["model"] = "other"
        server.conf.write_text(json.dumps(changed))
        self.assertFalse(server.start())
        self.assertIn("EmbeddingRebuildRequired", server.text())

    # --- Who can connect

    def test_other_computers_need_a_key(self):
        address = network_address()
        if not address:
            self.skipTest("this computer is not on a network")
        server = self.serve()
        key = self.sign_in()
        listing = "/api/v1/fs/ls?uri=viking://"
        self.assertEqual(server.call("GET", listing, key, host=address)[0], 200)
        self.assertEqual(server.call("GET", listing, "wrong", host=address)[0], 401)

        spec = server.call("GET", "/openapi.json")[1]
        answered = {}
        for path, operations in spec["paths"].items():
            for method in operations:
                body = None if method in ("get", "head") else {}
                url = re.sub(r"\{[^}]+\}", "x", path)
                status, _ = server.call(method.upper(), url, body=body, host=address)
                if status not in (401, 403):
                    answered[f"{method.upper()} {path}"] = status
        # None of these tells anything about the user's data.
        self.assertEqual(
            answered,
            {
                "GET /health": 200,
                "GET /ready": 200,
                "GET /metrics": 404,
                "GET /bot/v1/health": 503,
                "OPTIONS /webdav/resources": 204,
                "OPTIONS /webdav/resources/{resource_path}": 204,
            },
        )

    def test_the_host_setting_is_the_users(self):
        address = network_address()
        if not address:
            self.skipTest("this computer is not on a network")
        # Written by an earlier version of the app, so it changes once.
        server = self.serve(server={"host": "127.0.0.1"})
        self.assertEqual(server.call("GET", "/health", host=address)[0], 200)
        config = json.loads(server.conf.read_text())
        self.assertNotIn("host", config["server"])
        server.stop()
        config["server"]["host"] = "127.0.0.1"
        server.conf.write_text(json.dumps(config))
        self.assertTrue(server.start())
        self.assertEqual(server.call("GET", "/health", host=address)[0], 0)

    def test_a_server_without_keys_stays_on_this_computer(self):
        models = OpenAI()
        server = self.serve(
            server={"auth_mode": "dev", "root_api_key": None},
            vlm=models.model(),
            embedding={"dense": {**models.model(), "dimension": 256}},
        )
        self.assertEqual(server.call("GET", "/health")[0], 200)
        if address := network_address():
            self.assertEqual(server.call("GET", "/health", host=address)[0], 0)

    def test_first_launch(self):
        self.server = Server()
        self.addCleanup(self.clean_up)
        self.assertTrue(self.server.start(), self.server.text()[-1500:])
        config = json.loads(self.server.conf.read_text())["server"]
        self.assertEqual(config["auth_mode"], "api_key")
        self.assertGreaterEqual(len(config["root_api_key"]), 40)
        self.assertEqual(self.server.conf.stat().st_mode & 0o777, 0o600)

    def test_an_empty_account_list_from_an_earlier_version(self):
        server = self.serve()
        server.stop()
        accounts = server.folder / "data/viking/_system/accounts.json"
        self.assertIn("default", json.loads(accounts.read_text())["accounts"])
        accounts.write_text('{"accounts": {}}')
        self.assertTrue(server.start())
        self.sign_in()


def run(test: unittest.TestCase) -> tuple[unittest.TestCase, unittest.TestResult, float]:
    result, started = unittest.TestResult(), time.monotonic()
    test.run(result)
    return test, result, time.monotonic() - started


def main() -> None:
    wanted, started = sys.argv[1:], time.monotonic()
    names = unittest.TestLoader().getTestCaseNames(AppTest)
    tests = [AppTest(name) for name in names if not wanted or any(w in name for w in wanted)]
    if not tests:
        sys.exit(f"No test is called like {wanted}")
    problems = []
    with ThreadPoolExecutor(6) as pool:
        for done in as_completed([pool.submit(run, test) for test in tests]):
            test, result, seconds = done.result()
            bad = result.failures + result.errors
            problems += bad
            word = "FAILED" if bad else "skipped" if result.skipped else "ok"
            print(f"{word:8}{seconds:5.0f} s  {test._testMethodName}", flush=True)
    for test, why in problems:
        print(f"\n=== {test}\n{why}")
    seconds = time.monotonic() - started
    print(f"\n{len(tests)} tests, {len(problems)} problems ({seconds:.0f} s)")
    sys.exit(bool(problems))


if __name__ == "__main__":
    main()
