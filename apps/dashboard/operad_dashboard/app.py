"""Unified Studio API (`.conductor/foundry-workflows/design/studio-api-wave2.md`) + the built SPA at `/`."""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from importlib.metadata import version
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from operad import WorkflowOutput, WorkflowSpec, from_spec
from operad.ir.spec import WorkflowBundle
from operad.utils.errors import BudgetExceeded, BuildError, GatewayError, KnowledgeError
from operad.ir import intent, to_io_graph, to_mermaid
from operad.platform import gateways, knowledge
from operad.platform.registry import _check
from operad.runtime import run_context
from operad.runtime.context import check_tenant
from operad_dashboard import optimize
from operad_dashboard.evidence import evidence
from operad_dashboard.optimize import FitBody, RepairBody
from operad_dashboard.scorecards import benchmarks as scorecards
from operad_dashboard.store import Store

DIST = Path(__file__).resolve().parents[1] / "frontend" / "dist"
IMPORT_MAX_BYTES = 5 * 1024 * 1024  # bundle upload cap (413 beyond)
TENANT_HEADER = "X-Uthereal-Tenant"  # per-request tenant (run_context(tenant=...)); absent: the env/default tenant


class IntentBody(BaseModel):
    goal: str
    knowledge: list[str] = Field(default_factory=list)
    name: str | None = None


class PublishBody(BaseModel):
    name: str
    spec: WorkflowSpec


class PromoteBody(BaseModel):
    ref: str = "draft"
    to: str = "stable"


class Cassette(BaseModel):
    path: str  # relative to OPERAD_CASSETTE_DIR (as listed by GET /api/cassettes)
    mode: Literal["replay", "record_missing"] = "replay"


class RunBody(BaseModel):
    input: dict[str, Any] = Field(default_factory=dict)
    max_cost_microusd: int | None = None
    cassette: Cassette | None = None


class IngestBody(BaseModel):
    spec: WorkflowSpec
    output: dict[str, Any]
    name: str | None = None


def _get(fn: Callable[[], Any], what: str) -> Any:
    try:
        return fn()
    except KeyError:
        raise HTTPException(404, f"unknown {what}") from None


def _knowledge_url() -> str:
    return (os.environ.get("KNOWLEDGE_QUERY_URL") or knowledge.DEFAULT_URL).rstrip("/")


async def _healthz() -> dict[str, Any]:
    """The knowledge bridge's `/healthz` (2 s timeout), `{}` when it is offline or answers garbage."""
    try:
        async with httpx.AsyncClient(timeout=2.0) as c:
            r = await c.get(f"{_knowledge_url()}/healthz")
            r.raise_for_status()
            body = r.json()
    except (httpx.HTTPError, ValueError):
        return {}
    return body if isinstance(body, dict) else {}


def _under(env: str, default: str, name: str = "") -> Path:
    root = Path(os.environ.get(env, default)).resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root):
        raise HTTPException(404, "outside the configured directory")
    return path


def _name_ok(name: Any) -> bool:
    """A registry-safe workflow name (`[\\w.-]+`, no `..`, not ".")."""
    try:
        return isinstance(name, str) and name != "." and bool(_check("name", name))
    except ValueError:
        return False


def _row(line: str) -> dict[str, Any] | None:
    """One cassette row, or None when malformed (skipped by the listing)."""
    try:
        row = json.loads(line)
    except ValueError:
        return None
    return row if isinstance(row, dict) and "key" in row else None


def _status(exc: Exception) -> int:
    """Status of a failure raised during an `/invoke` run (the request already validated): 402 budget, 502
    Gateways/Knowledge service (`OutputTruncated` too), else 500 (a model/schema fault, ValueError included)."""
    if isinstance(exc, BudgetExceeded):
        return 402
    return 502 if isinstance(exc, (GatewayError, KnowledgeError)) else 500


def _tenant(request: Request) -> str | None:
    """The request's `TENANT_HEADER` (empty: None; a malformed one is a ValueError, so 422)."""
    return check_tenant(request.headers.get(TENANT_HEADER))


async def _as_tenant(tenant: str | None, work: Awaitable[Any]) -> Any:
    """Await `work` in a run scoped to `tenant` (blame/repair/fit re-execute as the stored runs' tenant)."""
    async with run_context(tenant=tenant):
        return await work


def _sse(stream: AsyncIterator[dict[str, Any]]) -> StreamingResponse:
    async def body() -> AsyncIterator[str]:
        async for ev in stream:
            yield f"event: {ev['event']}\ndata: {json.dumps(ev['data'], default=str)}\n\n"

    return StreamingResponse(body(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


def create_app(data_dir: str | Path | None = None) -> FastAPI:
    store = Store(data_dir or os.environ.get("OPERAD_DATA_DIR", ".operad-studio"))
    app = FastAPI(title="operad studio")
    app.state.store = store

    @app.exception_handler(ValueError)  # unsafe names/digests, forged spec_digest, invalid ingested output / run input
    @app.exception_handler(BuildError)  # a stored spec that no longer loads (moved/removed import path)
    async def invalid(_: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    def tapes(name: str = "") -> Path:
        return _under("OPERAD_CASSETTE_DIR", str(store.root / "cassettes"), name)

    def spec_of(digest: str) -> WorkflowSpec:
        return _get(lambda: store.find(digest), "workflow")[1]

    def output_of(run_id: str) -> tuple[dict[str, Any], WorkflowOutput]:
        doc = _get(lambda: store.run(run_id), "run")
        if doc["output"] is None:
            raise HTTPException(409, f"run is {doc['summary']['status']} with no output")
        return doc, WorkflowOutput.model_validate(doc["output"])

    # -- workflows / build --------------------------------------------------------------------
    @app.get("/api/workflows")
    def workflows() -> list[dict[str, Any]]:
        return store.workflows()

    @app.get("/api/workflows/{digest}")
    def workflow(digest: str) -> dict[str, Any]:
        spec = spec_of(digest)
        return {"spec": spec.model_dump(mode="json"), "graph": to_io_graph(spec), "mermaid": to_mermaid(spec)}

    @app.get("/api/workflows/{digest}/bundle")
    def export_bundle(digest: str) -> Response:
        name, spec = _get(lambda: store.find(digest), "workflow")
        body = WorkflowBundle.stamped(spec, name=name).model_dump_json(indent=2)
        file = f"{name}-{spec.spec_digest[:12]}.json"  # RFC 6266/5987: ASCII fallback + UTF-8 `filename*`
        ascii_file = re.sub(r"[^\w.-]", "_", file, flags=re.ASCII)
        disposition = f"attachment; filename=\"{ascii_file}\"; filename*=UTF-8''{quote(file)}"
        return Response(body, media_type="application/json", headers={"Content-Disposition": disposition})

    @app.post("/api/workflows/import")
    async def import_bundle(request: Request, name: str | None = None) -> dict[str, Any]:
        """A `WorkflowBundle` body (<= `IMPORT_MAX_BYTES`). Without `?name=`, its metadata name (when registry-safe)
        or root class names it, and a name that already holds other workflows is a 409."""
        raw = b""
        async for chunk in request.stream():
            if len(raw := raw + chunk) > IMPORT_MAX_BYTES:
                raise HTTPException(413, f"bundle exceeds {IMPORT_MAX_BYTES} bytes")
        bundle = WorkflowBundle.model_validate_json(raw)  # ValidationError is a ValueError: 422
        try:  # schema_drift (tampered/missing digest) and untrusted/unloadable imports
            if not bundle.spec.spec_digest:
                raise BuildError("schema_drift", "bundle has no spec_digest")
            await run_in_threadpool(from_spec, bundle.spec)
        except (BuildError, KeyError, ValueError, ImportError, AttributeError) as e:
            raise HTTPException(422, f"{type(e).__name__}: {e}") from e
        if name is None:
            suggested = bundle.metadata.get("name")
            name = suggested if _name_ok(suggested) else bundle.spec.root.partition("[")[0].rpartition(":")[2]
            if (store.registry.root / name).is_dir() and bundle.spec.spec_digest not in store.registry.versions(name):
                raise HTTPException(409, f"workflow {name!r} already exists: import with an explicit ?name=")
        elif not _name_ok(name):
            raise HTTPException(422, f"invalid name {name!r}")
        return {"name": name, "digest": store.publish(name, bundle.spec)}

    @app.post("/api/workflows/from_intent")
    async def build_from_intent(body: IntentBody, request: Request) -> dict[str, Any]:
        async with run_context(tenant=_tenant(request)):
            module = await intent.from_intent(body.goal, knowledge=body.knowledge)
        spec = module.to_spec()
        name = body.name or f"intent-{spec.spec_digest[:8]}"
        return {"name": name, "digest": store.publish(name, spec), "graph": to_io_graph(spec)}

    @app.post("/api/workflows")
    def publish(body: PublishBody) -> dict[str, Any]:
        return {"name": body.name, "digest": store.publish(body.name, body.spec)}

    @app.post("/api/workflows/{name}/promote")
    def promote(name: str, body: PromoteBody) -> dict[str, Any]:
        return {"name": name, "digest": _get(lambda: store.registry.promote(name, body.ref, body.to), "workflow ref")}

    # -- runs ---------------------------------------------------------------------------------
    def new_run(digest: str, body: RunBody, request: Request) -> tuple[str, Any]:
        cassette = {"path": str(tapes(body.cassette.path)), "mode": body.cassette.mode} if body.cassette else None
        args = (digest, body.input, body.max_cost_microusd, cassette, _tenant(request))
        return _get(lambda: store.new_run(*args), "workflow")

    @app.post("/api/workflows/{digest}/runs", status_code=202)
    async def start_run(digest: str, body: RunBody, request: Request) -> dict[str, str]:
        run_id, execute = new_run(digest, body, request)
        store.spawn(execute)
        return {"run_id": run_id}

    @app.post("/api/workflows/{digest}/invoke")
    async def invoke(digest: str, body: RunBody, request: Request) -> JSONResponse:
        """Synchronous run (persisted like `/runs`): the WorkflowOutput JSON. 404 unknown digest, 422 an input the
        workflow rejects / bad tenant header / unloadable spec (no run). A failed run answers `{detail, run_id}`:
        402 budget, 502 Gateways/Knowledge (`OutputTruncated` too), else 500. A client disconnect never cancels the
        run (shielded task): it completes, persisted, and its spend is not repeated."""
        run_id, execute = new_run(digest, body, request)
        summary, out, error = await asyncio.shield(store.spawn(execute))
        headers = {"X-Uth-Cost-Microusd": str(summary["cost_microusd"]), "X-Operad-Run-Id": run_id}
        if error is not None:
            return JSONResponse({"detail": summary["error"], "run_id": run_id}, _status(error), headers=headers)
        return JSONResponse(out.model_dump(mode="json"), headers=headers)  # type: ignore[union-attr]

    @app.post("/api/runs")
    def ingest(body: IngestBody) -> dict[str, str]:
        return {"run_id": store.ingest(body.spec, body.output, body.name)}

    @app.get("/api/runs")
    def runs(request: Request, tenant: str | None = None, scoped: bool = False) -> JSONResponse:
        """All runs; `?tenant=t` only those stored under tenant `t`; `?scoped=true` only those of the request's
        `TENANT_HEADER` tenant (no header: the runs started without one). A listing filter, not tenant isolation.
        Plain JSON summaries: no response model."""
        if tenant == "" or (scoped and tenant is not None):
            raise HTTPException(422, "`tenant` must be non-empty and is exclusive with `scoped=true`")
        rows = store.runs()
        if scoped or tenant is not None:
            want = _tenant(request) if scoped else check_tenant(tenant)
            rows = [s for s in rows if s.get("tenant") == want]
        return JSONResponse(rows)

    @app.get("/api/runs/{run_id}")
    def run(run_id: str) -> dict[str, Any]:
        doc = _get(lambda: store.run(run_id), "run")
        return {**doc["summary"], "output": (doc["output"] or {}).get("response")}

    @app.get("/api/runs/{run_id}/trace")
    def trace(run_id: str) -> dict[str, Any]:
        doc, out = output_of(run_id)
        spec = spec_of(doc["spec_digest"])
        s = doc["summary"]
        totals = {
            "latency_ms": out.latency_ms, "cost_microusd": out.cost_microusd,
            "budget_cap_microusd": s.get("budget_cap_microusd"), "input_tokens": out.input_tokens,
            "cached_input_tokens": out.cached_input_tokens, "output_tokens": out.output_tokens,
        }  # fmt: skip
        frames = [f.model_dump(mode="json") for f in out.trace.frames]  # full prompts: lazily, per frame (below)
        graph = to_io_graph(spec, out.trace)
        return {"run_id": run_id, "digest": spec.spec_digest, "status": s["status"], "totals": totals, "frames": frames, "graph": graph, **evidence(out)}

    @app.get("/api/runs/{run_id}/otel")
    def otel(run_id: str) -> dict[str, Any]:
        """OTLP/JSON `ExportTraceServiceRequest` of the run's trace (409 while running or without output)."""
        return output_of(run_id)[1].trace.to_otlp()

    @app.get("/api/runs/{run_id}/frames/{index}/prompt")
    def frame_prompt(run_id: str, index: int) -> dict[str, str | None]:
        tr = output_of(run_id)[1].trace
        if not 0 <= index < len(tr.frames):
            raise HTTPException(404, "unknown frame")
        return {"full_prompt": tr.full_prompt(tr.frames[index])}

    @app.get("/api/runs/{run_id}/events")
    def events(run_id: str) -> StreamingResponse:
        _get(lambda: store.run(run_id), "run")
        return _sse(store.events(run_id))

    # -- blame / repair / fit (operad.optim + operad.train over stored runs; see optimize.py) ---
    def tenant_of(docs: Iterable[dict[str, Any]]) -> str | None:
        """The one tenant of the stored runs a job re-executes (400 when they span several)."""
        tenants = {d["summary"].get("tenant") for d in docs}
        if len(tenants) > 1:
            raise HTTPException(400, f"runs span tenants {sorted(map(str, tenants))}: one job runs as one tenant")
        return next(iter(tenants), None)

    def publisher(name: str, alias: str) -> optimize.Publish:
        return lambda wf: store.publish(name, wf.to_spec(), alias=alias)

    def start_job(kind: str, work: Callable[[optimize.Emit], Any]) -> dict[str, str]:
        """At most one running job per kind: a second one is a 409 (poll the running job, then retry)."""
        if any(j["kind"] == kind and j["status"] == "running" for j in store.jobs.values()):
            raise HTTPException(409, f"a {kind} job is already running")
        return {"job_id": store.start_job(kind, work)}

    @app.post("/api/runs/{run_id}/blame")
    async def blame(run_id: str, body: RepairBody | None = None) -> dict[str, Any]:
        body = body or RepairBody()
        doc, out = output_of(run_id)
        return await _as_tenant(doc["summary"].get("tenant"), optimize.blame(optimize.sample(run_id, doc, out, body.expected), out, body))

    @app.post("/api/runs/{run_id}/repair", status_code=202)
    async def repair(run_id: str, body: RepairBody | None = None) -> dict[str, str]:
        body = body or RepairBody()
        doc, out = output_of(run_id)
        name, spec = _get(lambda: store.find(doc["spec_digest"]), "workflow")
        runs = {r: output_of(r) for r in body.canary_run_ids}
        s, canary = optimize.sample(run_id, doc, out, body.expected), optimize.samples(body.canary_run_ids, runs.__getitem__, {})
        tenant = tenant_of([doc, *(d for d, _ in runs.values())])
        return start_job("repair", lambda emit: _as_tenant(tenant, optimize.repair_job(
            from_spec(spec), s, canary, body, emit, publisher(name, "repair"))))

    @app.post("/api/workflows/{digest}/fit", status_code=202)
    async def fit(digest: str, body: FitBody) -> dict[str, str]:
        name, spec = _get(lambda: store.find(digest), "workflow")
        if not body.train_run_ids or not body.val_run_ids:
            raise HTTPException(400, "fit needs train_run_ids and val_run_ids: stored runs whose inputs become Samples")
        if both := sorted(set(body.train_run_ids) & set(body.val_run_ids)):
            raise HTTPException(400, f"runs in both train and val: {both}")
        runs = {r: output_of(r) for r in (*body.train_run_ids, *body.val_run_ids)}
        train, val = (optimize.samples(ids, runs.__getitem__, body.expected) for ids in (body.train_run_ids, body.val_run_ids))
        tenant = tenant_of(d for d, _ in runs.values())
        return start_job("fit", lambda emit: _as_tenant(tenant, optimize.fit_job(
            from_spec(spec), train, val, body, emit, publisher(name, "fit"))))

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str) -> dict[str, Any]:
        return _get(lambda: store.jobs[job_id], "job")

    @app.get("/api/jobs/{job_id}/events")
    def job_events(job_id: str) -> StreamingResponse:
        """Job events as they happen (`node_end` per evaluated invocation, `optim` progress), then `job_end`."""
        _get(lambda: store.jobs[job_id], "job")
        return _sse(store.follow(job_id))

    # -- read-only libraries ------------------------------------------------------------------
    @app.get("/api/benchmarks")
    def benchmarks() -> dict[str, Any]:
        return scorecards(_under("OPERAD_BENCHMARKS_DIR", "benchmarks/foundry_workflows"))

    @app.get("/api/knowledge/databases")
    async def databases() -> list[dict[str, Any]]:
        """Bridge corpora with their DuckDB tables (`<slug with - -> _>_*`, longest matching prefix wins); `[]` offline."""
        h = await _healthz()
        dbs, tables = h.get("corpora"), h.get("tabular_tables")
        dbs = [db for db in dbs if isinstance(db, str)] if isinstance(dbs, list) else []
        owned: dict[str, list[str]] = {db: [] for db in dbs}
        for t in tables if isinstance(tables, list) else ():
            prefixes = [db for db in dbs if isinstance(t, str) and t.startswith(db.replace("-", "_") + "_")]
            if prefixes:
                owned[max(prefixes, key=len)].append(t)
        return [{"id": db, "tables": ts} for db, ts in owned.items()]

    @app.get("/api/cassettes")
    def cassettes() -> list[dict[str, Any]]:
        root = tapes()
        files = sorted(root.rglob("*.jsonl")) if root.is_dir() else []
        return [{"name": str(p.relative_to(root)), "size_bytes": p.stat().st_size, "modified_at": p.stat().st_mtime} for p in files]

    @app.get("/api/cassettes/{name:path}")
    def cassette(name: str) -> list[dict[str, Any]]:
        path = tapes(name)
        if not path.is_file():
            raise HTTPException(404, "unknown cassette")
        rows = (_row(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
        return [{"key": r["key"], "kind": r.get("kind"), "response_preview": json.dumps(r.get("response"))[:240]} for r in rows if r]

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "ok": True,
            "version": version("operad"),
            "gateways_url": os.environ.get("GATEWAYS_AI_URL") or gateways.DEFAULT_URL,
            "knowledge_url": _knowledge_url(),
        }

    # -- SPA (built by `pnpm build` into frontend/dist) ---------------------------------------
    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> FileResponse:
        root = DIST.resolve()
        if path.startswith("api/") or not (root / "index.html").is_file():
            raise HTTPException(404)
        file = (root / path).resolve()
        return FileResponse(file if path and file.is_file() and file.is_relative_to(root) else root / "index.html")

    return app
