"""Retrieval behind the engine's effect boundary: every call is cassette-recorded with the LLM calls.

`RetrievalClient` is injectable (tests pass an in-memory fake); `HttpRetrieval` speaks uthereal's
`/retrieve` API. Effect keys hold only ids and the spec, never credentials.
"""

from __future__ import annotations

import os
from typing import Protocol

import httpx
from operad.runtime.effects import effect

from apps_uthereal.schemas.retrieval import RetrievalResult, RetrievalSpecification
from apps_uthereal.schemas.workflow import DatasetEntry, WorkspaceMetadata


class RetrievalError(Exception):
    pass


class RetrievalClient(Protocol):
    async def retrieve(self, spec: RetrievalSpecification, *, id_tenant: str, id_workspace: str, id_assistant: str) -> RetrievalResult: ...

    async def get_workspace_metadata(self, *, id_tenant: str, id_workspace: str, id_assistant: str) -> WorkspaceMetadata: ...


class HttpRetrieval:
    """`POST /retrieve/{tenant}/{workspace}` and `GET .../metadata`; `X-API-Key` from `UTHEREAL_API_KEY`."""

    def __init__(self, base_url: str, *, timeout: float = 60.0) -> None:
        key = os.environ.get("UTHEREAL_API_KEY")
        self._http = dict(base_url=base_url.rstrip("/"), headers={"X-API-Key": key} if key else {}, timeout=timeout)

    async def _call(self, method: str, path: str, **kw: object) -> dict:
        async with httpx.AsyncClient(**self._http) as http:
            resp = await http.request(method, path, **kw)
        if resp.status_code >= 400:
            raise RetrievalError(f"{method} {path}: {resp.status_code} {resp.text[:500]}")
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
