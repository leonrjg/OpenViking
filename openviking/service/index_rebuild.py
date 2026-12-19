# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# SPDX-License-Identifier: AGPL-3.0
"""Making the local search index again from the stored files.

The index holds the vectors of one embedding model. Two changes of model can be
followed without asking, because nothing is lost and nothing has to be paid again:
from an assumed local model whose engine is not installed, so that no vector was ever
made, and to a model in Wilkes, which runs on the user's own computers. For any other
change the server refuses to start, and the user decides.

Work that is left is recorded as files in the workspace, so that a restart resumes it.
"""

import asyncio
from pathlib import Path
from typing import Any, Optional

from openviking.models.embedder.local_embedders import local_models_installed
from openviking.server.identity import RequestContext, Role
from openviking_cli.exceptions import OpenVikingError
from openviking_cli.session.user_id import UserIdentifier
from openviking_cli.utils import get_logger

logger = get_logger(__name__)

# Files that were added while no model could embed or summarise them. Kept until there
# is a model that writes summaries.
NEEDS_SUMMARIES = "files-added-without-model"
# Files whose vectors are missing. All that search needs.
NEEDS_VECTORS = "files-without-vectors"
_BUSY_RETRY_SECONDS = 1


def _marker(config: Any, name: str) -> Path:
    return Path(config.storage.workspace) / name


def can_follow_model_change(
    config: Any, made_with: Optional[dict[str, Any]], wanted: dict[str, Any]
) -> bool:
    """Whether an index made with one model may be replaced by one for another."""
    if config.storage.vectordb.backend != "local" or not made_with:
        return False
    if made_with.get("provider") == "local" and not local_models_installed():
        return wanted.get("provider") != "local"
    return wanted.get("provider") == "wilkes"


def record_rebuild(config: Any, made_with: dict[str, Any]) -> None:
    """Remember, before the old index goes, that the files must be indexed again."""
    if made_with.get("provider") == "local" and not local_models_installed():
        _marker(config, NEEDS_SUMMARIES).touch()
    _marker(config, NEEDS_VECTORS).touch()


async def index_missing_files(service: Any, accounts: Any, config: Any) -> None:
    """Queue the files that the index does not have, in every account."""
    from openviking.config.binding import has_valid_cluster_resources

    summaries, vectors = _marker(config, NEEDS_SUMMARIES), _marker(config, NEEDS_VECTORS)
    if not summaries.exists() and not vectors.exists():
        return
    dense = config.embedding.dense
    if dense and dense._effective_provider() == "local" and not local_models_installed():
        return
    if summaries.exists() and has_valid_cluster_resources(config):
        mode, done = "semantic_and_vectors", (summaries, vectors)
    elif vectors.exists():
        mode, done = "vectors_only", (vectors,)
    else:
        return
    try:
        for account in await accounts.list_accounts():
            page = await accounts.list_users_page(account["account_id"], role_filter="admin")
            for user in page["users"][:1]:
                ctx = RequestContext(
                    user=UserIdentifier(account["account_id"], user["user_id"]), role=Role.ADMIN
                )
                await _reindex(service, mode, ctx)
        for marker in done:
            marker.unlink(missing_ok=True)
    except Exception as error:
        # The markers stay, so the next start tries again.
        logger.error("Could not index earlier files error_type=%s", type(error).__name__)


async def _reindex(service: Any, mode: str, ctx: RequestContext) -> None:
    while True:
        try:
            await service.reindex(uri="viking://", mode=mode, wait=False, ctx=ctx)
            return
        except OpenVikingError as error:
            if error.code != "CONFLICT":
                raise
            # The server still works on one of those files.
            await asyncio.sleep(_BUSY_RETRY_SECONDS)
