"""Unified Studio API (`.conductor/foundry-workflows/design/studio-api-wave2.md`) + the built SPA at `/`."""

from __future__ import annotations

import importlib
import json
import os
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from operad import WorkflowOutput, WorkflowSpec, from_spec
from operad.ir import intent, to_io_graph, to_mermaid
from operad.platform import gateways, knowledge
from operad_dashboard.evidence import evidence
from operad_dashboard.store import Store, jsonable

DIST = Path(__file__).resolve().parents[1] / "frontend" / "dist"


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


def _train(attr: str) -> Callable[..., Any]:
    """`operad.train.<attr>`, or 501 while orch-optim has not landed it on this branch."""
    try:
        return getattr(importlib.import_module("operad.train"), attr)
    except (ImportError, AttributeError):
        raise HTTPException(501, "operad.train not available") from None


def _under(env: str, default: str, name: str = "") -> Path:
    root = Path(os.environ.get(env, default)).resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root):
        raise HTTPException(404, "outside the configured directory")
    return path


def _scorecard(path: Path) -> dict[str, Any]:
    try:
        return {"scorecard": json.loads(path.read_text(encoding="utf-8"))}
    except (OSError, ValueError) as e:
        return {"scorecard": None, "error": f"{type(e).__name__}: {e}"}


def _row(line: str) -> dict[str, Any] | None:
    """One cassette row, or None when malformed (skipped by the listing)."""
    try:
        row = json.loads(line)
    except ValueError:
        return None
    return row if isinstance(row, dict) and "key" in row else None


def create_app(data_dir: str | Path | None = None) -> FastAPI:
    store = Store(data_dir or os.environ.get("OPERAD_DATA_DIR", ".operad-studio"))
    app = FastAPI(title="operad studio")
    app.state.store = store

    @app.exception_handler(ValueError)  # unsafe names/digests, forged spec_digest, invalid ingested output
    async def invalid(_: Request, exc: ValueError) -> JSONResponse:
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

    @app.post("/api/workflows/from_intent")
    async def build_from_intent(body: IntentBody) -> dict[str, Any]:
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
    @app.post("/api/workflows/{digest}/runs", status_code=202)
    async def start_run(digest: str, body: RunBody) -> dict[str, str]:
        cassette = {"path": str(tapes(body.cassette.path)), "mode": body.cassette.mode} if body.cassette else None
        return {"run_id": _get(lambda: store.start_run(digest, body.input, body.max_cost_microusd, cassette), "workflow")}

    @app.post("/api/runs")
    def ingest(body: IngestBody) -> dict[str, str]:
        return {"run_id": store.ingest(body.spec, body.output, body.name)}

    @app.get("/api/runs")
    def runs() -> list[dict[str, Any]]:
        return store.runs()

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
        frames = [f.model_dump(mode="json") for f in out.trace.frames]
        graph = to_io_graph(spec, out.trace)
        return {"run_id": run_id, "digest": spec.spec_digest, "status": s["status"], "totals": totals, "frames": frames, "graph": graph, **evidence(out)}

    @app.get("/api/runs/{run_id}/events")
    def events(run_id: str) -> StreamingResponse:
        _get(lambda: store.run(run_id), "run")

        async def sse() -> Any:
            async for ev in store.events(run_id):
                yield f"event: {ev['event']}\ndata: {json.dumps(ev['data'])}\n\n"

        return StreamingResponse(sse(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    # -- repair / fit (operad.train hooks) ----------------------------------------------------
    @app.post("/api/runs/{run_id}/blame")
    async def blame(run_id: str, body: dict[str, Any] | None = None) -> Any:
        fn = _train("blame")
        doc, out = output_of(run_id)
        spec = spec_of(doc["spec_digest"])
        return jsonable(await fn(from_spec(spec), out, **(body or {})))

    @app.post("/api/runs/{run_id}/repair", status_code=202)
    async def repair(run_id: str, body: dict[str, Any] | None = None) -> dict[str, str]:
        fn = _train("repair")
        doc, out = output_of(run_id)
        spec = spec_of(doc["spec_digest"])
        return {"job_id": store.start_job("repair", lambda on_event: fn(from_spec(spec), out, on_event=on_event, **(body or {})))}

    @app.post("/api/workflows/{digest}/fit", status_code=202)
    async def fit(digest: str, body: dict[str, Any] | None = None) -> dict[str, str]:
        fn = _train("fit")
        spec = spec_of(digest)
        return {"job_id": store.start_job("fit", lambda on_event: fn(from_spec(spec), on_event=on_event, **(body or {})))}

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str) -> dict[str, Any]:
        return _get(lambda: store.jobs[job_id], "job")

    # -- read-only libraries ------------------------------------------------------------------
    @app.get("/api/benchmarks")
    def benchmarks() -> list[dict[str, Any]]:
        root = _under("OPERAD_BENCHMARKS_DIR", "benchmarks/foundry_workflows")
        files = sorted(root.rglob("*.json")) if root.is_dir() else []
        return [{"name": str(p.relative_to(root)), **_scorecard(p)} for p in files]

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
            "knowledge_url": os.environ.get("KNOWLEDGE_QUERY_URL") or knowledge.DEFAULT_URL,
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
