"""Offline Foundry `/workflows/v1` contract on the Studio app: health, idempotency, invoke, pause / resume, resumable
SSE, errors, router flags, tenant erasure, auto OTLP export."""

from __future__ import annotations

import asyncio
import json
import sys
import threading

import httpx
import pytest
import respx
from operad_dashboard.app import create_app
from operad_dashboard.store import INDEX_MAX, SPECS_MAX, Store, _Lru
from pydantic import BaseModel

from operad import Agent
from operad.core import Configuration
from operad.core.build import Workflow, coerce
from operad.core.operators import ApprovalGate, Fn
from operad.ir.intent import WorkflowPlanSpec, compile_plan
from operad.ir.spec import WorkflowBundle, WorkflowSpec, allow_imports
from operad.ir.views import execution_envelope
from operad.platform import _http, gateways, knowledge
from operad.platform.knowledge import EvidenceSet, KnowledgeSearch
from operad.runtime.context import current_context
from operad.runtime.effects import effect
from operad.utils.errors import GatewayError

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
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c:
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
    assert (await c.get("/healthz")).json() == {"status": "ok"} and (await c.get("/readyz")).json() == {"status": "ok"}
    monkeypatch.setattr(app.state.store, "ready", lambda: False)
    r = await c.get("/readyz")
    assert r.status_code == 503 and r.json()["code"] == "upstream_unavailable"
    assert (await c.get("/api/health")).json()["ok"] and (await c.get("/api/runs/nope")).json() == {"detail": "unknown run"}
    with pytest.raises(ValueError):
        app.state.store._run_path("..")


async def test_service_only_app_serves_the_contract_without_studio(tmp_path):
    app = create_app(tmp_path / "data", studio=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get(V1)).json() == [] and (await c.get("/readyz")).json() == {"status": "ok"}
        assert [(await c.get(p)).status_code for p in ("/api/runs", "/api/health", "/")] == [404] * 3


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
    blank = await c.post(f"{V1}/import", json=bundle, headers={"Idempotency-Key": "k", "X-Uthereal-Tenant": ""})
    bad = await c.post(f"{V1}/import", json=bundle, headers={"Idempotency-Key": "k", "X-Uthereal-Tenant": "a;b"})
    assert blank.json() == first.json() and (bad.status_code, len(calls)) == (422, 1)  # "" is no tenant: the same slot
    envelope = execution_envelope(Who().to_spec()).model_dump(mode="json")
    assert first.json()["envelope"] == (await c.get(V1)).json()[0]["envelope"] == envelope and envelope["max_llm_calls"] == 2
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
    assert (await c.post(f"/api/workflows/{nan}/invoke", json={"input": {"text": "x"}})).json()["response"] == {"x": None}


async def test_errors_are_closed_error_responses(app):
    c = app.state.client
    digest = (await c.post(f"{V1}/import", json=WorkflowBundle(spec=Who().to_spec()).model_dump(mode="json"))).json()["digest"]
    cases = [(c.get(f"{V1}/runs/nope"), 404, "not_found"), (c.post(f"{V1}/{'0' * 64}/invoke", json={}), 404, "not_found"),
             (c.post(f"{V1}/{digest}/invoke", json={"input": []}), 422, "invalid_request"),
             (c.post(f"{V1}/{digest}/invoke", json={"input": {"txt": 1}}), 422, "invalid_request"),
             (c.post(f"{V1}/{digest}/invoke", json={"input": {"text": "x"}}, headers={"tracestate": "a" * 513}), 422, "invalid_request"),
             (c.post(f"{V1}/{digest}/invoke", json={"input": {"text": "x"}}, headers={"x-uthereal-caller": "\xc3\xa9".encode("latin-1")}), 422, "invalid_request"),
             (c.post(f"{V1}/import", content=b" " * (5 * 1024 * 1024 + 1), headers={"content-type": "application/json"}), 413, "payload_too_large"),
             (c.get(f"{V1}/nope/deeper"), 404, "not_found"), (c.delete(f"{V1}/runs/x"), 405, "method_not_allowed"),
             (c.post("/healthz", json={}), 405, "method_not_allowed"),
             (c.post(f"{V1}/{digest}/invoke", json={"input": {"text": "x"}, "max_cost_microusd": 0}), 402, "budget_exceeded")]  # fmt: skip
    for req, status, code in cases:
        r = await req
        assert (r.status_code, r.json()["code"]) == (status, code) and set(r.json()) <= {"code", "message", "details"}
    # Sanitized 422 validation errors never echo raw input or pydantic urls
    v422 = await c.post(f"{V1}/{digest}/invoke", json={"input": ["secret-payload-should-not-echo"]})
    assert v422.status_code == 422 and "secret-payload-should-not-echo" not in v422.text
    assert all(set(err) == {"location", "type", "message"} for err in v422.json()["details"]["errors"])
    # Oversized Idempotency-Key -> 422
    assert (await c.post(f"{V1}/{digest}/invoke", json={"input": {"text": "x"}}, headers={"Idempotency-Key": "k" * 201})).status_code == 422
    assert r.json()["details"]["run_id"] == r.headers["x-operad-run-id"]
    assert (await c.post("/api/workflows/x/invoke", json={"input": []})).json().keys() == {"detail"}  # Studio: FastAPI's 422


def exits(x: Q) -> Q:
    sys.exit(3)


async def test_specs_never_reach_the_stdlib_and_a_node_exit_is_a_run_error(app):
    c = app.state.client
    spec = Fn(exits, input=Q, output=Q).to_spec().model_dump(mode="json")
    spec["nodes"][0]["attrs"]["func"] = "operad.ir.spec:os.sys.exit"  # trusted prefix, stdlib via module globals
    spec["spec_digest"] = WorkflowSpec.model_validate(spec).compute_digest()
    r = await c.post(f"{V1}/import", json={"spec": spec})
    assert r.status_code == 422 and "invalid_spec" in r.json()["message"]
    r = await c.post(f"{V1}/{await imported(c, Fn(exits, input=Q, output=Q))}/invoke", json={"input": {"text": "x"}})
    assert r.status_code == 500 and "SystemExit" in r.json()["message"]
    assert (await c.get(f"{V1}/runs/{r.json()['details']['run_id']}")).json()["status"] == "error"
    assert (await c.get("/healthz")).json() == {"status": "ok"}  # the loop (and the server) still serve


async def test_new_run_loads_off_the_event_loop(app, monkeypatch):
    c, store, release = app.state.client, app.state.store, threading.Event()
    digest, find = await imported(c, Who()), store.find
    monkeypatch.setattr(store, "find", lambda *a: release.wait(5) and find(*a))  # a slow registry scan
    run = asyncio.ensure_future(c.post(f"{V1}/{digest}/invoke", json={"input": {"text": "x"}}))
    assert (await c.get("/healthz")).status_code == 200 and not run.done()  # served while the scan blocks
    release.set()
    assert (await run).status_code == 200


WRITES: list[str] = []
GW, KN, REL = "http://gw.test", "http://kn.test", {"revision": "r1", "source_snapshot_sha256": "s1"}
HEAD = {"scope": {"publication": {"database_id": "d1", "publication_id": "p1", "release": REL}}}
HITS = {**REL, "objects": [{"reference": {"model": "m.Claim", "identity": {"id_datasource": "ds", "id": f"o{i}"}},
                            "content": f"Clause {i}: notice is 30 days."} for i in (0, 1)]}  # fmt: skip
DRAFT = {"output": [{"type": "message", "content": [{"type": "output_text", "text": '{"text":"draft [C1]"}'}]}],
         "usage": {"input_tokens": 10, "output_tokens": 5}, "uth": {"cost_microusd": {"total": 7}}}  # fmt: skip


class Ask(BaseModel):
    question: str


class Note(BaseModel):
    text: str


def _write(n: Note) -> Note:
    WRITES.append(n.text)
    return Note(text=n.text.upper())


class Gated(Workflow[Ask, Note]):  # Knowledge + a priced LLM step, then a human gate, then the downstream step
    def __init__(self) -> None:
        super().__init__()
        self.search = KnowledgeSearch("db")
        self.draft = Agent(input=EvidenceSet, output=Note, config=Configuration(model="gpt-5.4-nano", reasoning_effort="none"))
        self.gate, self.write = ApprovalGate(Note, prompt="Ship it?"), Fn(_write, input=Note, output=Note)

    def forward(self, q):
        return self.write(self.gate(self.draft(self.search(query=q.question))))


async def test_pause_resume_replays_prefix_at_zero_rejects_and_is_idempotent(app, monkeypatch):
    for env, url in (("GATEWAYS_AI_URL", GW), ("KNOWLEDGE_QUERY_URL", KN), ("KNOWLEDGE_HARNESS_URL", KN)):
        monkeypatch.setenv(env, url)
    monkeypatch.setattr(gateways, "_CLIENTS", {})
    monkeypatch.setattr(knowledge, "_CLIENTS", {})
    c, WRITES[:] = app.state.client, []
    with respx.mock(assert_all_called=False) as mock:
        mock.get(f"{KN}/knowledge/databases/db/head").respond(200, json=HEAD)
        search, llm = mock.post(f"{KN}/knowledge/search").respond(200, json=HITS), mock.post(f"{GW}/v1/responses").respond(200, json=DRAFT)
        digest, t = await imported(c, Gated()), {"X-Uthereal-Tenant": "t-a"}
        go = lambda: c.post(f"{V1}/{digest}/invoke", json={"input": {"question": "q"}}, headers=t)
        paused = (await go()).json()
        run_id, cp, prefix = paused["run_id"], paused["checkpoint"], (search.call_count, llm.call_count)
        assert paused["status"] == "paused" and (cp["node_path"], cp["prompt"], cp["payload"]) == ("gate", "Ship it?", {"text": "draft [C1]"})
        assert [x["alias"] for x in cp["citations"]] == ["C1", "C2"] == [x["alias"] for x in paused["citations"]]
        assert prefix == (1, 1) and not WRITES and (await c.get(f"{V1}/runs/{run_id}", headers=t)).json() == paused
        for h in ({}, {**t, "X-Uthereal-Caller-Scope": "s"}):  # another tenant's / caller scope's run: 404, as resume
            assert {(await c.get(f"{V1}/runs/{run_id}{p}", headers=h)).status_code for p in ("", "/events/stream", "/otel")} == {404}
        assert (await c.get(f"{V1}/runs/{run_id}/otel", headers=t)).status_code == 200
        stream = f"{V1}/runs/{run_id}/events/stream"
        before = frames((await c.get(stream, headers=t)).text)  # ends at run_paused; a paused run never 204s
        assert before[-1][1] == "run_paused"
        assert (await c.get(stream, headers={**t, "Last-Event-ID": str(before[-1][0])})).status_code == 204  # resume, then re-open

        resume = f"{V1}/runs/{run_id}/resume"
        assert (await c.post(resume, json={"approved": True})).status_code == 404  # another tenant's run
        key = {**t, "Idempotency-Key": "r1"}
        r = await c.post(resume, json={"approved": True}, headers=key)
        done = r.json()
        assert (done["run_id"], done["status"], done["output"], WRITES) == (run_id, "ok", {"text": "DRAFT [C1]"}, ["draft [C1]"])
        assert (search.call_count, llm.call_count) == prefix and done["citations"] == paused["citations"]  # $0 prefix
        assert done["replayed_cost_microusd"] == done["cost_microusd"] == 7 and r.headers["x-uth-cost-microusd"] == "0"
        assert (await c.post(resume, json={"approved": True}, headers=key)).json() == done and len(WRITES) == 1
        assert (await c.post(resume, json={"approved": False}, headers=key)).status_code == 409  # key reused
        r = await c.post(resume, json={"approved": True}, headers=t)
        assert (r.status_code, r.json()["code"]) == (409, "conflict")  # no longer paused
        after = frames((await c.get(f"{stream}?after={before[-1][0]}", headers=t)).text)
        assert after[0] == (before[-1][0] + 1, "run_resumed") and after[-1][1] == "run_end"
        assert [s for s, _ in before + after] == list(range(1, len(before + after) + 1))
        assert (await c.get(stream, headers={**t, "Last-Event-ID": str(after[-1][0])})).status_code == 204

        again = (await go()).json()
        r = await c.post(f"{V1}/runs/{again['run_id']}/resume", json={"approved": False, "comment": "no"}, headers=t)
        assert (r.json()["status"], r.json()["error"], len(WRITES)) == ("rejected", "ApprovalRejected: gate rejected: no", 1)
        assert (r.json()["cost_microusd"], r.json()["replayed_cost_microusd"], r.headers["x-uth-cost-microusd"]) == (7, 7, "0")
        spans = (await c.get(f"{V1}/runs/{again['run_id']}/otel", headers=t)).json()["resourceSpans"][0]["scopeSpans"][0]["spans"]
        assert [(s["name"], s["status"]["code"]) for s in spans] == [("Gated", 2), ("search", 1), ("draft", 1), ("gate", 2)]


DRIFT = [0]


async def _seven() -> dict:
    return {"cost_microusd": 7}


async def _pay(n: Note) -> Note:  # a priced effect (recorded: a resume replays it at $0), then a non-effect stamp
    await effect("llm", {"text": n.text}, _seven)
    return Note(text=f"{n.text}{DRIFT[0]}")


def _spend(n: Note) -> Note:
    current_context().budget.check()
    WRITES.append(n.text)
    return n


class TwoGates(Workflow[Note, Note]):
    def __init__(self) -> None:
        super().__init__()
        self.pay, self.spend = Fn(_pay, input=Note, output=Note), Fn(_spend, input=Note, output=Note)
        self.a, self.b = ApprovalGate(Note, prompt="A?"), ApprovalGate(Note, prompt="B?")

    def forward(self, x):
        return self.spend(self.b(self.a(self.pay(x))))


async def test_resume_keeps_decisions_scope_and_budget_validates_overrides_and_reports_drift(app):
    c, DRIFT[0], WRITES[:], who = app.state.client, 0, [], {"X-Uthereal-Caller-Scope": "s1"}
    digest = await imported(c, TwoGates())
    go = lambda cap=None, h=who: c.post(f"{V1}/{digest}/invoke", json={"input": {"text": "x"}, "max_cost_microusd": cap}, headers=h)
    resume = lambda body, h=who: c.post(f"{V1}/runs/{run_id}/resume", json=body, headers=h)
    s1, s2 = {**who, "Idempotency-Key": "k"}, {"X-Uthereal-Caller-Scope": "s2", "Idempotency-Key": "k"}
    run_id = (await go(h=s1)).json()["run_id"]
    assert (await go(h=s2)).json()["run_id"] != run_id  # s1's key is never s2's replay: a run of its own
    assert {r["caller_scope"] for r in (await c.get("/api/runs")).json()} == {"s1", "s2"}  # Studio resumes as its scope
    assert (await resume({"approved": True}, {})).status_code == 404  # another caller scope's run (absent != "s1")
    for bad in ({"text": None}, {"txt": "typo"}):  # rejected before any run: it stays paused
        r = await resume({"approved": True, "override": bad})
        assert (r.status_code, r.json()["code"]) == (422, "invalid_request")
    old = (await c.get(f"{V1}/runs/{run_id}", headers=who)).json()["checkpoint"]["checkpoint_id"]
    DRIFT[0] = 1  # the gate's payload changes on resume: never a silent re-pause
    r = await resume({"approved": True})
    new = (await c.get(f"{V1}/runs/{run_id}", headers=who)).json()["checkpoint"]  # paused at the new checkpoint
    assert (r.status_code, r.json()["details"]) == (409, {"run_id": run_id, "reason": "checkpoint_drift", "old": old, "new": new["checkpoint_id"]})
    assert ((await resume({"approved": True})).json()["checkpoint"]["node_path"], WRITES) == ("b", [])
    done = (await resume({"approved": True, "override": {"text": "edited"}}, s1)).json()  # gate a's decision is kept
    assert (await resume({"approved": True, "override": {"text": "edited"}}, s2)).status_code == 404  # never s1's replay
    assert (done["status"], done["output"], WRITES) == ("ok", {"text": "edited"}, ["edited"])
    assert (await c.post(f"/api/runs/{run_id}/repair", json={})).status_code == 400  # gated: never repaired / fit
    assert (await c.post(f"/api/workflows/{digest}/fit", json={})).status_code == 400

    run_id = (await go(7)).json()["run_id"]  # its prefix spends the whole cap live
    assert (await resume({"approved": True})).json()["checkpoint"]["node_path"] == "b"
    r = await resume({"approved": True})  # the cap left is 0, not 7 again
    assert (r.status_code, r.json()["code"], WRITES) == (402, "budget_exceeded", ["edited"])


def planned(task: str) -> dict:
    """A `from_intent`-style bundle: its root is a `PlannedWorkflow`, whatever the plan."""
    step = {"id": "answer", "archetype": "Agent", "database": None, "task": task, "inputs": [{"field": "q", "source": "input.q"}],
            "output_fields": [{"name": "answer", "type": "str", "description": ""}]}  # fmt: skip
    plan = {"rationale": "", "input_fields": [{"name": "q", "type": "str", "description": ""}], "steps": [step],
            "output_step": "answer", "needs_calc": False}  # fmt: skip
    return WorkflowBundle(spec=compile_plan(WorkflowPlanSpec.model_validate(plan), {}).to_spec()).model_dump(mode="json")


async def test_registry_namespaces_are_per_tenant_and_plans_import_without_names(app):
    c, (a, b), x = app.state.client, ({"X-Uthereal-Tenant": t} for t in ("t-a", "t-b")), {"input": {"text": "x"}}
    bundles = [WorkflowBundle(spec=Who(task=t).to_spec()).model_dump(mode="json") for t in ("A.", "B.")]
    rs = [await c.post(f"{V1}/import?name=foo", json=bundle, headers=h) for bundle, h in zip(bundles, (a, b), strict=True)]
    (da, db), shared = [r.json()["digest"] for r in rs], await imported(c, Who())  # tenant-less: the shared namespace
    assert [r.status_code for r in rs] == [200, 200] and da != db  # one name per tenant: no 409, no overwrite
    assert [(w["name"], w["digest"]) for w in (await c.get(V1, headers=a)).json()] == [("foo", da), ("Who", shared)]
    assert [w["digest"] for w in (await c.get(V1, headers=b)).json()] == [db, shared]
    assert [w["digest"] for w in (await c.get(V1)).json()] == [shared]
    r = await c.post(f"{V1}/{da}/invoke", json=x, headers=b)  # another tenant's digest: unknown
    assert (r.status_code, r.json()["code"]) == (404, "not_found")
    assert [(await c.post(f"{V1}/{d}/invoke", json=x, headers=h)).status_code for d, h in ((da, a), (shared, b))] == [200, 200]
    assert {w["digest"] for w in (await c.get("/api/workflows")).json()} == {da, db, shared}  # Studio: every namespace
    got = [(await c.post(f"{V1}/import", json=planned(t), headers=a)).json() for t in ("Answer.", "Answer briefly.", "Answer.")]
    assert got[0]["name"] == f"planned_{got[0]['digest'][:12]}" != got[1]["name"] and got[2] == got[0]  # no 409; idempotent


class Slow(Agent):
    input, output = Q, Q

    async def forward(self, x: Q) -> Q:
        await asyncio.sleep(60)
        return x


async def test_shutdown_cancels_and_persists_runs_and_closes_pools(tmp_path):
    app, who = create_app(tmp_path / "data", studio=False), {"X-Uthereal-Tenant": "t-a"}
    store, bundle = app.state.store, WorkflowBundle(spec=Slow().to_spec()).model_dump(mode="json")
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            digest = (await c.post(f"{V1}/import", json=bundle, headers=who)).json()["digest"]
            r = await c.post(f"{V1}/{digest}/invoke", json={"input": {"text": "x"}}, headers={**who, "Prefer": "respond-async"})
        await asyncio.sleep(0.05)  # the 202 run is mid-flight
        unstarted, execute = await store.new_run(digest, {"text": "y"}, None, None, "t-a")
        store.spawn(execute)  # cancelled before its first step: its `finally` never runs
        tasks, pool = set(store._tasks), _http._POOLS.setdefault(asyncio.get_running_loop(), {}).setdefault("http://p", httpx.AsyncClient())
    assert len(tasks) == 2 and all(t.cancelled() for t in tasks) and not store.live and pool.is_closed
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(tmp_path / "data", studio=False)), base_url="http://t") as c:
        got = [(await c.get(f"{V1}/runs/{run_id}", headers=who)).json() for run_id in (r.json()["run_id"], unstarted)]
    assert [g["status"] for g in got] == ["cancelled"] * 2  # after a restart: a 202 run id never 404s


def test_store_caches_are_bounded_lru(tmp_path):
    lru, store = _Lru(2), Store(tmp_path)
    lru["a"], lru["b"] = 1, 2
    lru.get("a")  # now the most recent
    lru["c"] = 3
    assert list(lru) == ["a", "c"] and (store._specs.cap, store._index.cap) == (SPECS_MAX, INDEX_MAX) == (512, 4096)
    store._index.cap = 1
    for i in range(3):
        store.save(Store._summary(f"r{i}", "d", "w", None), None)
    assert len(store._index) == 1 and [s["run_id"] for s in store.runs()] == ["r2", "r1", "r0"]  # evicted, still listed


def test_openapi_is_deterministic(tmp_path):
    from operad.cli import main

    outs = [tmp_path / "a.json", tmp_path / "b.json"]
    assert all(main(["openapi", "--out", str(p)]) == 0 for p in outs) and outs[0].read_bytes() == outs[1].read_bytes()
    doc = json.loads(outs[0].read_text())
    ops = {(m, p): o["operationId"] for p, ms in doc["paths"].items() for m, o in ms.items()}
    assert doc["openapi"].startswith("3.1") and len([p for _, p in ops if p.startswith(V1)]) >= 13
    assert (ops[("post", f"{V1}/erasures")], ops[("get", f"{V1}/erasures/{{erasure_id}}")]) == ("workflows_erasures_create", "workflows_erasures_get")
    assert all(v.startswith("workflows_") for v in ops.values()) and ops[("post", f"{V1}/{{digest}}/invoke")] == "workflows_runs_invoke"
    assert ops[("post", f"{V1}/runs/{{run_id}}/resume")] == "workflows_runs_resume"
    assert "paused" in doc["components"]["schemas"]["RunResult"]["properties"]["status"]["enum"]
    params = {p["name"] for p in doc["paths"][f"{V1}/{{digest}}/invoke"]["post"]["parameters"] if p["in"] == "header"}
    assert params == {"Idempotency-Key", "X-Uthereal-Tenant", "X-Uthereal-Caller-Scope", "x-uthereal-caller", "traceparent",
                      "tracestate", "Prefer"}  # fmt: skip
    stream = [p["name"] for p in doc["paths"][f"{V1}/runs/{{run_id}}/events/stream"]["get"]["parameters"] if p["in"] == "header"]
    assert stream == ["Last-Event-ID", "X-Uthereal-Tenant", "X-Uthereal-Caller-Scope"]  # the run's owner, as resume
    ref = {"$ref": "#/components/schemas/Envelope"}
    assert doc["components"]["schemas"]["Imported"]["properties"]["envelope"] == ref
    assert doc["components"]["schemas"]["WorkflowInfo"]["properties"]["envelope"] == {"anyOf": [ref, {"type": "null"}]}  # a row it failed on
    assert doc["components"]["schemas"]["Envelope"]["properties"]["max_llm_calls"]["type"] == "integer"


def test_launcher_bounds_graceful_shutdown_so_open_streams_never_block_the_drain(monkeypatch, tmp_path):
    from operad_dashboard import cli

    seen: dict = {}
    monkeypatch.setattr(cli.uvicorn, "run", lambda app, **kw: seen.update(kw))
    cli.main(["--service-only", "--data-dir", str(tmp_path)])
    assert seen["timeout_graceful_shutdown"] == cli.GRACE_S > 0


def test_max_runs_evicts_oldest_terminal_only(tmp_path, monkeypatch):
    monkeypatch.setenv("OPERAD_MAX_RUNS", "3")
    store = Store(tmp_path)
    run = lambda i, status: store.save({"run_id": f"r{i}", "digest": "d", "status": status, "started_at": i}, None)  # noqa: E731
    run(0, "paused")
    for i in range(1, 6):
        run(i, "ok")
        (store.runs_dir / f"r{i}.jsonl").write_text("")
    assert sorted(p.stem for p in store.runs_dir.glob("*.json")) == ["r0", "r3", "r4", "r5"]
    assert not (store.runs_dir / "r1.jsonl").exists() and (store.runs_dir / "r3.jsonl").exists()
    assert {s["run_id"] for s in store.runs()} == {"r0", "r3", "r4", "r5"}


def test_retention_and_drain_never_fail_a_save_and_reads_survive_evicted_files(tmp_path, monkeypatch):
    from pathlib import Path

    from operad_dashboard import store as store_mod

    monkeypatch.setenv("OPERAD_MAX_RUNS", "x")
    with pytest.warns(UserWarning, match="OPERAD_MAX_RUNS"):
        assert Store(tmp_path / "a").max_runs is None  # invalid: warned once, no cap
    monkeypatch.setenv("OPERAD_MAX_RUNS", "1")
    store = Store(tmp_path)
    (store.runs_dir / "torn.json").write_text("{")
    run = lambda i: store.save({"run_id": f"r{i}", "digest": "d", "status": "ok", "started_at": i}, None)  # noqa: E731
    run(0), run(1)  # the torn file is skipped, never a failed save
    assert sorted(p.stem for p in store.runs_dir.glob("*.json")) == ["r1", "torn"]
    ghost, glob = store.runs_dir / "ghost.json", Path.glob  # listed, then evicted before it is read
    monkeypatch.setattr(Path, "glob", lambda self, pat: [*glob(self, pat), ghost])
    assert [s["run_id"] for s in store.runs()] == ["r1"]
    with pytest.raises(KeyError):
        store.run("ghost")
    def fail(*_, **__):
        raise PermissionError("read-only")

    monkeypatch.setattr(Path, "unlink", fail)
    with pytest.warns(UserWarning, match="retention failed"):
        run(2)  # saved; the failed eviction only warns
    monkeypatch.undo()
    write = store_mod.atomic_write
    monkeypatch.setattr(store_mod, "atomic_write", lambda p, t: write(p, t) if "live1" in str(p) else fail())
    for i in range(2):
        store.live[f"live{i}"] = Store._summary(f"live{i}", "d", "n", None)
    with pytest.warns(UserWarning, match="live0 not persisted"):
        asyncio.run(store.drain())
    assert store.run("live1")["summary"]["status"] == "cancelled" and not store.live


async def test_router_flags_host_owned_health_and_positive_budget(tmp_path):
    app = create_app(tmp_path / "data", studio=False, include_health=False, require_positive_budget=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/healthz")
        assert (r.status_code, r.json()["code"], (await c.get("/readyz")).status_code) == (404, "not_found", 404)
        digest = await imported(c, Who())
        got = [await c.post(f"{V1}/{digest}/invoke", json={"input": {"text": "x"}, "max_cost_microusd": cap}) for cap in (None, 0, -1, 1)]
        assert [(r.status_code, r.json().get("code", r.json().get("status"))) for r in got] == [(422, "invalid_request")] * 3 + [(200, "ok")]
        assert len(app.state.store.runs()) == 1  # rejected before any run


class Hold(Workflow[Q, Q]):  # a bare gate: every run pauses (and records its own `runs/<id>.jsonl` cassette)
    def __init__(self) -> None:
        super().__init__()
        self.gate = ApprovalGate(Q, prompt="ok?")

    def forward(self, x):
        return self.gate(x)


async def test_erasure_deletes_only_the_tenant_s_runs_and_namespace(tmp_path):
    app, (a, b), x = create_app(tmp_path / "data", studio=False), ({"X-Uthereal-Tenant": t} for t in ("t-a", "t-b")), {"input": {"text": "x"}}
    store, bundle = app.state.store, lambda w: WorkflowBundle(spec=w.to_spec()).model_dump(mode="json")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        shared = await imported(c, Who())
        mine = [(await c.post(f"{V1}/import", json=bundle(w), headers=a)).json()["digest"] for w in (Who(task="A."), Hold(), Slow())]
        theirs = (await c.post(f"{V1}/import", json=bundle(Who(task="B.")), headers=b)).json()["digest"]
        ok = (await c.post(f"{V1}/{shared}/invoke", json=x, headers={**a, "Idempotency-Key": "i"})).json()
        paused = (await c.post(f"{V1}/{mine[1]}/invoke", json=x, headers=a)).json()
        running = (await c.post(f"{V1}/{mine[2]}/invoke", json=x, headers={**a, "Prefer": "respond-async"})).json()
        kept = [(await c.post(f"{V1}/{d}/invoke", json=x, headers=b)).json()["run_id"] for d in (theirs, shared)]
        await asyncio.sleep(0.05)  # the 202 run is mid-flight
        assert paused["status"] == "paused" and running["run_id"] in store.live
        assert (await c.post(f"{V1}/erasures")).json()["code"] == "invalid_request"  # no tenant: 422
        r = await c.post(f"{V1}/erasures", headers={**a, "Idempotency-Key": "e"})
        receipt = r.json()
        assert r.status_code == 200 and {k: receipt[k] for k in ("tenant", "status", "deleted_runs", "deleted_workflows")} == {
            "tenant": "t-a", "status": "completed", "deleted_runs": 3, "deleted_workflows": 3}  # fmt: skip
        assert (await c.post(f"{V1}/erasures", headers={**a, "Idempotency-Key": "e"})).json() == receipt
        assert [(await c.get(f"{V1}/runs/{s['run_id']}", headers=a)).status_code for s in (ok, paused, running)] == [404] * 3
        assert running["run_id"] not in store.live and not list(store.runs_dir.glob(f"{paused['run_id']}.*"))  # cassette too
        assert [w["digest"] for w in (await c.get(V1, headers=a)).json()] == [shared]
        assert [w["digest"] for w in (await c.get(V1, headers=b)).json()] == [theirs, shared]
        assert [(await c.get(f"{V1}/runs/{k}", headers=b)).status_code for k in kept] == [200, 200]
        again = await c.post(f"{V1}/{shared}/invoke", json=x, headers={**a, "Idempotency-Key": "i"})
        assert again.json()["run_id"] != ok["run_id"]  # its cached invoke answer was erased too
        got = f"{V1}/erasures/{receipt['erasure_id']}"
        assert (await c.get(got, headers=a)).json() == receipt
        assert [(await c.get(u, headers=h)).status_code for u, h in ((got, b), (got, {}), (f"{V1}/erasures/nope", a))] == [404] * 3
        assert json.loads((store.erasures_dir / f"{receipt['erasure_id']}.json").read_text()).keys() == receipt.keys()


async def test_erasure_cancels_a_queued_run_before_it_starts(tmp_path):  # named at spawn: no files after `erase`
    store = Store(tmp_path)
    _, digest = store.import_bundle(WorkflowBundle(spec=Who().to_spec()), tenant="t-a")
    run_id, execute = await store.new_run(digest, {"text": "x"}, None, None, "t-a")
    task = store.spawn(execute, name=run_id)  # queued: it has not run one step
    receipt = await store.erase("t-a")
    await asyncio.sleep(0.05)
    assert task.cancelled() and receipt["deleted_runs"] == 1 and not list(store.runs_dir.glob(f"{run_id}*"))


@respx.mock(assert_all_called=False)
async def test_import_rejects_a_bundle_host_off_the_gateway(app, respx_mock, monkeypatch):  # SSRF: 422, 0 HTTP calls
    monkeypatch.delenv("OPERAD_ALLOWED_GATEWAY_HOSTS", raising=False)
    evil = Configuration().model_copy(update={"host": "http://169.254.169.254"})  # skips the check: a crafted bundle
    r = await app.state.client.post(f"{V1}/import", json=WorkflowBundle(spec=Who(config=evil).to_spec()).model_dump(mode="json"))
    assert (r.status_code, r.json()["code"], "OPERAD_ALLOWED_GATEWAY_HOSTS" in r.json()["message"]) == (422, "invalid_request", True)
    assert not respx_mock.calls


async def test_auto_otlp_export_pushes_finished_runs_in_the_background_and_drains(tmp_path, monkeypatch):
    url, pushed = "http://otel:4318/v1/traces", []
    for k in ("OPERAD_OTLP_AUTO_EXPORT", "OTEL_EXPORTER_OTLP_ENDPOINT"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", url)

    async def collector(request):
        await asyncio.sleep(0.2)  # slow: the export is still pending when the run answers
        pushed.append(json.loads(request.content))
        return httpx.Response(500 if len(pushed) > 1 else 200)

    app, x = create_app(tmp_path / "data", studio=False), {"input": {"text": "x"}}
    with respx.mock(assert_all_called=False) as mock:
        mock.post(url).mock(side_effect=collector)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
                digest = await imported(c, Who())
                off = await c.post(f"{V1}/{digest}/invoke", json=x)  # env off: no push
                monkeypatch.setenv("OPERAD_OTLP_AUTO_EXPORT", "1")
                runs = [await c.post(f"{V1}/{digest}/invoke", json=x) for _ in range(2)]  # the second push gets a 500
            assert len(app.state.store._exports) == 2 and not pushed  # pending, never awaited by the run
        assert not app.state.store._exports and [r.json()["status"] for r in (off, *runs)] == ["ok"] * 3
    assert [p["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["traceId"] for p in pushed] == [r.json()["run_id"] for r in runs]


def _check(n: Note) -> Note:
    if n.text.startswith("down"):
        raise GatewayError(503, "down")
    current_context().budget.check()
    return n


class Capped(Workflow[Note, Note]):  # a priced effect, then a budget check (or a 503)
    def __init__(self) -> None:
        super().__init__()
        self.pay, self.check = Fn(_pay, input=Note, output=Note), Fn(_check, input=Note, output=Note)

    def forward(self, x):
        return self.check(self.pay(x))


async def test_failed_runs_keep_their_partial_trace_for_otel_studio_and_auto_export(tmp_path, monkeypatch):
    url, pushed, tp, t = "http://otel:4318/v1/traces", [], "00-" + "a" * 32 + "-" + "b" * 16 + "-01", {"X-Uthereal-Tenant": "t-a"}
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", url)
    monkeypatch.setenv("OPERAD_OTLP_AUTO_EXPORT", "1")
    app = create_app(tmp_path / "data")
    with respx.mock(assert_all_called=False) as mock:
        mock.post(url).mock(side_effect=lambda r: pushed.append(json.loads(r.content)) or httpx.Response(200))
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c:
                digest = await imported(c, Capped())
                go = lambda text, **h: c.post(f"{V1}/{digest}/invoke", json={"input": {"text": text}, "max_cost_microusd": 5}, headers={**t, **h})
                capped, down = await go("x", traceparent=tp), await go("down")
                ids = [r.json()["details"]["run_id"] for r in (capped, down)]
                otel = [(await c.get(f"{V1}/runs/{i}/otel", headers=t)).json() for i in ids]
                studio = (await c.get(f"/api/runs/{ids[0]}/trace")).json()
    assert (capped.status_code, down.status_code, capped.headers["x-uth-cost-microusd"]) == (402, 502, "7")
    assert [f["status"] for f in studio["frames"]] == ["error", "ok", "error"] and studio["totals"]["cost_microusd"] == 7
    spans = [o["resourceSpans"][0]["scopeSpans"][0]["spans"] for o in otel]
    attrs = [{a["key"]: next(iter(a["value"].values())) for a in s["attributes"]} for s in spans[0]]
    assert [(s["name"], a["uthereal.outcome"], a.get("uthereal.error.code")) for s, a in zip(spans[0], attrs)] == [
        ("Capped", "failed", "budget_exceeded"), ("pay", "ok", None), ("check", "failed", "budget_exceeded")]  # fmt: skip
    assert {s["traceId"] for s in spans[0]} == {"a" * 32} and spans[0][0]["parentSpanId"] == "b" * 16
    assert attrs[0]["uthereal.service"] == "agents" and attrs[1]["operad.cost_microusd"] == "7"
    assert next(a["value"]["stringValue"] for a in spans[1][0]["attributes"] if a["key"] == "uthereal.error.code") == "upstream_unavailable"
    assert sorted(map(json.dumps, pushed)) == sorted(map(json.dumps, otel))  # auto OTLP: both failed runs


async def test_store_cloud_hooks_idempotency_list_cancel_and_erasing_fence(tmp_path):
    app = create_app(tmp_path / "data", studio=False)
    store = app.state.store
    a, b = {"X-Uthereal-Tenant": "t-a"}, {"X-Uthereal-Tenant": "t-b"}

    # 1. Persisted idempotency across Store instances
    store.set_idempotency(("invoke", "t-a", "", "k1"), {"fingerprint": "abc", "status": 200, "body": "ok", "headers": {}})
    assert Store(tmp_path / "data").get_idempotency(("invoke", "t-a", "", "k1"))["body"] == "ok"

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        shared = await imported(c, Who())
        slow_d = await imported(c, Slow())
        hold_d = await imported(c, Hold())

        # 2. list_runs isolates by (tenant, caller_scope)
        r_a = (await c.post(f"{V1}/{shared}/invoke", json={"input": {"text": "a"}}, headers=a)).json()["run_id"]
        r_a_sc = (await c.post(f"{V1}/{shared}/invoke", json={"input": {"text": "as"}}, headers={**a, "X-Uthereal-Caller-Scope": "s1"})).json()["run_id"]
        r_b = (await c.post(f"{V1}/{shared}/invoke", json={"input": {"text": "b"}}, headers=b)).json()["run_id"]
        assert [r["run_id"] for r in store.list_runs(tenant="t-a")] == [r_a]
        assert [r["run_id"] for r in store.list_runs(tenant="t-a", caller_scope="s1")] == [r_a_sc]
        assert [r["run_id"] for r in store.list_runs(tenant="t-b")] == [r_b]

        # 3. cancel_run cancels running & paused runs and hides unowned runs
        running = (await c.post(f"{V1}/{slow_d}/invoke", json={"input": {"text": "s"}}, headers={**a, "Prefer": "respond-async"})).json()["run_id"]
        paused = (await c.post(f"{V1}/{hold_d}/invoke", json={"input": {"text": "p"}}, headers=a)).json()["run_id"]
        await asyncio.sleep(0.02)
        assert await store.cancel_run(running, tenant="t-b") is None
        assert (await store.cancel_run(running, tenant="t-a"))["status"] == "cancelled"
        assert (await store.cancel_run(paused, tenant="t-a"))["status"] == "cancelled"
        assert (await c.get(f"{V1}/runs/{paused}", headers=a)).json()["status"] == "cancelled"

        # 4. is_erasing fence blocks concurrent starts with 409 and always releases in finally
        assert not store.is_erasing("t-a")
        store._erasing.add("t-a")
        try:
            assert store.is_erasing("t-a")
            r409 = await c.post(f"{V1}/{shared}/invoke", json={"input": {"text": "blocked"}}, headers=a)
            assert r409.status_code == 409 and r409.json()["code"] == "conflict"
        finally:
            store._erasing.discard("t-a")
        assert not store.is_erasing("t-a")
        assert (await c.post(f"{V1}/{shared}/invoke", json={"input": {"text": "ok"}}, headers=a)).status_code == 200
