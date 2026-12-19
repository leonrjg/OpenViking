# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Wilkes embeddings, against a small HTTP server that answers like Wilkes."""

import http.server
import json
import threading
from unittest.mock import Mock

import pytest

from openviking.config.config_file import preview_config_file
from openviking.models.embedder.wilkes_embedders import (
    WilkesDenseEmbedder,
    is_wilkes_closed,
    list_wilkes_models,
    wilkes_address,
)
from openviking.models.model_error import ModelError, ModelErrorKind
from openviking.server.model_connection_test import probe_model
from openviking_cli.utils.config.embedding_config import EmbeddingConfig

MODEL = "Fastembed/AllMiniLML6V2"


class FakeWilkes(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _answer(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _refused(self):
        token = self.server.token
        if token and self.headers.get("Authorization") != f"Bearer {token}":
            self._answer(401, {"error": "token required"})
            return True
        return False

    def do_GET(self):
        if not self._refused():
            models = [
                ("Fastembed", "AllMiniLML6V2", "MiniLM", True),
                ("SBERT", "intfloat/e5-small-v2", "e5-small-v2", False),
            ]
            keys = ("engine", "model_id", "display_name", "locally_available")
            self._answer(200, {"models": [dict(zip(keys, model, strict=True)) for model in models]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self._refused():
            return
        self.server.requests.append((self.path, body))
        if self.server.failure:
            self._answer(*self.server.failure)
            return
        size = {"AllMiniLML6V2": 3, "org/other": 5}[body["embedder"]["model"]]
        identity = {"engine": body["embedder"]["engine"], "model_id": body["embedder"]["model"]}
        reply = {"vectors": [[0.5] * size], "embedding_space_identity": identity}
        if self.server.old_version:
            del reply["embedding_space_identity"]
        self._answer(200, reply)


@pytest.fixture
def wilkes():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeWilkes)
    server.token = server.failure = None
    server.old_version = False
    server.requests = []
    server.address = f"127.0.0.1:{server.server_port}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def dense(server, **fields):
    section = {"provider": "wilkes", "model": MODEL, "dimension": 3, "api_base": server.address}
    return EmbeddingConfig.model_validate({"dense": {**section, **fields}, "max_retries": 0})


@pytest.mark.parametrize(
    "given, expected",
    [
        (None, "http://127.0.0.1:2020"),
        (" 10.0.0.2:2020/ ", "http://10.0.0.2:2020"),
        ("https://mini.local", "https://mini.local"),
    ],
)
def test_address(given, expected):
    assert wilkes_address(given) == expected


async def test_documents_and_queries_use_their_own_routes(wilkes):
    embedder = dense(wilkes).get_embedder()
    assert embedder.embed("a note").dense_vector == [0.5] * 3
    assert (await embedder.embed_async("a question", is_query=True)).dense_vector == [0.5] * 3
    assert embedder.get_dimension() == 3
    embedder.close()
    address = {"engine": "Fastembed", "model": "AllMiniLML6V2"}
    assert wilkes.requests == [
        ("/api/embed/text", {"texts": ["a note"], "embedder": address}),
        ("/api/embed/query", {"texts": ["a question"], "embedder": address}),
    ]


def test_token(wilkes):
    wilkes.token = "secret"
    with pytest.raises(ModelError) as refused:
        dense(wilkes).get_embedder().embed("a")
    assert refused.value.kind is ModelErrorKind.AUTHENTICATION_ERROR
    assert dense(wilkes, api_key="secret").get_embedder().embed("a").dense_vector


@pytest.mark.parametrize(
    "failure, kind",
    [
        ((409, {"code": "MODEL_NOT_INSTALLED", "error": "x"}), ModelErrorKind.MODEL_NOT_FOUND),
        ((422, "unknown variant"), ModelErrorKind.MODEL_NOT_FOUND),
        ((400, {"error": "worker died"}), ModelErrorKind.TRANSIENT_SERVICE_ERROR),
        ((500, {"error": "x"}), ModelErrorKind.TRANSIENT_SERVICE_ERROR),
    ],
)
def test_failures(wilkes, failure, kind):
    wilkes.failure = failure
    with pytest.raises(ModelError) as error:
        WilkesDenseEmbedder(MODEL, wilkes.address).embed("a")
    assert error.value.kind is kind
    assert not is_wilkes_closed(error.value)


def test_failure_message_leaves_out_the_traceback(wilkes):
    trace = "Could not embed: the worker failed: Traceback (most recent call last):\n  File"
    wilkes.failure = (400, {"error": trace})
    with pytest.raises(ModelError) as error:
        WilkesDenseEmbedder(MODEL, wilkes.address).embed("a")
    assert str(error.value) == "Wilkes answered 400: Could not embed: the worker failed"


def test_unreachable_is_a_network_error():
    with pytest.raises(ModelError) as error:
        WilkesDenseEmbedder(MODEL, "127.0.0.1:9").embed("a")
    assert error.value.kind is ModelErrorKind.TRANSIENT_NETWORK_ERROR
    assert is_wilkes_closed(error.value)


def test_vectors_of_another_model_or_size_are_refused(wilkes):
    with pytest.raises(ModelError, match="vectors of 3 numbers"):
        dense(wilkes, dimension=4).get_embedder().embed("a")
    wilkes.old_version = True
    with pytest.raises(ModelError, match="newer version"):
        dense(wilkes).get_embedder().embed("a")


@pytest.mark.parametrize("change", [{"model": "AllMiniLML6V2"}, {"dimension": None}])
def test_incomplete_configuration_is_refused(wilkes, change):
    with pytest.raises(ValueError):
        dense(wilkes, **change)


def test_only_installed_models_are_listed(wilkes):
    assert list_wilkes_models(wilkes.address, None) == [{"id": MODEL, "name": "MiniLM (Fastembed)"}]


async def test_connection_test(wilkes):
    binding = {"provider": "wilkes", "model": MODEL, "api_base": wilkes.address}
    assert (await probe_model("embedding", binding, {"dimension": 3}))["ok"]
    # A draft has no dimension yet.
    assert (await probe_model("embedding", binding, {}))["ok"]


def apply(content, *bindings):
    form = {"embedding": {"dense": {"credentials": list(bindings)}}}
    content = preview_config_file(json.dumps(content), form)["content"]
    return json.loads(content)


def test_form_fills_in_the_dimension(wilkes):
    binding = {"provider": "wilkes", "model": MODEL, "api_base": wilkes.address}
    saved = apply({}, binding)
    section = saved["embedding"]["dense"]
    assert (section["model"], section["dimension"]) == (MODEL, 3)

    # Unchanged: Wilkes is not asked again, so it may be closed.
    wilkes.requests.clear()
    assert apply(saved, binding) == saved and not wilkes.requests

    other = apply(saved, {**binding, "model": "SBERT/org/other"})["embedding"]["dense"]
    assert (other["model"], other["dimension"]) == ("SBERT/org/other", 5)

    openai = {"provider": "openai", "model": "text-embedding-3-small", "api_key": "k"}
    back = apply(saved, {**openai, "api_base": None})["embedding"]["dense"]
    assert "dimension" not in back and "model" not in back


def test_first_model_is_not_added_behind_one_that_cannot_run(monkeypatch):
    def shown(content):
        return preview_config_file(content)["models"]["embedding"]["config"]["dense"]

    for installed, names in ((False, []), (True, ["local"])):
        monkeypatch.setattr(
            "openviking.config.config_file.local_models_installed", Mock(return_value=installed)
        )
        assert [binding["provider"] for binding in shown("{}")["credentials"]] == names
    # Changing other embedding settings first does not write an empty model list.
    form = {"embedding": {"max_retries": 5, "dense": {"credentials": []}}}
    saved = json.loads(preview_config_file("{}", form)["content"])
    assert saved == {"embedding": {"max_retries": 5}}


def test_form_explains_what_is_wrong(wilkes):
    binding = {"provider": "wilkes", "model": MODEL, "api_base": "127.0.0.1:9"}
    with pytest.raises(ValueError, match="does not answer at http://127.0.0.1:9"):
        apply({}, binding)
    with pytest.raises(ValueError, match="Choose one"):
        apply({}, {**binding, "model": None})
    openai = {"provider": "openai", "model": "text-embedding-3-small", "api_key": "k"}
    with pytest.raises(ValueError, match="Remove the others"):
        apply({}, openai, binding)
