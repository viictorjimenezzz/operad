"""Retrieval behind the engine's effect boundary: every call is cassette-recorded with the LLM calls.

`RetrievalClient` is injectable (tests pass an in-memory fake); `HttpRetrieval` speaks uthereal's
`/retrieve` API. Effect keys hold only ids and the spec, never credentials.
"""

from __future__ import annotations

import os
from typing import Protocol

from operad.platform._http import send
from operad.runtime.effects import effect

from apps_uthereal.schemas.retrieval import RetrievalResult, RetrievalSpecification
from apps_uthereal.schemas.workflow import DatasetEntry, WorkspaceMetadata


class RetrievalError(Exception):
    pass


class RetrievalClient(Protocol):
    async def retrieve(self, spec: RetrievalSpecification, *, id_tenant: str, id_workspace: str, id_assistant: str) -> RetrievalResult: ...

    async def get_workspace_metadata(self, *, id_tenant: str, id_workspace: str, id_assistant: str) -> WorkspaceMetadata: ...


class HttpRetrieval:
    """`POST /retrieve/{tenant}/{workspace}` and `GET .../metadata`; `X-API-Key` from `UTHEREAL_API_KEY`. Requests share
    the engine's pooled keep-alive client per (event loop, base URL), on the `knowledge` slots; no retries."""

    def __init__(self, base_url: str, *, timeout: float = 60.0) -> None:
        key = os.environ.get("UTHEREAL_API_KEY")
        self._base, self._timeout = base_url.rstrip("/"), timeout
        self._headers = {"X-API-Key": key} if key else {}

    async def _call(self, method: str, path: str, **kw: object) -> dict:
        def error(status: int, text: str) -> RetrievalError:
            return RetrievalError(f"{method} {path}: {status} {text}")

        resp = await send("knowledge", self._base, "retrieve", method, path, retry=lambda *_: False, delays=(), error=error,
                          headers=self._headers, timeout=self._timeout, **kw)  # fmt: skip
        return resp.json()

    async def retrieve(self, spec: RetrievalSpecification, *, id_tenant: str, id_workspace: str, id_assistant: str) -> RetrievalResult:
        body = {"id_assistant": id_assistant, "spec": spec.model_dump(mode="json", by_alias=True)}
        data = await self._call("POST", f"/retrieve/{id_tenant}/{id_workspace}", json=body)
        return RetrievalResult.model_validate(data.get("result", data))

    async def get_workspace_metadata(self, *, id_tenant: str, id_workspace: str, id_assistant: str) -> WorkspaceMetadata:
        data = await self._call("GET", f"/retrieve/{id_tenant}/{id_workspace}/metadata", params={"id_assistant": id_assistant})
        return WorkspaceMetadata.model_validate(data)


def _require(client: RetrievalClient | None) -> RetrievalClient:
    if client is None:
        raise RetrievalError("retrieval needed but no client is configured (pass --rag-base-url)")
    return client


async def retrieve(client: RetrievalClient | None, spec: RetrievalSpecification, ids: dict[str, str]) -> RetrievalResult:
    async def call() -> dict:
        return (await _require(client).retrieve(spec, **ids)).model_dump(mode="json", by_alias=True)

    request = {"op": "retrieve", **ids, "spec": spec.model_dump(mode="json", by_alias=True)}
    return RetrievalResult.model_validate(await effect("knowledge_query", request, call))


async def workspace_metadata(client: RetrievalClient | None, entry: DatasetEntry) -> WorkspaceMetadata:
    ids = {"id_tenant": entry.id_tenant, "id_workspace": entry.workspace_id, "id_assistant": entry.id_assistant}

    async def call() -> dict:
        return (await _require(client).get_workspace_metadata(**ids)).model_dump(mode="json")

    return WorkspaceMetadata.model_validate(await effect("knowledge_query", {"op": "workspace_metadata", **ids}, call))
