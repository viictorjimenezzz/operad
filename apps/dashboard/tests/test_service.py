"""Offline Foundry `/workflows/v1` contract on the Studio app: health, idempotency, invoke, resumable SSE, errors."""

from __future__ import annotations

import json

import httpx
import pytest
from operad_dashboard.app import create_app
from pydantic import BaseModel

from operad import Agent
from operad.core.build import coerce
from operad.ir.spec import WorkflowBundle, allow_imports
from operad.ir.views import execution_envelope
from operad.runtime.context import current_context

allow_imports(__name__)
V1 = "/workflows/v1"


class Q(BaseModel):
    text: str


class Who(Agent):  # FakeLeaf-style: answers with the run's identity; a 0 cap trips the budget check
    input, output = Q, Q

    async def forward(self, x: Q) -> Q:
        ctx = current_context()
        ctx.budget.check()
        return coerce(self.output, {"text": f"{ctx.tenant}|{ctx.caller_scope}|{ctx.caller}|{ctx.traceparent}"})


@pytest.fixture
async def app(tmp_path):
    app = create_app(tmp_path / "data")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        app.state.client = c
        yield app


class Num(BaseModel):
    x: float


class Nan(Agent):
    input, output = Q, Num

    async def forward(self, x: Q) -> Num:
        return Num(x=float("nan"))


async def imported(c, agent: Agent) -> str:
    return (await c.post(f"{V1}/import", json=WorkflowBundle(spec=agent.to_spec()).model_dump(mode="json"))).json()["digest"]


def frames(sse: str) -> list[tuple[int, str]]:
    return [(int(b.split("\n")[0][4:]), b.split("\n")[1][7:]) for b in sse.strip().split("\n\n") if b.startswith("id:")]


async def test_health_readiness_and_studio_api_untouched(app, monkeypatch):
    c = app.state.client
    assert (await c.get("/healthz")).json() == {"status": "ok"} and (await c.get("/readyz")).json() == {"status": "ready"}
    monkeypatch.setattr(app.state.store, "ready", lambda: False)
    r = await c.get("/readyz")
    assert r.status_code == 503 and r.json()["code"] == "upstream_unavailable"
    assert (await c.get("/api/health")).json()["ok"] and (await c.get("/api/runs/nope")).json() == {"detail": "unknown run"}
    with pytest.raises(ValueError):
        app.state.store._run_path("..")


async def test_import_is_idempotent_per_key(app, monkeypatch):
    c, store, calls = app.state.client, app.state.store, []
    real = store.import_bundle
    monkeypatch.setattr(store, "import_bundle", lambda *a: calls.append(a) or real(*a))
    bundle = WorkflowBundle(spec=Who().to_spec()).model_dump(mode="json")
    first, again = [await c.post(f"{V1}/import", json=bundle, headers={"Idempotency-Key": "k"}) for _ in range(2)]
    assert first.status_code == again.status_code == 200 and first.json() == again.json() and len(calls) == 1
    r = await c.post(f"{V1}/import?name=other", json=bundle, headers={"Idempotency-Key": "k"})
    assert r.status_code == 409 and r.json()["code"] == "conflict" and len(calls) == 1
    assert [w["digest"] for w in (await c.get(V1)).json()] == [first.json()["digest"]]
    envelope = execution_envelope(Who().to_spec()).model_dump(mode="json")
    assert first.json()["envelope"] == (await c.get(V1)).json()[0]["envelope"] == envelope and envelope["max_llm_calls"] == 1
    store._specs.clear()  # a spec the envelope cannot bound: that row has no envelope, the listing never 500s
    monkeypatch.setattr("operad_dashboard.store.execution_envelope", lambda spec: 1 / 0)
    assert [w["envelope"] for w in (await c.get(V1)).json()] == [None]


async def test_idempotent_replays_are_fresh_responses_under_gzip(app):
    from fastapi import FastAPI
    from fastapi.middleware.gzip import GZipMiddleware

    from operad.platform.service import workflows_router

    gz = FastAPI()
    gz.add_middleware(GZipMiddleware, minimum_size=1)  # rewrites the headers of the Response it sends
    gz.include_router(workflows_router(app.state.store))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gz), base_url="http://t") as c:
        digest = await imported(c, Who())
        rs = [await c.post(f"{V1}/{digest}/invoke", json={"input": {"text": "hi"}}, headers={"Idempotency-Key": "z"})
              for _ in range(3)]  # fmt: skip
    assert {r.headers["content-encoding"] for r in rs} == {"gzip"} and rs[0].json() == rs[1].json() == rs[2].json()


async def test_invoke_sync_async_run_get_and_resumable_sse(app):
    c = app.state.client
    digest = (await c.post(f"{V1}/import", json=WorkflowBundle(spec=Who().to_spec()).model_dump(mode="json"))).json()["digest"]
    who = {"X-Uthereal-Tenant": "t-a", "X-Uthereal-Caller-Scope": "cortex", "x-uthereal-caller": "u1",
           "traceparent": "00-" + "a" * 32 + "-" + "b" * 16 + "-01", "Idempotency-Key": "i1"}  # fmt: skip
    r = await c.post(f"{V1}/{digest}/invoke", json={"input": {"text": "hi"}}, headers=who)
    body = r.json()
    assert r.status_code == 200 and set(body) >= {"run_id", "digest", "output", "citations", "tables", "cost_microusd", "duration_ms"}
    assert body["output"] == {"text": f"t-a|cortex|u1|{who['traceparent']}"} and body["digest"] == digest
    assert r.headers["x-uth-cost-microusd"] == "0" and r.headers["x-operad-run-id"] == body["run_id"]
    again = await c.post(f"{V1}/{digest}/invoke", json={"input": {"text": "hi"}}, headers=who)
    assert again.json()["run_id"] == body["run_id"] and len((await c.get("/api/runs")).json()) == 1

    r = await c.post(f"{V1}/{digest}/invoke", json={"input": {"text": "x"}}, headers={"Prefer": "respond-async"})
    run_id = r.json()["run_id"]
    assert r.status_code == 202 and r.headers["location"] == f"{V1}/runs/{run_id}"
    stream = f"{V1}/runs/{run_id}/events/stream"
    full = await c.get(stream)
    seqs = frames(full.text)
    assert full.headers["cache-control"] == "no-store" and full.headers["x-accel-buffering"] == "no"
    assert [s for s, _ in seqs] == list(range(1, len(seqs) + 1)) and seqs[-1][1] == "run_end" and len(seqs) == 3
    assert frames((await c.get(stream, headers={"Last-Event-ID": "1"})).text) == seqs[1:]
    assert frames((await c.get(f"{stream}?after=2")).text) == seqs[2:]
    got = await c.get(r.headers["location"])
    assert got.json()["status"] == "ok" and got.headers["x-uth-cost-microusd"] == "0"
    assert (await c.get(f"{V1}/runs/{run_id}/otel")).json()["resourceSpans"]
    assert (await c.get(stream, headers={"Last-Event-ID": "3"})).status_code == 204  # finished: no reconnect loop
    app.state.store._events.pop(run_id)  # log evicted: run_end rebuilt with its own seq, never after + 1
    assert frames((await c.get(f"{stream}?after=1")).text) == [(3, "run_end")]
    assert (await c.get(f"{stream}?after=3")).status_code == 204


async def test_nan_output_and_post_run_failures_never_rerun(app, monkeypatch):
    from operad.platform import service

    c = app.state.client
    nan = await imported(c, Nan())
    r = await c.post(f"{V1}/{nan}/invoke", json={"input": {"text": "x"}})
    assert r.status_code == 200 and r.json()["output"] == {"x": None}
    assert (await c.get(f"{V1}/runs/{r.json()['run_id']}")).json()["output"] == {"x": None}
    monkeypatch.setattr(service, "_result", lambda *a: (_ for _ in ()).throw(ValueError("late")))  # after the run
    key = {"Idempotency-Key": "late"}
    first, again = [await c.post(f"{V1}/{nan}/invoke", json={"input": {"text": "x"}}, headers=key) for _ in range(2)]
    assert first.status_code == again.status_code == 500 and first.json() == again.json()
    assert first.json()["code"] == "internal_error" and len((await c.get("/api/runs")).json()) == 2  # never re-run


async def test_errors_are_closed_error_responses(app):
    c = app.state.client
    digest = (await c.post(f"{V1}/import", json=WorkflowBundle(spec=Who().to_spec()).model_dump(mode="json"))).json()["digest"]
    cases = [(c.get(f"{V1}/runs/nope"), 404, "not_found"), (c.post(f"{V1}/{'0' * 64}/invoke", json={}), 404, "not_found"),
             (c.post(f"{V1}/{digest}/invoke", json={"input": []}), 422, "invalid_request"),
             (c.post(f"{V1}/{digest}/invoke", json={"input": {"txt": 1}}), 422, "invalid_request"),
             (c.post(f"{V1}/{digest}/invoke", json={"input": {"text": "x"}}, headers={"tracestate": "a" * 513}), 422, "invalid_request"),
             (c.post(f"{V1}/{digest}/invoke", json={"input": {"text": "x"}}, headers={"x-uthereal-caller": "\xc3\xa9".encode("latin-1")}), 422, "invalid_request"),
             (c.post(f"{V1}/import", content=b" " * (5 * 1024 * 1024 + 1)), 413, "invalid_request"),
             (c.get(f"{V1}/nope/deeper"), 404, "not_found"), (c.delete(f"{V1}/runs/x"), 405, "invalid_request"),
             (c.post("/healthz"), 405, "invalid_request"),
             (c.post(f"{V1}/{digest}/invoke", json={"input": {"text": "x"}, "max_cost_microusd": 0}), 402, "budget_exceeded")]  # fmt: skip
    for req, status, code in cases:
        r = await req
        assert (r.status_code, r.json()["code"]) == (status, code) and set(r.json()) == {"code", "message", "details"}
    assert r.json()["details"]["run_id"] == r.headers["x-operad-run-id"]
    assert (await c.post("/api/workflows/x/invoke", json={"input": []})).json().keys() == {"detail"}  # Studio: FastAPI's 422


def test_openapi_is_deterministic(tmp_path):
    from operad.cli import main

    outs = [tmp_path / "a.json", tmp_path / "b.json"]
    assert all(main(["openapi", "--out", str(p)]) == 0 for p in outs) and outs[0].read_bytes() == outs[1].read_bytes()
    doc = json.loads(outs[0].read_text())
    ops = {(m, p): o["operationId"] for p, ms in doc["paths"].items() for m, o in ms.items()}
    assert doc["openapi"].startswith("3.1") and len([p for _, p in ops if p.startswith(V1)]) == 6
    assert all(v.startswith("workflows_") for v in ops.values()) and ops[("post", f"{V1}/{{digest}}/invoke")] == "workflows_runs_invoke"
    params = {p["name"] for p in doc["paths"][f"{V1}/{{digest}}/invoke"]["post"]["parameters"] if p["in"] == "header"}
    assert params == {"Idempotency-Key", "X-Uthereal-Tenant", "X-Uthereal-Caller-Scope", "x-uthereal-caller", "traceparent",
                      "tracestate", "Prefer"}  # fmt: skip
    assert doc["paths"][f"{V1}/runs/{{run_id}}/events/stream"]["get"]["parameters"][-1]["name"] == "Last-Event-ID"
    ref = {"$ref": "#/components/schemas/Envelope"}
    assert doc["components"]["schemas"]["Imported"]["properties"]["envelope"] == ref
    assert doc["components"]["schemas"]["WorkflowInfo"]["properties"]["envelope"] == {"anyOf": [ref, {"type": "null"}]}  # a row it failed on
    assert doc["components"]["schemas"]["Envelope"]["properties"]["max_llm_calls"]["type"] == "integer"
