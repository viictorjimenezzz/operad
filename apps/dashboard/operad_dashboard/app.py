"""Unified Studio API (`.conductor/foundry-workflows/design/studio-api-wave2.md`) + the built SPA at `/`."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from importlib.metadata import version
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field
from starlette.datastructures import Headers

from operad import WorkflowOutput, WorkflowSpec, from_spec
from operad.ir.spec import WorkflowBundle
from operad.ir.views import execution_envelope
from operad.utils.errors import BuildError
from operad.ir import intent, to_io_graph, to_mermaid
from operad.platform import _http, gateways, knowledge
from operad.platform.service import ApiError, _error, add_error_handler, jsonable, read_capped, run_status, workflows_router
from operad.runtime import run_context
from operad.runtime.context import check_tenant
from operad_dashboard import optimize
from operad_dashboard.evidence import evidence
from operad_dashboard.optimize import DraftRubricBody, FitBody, RepairBody
from operad_dashboard.scorecards import benchmarks as scorecards
from operad_dashboard.store import Store, default_name

DIST = Path(__file__).resolve().parents[1] / "frontend" / "dist"
TENANT_HEADER = "X-Uthereal-Tenant"  # per-request tenant (run_context(tenant=...)); absent: the env/default tenant
HOSTS_ENV = "OPERAD_STUDIO_HOSTS"  # comma-separated extra Host names Studio answers (beyond loopback + the bound host)
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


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


class RatingBody(BaseModel):
    score: float = Field(ge=0.0, le=1.0)
    note: str = ""
    tags: list[str] = Field(default_factory=list)


CASSETTE_PREVIEW_MAX = 8192


def _preview_json(val: Any, limit: int = CASSETTE_PREVIEW_MAX) -> Any:
    if val is None:
        return None
    raw = json.dumps(val, default=str)
    return val if len(raw) <= limit else raw[:limit] + "…"


def _cassette_entry(r: dict[str, Any]) -> dict[str, Any]:
    req, resp = r.get("request"), r.get("response")
    req_d = req if isinstance(req, dict) else {}
    resp_d = resp if isinstance(resp, dict) else {}
    uth = resp_d.get("uth") if isinstance(resp_d.get("uth"), dict) else {}
    uth_cost = uth.get("cost_microusd")
    cost = r.get("cost_microusd")
    if cost is None:
        cost = resp_d.get("cost_microusd")
    if cost is None and isinstance(uth_cost, dict):
        cost = uth_cost.get("total")
    elif cost is None and isinstance(uth_cost, (int, float)):
        cost = uth_cost
    model = r.get("model") or req_d.get("model") or resp_d.get("model")
    latency = r.get("latency_ms") if r.get("latency_ms") is not None else resp_d.get("latency_ms")
    return {
        "key": r["key"],
        "kind": r.get("kind"),
        "model": model,
        "cost_microusd": cost,
        "latency_ms": latency,
        "request": _preview_json(req),
        "response": _preview_json(resp),
        "response_preview": json.dumps(resp, default=str)[:CASSETTE_PREVIEW_MAX],
    }


def _enrich_graph(spec: WorkflowSpec, graph: dict[str, Any]) -> dict[str, Any]:
    """Attach full node parameter values (`task`, `rules`, `examples`, `config`, `params`, `requires_grad`, `role`)
    onto each `to_io_graph` node so Studio can inspect prompts, rules, and examples without stripping them."""
    by_path = {n.path: n for n in spec.nodes}
    nodes = []
    for node in graph["nodes"]:
        sn = by_path.get(node["path"])
        if sn is None:
            nodes.append(node)
            continue
        params = {
            k: {"value": p.get("value"), "kind": p.get("kind"), "requires_grad": bool(p.get("requires_grad"))}
            for k, p in sn.params.items()
        }
        val = lambda k: (sn.params.get(k) or {}).get("value")  # noqa: E731
        nodes.append({
            **node,
            "role": sn.attrs.get("role"),
            "task": val("task"),
            "rules": val("rules"),
            "examples": val("examples"),
            "config": val("config") if val("config") is not None else sn.attrs.get("config"),
            "requires_grad": [k for k, p in sn.params.items() if p.get("requires_grad")],
            "params": params,
        })
    return {**graph, "nodes": nodes}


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


def _row(line: str) -> dict[str, Any] | None:
    """One cassette row, or None when malformed (skipped by the listing)."""
    try:
        row = json.loads(line)
    except ValueError:
        return None
    return row if isinstance(row, dict) and "key" in row else None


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


class _LocalOnly:
    """Studio's ASGI guard, on every route: a Host naming none of `hosts` (port ignored) is a 400 (DNS rebinding); a
    POST whose Content-Type is not `application/json` is a 415 (a cross-site page sends text/plain, form or untyped
    bodies without a CORS preflight). Both as `ErrorResponse`s."""

    def __init__(self, app: Any, hosts: set[str]) -> None:
        self.app, self.hosts = app, hosts

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            try:
                host = urlsplit(f"//{headers.get('host', '')}").hostname
            except ValueError:  # a malformed IPv6 literal
                host = None
            if host not in self.hosts:
                return await _error(400, "invalid Host header")(scope, receive, send)
            if scope["method"] == "POST" and headers.get("content-type", "").partition(";")[0].strip().lower() != "application/json":
                return await _error(415, "POST bodies must be application/json")(scope, receive, send)
        await self.app(scope, receive, send)


class _Bounded(APIRoute):
    """Studio routes: a POST body is read once, bounded as on the service routes (`read_capped`: 413 beyond)."""

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def route(request: Request) -> Response:
            if request.method == "POST" and (cap := await read_capped(request)):
                return JSONResponse({"detail": f"request body exceeds {cap} bytes"}, 413)
            return await handler(request)

        return route


def create_app(data_dir: str | Path | None = None, *, studio: bool = True, hosts: Iterable[str] = (), include_health: bool = True,
               require_positive_budget: bool = False) -> FastAPI:  # fmt: skip
    """Studio (`/api/*` + SPA) over the Foundry service (`/workflows/v1`, `/healthz`, `/readyz`). Studio is a local
    developer tool: `/api/*` lists every tenant's runs and serves any trace; it answers only `LOCAL_HOSTS`, `hosts`
    (the bound host) and `OPERAD_STUDIO_HOSTS`, and only JSON POSTs (`_LocalOnly`). Foundry deploys `studio=False`
    (`operad-dashboard --service-only`): the service routes alone, where runs are tenant + caller-scope owned, with
    no Host / Content-Type rule (Foundry fronts it). Studio's `/api/*` is a developer view of every registry namespace
    (it imports and publishes to the shared one); `/workflows/v1` sees only the request tenant's and the shared one.
    `include_health` / `require_positive_budget`: as `workflows_router`. Shutdown (lifespan) drains: in-flight run / job
    tasks are cancelled and awaited, then pending OTLP exports (`Store.drain`, <= `DRAIN_S`), a run still live is
    persisted `cancelled`, and the pooled HTTP clients close."""
    store = Store(data_dir or os.environ.get("OPERAD_DATA_DIR", ".operad-studio"))

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await store.drain()
        await _http.aclose_all()

    app = FastAPI(title="operad studio" if studio else "operad workflows", lifespan=lifespan)
    app.state.store = store
    app.include_router(workflows_router(store, include_health=include_health, require_positive_budget=require_positive_budget))  # Foundry `/workflows/v1` + `/healthz` `/readyz`, before the SPA catch-all
    add_error_handler(app)  # their unmatched 404 / 405: ErrorResponse too
    if not studio:
        return app
    allowed = {*LOCAL_HOSTS, *hosts, *os.environ.get(HOSTS_ENV, "").split(",")}
    app.add_middleware(_LocalOnly, hosts={h.strip().strip("[]").lower() for h in allowed} - {""})
    app.router.route_class = _Bounded  # the Studio routes below

    @app.exception_handler(ValueError)  # unsafe names/digests, forged spec_digest, invalid ingested output / run input
    @app.exception_handler(BuildError)  # a stored spec that no longer loads (moved/removed import path)
    async def invalid(_: Request, exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=422)

    @app.exception_handler(ApiError)  # e.g. 409 erasure fence / concurrent resume on Studio routes
    async def api_err(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse({"detail": exc.args[1]}, status_code=exc.args[0])

    def tapes(name: str = "") -> Path:
        return _under("OPERAD_CASSETTE_DIR", str(store.root / "cassettes"), name)

    def spec_of(digest: str) -> WorkflowSpec:
        return _get(lambda: store.find(digest), "workflow")[2]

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
        _, wf_name, spec = _get(lambda: store.find(digest), "workflow")
        graph = _enrich_graph(spec, to_io_graph(spec))
        input_schema = spec.types[spec.nodes[0].input_type].json_schema if spec.nodes else {}
        return {
            "name": wf_name,
            "spec": spec.model_dump(mode="json"),
            "graph": graph,
            "mermaid": to_mermaid(spec),
            "input_schema": input_schema,
        }

    @app.get("/api/workflows/{digest}/bundle")
    def export_bundle(digest: str) -> Response:
        _, name, spec = _get(lambda: store.find(digest), "workflow")
        body = WorkflowBundle.stamped(spec, name=name).model_dump_json(indent=2)
        file = f"{name}-{spec.spec_digest[:12]}.json"  # RFC 6266/5987: ASCII fallback + UTF-8 `filename*`
        ascii_file = re.sub(r"[^\w.-]", "_", file, flags=re.ASCII)
        disposition = f"attachment; filename=\"{ascii_file}\"; filename*=UTF-8''{quote(file)}"
        return Response(body, media_type="application/json", headers={"Content-Disposition": disposition})

    @app.post("/api/workflows/import")
    async def import_bundle(request: Request, name: str | None = None) -> dict[str, Any]:
        """A `WorkflowBundle` body (<= `IMPORT_MAX_BYTES`), into the shared namespace. Without `?name=`, its metadata
        name (when registry-safe) or `default_name` names it, and a name that already holds other workflows is a 409."""
        bundle = WorkflowBundle.model_validate_json(await request.body())  # ValidationError is a ValueError: 422
        try:  # ValueError (422): schema_drift, untrusted/unloadable imports, an unsafe name
            name, digest = await run_in_threadpool(store.import_bundle, bundle, name)
        except FileExistsError as e:
            raise HTTPException(409, str(e)) from None
        return {"name": name, "digest": digest}

    @app.post("/api/workflows/from_intent")
    async def build_from_intent(body: IntentBody, request: Request) -> dict[str, Any]:
        async with run_context(tenant=_tenant(request)):
            module = await intent.from_intent(body.goal, knowledge=body.knowledge)
        spec = module.to_spec()
        name = body.name or default_name(spec)
        return {"name": name, "digest": store.publish(name, spec), "graph": to_io_graph(spec)}

    @app.post("/api/workflows")
    def publish(body: PublishBody) -> dict[str, Any]:
        return {"name": body.name, "digest": store.publish(body.name, body.spec)}

    @app.post("/api/workflows/{name}/promote")
    def promote(name: str, body: PromoteBody) -> dict[str, Any]:
        return {"name": name, "digest": _get(lambda: store.registry.promote(name, body.ref, body.to), "workflow ref")}

    # -- runs ---------------------------------------------------------------------------------
    async def new_run(digest: str, body: RunBody, request: Request) -> tuple[str, Any]:
        cassette = {"path": str(tapes(body.cassette.path)), "mode": body.cassette.mode} if body.cassette else None
        try:
            return await store.new_run(digest, body.input, body.max_cost_microusd, cassette, _tenant(request))
        except KeyError:
            raise HTTPException(404, "unknown workflow") from None

    @app.post("/api/workflows/{digest}/runs", status_code=202)
    async def start_run(digest: str, body: RunBody, request: Request) -> dict[str, str]:
        run_id, execute = await new_run(digest, body, request)
        store.spawn(execute, name=run_id)
        return {"run_id": run_id}

    @app.post("/api/workflows/{digest}/invoke")
    async def invoke(digest: str, body: RunBody, request: Request) -> JSONResponse:
        """Synchronous run (persisted like `/runs`): the WorkflowOutput JSON. 404 unknown digest, 422 an input the
        workflow rejects / bad tenant header / unloadable spec (no run). A failed run answers `{detail, run_id}`:
        402 budget, 502 Gateways/Knowledge (`OutputTruncated` too), else 500. A client disconnect never cancels the
        run (shielded task): it completes, persisted, and its spend is not repeated."""
        run_id, execute = await new_run(digest, body, request)
        summary, out, error = await asyncio.shield(store.spawn(execute, name=run_id))
        headers = {"X-Uth-Cost-Microusd": str(summary["cost_microusd"]), "X-Operad-Run-Id": run_id}
        if error is not None:
            return JSONResponse({"detail": summary["error"], "run_id": run_id}, run_status(error), headers=headers)
        return JSONResponse(jsonable(out), headers=headers)  # NaN / inf -> null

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

    @app.post("/api/runs/{run_id}/rating")
    def rate_run(run_id: str, body: RatingBody) -> dict[str, Any]:
        return _get(lambda: store.rate_run(run_id, body.score, body.note, body.tags), "run")

    @app.get("/api/runs/{run_id}/rating")
    def get_rating(run_id: str) -> dict[str, Any]:
        row = _get(lambda: store.rating(run_id), "run")
        return row or {"run_id": run_id, "score": None, "note": "", "tags": [], "created_at": None}

    @app.get("/api/blobs/{sha256}")
    def get_blob(sha256: str) -> Response:
        data, media_type = _get(lambda: store.get_blob(sha256), "blob")
        return Response(data, media_type=media_type, headers={"Cache-Control": "public, max-age=31536000, immutable"})

    # -- blame / repair / fit (operad.optim + operad.train over stored runs; see optimize.py) ---
    def tenant_of(docs: Iterable[dict[str, Any]]) -> str | None:
        """The one tenant of the stored runs a job re-executes (400 when they span several)."""
        tenants = {d["summary"].get("tenant") for d in docs}
        if len(tenants) > 1:
            raise HTTPException(400, f"runs span tenants {sorted(map(str, tenants))}: one job runs as one tenant")
        return next(iter(tenants), None)

    def ungated(digest: str, alias: str) -> tuple[optimize.Publish, WorkflowSpec, str]:
        """(publisher to `alias` under its name and namespace, spec, name) of a workflow a repair / fit job may
        re-execute: a gated one (its runs pause) is a 400."""
        registry, name, spec = _get(lambda: store.find(digest), "workflow")
        if execution_envelope(spec).has_checkpoints:
            raise HTTPException(400, "gated workflows cannot be fit/repaired: an ApprovalGate pauses their runs")
        return (lambda wf: registry.publish(name, wf.to_spec(), alias=alias)), spec, name

    def start_job(kind: str, work: Callable[[optimize.Emit], Any], meta: dict[str, Any] | None = None) -> dict[str, str]:
        """At most one running job per kind: a second one is a 409 (poll the running job, then retry)."""
        if any(j["kind"] == kind and j["status"] == "running" for j in store.jobs.values()):
            raise HTTPException(409, f"a {kind} job is already running")
        return {"job_id": store.start_job(kind, work, meta=meta)}

    @app.post("/api/runs/{run_id}/blame")
    async def blame(run_id: str, body: RepairBody | None = None) -> dict[str, Any]:
        body = body or RepairBody()
        doc, out = output_of(run_id)
        return await _as_tenant(doc["summary"].get("tenant"), optimize.blame(optimize.sample(run_id, doc, out, body.expected), out, body))

    def _start_repair(run_id: str, body: RepairBody, digest_override: str | None = None) -> dict[str, str]:
        doc, out = output_of(run_id)
        digest = digest_override or doc["spec_digest"]
        publish, spec, wf_name = ungated(digest, "repair")
        runs = {r: output_of(r) for r in body.canary_run_ids}
        s, canary = optimize.sample(run_id, doc, out, body.expected), optimize.samples(body.canary_run_ids, runs.__getitem__, {})
        tenant = tenant_of([doc, *(d for d, _ in runs.values())])
        meta = {"digest": digest, "workflow_name": wf_name, "run_id": run_id}
        return start_job("repair", lambda emit: _as_tenant(tenant, optimize.repair_job(
            from_spec(spec), s, canary, body, emit, publish, before_output=out)), meta=meta)

    @app.post("/api/runs/{run_id}/repair", status_code=202)
    async def repair(run_id: str, body: RepairBody | None = None) -> dict[str, str]:
        return _start_repair(run_id, body or RepairBody())

    @app.post("/api/workflows/{digest}/repair", status_code=202)
    async def repair_workflow(digest: str, body: RepairBody) -> dict[str, str]:
        if not body.run_id:
            raise HTTPException(400, "repair needs run_id of a stored run")
        return _start_repair(body.run_id, body, digest_override=digest)

    @app.post("/api/workflows/{digest}/draft_rubric")
    async def draft_rubric_route(digest: str, body: DraftRubricBody) -> dict[str, str]:
        spec = spec_of(digest)
        runs = {r: output_of(r) for r in body.run_ids}
        samples_ = optimize.samples(body.run_ids, runs.__getitem__, body.expected)
        tenant = tenant_of(d for d, _ in runs.values())
        rubric = await _as_tenant(tenant, optimize.draft_rubric(from_spec(spec), samples_))
        return {"rubric": rubric}

    @app.post("/api/workflows/{digest}/fit", status_code=202)
    async def fit(digest: str, body: FitBody) -> dict[str, str]:
        publish, spec, wf_name = ungated(digest, "fit")
        if not body.train_run_ids or not body.val_run_ids:
            raise HTTPException(400, "fit needs train_run_ids and val_run_ids: stored runs whose inputs become Samples")
        if both := sorted(set(body.train_run_ids) & set(body.val_run_ids)):
            raise HTTPException(400, f"runs in both train and val: {both}")
        runs = {r: output_of(r) for r in (*body.train_run_ids, *body.val_run_ids)}
        train, val = (optimize.samples(ids, runs.__getitem__, body.expected) for ids in (body.train_run_ids, body.val_run_ids))
        tenant = tenant_of(d for d, _ in runs.values())
        meta = {"digest": digest, "workflow_name": wf_name, "mode": body.mode, "steps": body.steps}
        return start_job("fit", lambda emit: _as_tenant(tenant, optimize.fit_job(
            from_spec(spec), train, val, body, emit, publish)), meta=meta)

    @app.get("/api/jobs")
    def list_jobs(kind: Literal["fit", "repair"] | None = None, limit: int = 100) -> list[dict[str, Any]]:
        return store.list_jobs(kind=kind, limit=limit)

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str) -> dict[str, Any]:
        return _get(lambda: store.job(job_id), "job")

    @app.get("/api/jobs/{job_id}/events")
    def job_events(job_id: str) -> StreamingResponse:
        """Job events as they happen (`node_end` per evaluated invocation, `optim` progress), then `job_end`."""
        _get(lambda: store.job(job_id), "job")
        return _sse(store.job_events(job_id))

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
        return [_cassette_entry(r) for r in rows if r]

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "ok": True,
            "version": version("operad"),
            "gateways_url": os.environ.get("GATEWAYS_AI_URL") or gateways.GATEWAY_URL,
            "knowledge_url": _knowledge_url(),
        }

    # -- SPA (built by `pnpm build` into frontend/dist) ---------------------------------------
    @app.get("/{path:path}", include_in_schema=False)
    def spa(path: str) -> FileResponse:
        root = DIST.resolve()
        api = path.startswith(("api/", "workflows/v1/")) or path in ("workflows/v1", "healthz", "readyz")  # no SPA deep link
        if api or not (root / "index.html").is_file():
            raise HTTPException(404)
        file = (root / path).resolve()
        return FileResponse(file if path and file.is_file() and file.is_relative_to(root) else root / "index.html")

    return app
