"""Knowledge + Harness HTTP client over the loopback bridge (`KNOWLEDGE_QUERY_URL`, `KNOWLEDGE_HARNESS_URL`).

Every call is one `effect` (keys carry the pinned publication, never the token). Lanes split by upstream cost:
`knowledge` (search), `knowledge-read` (read*/harness), `knowledge-local` (head + tabular). Cold publications
503 while hydrating (retried 2s -> 5s -> 10s... for <= 60s). Coalescing, the pinned LRU and the opt-in disk cache
(`OPERAD_KNOWLEDGE_CACHE_DIR`) live inside the effect's `call`, so cassettes record every occurrence.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import math
import os
import re
import time
import uuid
from collections import Counter, OrderedDict
from collections.abc import Awaitable, Callable, Hashable, Sequence
from pathlib import Path
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, Field

from operad.core.parameters import hyper
from operad.platform._http import Secret, ServiceNode, client_error, credentials, headers, send, tenant_key
from operad.platform.sidecar import (
    ArtifactSidecar,
    BindTicket,
    FocusedVerbatimWindow,
    Pin,
    VerifiedCitationBinding,
)
from operad.runtime.context import current_context, current_frame, current_tenant
from operad.runtime.effects import effect
from operad.runtime.fanout import bounded, gather, grace, note_trimmed
from operad.utils.errors import BuildError, KnowledgeError
from operad.utils.files import atomic_write
from operad.utils.hashing import canonical_json, sha256_hex

SearchMode = Literal["hybrid", "lexical", "dense"]

DEFAULT_URL = "http://127.0.0.1:18500"


def _env_seconds(name: str, default: float) -> float:
    """Seconds from `name`; unparsable, non-finite or negative -> `default`."""
    try:
        v = float(os.environ.get(name, default))
    except ValueError:
        return default
    return v if math.isfinite(v) and v >= 0 else default


# Search tail guards (the bridge never cancels abandoned requests): a hybrid/dense attempt gets HYBRID_DEADLINE_S
# (0: none) and races a lexical hedge after HEDGE_AFTER_S (0: never).
SEARCH_TIMEOUT_S = _env_seconds("KNOWLEDGE_TIMEOUT_S", 90.0)
HYBRID_DEADLINE_S = _env_seconds("OPERAD_HYBRID_DEADLINE_S", 18.0)
HEDGE_AFTER_S = _env_seconds("OPERAD_HEDGE_AFTER_S", 10.0)
READ_TIMEOUT_S = 30.0
LOCAL_TIMEOUT_S = 15.0
LRU_MAX = 256
POLL_S = 0.5
COLD_START_DELAYS = (2.0, 5.0, 10.0)  # last delay repeats
COLD_START_BUDGET_S = 60.0
CACHE_DIR_ENV = "OPERAD_KNOWLEDGE_CACHE_DIR"
# Immutable under a publication pin; `head` (moving), harness and read/read-source are never disk-cached.
_DISK_ROUTES = frozenset({"/knowledge/search", "/knowledge/read-objects", "/knowledge/tabular/query", "/knowledge/tabular/values"})


class KnowledgeObject(BaseModel):
    """One Knowledge object: `reference` is the citation identity, `content` its verbatim text."""

    reference: dict[str, Any]
    record_kind: str | None = None
    content: str = ""
    title: str = ""  # nearest `ancestor_header` context, when the service supplies one
    section_path: str | None = None
    context: str | None = None  # surrounding verbatim rendition (`source_context.renditions[0]`)
    metadata: dict[str, Any] = Field(default_factory=dict)
    serialized: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_wire(cls, obj: dict[str, Any]) -> KnowledgeObject:
        ser = obj.get("serialized") or {}
        src = ser.get("source_context") or {}
        headers = [c["content"] for c in src.get("context") or () if c.get("relation") == "ancestor_header"]
        return cls(
            reference=obj["reference"],
            record_kind=obj.get("record_kind"),
            content=obj.get("content") or ser.get("content") or "",
            title=ser.get("title") or (ser.get("metadata") or {}).get("title") or (headers[0] if headers else ""),
            section_path=ser.get("section_path"),
            context=next(iter(src.get("renditions") or ()), None),
            metadata=ser.get("metadata") or {},
            serialized=ser,
        )


class KnowledgeHits(BaseModel):
    """Objects from search / read-objects / read-source, stamped with the snapshot that produced them."""

    revision: str
    source_snapshot_sha256: str
    objects: list[KnowledgeObject]
    truncated: bool = False
    warnings: list[Any] = Field(default_factory=list)
    missing_references: list[dict[str, Any]] = Field(default_factory=list)
    fallback_mode: SearchMode | None = None  # set when a slow hybrid/dense search was answered lexically

    @classmethod
    def from_wire(cls, data: dict[str, Any]) -> KnowledgeHits:
        """`objects`, then the `per_source` `groups[].hits` not among them (by reference) whose `excerpt` is complete:
        it is their verbatim `content` (a partial or missing excerpt never binds)."""
        objects = [KnowledgeObject.from_wire(o) for o in data.get("objects") or ()]
        seen = {canonical_json(o.reference) for o in objects}
        for h in (h for g in data.get("groups") or () for h in g.get("hits") or ()):
            complete = h.get("excerpt_complete") and h.get("excerpt") is not None
            if complete and (key := canonical_json(h["reference"])) not in seen:
                seen.add(key)
                objects.append(KnowledgeObject.from_wire({**h, "content": h.get("excerpt")}))
        return cls(
            fallback_mode=data.get("fallback_mode"),
            revision=data["revision"],
            source_snapshot_sha256=data["source_snapshot_sha256"],
            objects=objects,
            truncated=bool(data.get("truncated")),
            warnings=data.get("warnings") or [],
            missing_references=data.get("missing_references") or [],
        )


class TableResult(BaseModel):
    sql: str
    columns: list[str]
    rows: list[list[Any]]
    truncated: bool = False
    snapshot_sha256: str | None = None


class TabularValues(BaseModel):
    """Most frequent non-null values of one column (`counts[i]` rows hold `values[i]`), plus column stats."""

    table: str
    column: str
    values: list[Any]
    counts: list[int]
    distinct_count: int
    total_rows: int
    null_count: int = 0
    snapshot_sha256: str | None = None


class AskResult(BaseModel):
    """Harness answer; `resolutions` items: `{marker, status, binding: {handle, revision,
    source_snapshot_sha256, reference}, source: {title, excerpt}}`."""

    run_id: str
    text: str
    resolutions: list[dict[str, Any]] = Field(default_factory=list)


def _identity(base_url: str | None, token: str | None = None, tenant: str | None = None) -> tuple[str, str, Secret, str]:
    """(query URL, harness URL, bearer, tenant): explicit args, else env, else the local defaults."""
    base = (base_url or os.environ.get("KNOWLEDGE_QUERY_URL") or DEFAULT_URL).rstrip("/")
    harness = (os.environ.get("KNOWLEDGE_HARNESS_URL") or DEFAULT_URL).rstrip("/")
    return base, harness, *credentials(token, "KNOWLEDGE_TOKEN", tenant)


class KnowledgeClient:
    """Construction is offline; pooled transports open on first call."""

    def __init__(self, base_url: str | None = None, *, token: str | None = None, tenant: str | None = None) -> None:
        self.base_url, self.harness_url, self._token, self._tenant = _identity(base_url, token, tenant)
        self._inflight: dict[str, asyncio.Task[str]] = {}
        self._waiters: dict[asyncio.Task[str], int] = {}  # in-flight fetch -> callers awaiting it
        self._lru: OrderedDict[str, str] = OrderedDict()  # key -> response JSON (each hit parses its own copy)
        self._releases: dict[str, tuple[str, str]] = {}  # publication_id -> (revision, source_snapshot_sha256)

    def __repr__(self) -> str:
        return f"KnowledgeClient({self.base_url!r})"

    async def head(self, database: str) -> Pin:
        """Current publication pin; `database_id` is kept as requested (slug or UUID) for sidecar lookup."""
        data = await self._query("GET", f"/knowledge/databases/{database}/head", database)
        pub = data["scope"]["publication"]
        release = pub["release"]
        self._releases[pub["publication_id"]] = (release["revision"], release["source_snapshot_sha256"])
        return Pin(database_id=database, publication_id=pub["publication_id"], revision=release["revision"],
                   source_snapshot_sha256=release["source_snapshot_sha256"])  # fmt: skip

    async def search(
        self, database: str, query: str, *, mode: SearchMode = "hybrid", limit: int = 8, publication_id: str | None = None,
        **filters: Any,
    ) -> KnowledgeHits:
        """Hybrid/dense: deadline + lexical hedge (`_search_call`); a lexical answer carries `fallback_mode="lexical"`
        and is cached only under the lexical request (which later identical hybrid/dense searches read first)."""
        body = {"query": query, "mode": mode, "limit": limit, **filters}
        return KnowledgeHits.from_wire(await self._db_post("/knowledge/search", database, publication_id, body))

    async def read(self, database: str, request: dict[str, Any], *, publication_id: str | None = None) -> dict:
        """Raw `/knowledge/read` (`request.operation` in object/provenance/relationships/hierarchy/...)."""
        return await self._db_post("/knowledge/read", database, publication_id, {"request": request})

    async def read_objects(
        self, database: str, references: list[dict[str, Any]], *, publication_id: str | None = None
    ) -> KnowledgeHits:
        body = {"references": references}
        return KnowledgeHits.from_wire(await self._db_post("/knowledge/read-objects", database, publication_id, body))

    async def read_source(
        self, database: str, source: dict[str, Any], start_order: int = 0, limit: int = 20, *, publication_id: str | None = None
    ) -> KnowledgeHits:
        body = {"source": source, "start_order": start_order, "limit": limit}
        return KnowledgeHits.from_wire(await self._db_post("/knowledge/read-source", database, publication_id, body))

    async def tabular_overview(self, database: str) -> dict:
        """`{tables: [{name, row_count, column_count, grain, description}], snapshot_sha256, ...}`."""
        return await self._query("GET", "/knowledge/tabular/overview", database, params={"database_id": database})

    async def tabular_schema(self, database: str) -> dict:
        """`{tables: [{name, columns: [{name, data_type, nullable, description}]}], snapshot_sha256, ...}`."""
        return await self._query("GET", "/knowledge/tabular/schema", database, params={"database_id": database})

    async def tabular_query(
        self, database: str, sql: str, *, parameters: tuple[Any, ...] | list[Any] = (), max_rows: int = 200,
        publication_id: str | None = None,
    ) -> TableResult:
        body = {"sql": sql, "parameters": list(parameters), "max_rows": max_rows}
        data = await self._db_post("/knowledge/tabular/query", database, publication_id, body)
        return TableResult(
            sql=data.get("sql", sql),
            columns=[c["name"] for c in data["columns"]],
            rows=data["rows"],
            truncated=bool(data.get("truncated")),
            snapshot_sha256=data.get("snapshot_sha256"),
        )

    async def tabular_values(
        self, database_id: str, table: str, column: str, *, limit: int = 10, publication_id: str | None = None
    ) -> TabularValues:
        """Top-`limit` (bridge caps at 20) values by frequency: enum grounding for SQL filter literals."""
        body = {"target": {"table": table, "column": column}, "limit": limit}
        data = await self._db_post("/knowledge/tabular/values", database_id, publication_id, body)
        items = data.get("items") or []
        return TabularValues(
            table=table,
            column=column,
            values=[i["value"] for i in items],
            counts=[int(i["count"]) for i in items],
            distinct_count=int(data.get("distinct_count") or 0),
            total_rows=int(data.get("total_rows") or 0),
            null_count=int(data.get("null_count") or 0),
            snapshot_sha256=data.get("snapshot_sha256"),
        )

    async def ask(
        self, database: str, question: str, *, depth: str = "quick", timeout_s: float = 180.0, publication_id: str | None = None
    ) -> AskResult:
        """One grounded Harness turn: session -> run -> poll -> result, recorded as a single effect."""
        session = {"database_id": database, "tier": depth}
        if publication_id is not None:
            session["publication"] = {"database_id": database, "publication_id": publication_id}
        request = {"session": session, "text": question, "grounded": True}

        async def call() -> dict[str, Any]:
            base, deadline = self.harness_url, time.monotonic() + timeout_s
            sid = (await self._send("POST", base, "/harness/sessions", json=session))["session_id"]
            run_id = uuid.uuid4().hex
            run = {"run_id": run_id, "session_id": sid, "text": question, "grounded": True}
            status = (await self._send("POST", base, "/harness/runs", json=run))["status"]
            while status in ("queued", "running"):
                if time.monotonic() > deadline:
                    raise KnowledgeError(504, f"harness run {run_id} still {status} after {timeout_s}s")
                await asyncio.sleep(POLL_S)
                status = (await self._send("GET", base, f"/harness/runs/{run_id}"))["status"]
            if status != "completed":
                raise KnowledgeError(502, f"harness run {run_id} ended {status}")
            result = await self._send("GET", base, f"/harness/runs/{run_id}/result")
            return {"run_id": run_id, "text": result["text"], "resolutions": result["citations"]["resolutions"]}

        key = self._key("/harness/runs", database, publication_id, request)
        return AskResult.model_validate(await effect("knowledge_ask", request, call, key=key))

    async def _db_post(self, path: str, database: str, publication_id: str | None, body: dict) -> dict:
        body = {"database_id": database, **({"publication_id": publication_id} if publication_id else {}), **body}
        return await self._query("POST", path, database, publication_id, json=body)

    async def _search_call(self, body: dict[str, Any]) -> dict[str, Any]:
        """Hybrid/dense attempt raced by a lexical hedge (first success wins; a 4xx from it is raised, never masked);
        without a hedge, a timeout/503/504 retries once lexically. The loser is cancelled and awaited."""
        path = "/knowledge/search"
        if body["mode"] == "lexical":
            return await self._send("POST", self.base_url, path, json=body)
        lexical = {**body, "mode": "lexical"}
        primary = asyncio.create_task(self._send("POST", self.base_url, path, json=body, timeout=HYBRID_DEADLINE_S, retry=False))
        hedge: asyncio.Task[dict[str, Any]] | None = None
        try:
            await asyncio.wait({primary}, timeout=HEDGE_AFTER_S or None)
            if not primary.done():
                hedge = asyncio.create_task(self._send("POST", self.base_url, path, json=lexical, lane="knowledge-hedge"))
                pending: set[asyncio.Task[dict[str, Any]]] = {primary, hedge}
                while pending:
                    done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                    for t in sorted(done, key=lambda t: t is hedge):  # a tie goes to the primary
                        if t.exception() is None:
                            return t.result() if t is primary else _fallback(t.result())
                        if t is primary and client_error(t.exception()):
                            raise t.exception()  # type: ignore[misc]
            exc = primary.exception()
            if exc is None:
                return primary.result()
            retryable = isinstance(exc, KnowledgeError) and exc.status in (0, 503, 504)
            if hedge is not None:  # both legs failed: the hedge already was the lexical retry
                raise hedge.exception() if retryable else exc  # type: ignore[misc]
            if not retryable:
                raise exc
        finally:
            legs = [t for t in (primary, hedge) if t is not None and not t.done()]
            for t in legs:
                t.cancel()
            await asyncio.gather(*legs, return_exceptions=True)
        return _fallback(await self._send("POST", self.base_url, path, json=lexical))

    async def _query(
        self, method: str, path: str, database: str, publication_id: str | None = None, *, json: dict | None = None,
        params: dict | None = None,
    ) -> dict:
        request = {"method": method, "path": path, "params": params, "json": json}
        key = self._key(path, database, publication_id, {"params": params, "json": json})
        tenant = current_tenant(self._tenant)  # tenants (and caller scopes) never share coalesced, LRU or disk answers
        ctx = current_context()
        scope = {"caller_scope": ctx.caller_scope} if ctx is not None and ctx.caller_scope else {}

        def slot(req: dict[str, Any]) -> tuple[str, Path | None]:  # (coalescing/LRU key, disk cache path)
            share = sha256_hex({"url": self.base_url, "tenant": tenant, "token": self._token.fingerprint(), **scope, **req})
            return share, self._disk_path(path, publication_id, {**req, **scope}, tenant)

        async def fetch() -> dict[str, Any]:
            if path == "/knowledge/search":
                return await self._search_call(json or {})
            return await self._send(method, self.base_url, path, json=json, params=params)

        lexical = None
        if path == "/knowledge/search" and json and json["mode"] != "lexical":
            lexical = slot({**request, "json": {**json, "mode": "lexical"}})
        share, disk = slot(request)
        call = lambda: self._shared(share, publication_id, fetch, disk, lexical)  # noqa: E731
        return await effect("knowledge_query", request, call, key=key)

    def _disk_path(self, route: str, publication_id: str | None, request: dict[str, Any], tenant: str) -> Path | None:
        """Cache file for a pinned immutable answer, keyed by the release `head` reported for the publication."""
        root = os.environ.get(CACHE_DIR_ENV)
        release = self._releases.get(publication_id) if publication_id else None
        if not root or release is None or route not in _DISK_ROUTES:
            return None
        revision, snapshot = release
        material = {"revision": revision, "source_snapshot_sha256": snapshot, "route": route, "request": request,
                    "tenant": tenant}  # fmt: skip
        digest = sha256_hex(material)
        return Path(root) / digest[:2] / f"{digest}.json"

    async def _shared(
        self, key: str, pinned: str | None, fetch: Callable[[], Awaitable[dict]], disk: Path | None = None,
        lexical: tuple[str, Path | None] | None = None,
    ) -> dict[str, Any]:
        """One wire call per identical in-flight request (a shielded task: a cancelled caller never cancels the others;
        the last one leaving cancels and awaits it); pinned answers kept in the LRU (+ disk), a `fallback_mode` one
        under its `lexical` (key, disk path) instead. Answers travel as JSON text: each caller parses a private copy."""
        if lexical and (hit := self._lru.get(lexical[0])) is not None:
            return _fallback(json.loads(hit))
        if lexical and (cached := _disk_read(lexical[1])):
            return _fallback(cached[1])
        if (hit := self._lru.get(key)) is not None:
            self._lru.move_to_end(key)
            return json.loads(hit)
        task = self._inflight.get(key)
        if task is None or task.get_loop() is not asyncio.get_running_loop():
            if cached := _disk_read(disk):
                self._keep(key, cached[0])
                return cached[1]
            task = self._inflight[key] = asyncio.create_task(self._fetch_text(key, pinned, fetch, disk, lexical))
            task.add_done_callback(lambda t: self._settle(key, t))
        self._waiters[task] = self._waiters.get(task, 0) + 1
        try:
            return json.loads(await asyncio.shield(task))
        finally:
            if n := self._waiters.pop(task) - 1:
                self._waiters[task] = n
            elif not task.done():
                task.cancel()
                await asyncio.wait((task,))

    async def _fetch_text(
        self, key: str, pinned: str | None, fetch: Callable[[], Awaitable[dict]], disk: Path | None,
        lexical: tuple[str, Path | None] | None = None,
    ) -> str:  # fmt: skip
        data = await fetch()
        text = json.dumps(data)
        if pinned and lexical and "fallback_mode" in data:  # the lexical answer it is, never this request's
            self._keep(lexical[0], json.dumps({k: v for k, v in data.items() if k != "fallback_mode"}), lexical[1])
        if not pinned or "fallback_mode" in data:  # degraded answers are never cached under their own key
            return text
        self._keep(key, text, disk)
        return text

    def _keep(self, key: str, text: str, disk: Path | None = None) -> None:
        if disk is not None:
            with contextlib.suppress(OSError):  # best effort; atomic: concurrent processes never see a partial file
                disk.parent.mkdir(parents=True, exist_ok=True)
                atomic_write(disk, text)
        self._lru[key] = text
        if len(self._lru) > LRU_MAX:
            self._lru.popitem(last=False)

    def _settle(self, key: str, task: asyncio.Task[str]) -> None:
        if self._inflight.get(key) is task:
            del self._inflight[key]
        if not task.cancelled():
            task.exception()  # mark retrieved: awaiting callers re-raise it, none may be left

    @staticmethod
    def _key(route: str, database: str, publication_id: str | None, material: Any) -> dict[str, Any]:
        return tenant_key({"route": route, "database": database, "publication_or_snapshot": publication_id,
                           "input_hash": sha256_hex(material)})  # fmt: skip

    async def _send(
        self, method: str, base: str, path: str, *, json: dict | None = None, params: dict | None = None,
        timeout: float | None = None, retry: bool = True, lane: str | None = None,
    ) -> dict[str, Any]:  # fmt: skip
        """One request on its route's lane (or `lane`); a cold 503 is retried when `retry`. `timeout=0`: none."""
        route_lane, route_timeout = _route(path)

        def cold(resp: Any, exc: Exception | None) -> bool:  # a publication still hydrating
            return retry and resp is not None and resp.status_code == 503

        resp = await send("knowledge", base, lane or route_lane, method, path, json=json, params=params, retry=cold,
                          delays=itertools.chain(COLD_START_DELAYS, itertools.repeat(COLD_START_DELAYS[-1])),
                          budget_s=COLD_START_BUDGET_S, headers=headers(self._token, self._tenant, route_lane),
                          error=KnowledgeError, timeout=route_timeout if timeout is None else timeout or None)  # fmt: skip
        return resp.json()


def _fallback(data: dict[str, Any]) -> dict[str, Any]:
    """A lexical answer to a hybrid/dense search."""
    return {**data, "fallback_mode": "lexical"}


def _disk_read(path: Path | None) -> tuple[str, dict[str, Any]] | None:
    """Cached (text, parsed answer), parsed once; no path, or a missing, unreadable or corrupt file is a miss."""
    if path is None:
        return None
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads(text)
    except (OSError, ValueError):
        return None
    return (text, data) if isinstance(data, dict) else None


def _route(path: str) -> tuple[str, float]:
    """(slot lane, per-attempt timeout) for a bridge route."""
    if path == "/knowledge/search":
        return "knowledge", SEARCH_TIMEOUT_S
    if path.startswith("/knowledge/tabular") or path.endswith("/head"):
        return "knowledge-local", LOCAL_TIMEOUT_S
    return "knowledge-read", READ_TIMEOUT_S


# -- platform modules ------------------------------------------------------------------------
class KnowledgeQuery(BaseModel):
    query: str


class Evidence(BaseModel):
    """Tier-1 view of one bound object: alias + compact receipt, never the full text."""

    alias: str
    handle: str
    title: str
    receipt: str


class EvidenceSet(BaseModel):
    """`receipts` mirrors `items[i].receipt` as `list[str]` (wires into `DecisionBatchScorer(items=...)`);
    it is excluded from dumps so prompts carry each receipt once."""

    items: list[Evidence]
    receipts: list[str] = Field(default_factory=list, exclude=True)


class ReadRequest(BaseModel):
    aliases: list[str]
    focus: str | None = None


class VerbatimSet(BaseModel):
    windows: list[FocusedVerbatimWindow]


class TabularQuery(BaseModel):
    sql: str


class TableOut(BaseModel):
    alias: str
    columns: list[str]
    rows: list[list[str | float | int | None]]
    truncated: bool  # rows may be missing: the service capped them, or the SQL's trailing LIMIT was reached
    error: str | None = None  # rejected SQL (4xx): an empty table the synthesizer can see, never a crashed run


class AskQuery(BaseModel):
    question: str


class AskOut(BaseModel):
    text: str
    aliases: list[str]


_CLIENTS: dict[tuple[str, ...], KnowledgeClient] = {}
_BRACKETS = re.compile(r"\[([^\[\]]+)\]")


def knowledge_client(base_url: str | None = None) -> KnowledgeClient:
    """One process-wide client per (query URL, harness URL, tenant, token fingerprint), all env-resolved."""
    base, harness, token, tenant = _identity(base_url)
    key = (base, harness, tenant, token.fingerprint())
    return _CLIENTS.get(key) or _CLIENTS.setdefault(key, KnowledgeClient(base_url))


def _sidecar() -> ArtifactSidecar:
    return current_context().sidecar  # type: ignore[union-attr]  # nodes always run inside invoke()


# Every empty-output field across EvidenceSet / VerbatimSet / TableOut / AskOut (pydantic ignores the rest).
_EMPTY: dict[str, Any] = {"items": [], "windows": [], "alias": "", "columns": [], "rows": [], "truncated": False,
                          "text": "", "aliases": []}  # fmt: skip


def empty_table(error: str | None = None) -> TableOut:
    """The empty table of a text-only route, rejected SQL or a fail-soft service error (registered nowhere)."""
    return TableOut.model_validate({**_EMPTY, "error": error})


T = TypeVar("T")
_GAP = object()  # `rrf_fuse` padding past a list's end


def rrf_fuse(ranked_lists: Sequence[Sequence[T]], *, k: int = 60, key: Callable[[T], Hashable] = lambda x: x) -> list[T]:
    """$0 Reciprocal Rank Fusion: unique items (by `key`) by descending sum of 1/(k + rank) over the lists (1-based; a
    repeat within a list counts once); ties keep first appearance, read rank by rank across the lists."""
    score: dict[Hashable, float] = {}
    first: dict[Hashable, T] = {}
    seen: list[set[Hashable]] = [set() for _ in ranked_lists]
    for rank, row in enumerate(itertools.zip_longest(*ranked_lists, fillvalue=_GAP), 1):  # rank-major: tied sums add alike
        for s, x in zip(seen, row, strict=True):
            if x is not _GAP and (kx := key(x)) not in s:
                s.add(kx)
                first.setdefault(kx, x)
                score[kx] = score.get(kx, 0.0) + 1 / (k + rank)
    return [first[kx] for kx in sorted(first, key=score.__getitem__, reverse=True)]


def source_filter(doc: Sequence[str]) -> dict[str, str]:
    """A source document `(id_database, id_datasource)` (`source_of`) as the search `source` filter."""
    return dict(zip(("id_database", "id_datasource"), doc, strict=True))


class _KnowledgeNode(ServiceNode):
    """Platform node over one database (run-pinned publication); subclasses implement `_answer`, binding on the
    ticket taken at call start. `fail_soft` (`ServiceNode`): a `TableOut` carries the `error`."""

    _errors, _empty = KnowledgeError, _EMPTY

    def __init__(self, database: str, *, fail_soft: bool = False, **hypers: Any) -> None:
        super().__init__(fail_soft=fail_soft, **hypers)
        self.database = database

    def _spec_attrs(self) -> dict[str, Any]:
        return {"database": self.database, **super()._spec_attrs()}

    async def _pin(self, sc: ArtifactSidecar) -> Pin:
        """Head pin, fetched once per run per database (concurrent first calls share one request)."""
        db = self.database
        return sc.pin(db) or sc.set_pin(await sc.coalesce(("head", db), lambda: knowledge_client().head(db)))

    async def _call(self, x: BaseModel) -> BaseModel:
        sc = _sidecar()
        ticket = sc.ticket()
        try:
            return await self._answer(sc, ticket, x)
        finally:
            ticket.release()

    async def _answer(self, sc: ArtifactSidecar, ticket: BindTicket, x: Any) -> BaseModel:
        raise NotImplementedError

    def _approved(self, sc: ArtifactSidecar, aliases: list[str]) -> list[VerifiedCitationBinding]:
        """Distinct known aliases (not handles) bound from this database, in request order."""
        cites, db = sc._citations, self.database
        return [b for a in dict.fromkeys(aliases) if (b := cites.get(a)) is not None and b.alias == a and b.database_id == db]

    async def _bind(
        self, ticket: BindTicket, sc: ArtifactSidecar, pin: Pin, objects: list[KnowledgeObject]
    ) -> list[VerifiedCitationBinding]:
        await ticket.turn()
        bound = [
            sc.bind(pin, o.reference, text=o.content, title=o.title, section_path=o.section_path, metadata=o.metadata)
            for o in objects
        ]
        if (frame := current_frame()) is not None:
            frame.minted_citations.extend(b.handle for b in bound)
        return bound


class _SearchNode(_KnowledgeNode):
    """Static filters: `source` (one `(id_database, id_datasource)` document, as `source_of`) and `kinds` (object
    models). One search per kind (x `mode` and `lexical` if `dual_search`), `rrf_fuse`d, cut to `top_k`. `per_source`:
    sent to the bridge (its `groups` hits extend `objects`) and kept per source document (`source_of`) when fused."""

    top_k = hyper(8, (4, 8, 16, 32))
    mode = hyper("hybrid", ("hybrid", "lexical", "dense"))

    def __init__(self, database: str, *, source: Sequence[str] | None = None, kinds: Sequence[str] | None = None,
                 dual_search: bool = False, per_source: int | None = None, fail_soft: bool = False,
                 **hypers: Any) -> None:  # fmt: skip
        super().__init__(database, fail_soft=fail_soft, **hypers)
        self.dual_search, self.per_source = dual_search, per_source
        if source is not None and (isinstance(source, str) or len(source) != 2):
            raise BuildError("invalid_spec", f"source must be (id_database, id_datasource), got {source!r}")
        self.source = tuple(source) if source else None
        self.kinds = tuple(kinds) if kinds else None

    def _spec_attrs(self) -> dict[str, Any]:
        return {**super()._spec_attrs(), **({"source": list(self.source)} if self.source else {}),
                **({"kinds": list(self.kinds)} if self.kinds else {}), **({"dual_search": True} if self.dual_search else {}),
                **({"per_source": n} if (n := self.per_source) else {})}  # fmt: skip

    async def _search(self, sc: ArtifactSidecar, ticket: BindTicket, query: str) -> list[VerifiedCitationBinding]:
        pin, client = await self._pin(sc), knowledge_client()
        kw: dict[str, Any] = {"limit": self.top_k, "publication_id": pin.publication_id,
                              **({"per_source": n} if (n := self.per_source) else {})}  # fmt: skip
        if self.source:
            kw["source"] = source_filter(self.source)
        modes = dict.fromkeys((self.mode, "lexical") if self.dual_search else (self.mode,))
        kinds = [{"model": k} for k in self.kinds] if self.kinds else [{}]
        parts = await bounded(gather(client.search(self.database, query, mode=m, **kw, **k) for m in modes for k in kinds),
                              hit=lambda ps: any(p.objects for p in ps))  # None: a trimmed straggler (`grace`)
        if parts is None:
            note_trimmed(1)
        hits = rrf_fuse([p.objects for p in parts or ()], key=lambda o: canonical_json(o.reference))
        if n:  # a source-less hit is its own source
            taken: Counter[Any] = Counter()
            hits = [o for o in hits if taken.update([s := source_of(o) or id(o)]) or taken[s] <= n]  # type: ignore[arg-type]
        return await self._bind(ticket, sc, pin, hits[: self.top_k])


class KnowledgeSearch(_SearchNode):
    """Query -> Tier-1 receipts; every hit's verbatim text is bound in the sidecar, not returned."""

    input, output = KnowledgeQuery, EvidenceSet

    async def _answer(self, sc: ArtifactSidecar, ticket: BindTicket, x: KnowledgeQuery) -> EvidenceSet:
        items = [Evidence(alias=b.alias, handle=b.handle, title=b.title, receipt=sc.receipt(b.alias))
                 for b in await self._search(sc, ticket, x.query)]  # fmt: skip
        return EvidenceSet(items=items, receipts=[e.receipt for e in items])


class KnowledgeRetrieve(_SearchNode):
    """Query -> Tier-2 windows of the top hits in one call (search objects already carry verbatim text)."""

    input, output = KnowledgeQuery, VerbatimSet
    top_k = 4

    async def _answer(self, sc: ArtifactSidecar, ticket: BindTicket, x: KnowledgeQuery) -> VerbatimSet:
        return VerbatimSet(windows=[sc.window(b.alias, x.query) for b in await self._search(sc, ticket, x.query)])


class KnowledgeRead(_KnowledgeNode):
    """Approved aliases -> Tier-2 verbatim windows from the sidecar (no network; unknown aliases dropped)."""

    input, output = ReadRequest, VerbatimSet

    async def forward(self, x: ReadRequest) -> VerbatimSet:
        sc = _sidecar()
        return VerbatimSet(windows=[sc.window(b.alias, x.focus) for b in self._approved(sc, x.aliases)])


ELEMENT_MODEL = "uth.src.dbelement.document.element.DocumentElement"
DOC_CHARS = 6000  # verbatim budget per expanded document
TOTAL_CHARS = 18000  # verbatim budget across expanded documents (approval order)
FEW_ELEMENTS = 2  # a source with this few elements AND under half a window of element text is a record


def source_of(b: VerifiedCitationBinding) -> tuple[str, str] | None:
    """The bound object's source document (`identity` id_database, id_datasource), when it has one."""
    ident = b.reference.get("identity") or {}
    doc = (ident.get("id_database"), ident.get("id_datasource"))
    return doc if all(doc) else None  # type: ignore[return-value]


def _reading_key(reading: dict[str, int | None], alias: str) -> tuple[bool, int]:
    """Approved hits the document search did not return lead, then reading order; unordered objects trail."""
    order = reading.get(alias)
    return alias in reading and order is None, -1 if order is None else order


class KnowledgeExpand(_KnowledgeNode):
    """Approved aliases -> verbatim windows read around them: one source-scoped element search per document.

    The first `max_docs` source documents (`source_of`) each get one focus-ranked `DocumentElement` search (a
    record-type source, <= `FEW_ELEMENTS` short elements, also one unfiltered search). Hits bind as new `[C#]`s; each
    document returns <= `DOC_CHARS` (all <= `TOTAL_CHARS`) of <= `window_chars` windows (approved first, then by
    rank) in reading order. Other approved aliases get their plain focused window (as `KnowledgeRead`).
    `grace_s`: document reads still running that long after one returned >= 1 hit are dropped (`fanout.grace`):
    their approved aliases get plain windows too.
    """

    input, output = ReadRequest, VerbatimSet
    per_doc = hyper(12, (6, 12, 20))
    max_docs = hyper(6, (2, 3, 4, 6, 8))
    window_chars = hyper(2400, (1200, 2400, 4000))

    def __init__(self, database: str, *, grace_s: float | None = None, **kw: Any) -> None:
        super().__init__(database, **kw)
        self.grace_s = grace_s

    def _spec_attrs(self) -> dict[str, Any]:
        return {**super()._spec_attrs(), **({"grace_s": self.grace_s} if self.grace_s is not None else {})}

    async def _answer(self, sc: ArtifactSidecar, ticket: BindTicket, x: ReadRequest) -> VerbatimSet:
        db, query, approved = self.database, x.focus or "*", self._approved(sc, x.aliases)
        docs: dict[tuple[str, str], list[str]] = {}
        for b in approved:
            if (doc := source_of(b)) is not None and (doc in docs or len(docs) < self.max_docs):
                docs.setdefault(doc, []).append(b.alias)
        pin = await self._pin(sc) if docs else None
        client = knowledge_client()

        async def read(doc: tuple[str, str]) -> list[KnowledgeObject]:  # pinned: the client shares and caches it
            kw = {"limit": self.per_doc, "publication_id": pin.publication_id, "source": source_filter(doc)}
            hits = (await client.search(db, query, model=ELEMENT_MODEL, **kw)).objects
            if len(hits) <= FEW_ELEMENTS and sum(len(o.content) for o in hits) < self.window_chars / 2:
                seen = {canonical_json(o.reference) for o in hits}
                records = (await client.search(db, query, **kw)).objects
                hits = [*hits, *(o for o in records if canonical_json(o.reference) not in seen)]
            return hits

        with grace(self.grace_s):
            found = await gather(bounded(read(d)) for d in docs)  # a failed read cancels (and awaits) the others
        note_trimmed(found.count(None))
        docs = {d: m for (d, m), hits in zip(docs.items(), found) if hits is not None}  # trimmed: plain windows
        found = [hits for hits in found if hits is not None]
        objs = [o for h in found for o in h]
        bound = iter(await self._bind(ticket, sc, pin, objs) if docs else ())
        reading: dict[str, int | None] = {}
        windows, left = [], TOTAL_CHARS
        for mine, hits in zip(docs.values(), found):
            ranked = [b.alias for b in itertools.islice(bound, len(hits))]
            reading.update((a, o.serialized.get("reading_order")) for a, o in zip(ranked, hits))
            budget, kept = min(DOC_CHARS, left), []
            for a in dict.fromkeys([*mine, *ranked]):  # approved first, then by search rank, until the budget is spent
                if budget <= 0:
                    break
                kept.append(w := sc.window(a, x.focus, max_chars=min(budget, self.window_chars)))
                budget, left = budget - len(w.text), left - len(w.text)
            windows += sorted(kept, key=lambda w: _reading_key(reading, w.alias))
        grouped = {a for m in docs.values() for a in m}
        return VerbatimSet(windows=[*windows, *(sc.window(b.alias, x.focus) for b in approved if b.alias not in grouped)])


_LIMIT = re.compile(r"\blimit\s+(\d+)\s*;?\s*$", re.I)  # a trailing `LIMIT N`


class KnowledgeTabular(_KnowledgeNode):
    """SQL over the database's tables -> `T#` alias + rows (registered in the sidecar)."""

    input, output = TabularQuery, TableOut
    max_rows = hyper(200, (50, 200, 1000))

    async def _answer(self, sc: ArtifactSidecar, ticket: BindTicket, x: TabularQuery) -> TableOut:
        pin = await self._pin(sc)
        client = knowledge_client()
        try:
            res = await client.tabular_query(self.database, x.sql, max_rows=self.max_rows, publication_id=pin.publication_id)
        except KnowledgeError as exc:
            if not 400 <= exc.status < 500:
                raise
            return empty_table(str(exc)[:300])
        await ticket.turn()
        ref = sc.add_table(pin, res.sql, res.rows, res.columns, res.snapshot_sha256)
        limit = _LIMIT.search(res.sql)
        truncated = res.truncated or (limit is not None and len(res.rows) >= int(limit[1]))
        return TableOut(alias=ref.alias, columns=res.columns, rows=res.rows, truncated=truncated)


class KnowledgeAsk(_KnowledgeNode):
    """Grounded Harness answer; cited objects are hydrated (one batched read) and bound, markers -> `[C#]`."""

    input, output = AskQuery, AskOut
    depth = hyper("quick", ("quick", "standard"))

    async def _answer(self, sc: ArtifactSidecar, ticket: BindTicket, x: AskQuery) -> AskOut:
        client = knowledge_client()
        pin = await self._pin(sc)
        ans = await client.ask(self.database, x.question, depth=self.depth, publication_id=pin.publication_id)
        refs = [r["binding"]["reference"] for r in ans.resolutions if r.get("status") == "resolved"]
        key = ("read-objects", self.database, canonical_json(refs))
        read = lambda: client.read_objects(self.database, refs, publication_id=pin.publication_id)
        objects = (await sc.coalesce(key, read)).objects if refs else []
        by_ref = {canonical_json(o.reference): b for o, b in zip(objects, await self._bind(ticket, sc, pin, objects))}
        mapping: dict[str, str | None] = {}  # harness marker -> our alias (None: unverified, dropped)
        for r in ans.resolutions:
            b = by_ref.get(canonical_json(r["binding"]["reference"])) if r.get("status") == "resolved" else None
            mapping[r["marker"].strip("[]")] = b.alias if b is not None else None

        def remap(m: re.Match[str]) -> str:
            parts = [p.strip() for p in m.group(1).split(",")]
            if not any(p in mapping for p in parts):
                return m.group(0)
            kept = [a for a in (mapping.get(p, p) for p in parts) if a]
            return f"[{', '.join(kept)}]" if kept else ""

        aliases = [a for a in dict.fromkeys(mapping.values()) if a]
        return AskOut(text=_BRACKETS.sub(remap, ans.text), aliases=aliases)
