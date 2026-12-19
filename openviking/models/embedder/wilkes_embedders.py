# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Dense embeddings from Wilkes (https://github.com/leonrjg/Wilkes).

Wilkes runs open embedding models on the user's own computer and shares them over
its HTTP API (Settings > Servers > HTTP API). Documents and queries have a route
each, because many models embed the two differently; Wilkes applies the model's own
prefixes, so there is nothing to configure here.
"""

from typing import Any, Dict, List, Optional

import httpx

from openviking.models.embedder.base import DenseEmbedderBase, EmbedResult
from openviking.models.model_error import (
    ModelError,
    ModelErrorKind,
    model_error_boundary,
    model_error_from_status,
    model_error_kind,
)
from openviking.utils.async_client_cache import LoopScopedAsyncClientCache
from openviking_cli.utils import get_logger

logger = get_logger(__name__)

WILKES_DEFAULT_API_BASE = "http://127.0.0.1:2020"
# An absent computer is known quickly. An answer may take long: the first request
# after a while makes Wilkes load the model.
_TIMEOUT = httpx.Timeout(120.0, connect=5.0)


def wilkes_address(api_base: Optional[str]) -> str:
    """The base URL of a Wilkes HTTP API; a bare ``host:port`` is read as HTTP."""
    address = (api_base or "").strip().rstrip("/") or WILKES_DEFAULT_API_BASE
    return address if "://" in address else f"http://{address}"


def split_wilkes_model(model: Optional[str]) -> tuple[str, str]:
    """Split ``<engine>/<model id>``. Two engines can offer the same model, with
    different vectors, so the engine is part of the name."""
    engine, _, model_id = (model or "").strip().partition("/")
    if not engine or not model_id:
        raise ValueError(
            f"Wilkes model '{model or ''}' must name its engine, as in 'Fastembed/AllMiniLML6V2'"
        )
    return engine, model_id


def _client_options(api_base: Optional[str], api_key: Optional[str]) -> Dict[str, Any]:
    return {
        "base_url": wilkes_address(api_base),
        "headers": {"Authorization": f"Bearer {api_key}"} if api_key else {},
        "timeout": _TIMEOUT,
        # Wilkes is on this computer or a nearby one, which a system proxy can't reach.
        "trust_env": False,
    }


def _raise_for_status(response: httpx.Response) -> None:
    if response.is_success:
        return
    try:
        body = response.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    code = body.get("code")
    # A model that fails in Wilkes comes with its whole Python traceback.
    reason, _, _ = str(body.get("error") or response.text).partition("Traceback (most recent")
    message = f"Wilkes answered {response.status_code}: {reason.strip(': ')[:500]}"
    if code == "MODEL_NOT_INSTALLED" or response.status_code == 422:
        # 422: Wilkes does not know the engine.
        raise ModelError(
            ModelErrorKind.MODEL_NOT_FOUND,
            message,
            provider="wilkes",
            status_code=response.status_code,
            code=code,
        )
    if response.status_code == 400:
        # Requests from here are well formed, so this is the model failing to load or
        # run, and not a reason to give up on the text.
        raise ModelError(
            ModelErrorKind.TRANSIENT_SERVICE_ERROR, message, provider="wilkes", status_code=400
        )
    raise model_error_from_status(response.status_code, message, provider="wilkes", code=code)


def is_wilkes_closed(error: BaseException) -> bool:
    """Whether nothing listened at the Wilkes address: the app is closed, or its
    computer is off. Work that can wait should, until it is back."""
    cause = error.__cause__
    return (
        isinstance(error, ModelError)
        and error.provider == "wilkes"
        and isinstance(cause, (httpx.ConnectError, httpx.ConnectTimeout))
    )


def wilkes_error_message(error: Exception, api_base: Optional[str]) -> str:
    """What to do about ``error``, for whoever is setting Wilkes up."""
    kind = model_error_kind(error)
    if kind is ModelErrorKind.TRANSIENT_NETWORK_ERROR:
        return (
            f"Wilkes does not answer at {wilkes_address(api_base)}. Open Wilkes, turn on "
            "Settings > Servers > HTTP API, and use the address shown there. If it is on another "
            "Mac, also allow this app under System Settings > Privacy & Security > Local Network."
        )
    if kind is ModelErrorKind.AUTHENTICATION_ERROR:
        return "Wilkes requires its token: copy it from Settings > Servers > HTTP API."
    return str(error)


def list_wilkes_models(api_base: Optional[str], api_key: Optional[str]) -> List[Dict[str, Any]]:
    """The models installed in Wilkes, named as ``WilkesDenseEmbedder`` takes them."""
    with httpx.Client(**_client_options(api_base, api_key)) as client:
        response = client.get("/api/embed/capabilities", timeout=10.0)
    _raise_for_status(response)
    return [
        {
            "id": f"{model['engine']}/{model['model_id']}",
            "name": f"{model['display_name']} ({model['engine']})",
        }
        for model in response.json()["models"]
        if model["locally_available"]
    ]


class WilkesDenseEmbedder(DenseEmbedderBase):
    """Embeds with a model installed in Wilkes."""

    def __init__(
        self,
        model_name: str,
        api_base: Optional[str] = None,
        api_key: Optional[str] = None,
        dimension: Optional[int] = None,
        config: Optional[Dict[str, Any]] = None,
    ):
        """``dimension`` is what the replies must have; None accepts what the model gives."""
        super().__init__(model_name, config)
        self.provider = "wilkes"
        self.engine, self.model_id = split_wilkes_model(model_name)
        self.dimension = dimension
        self._options = _client_options(api_base, api_key)
        self.client = httpx.Client(**self._options)
        self._async_client_cache = LoopScopedAsyncClientCache()

    def _request(self, text: str, is_query: bool) -> Dict[str, Any]:
        return {
            "url": "/api/embed/query" if is_query else "/api/embed/text",
            "json": {
                "texts": [text],
                "embedder": {"engine": self.engine, "model": self.model_id},
            },
        }

    def _result(self, response: httpx.Response) -> EmbedResult:
        _raise_for_status(response)
        reply = response.json()
        # Wilkes versions that cannot embed with a named model ignore the name, and
        # answer with whichever model the user last worked with.
        space = reply.get("embedding_space_identity") or {}
        answered = (str(space.get("engine")).lower(), space.get("model_id"))
        if answered != (self.engine.lower(), self.model_id):
            raise ModelError(
                ModelErrorKind.UNSUPPORTED,
                f"Wilkes did not embed with {self.model_name}; it needs a newer version",
                provider="wilkes",
            )
        [vector] = reply["vectors"]
        if self.dimension is not None and len(vector) != self.dimension:
            raise ModelError(
                ModelErrorKind.UNSUPPORTED,
                f"{self.model_name} gives vectors of {len(vector)} numbers, "
                f"but 'dimension' is {self.dimension}",
                provider="wilkes",
            )
        self.record_call_without_usage()
        return EmbedResult(dense_vector=vector)

    @model_error_boundary
    def embed(self, text: str, is_query: bool = False) -> EmbedResult:
        return self._run_once(
            lambda: self._result(self.client.post(**self._request(text, is_query))),
            logger=logger,
            operation_name="Wilkes embedding",
        )

    @model_error_boundary
    async def embed_async(self, text: str, is_query: bool = False) -> EmbedResult:
        client = self._async_client_cache.get(lambda: httpx.AsyncClient(**self._options))

        async def _call() -> EmbedResult:
            return self._result(await client.post(**self._request(text, is_query)))

        return await self._run_once_async(
            _call,
            is_query=is_query,
            logger=logger,
            operation_name="Wilkes async embedding",
        )

    def get_dimension(self) -> int:
        if self.dimension is None:
            raise ValueError(f"The dimension of {self.model_name} is not configured")
        return self.dimension

    def close(self) -> None:
        self.client.close()
        self._async_client_cache.close_all_with_aclose()
