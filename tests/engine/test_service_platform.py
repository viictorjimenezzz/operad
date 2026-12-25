"""Foundry Cloud multi-replica service seams, WorkflowClient extensions, configure_transport, and OTEL_SERVICE_NAME."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import BaseModel

from operad.core.module import WorkflowOutput
from operad.ir.spec import WorkflowBundle, from_spec
from operad.platform import WorkflowClient, configure_transport
from operad.platform._http import aclose_all, pooled
from operad.platform.foundry import PredictNode
from operad.platform.service import openapi, workflows_router
from operad.runtime.trace import TraceFrame, WorkflowTrace
from tests.engine.conftest import FakeLeaf


class Q(BaseModel):
    text: str


class A(BaseModel):
    text: str


class Echo(FakeLeaf):
    input, output = Q, A
    task = "Echo."

    async def forward(self, x: Q) -> A:
        return A(text=x.text.upper())


class FakeStore:
    """In-memory WorkflowStore exercising all optional multi-replica hooks."""

    def __init__(self, *, with_hooks: bool = True) -> None:
        self.bundles: dict[tuple[str | None, str], tuple[str, WorkflowBundle]] = {}
        self.runs_data: dict[str, dict[str, Any]] = {}
        self.erasures_data: dict[str, dict[str, Any]] = {}
        self.idem: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        self.erasing_tenants: set[str] = set()
        self.last_cassette: dict[str, Any] | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self.erase_gate: asyncio.Event | None = None
        if not with_hooks:
            for attr in ("get_idempotency", "set_idempotency", "is_erasing", "list_runs", "cancel_run", "get_workflow"):
                setattr(self, attr, None)

    def ready(self) -> bool:
        return True

    def workflows(self, tenant: str | None) -> list[dict[str, Any]]:
        rows = []
        for (t, d), (name, b) in self.bundles.items():
            if t in (tenant, None):
                rows.append({"name": name, "digest": d, "envelope": None, "aliases": {},
                             "root": b.spec.root, "nodes": len(b.spec.nodes), "created_at": 1.0})
        return rows

    def get_workflow(self, digest: str, tenant: str | None = None) -> dict[str, Any]:
        for t in (tenant, None):
            if (hit := self.bundles.get((t, digest))) is not None:
                name, b = hit
                return {"name": name, "digest": digest, "spec": b.spec.model_dump(mode="json")}
        raise KeyError(digest)

    def import_bundle(self, bundle: WorkflowBundle, name: str | None, tenant: str | None) -> tuple[str, str]:
        d = bundle.spec.spec_digest or bundle.spec.compute_digest()
        n = name or f"wf_{d[:8]}"
        self.bundles[(tenant, d)] = (n, bundle)
        return n, d

    async def new_run(
        self, digest: str, x: dict[str, Any], cap: int | None, cassette: dict[str, Any] | None, tenant: str | None,
        run_id: str | None = None, *, namespace: Any = ..., **context: Any,
    ):
        self.last_cassette = cassette
        hit = self.bundles.get((namespace, digest)) or self.bundles.get((None, digest))
        if hit is None:
            raise KeyError(digest)
        _, bundle = hit
        wf = from_spec(bundle.spec)
        rid = run_id or f"run-{len(self.runs_data) + 1}"
        summary = {"run_id": rid, "digest": digest, "status": "running", "cost_microusd": 0,
                   "replayed_cost_microusd": 0, "latency_ms": 1.0, "error": None,
                   "tenant": tenant, "caller_scope": context.get("caller_scope")}
        self.runs_data[rid] = {"summary": summary, "output": None, "input": x}

        async def execute():
            out: WorkflowOutput = await wf.invoke(x)
            summary["status"] = "ok"
            self.runs_data[rid]["output"] = out.model_dump(mode="json")
            return summary, out, None

        return rid, execute()

    def spawn(self, coro, *, name=None):
        t = asyncio.create_task(coro, name=name)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return t

    def run(self, run_id: str) -> dict[str, Any]:
        return self.runs_data[run_id]

    def runs(self) -> list[dict[str, Any]]:
        return [d["summary"] for d in self.runs_data.values()]

    def list_runs(self, tenant: str | None = None, caller_scope: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        return [d["summary"] for d in self.runs_data.values()
                if d["summary"].get("tenant") == tenant and d["summary"].get("caller_scope") == caller_scope][:limit]

    def cancel_run(self, run_id: str, tenant: str | None, caller_scope: str | None = None) -> dict[str, Any] | None:
        doc = self.runs_data.get(run_id)
        if doc is None or (doc["summary"].get("tenant"), doc["summary"].get("caller_scope")) != (tenant, caller_scope):
            return None
        doc["summary"]["status"] = "cancelled"
        return dict(doc["summary"])

    def get_idempotency(self, key: tuple[str, str, str, str]) -> dict[str, Any] | None:
        return self.idem.get(key)

    def set_idempotency(self, key: tuple[str, str, str, str], val: dict[str, Any]) -> None:
        self.idem[key] = val

    def is_erasing(self, tenant: str) -> bool:
        return tenant in self.erasing_tenants

    async def erase(self, tenant: str) -> dict[str, Any]:
        if self.erase_gate is not None:
            await self.erase_gate.wait()
        eid = f"er-{len(self.erasures_data) + 1}"
        rec = {"erasure_id": eid, "tenant": tenant, "status": "completed", "deleted_runs": 0,
               "deleted_workflows": 0, "completed_at": datetime.now(UTC).isoformat()}
        self.erasures_data[eid] = rec
        return rec

    def erasure(self, erasure_id: str) -> dict[str, Any]:
        return self.erasures_data[erasure_id]

    async def events(self, run_id: str, after: int = 0):
        if False:
            yield {}


def _app(store: Any) -> FastAPI:
    app = FastAPI()
    app.include_router(workflows_router(store))
    return app


def test_openapi_declares_new_operation_ids():
    doc = openapi()
    ops = {(m, p): o["operationId"] for p, ms in doc["paths"].items() for m, o in ms.items()}
    assert ops[("get", "/workflows/v1/runs")] == "workflows_runs_list"
    assert ops[("post", "/workflows/v1/runs/{run_id}/cancel")] == "workflows_runs_cancel"
    assert ops[("get", "/workflows/v1/{digest}")] == "workflows_get"
    assert ops[("post", "/workflows/v1/from_intent")] == "workflows_from_intent"
    invoke_props = doc["components"]["schemas"]["InvokeBody"]["properties"]
    assert "cassette" in invoke_props and "cassette_mode" in invoke_props


async def test_service_and_client_new_routes_cassette_and_erasure_fence(monkeypatch):
    store = FakeStore()
    transport = httpx.ASGITransport(app=_app(store))
    async with WorkflowClient("http://test", transport=transport) as client:
        imp = await client.import_bundle(WorkflowBundle(spec=Echo().to_spec()), name="echo", tenant="t1")
        got = await client.get_workflow(imp.digest, tenant="t1")
        assert got["digest"] == imp.digest and got["name"] == "echo" and "spec" in got

        # Invoke with cassette kwargs forwarded to store.new_run
        res = await client.invoke(imp.digest, {"text": "hello"}, cassette="/tmp/c.jsonl",
                                  cassette_mode="record_missing", tenant="t1", caller_scope="s1")
        assert res.status == "ok" and res.output == {"text": "HELLO"}
        assert store.last_cassette == {"path": "/tmp/c.jsonl", "mode": "record_missing"}

        # List runs isolated by tenant + caller_scope
        runs = await client.list_runs(limit=10, tenant="t1", caller_scope="s1")
        assert [r["run_id"] for r in runs] == [res.run_id]
        assert await client.list_runs(tenant="t1", caller_scope="other") == []

        # Cancel run
        cancelled = await client.cancel_run(res.run_id, tenant="t1", caller_scope="s1")
        assert cancelled["status"] == "cancelled"

        # Erasure fencing via store.is_erasing -> 409 erasure_in_progress
        store.erasing_tenants.add("t1")
        with pytest.raises(Exception) as exc:
            await client.invoke(imp.digest, {"text": "blocked"}, tenant="t1")
        assert exc.value.status == 409 and exc.value.details["reason"] == "erasure_in_progress"
        store.erasing_tenants.remove("t1")

        # POST /workflows/v1/from_intent via WorkflowClient.from_intent
        async def fake_from_intent(goal, **kw):
            return Echo().build()

        monkeypatch.setattr("operad.ir.intent.from_intent", fake_from_intent)
        built = await client.from_intent("Echo text", knowledge=["db1"], name="built_echo", tenant="t1")
        assert built.name == "built_echo" and built.digest == Echo().spec_digest
        assert "nodes" in built.io_graph and built.spec["spec_digest"] == built.digest


async def test_store_backed_idempotency_across_replicas():
    store = FakeStore()
    # Two separate routers sharing the same store simulate two replicas
    app1, app2 = _app(store), _app(store)
    imp_bundle = WorkflowBundle(spec=Echo().to_spec())
    async with (
        WorkflowClient("http://r1", transport=httpx.ASGITransport(app=app1)) as r1,
        WorkflowClient("http://r2", transport=httpx.ASGITransport(app=app2)) as r2,
    ):
        imp = await r1.import_bundle(imp_bundle, name="echo", tenant="t1")
        first = await r1.invoke(imp.digest, {"text": "once"}, tenant="t1", idempotency_key="k1")
        # Replica 2 sees cached response from store.get_idempotency without creating a second run
        second = await r2.invoke(imp.digest, {"text": "once"}, tenant="t1", idempotency_key="k1")
        assert second.run_id == first.run_id and len(store.runs_data) == 1
        with pytest.raises(Exception) as conflict:
            await r2.invoke(imp.digest, {"text": "different"}, tenant="t1", idempotency_key="k1")
        assert conflict.value.status == 409


async def test_in_memory_fallbacks_when_store_lacks_optional_methods():
    store = FakeStore(with_hooks=False)
    store.erase_gate = asyncio.Event()
    app = _app(store)
    async with WorkflowClient("http://t", transport=httpx.ASGITransport(app=app)) as client:
        imp = await client.import_bundle(WorkflowBundle(spec=Echo().to_spec()), name="echo", tenant="t1")
        # Fallback get_workflow searches store.workflows()
        assert (await client.get_workflow(imp.digest, tenant="t1"))["digest"] == imp.digest
        res = await client.invoke(imp.digest, {"text": "hi"}, tenant="t1")
        # Fallback list_runs filters store.runs()
        assert [r["run_id"] for r in await client.list_runs(tenant="t1")] == [res.run_id]
        # Fallback cancel_run checks owned()
        assert (await client.cancel_run(res.run_id, tenant="t1"))["run_id"] == res.run_id
        # In-memory erasure fence rejects concurrent invoke while erase() is in-flight
        erase_task = asyncio.create_task(client.create_erasure(tenant="t1"))
        await asyncio.sleep(0.01)
        with pytest.raises(Exception) as blocked:
            await client.invoke(imp.digest, {"text": "during-erase"}, tenant="t1")
        assert blocked.value.status == 409 and blocked.value.details["reason"] == "erasure_in_progress"
        store.erase_gate.set()
        assert (await erase_task).status == "completed"


async def test_configure_transport_hooks_entra_client_for_foundry(monkeypatch):
    seen_headers: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        return httpx.Response(200, json={"predictions": [{"y": 1}], "model_version": "v1"})

    monkeypatch.setenv("FOUNDRY_URL", "http://entra.local")
    configure_transport(
        "foundry",
        lambda base: httpx.AsyncClient(base_url=base, transport=httpx.MockTransport(handler),
                                       headers={"x-entra-signed": "sig-123"}),
    )
    try:
        out = await PredictNode("ep-1").invoke({"inputs": [{"a": 1}]})
        assert out.response.predictions == [{"y": 1}]
        assert seen_headers[0]["x-entra-signed"] == "sig-123"
        # Gateways kind alias ("gateways_ai" -> "gateways") also resolves through configure_transport
        configure_transport("gateways", lambda base: httpx.AsyncClient(base_url=base, headers={"x-gw": "1"}))
        assert pooled("gateways_ai", "http://gw.local").headers["x-gw"] == "1"
    finally:
        configure_transport("foundry", None)
        configure_transport("gateways", None)
        await aclose_all()
    with pytest.raises(ValueError, match="unknown transport kind"):
        configure_transport("bogus", None)  # type: ignore[arg-type]


def test_otlp_service_name_argument_and_env(monkeypatch):
    trace = WorkflowTrace(run_id="r1", frames=[TraceFrame(node_path="a", node_kind="transform", node_class="Fn")])
    monkeypatch.delenv("OTEL_SERVICE_NAME", raising=False)
    assert trace.to_otlp()["resourceSpans"][0]["resource"]["attributes"] == [
        {"key": "service.name", "value": {"stringValue": "operad"}}
    ]
    monkeypatch.setenv("OTEL_SERVICE_NAME", "foundry-workflows-prod")
    assert trace.to_otlp()["resourceSpans"][0]["resource"]["attributes"] == [
        {"key": "service.name", "value": {"stringValue": "foundry-workflows-prod"}}
    ]
    assert trace.to_otlp(service_name="explicit-svc")["resourceSpans"][0]["resource"]["attributes"] == [
        {"key": "service.name", "value": {"stringValue": "explicit-svc"}}
    ]


def test_include_erasures_false_omits_erasure_routes():
    app = FastAPI()
    app.include_router(workflows_router(FakeStore(), include_health=False, include_erasures=False))
    paths = set(app.openapi()["paths"])
    assert "/workflows/v1/erasures" not in paths and "/workflows/v1/erasures/{erasure_id}" not in paths
    assert "/healthz" not in paths and "/readyz" not in paths
    assert "/workflows/v1/{digest}/invoke" in paths
