"""What the app's tests share: stand-ins for the model services, and a running server.

The stand-in embeddings count words, so a search finds the texts that share words with it.
"""

import hashlib
import http.client
import http.server
import json
import math
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
APP = REPO / "build/macos/OpenViking.app"
WILKES_MODELS = {"Fastembed/small": 256, "SBERT/org/large": 384}


def vector(text: str, size: int) -> list[float]:
    values = [0.0] * size
    for word in re.findall(r"[a-z]{3,}", str(text).lower()):
        values[int(hashlib.md5(word.encode()).hexdigest(), 16) % size] += 1
    values[0] += 0.01
    length = math.sqrt(sum(x * x for x in values))
    return [x / length for x in values]


class Service:
    """A local HTTP service that can be closed, and opened again at the same address."""

    def __init__(self) -> None:
        self.port = 0
        self.asked: list[str] = []
        self.open()
        self.address = f"127.0.0.1:{self.port}"

    def open(self) -> None:
        service = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else {}
                service.asked.append(self.path)
                status, reply = service.answer(self.path, body)
                data = json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _handle

        self._http = http.server.ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.port = self._http.server_port
        threading.Thread(target=self._http.serve_forever, args=(0.05,), daemon=True).start()

    def close(self) -> None:
        self._http.shutdown()
        self._http.server_close()


class OpenAI(Service):
    def answer(self, path, body):
        if "embeddings" in path:
            texts = [body["input"]] if isinstance(body["input"], str) else body["input"]
            data = [
                {"object": "embedding", "index": i, "embedding": vector(text, 256)}
                for i, text in enumerate(texts)
            ]
            usage = {"prompt_tokens": 1, "total_tokens": 1}
            return 200, {"object": "list", "model": "fake", "data": data, "usage": usage}
        message = {"role": "assistant", "content": "A short note about walrus migration."}
        return 200, {
            "id": "x",
            "object": "chat.completion",
            "created": 1,
            "model": "fake",
            "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }

    def model(self) -> dict:
        base = f"http://{self.address}/v1"
        return {"provider": "openai", "model": "fake", "api_key": "k", "api_base": base}


class Wilkes(Service):
    def answer(self, path, body):
        if path == "/api/embed/capabilities":
            listed = [*WILKES_MODELS, "SBERT/org/missing"]
            return 200, {
                "models": [
                    {
                        "engine": name.partition("/")[0],
                        "model_id": name.partition("/")[2],
                        "display_name": name.rpartition("/")[2],
                        "locally_available": name in WILKES_MODELS,
                    }
                    for name in listed
                ]
            }
        engine, model = body["embedder"]["engine"], body["embedder"]["model"]
        size = WILKES_MODELS.get(f"{engine}/{model}")
        if size is None:
            error = f"{model} is not installed on this host"
            return 409, {"code": "MODEL_NOT_INSTALLED", "error": error}
        return 200, {
            "vectors": [vector(text, size) for text in body["texts"]],
            "embedding_space_identity": {"engine": engine, "model_id": model},
        }


class Server:
    """The server inside the built app, with its own data folder."""

    def __init__(self, config: dict | None = None, app: Path = APP) -> None:
        self.folder = Path(tempfile.mkdtemp(prefix="openviking-test-"))
        self.conf = self.folder / "ov.conf"
        self.log = self.folder / "server.log"
        self.resources = app / "Contents/Resources"
        self.starts = 0
        self.port = None
        if config is not None:
            config.setdefault("storage", {"workspace": str(self.folder / "data")})
            self.conf.write_text(json.dumps(config))

    def start(self) -> bool:
        env = {
            "HOME": str(self.folder),
            "PATH": "/usr/bin:/bin",
            "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
            "OPENVIKING_CONFIG_FILE": str(self.conf),
            "PYTHONUNBUFFERED": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        python = self.resources / "python/bin/python3.13"
        with self.log.open("a") as log:
            self.process = subprocess.Popen(
                [python, "-I", "-B", self.resources / "server.py"],
                stdin=subprocess.PIPE,
                stdout=log,
                stderr=subprocess.STDOUT,
                cwd=self.folder,
                env=env,
            )
        return self.ready()

    def ready(self) -> bool:
        """Waits for one more start than before."""
        self.starts += 1
        end = time.time() + 90
        while time.time() < end and self.process.poll() is None:
            urls = re.findall(r"^OPENVIKING_APP_URL=http://127\.0\.0\.1:(\d+)/", self.text(), re.M)
            if len(urls) >= self.starts:
                self.port = int(urls[-1])
                if self.call("GET", "/ready")[0] == 200:
                    return True
            time.sleep(0.1)
        return False

    def stop(self) -> int:
        self.process.stdin.close()
        try:
            return self.process.wait(25)
        except subprocess.TimeoutExpired:
            self.process.kill()
            raise

    def text(self) -> str:
        return self.log.read_text(errors="replace") if self.log.exists() else ""

    def call(self, method, path, key=None, body=None, host="127.0.0.1", headers=None, **query):
        url = f"http://{host}:{self.port}{path}"
        if query:
            url += "?" + urllib.parse.urlencode(query)
        request = urllib.request.Request(
            url,
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={
                "Content-Type": "application/json",
                **({"X-API-Key": key} if key else {}),
                **(headers or {}),
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=150) as response:
                status, data = response.status, response.read()
        except urllib.error.HTTPError as error:
            status, data = error.code, error.read()
        except (OSError, http.client.HTTPException) as error:
            return 0, str(error)
        try:
            return status, json.loads(data)
        except ValueError:
            return status, data.decode(errors="replace")


def until(check, seconds=60):
    end = time.time() + seconds
    while not (result := check()) and time.time() < end:
        time.sleep(0.2)
    return result
