"""Minimal async client for the shared loopback bridge (06-WIRE-AND-SCORERS §1-2). No secrets: the bridge
mints real tokens in memory; `local-benchmark-token` is its fixed loopback placeholder."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from benchmarks.foundry_workflows.datasets import source_doc_ids

GATEWAY = "http://127.0.0.1:18443"
KNOWLEDGE = "http://127.0.0.1:18500"
TENANT = "722917c9-4a07-8cea-8136-a856c1e7254c"
HEADERS = {"Authorization": "Bearer local-benchmark-token", "X-Uthereal-Tenant": TENANT}
BACKOFF = (2, 5, 10)  # then 10s steps, capped at 60s total
RETRY = {429, 500, 502, 503, 504}


@dataclass
class Usage:
    cost_microusd: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    n_calls: int = 0

    def add(self, uth: dict[str, Any]) -> None:
        u = uth.get("usage") or {}
        self.cost_microusd += int(uth["cost_microusd"]["total"])
        self.input_tokens += int(u.get("input") or 0)
        self.cached_tokens += int(u.get("cache_read") or 0)
        self.output_tokens += int(u.get("output") or 0)
        self.reasoning_tokens += int(u.get("reasoning") or 0)
        self.n_calls += 1


@dataclass
class Bridge:
    http: httpx.AsyncClient
    knowledge_slots: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(4))
    _doc_ids: dict[str, dict[str, str]] = field(default_factory=dict)

    async def _send(self, method: str, url: str, slots: asyncio.Semaphore | None, **kw: Any) -> httpx.Response:
        """Retry transient statuses with 2s -> 5s -> 10s backoff for at most 60s; never hold a slot while sleeping."""
        start = time.monotonic()
        for attempt in range(100):
            delay = BACKOFF[min(attempt, len(BACKOFF) - 1)]
            try:
                if slots is None:
                    resp = await self.http.request(method, url, **kw)
                else:
                    async with slots:
                        resp = await self.http.request(method, url, **kw)
            except httpx.ConnectError:  # shared bridge restarting
                if time.monotonic() - start + delay > 60:
                    raise
                await asyncio.sleep(delay)
                continue
            if resp.status_code not in RETRY or time.monotonic() - start + delay > 60:
                resp.raise_for_status()
                return resp
            await asyncio.sleep(delay)
        raise AssertionError("unreachable")

    async def respond(self, body: dict[str, Any], operation: str, usage: Usage) -> dict[str, Any]:
        """`POST /v1/responses`; adds the live `uth` cost/usage record to `usage`."""
        headers = {**HEADERS, "x-uth-attribution": f"tenant={TENANT};operation={operation}"}
        resp = await self._send("POST", f"{GATEWAY}/v1/responses", None, json={"store": False, **body}, headers=headers)
        data = resp.json()
        usage.add(data["uth"])
        assert int(resp.headers["x-uth-cost-microusd"]) == data["uth"]["cost_microusd"]["total"]
        return data

    async def knowledge(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        resp = await self._send(method, f"{KNOWLEDGE}{path}", self.knowledge_slots, headers=HEADERS, **kw)
        return resp.json()

    async def doc_ids(self, suite: str) -> dict[str, str]:
        """`id_datasource -> scorer doc_id`. enterpriserag has no source-descriptions export; its live tabular
        panel (extracted from the same publication) carries `id_datasource -> record_id (dsid_*)` for all 2,254 docs."""
        if suite not in self._doc_ids:
            if suite == "enterpriserag":
                rows: list[list[str]] = []
                while not rows or len(rows) % 1000 == 0:
                    sql = f"SELECT id_datasource, record_id FROM enterpriserag_operations ORDER BY item_id LIMIT 1000 OFFSET {len(rows)}"
                    page = (await self.knowledge("POST", "/knowledge/tabular/query", json={"database_id": suite, "sql": sql, "parameters": [], "max_rows": 1000}))["rows"]
                    rows += page
                    if not page:
                        break
                self._doc_ids[suite] = dict(rows)
            else:
                self._doc_ids[suite] = source_doc_ids(suite)
        return self._doc_ids[suite]
