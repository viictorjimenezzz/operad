"""`WorkflowStore` conformance (offline): the `/workflows/v1` contract through `workflows_router(store)`, for each
store `FACTORIES` makes. A host store (a Postgres one, say) joins by adding its factory: `data_dir -> WorkflowStore`."""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI
from operad_dashboard.store import Store
from test_service import DRIFT, V1, WRITES, Hold, TwoGates, Who, frames

from operad.ir.spec import WorkflowBundle
from operad.platform.service import workflows_router

FACTORIES = [Store]
A, B, X = {"X-Uthereal-Tenant": "t-a"}, {"X-Uthereal-Tenant": "t-b"}, {"input": {"text": "x"}}


@pytest.fixture(params=FACTORIES)
async def c(request, tmp_path):
    app = FastAPI()
    app.include_router(workflows_router(request.param(tmp_path / "data")))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        yield client


def bundle(workflow) -> dict:
    return WorkflowBundle(spec=workflow.to_spec()).model_dump(mode="json")


async def imp(c, workflow, h=None) -> str:
    return (await c.post(f"{V1}/import", json=bundle(workflow), headers=h)).json()["digest"]


def outcomes(otlp: dict) -> set[str]:
    spans = otlp["resourceSpans"][0]["scopeSpans"][0]["spans"]
    return {a["value"]["stringValue"] for s in spans for a in s["attributes"] if a["key"] == "uthereal.outcome"}


async def test_tenant_namespaces_see_their_own_then_the_shared_catalog(c):
    shared, da, db = await imp(c, Who()), await imp(c, Who(task="A."), A), await imp(c, Who(task="B."), B)
    assert [[w["digest"] for w in (await c.get(V1, headers=h)).json()] for h in (A, B, {})] == [[da, shared], [db, shared], [shared]]
    got = [(await c.post(f"{V1}/{d}/invoke", json=X, headers=h)).status_code for d, h in ((da, B), (da, A), (shared, B))]
    assert got == [404, 200, 200]  # another tenant's digest is unknown; the shared one runs for every tenant


async def test_runs_are_visible_only_to_their_tenant_and_caller_scope(c):
    me = {**A, "X-Uthereal-Caller-Scope": "s"}
    run_id = (await c.post(f"{V1}/{await imp(c, Hold(), A)}/invoke", json=X, headers=me)).json()["run_id"]
    for h in ({}, A, B, {**B, "X-Uthereal-Caller-Scope": "s"}):
        got = [await c.get(f"{V1}/runs/{run_id}{p}", headers=h) for p in ("", "/events/stream", "/otel")]
        got.append(await c.post(f"{V1}/runs/{run_id}/resume", json={"approved": True}, headers=h))
        assert {(r.status_code, r.json()["code"]) for r in got} == {(404, "not_found")}
    assert (await c.get(f"{V1}/runs/{run_id}", headers=me)).json()["status"] == "paused"
    assert frames((await c.get(f"{V1}/runs/{run_id}/events/stream", headers=me)).text)[-1][1] == "run_paused"
    assert (await c.post(f"{V1}/runs/{run_id}/resume", json={"approved": True}, headers=me)).json()["status"] == "ok"


async def test_idempotency_keys_replay_the_answer_and_conflict_on_another_body(c):
    k = {**A, "Idempotency-Key": "k"}
    imports = [await c.post(f"{V1}/import{q}", json=bundle(Who()), headers=k) for q in ("", "", "?name=other")]
    digest, hold = imports[0].json()["digest"], await imp(c, Hold(), A)
    invokes = [await c.post(f"{V1}/{digest}/invoke", json=b, headers=k) for b in (X, X, {"input": {"text": "y"}})]
    run_id = (await c.post(f"{V1}/{hold}/invoke", json=X, headers=A)).json()["run_id"]
    resumes = [await c.post(f"{V1}/runs/{run_id}/resume", json={"approved": a}, headers=k) for a in (True, True, False)]
    for first, again, other in (imports, invokes, resumes):
        assert (first.status_code, again.json(), other.status_code, other.json()["code"]) == (200, first.json(), 409, "conflict")
    erasures = [(await c.post(f"{V1}/erasures", headers=k)).json() for _ in range(2)]
    assert erasures[0] == erasures[1] and erasures[0]["deleted_runs"] == 2  # erased once: the same receipt


async def test_resume_continues_the_run_replays_the_prefix_at_zero_and_reports_drift(c):
    DRIFT[0], WRITES[:], digest = 0, [], await imp(c, TwoGates())
    paused = (await c.post(f"{V1}/{digest}/invoke", json=X)).json()
    run_id, stream = paused["run_id"], f"{V1}/runs/{paused['run_id']}/events/stream"
    resume = lambda: c.post(f"{V1}/runs/{run_id}/resume", json={"approved": True})  # noqa: E731
    assert (paused["status"], paused["checkpoint"]["node_path"], paused["cost_microusd"]) == ("paused", "a", 7)
    before = frames((await c.get(stream)).text)
    r = await resume()  # gate a decided: the priced prefix replays at $0, then it pauses at gate b
    assert (r.json()["run_id"], r.json()["checkpoint"]["node_path"], r.json()["replayed_cost_microusd"]) == (run_id, "b", 7)
    after = frames((await c.get(f"{stream}?after={before[-1][0]}")).text)
    assert after[0] == (before[-1][0] + 1, "run_resumed") and after[-1][1] == "run_paused"
    r = await resume()
    assert (r.json()["status"], r.json()["output"], r.json()["cost_microusd"], r.headers["x-uth-cost-microusd"]) == ("ok", {"text": "x0"}, 7, "0")
    assert WRITES == ["x0"] and (await resume()).status_code == 409  # no longer paused
    run_id = (await c.post(f"{V1}/{digest}/invoke", json=X)).json()["run_id"]
    old, DRIFT[0] = (await c.get(f"{V1}/runs/{run_id}")).json()["checkpoint"]["checkpoint_id"], 1  # gate a's payload changes
    r = await resume()
    new = (await c.get(f"{V1}/runs/{run_id}")).json()["checkpoint"]
    assert (r.status_code, r.json()["details"], new["node_path"]) == (409, {"run_id": run_id, "reason": "checkpoint_drift", "old": old,
                                                                              "new": new["checkpoint_id"]}, "a")  # fmt: skip


async def test_erasure_deletes_only_the_tenant_s_runs_and_namespace(c):
    shared, mine, theirs = await imp(c, Who()), await imp(c, Hold(), A), await imp(c, Who(task="B."), B)
    runs = [(await c.post(f"{V1}/{d}/invoke", json=X, headers=h)).json()["run_id"] for d, h in ((shared, A), (mine, A), (theirs, B), (shared, B))]
    receipt = (await c.post(f"{V1}/erasures", headers=A)).json()
    assert (receipt["tenant"], receipt["status"], receipt["deleted_runs"], receipt["deleted_workflows"]) == ("t-a", "completed", 2, 1)
    assert [(await c.get(f"{V1}/runs/{r}", headers=h)).status_code for r, h in zip(runs, (A, A, B, B))] == [404, 404, 200, 200]
    assert [[w["digest"] for w in (await c.get(V1, headers=h)).json()] for h in (A, B)] == [[shared], [theirs, shared]]
    assert (await c.post(f"{V1}/{mine}/invoke", json=X, headers=A)).status_code == 404  # its namespace is gone
    url = f"{V1}/erasures/{receipt['erasure_id']}"
    assert [(await c.get(u, headers=h)).status_code for u, h in ((url, A), (url, B), (url, {}), (f"{V1}/erasures/nope", A))] == [200, 404, 404, 404]
    assert (await c.get(url, headers=A)).json() == receipt


@pytest.mark.parametrize(("status", "outcome"), [("ok", "ok"), ("error", "failed"), ("rejected", "failed")])
async def test_otel_of_a_finished_run(c, status, outcome):
    digest = await imp(c, Hold() if status == "rejected" else Who())
    cap = 0 if status == "error" else None  # a 0 cap: budget_exceeded
    run_id = (await c.post(f"{V1}/{digest}/invoke", json={**X, "max_cost_microusd": cap})).headers["x-operad-run-id"]
    if status == "rejected":
        run_id = (await c.post(f"{V1}/runs/{run_id}/resume", json={"approved": False})).json()["run_id"]
    assert (await c.get(f"{V1}/runs/{run_id}")).json()["status"] == status
    r = await c.get(f"{V1}/runs/{run_id}/otel")
    assert r.status_code == 200 and outcome in outcomes(r.json())
