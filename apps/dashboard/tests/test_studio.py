"""Offline Studio API: ingest + trace evidence, live run + SSE, from_intent, registry, 501 hooks."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from operad_dashboard.app import create_app
from pydantic import BaseModel

from operad import Agent, Sequential
from operad.core.build import coerce
from operad.platform.sidecar import Pin
from operad.runtime.context import current_context

QUOTE = "The notice period is thirty days"


class Q(BaseModel):
    text: str


class Answer(BaseModel):
    answer: str


class Upper(Agent):  # FakeLeaf-style: never touches a provider
    input, output = Q, Q

    async def forward(self, x: Q) -> Q:
        return coerce(self.output, {"text": x.text.upper()})


class Cite(Agent):
    """Mints one verified citation, then answers with a verified quote, a fabricated marker and a bad quote."""

    input, output = Q, Answer

    async def forward(self, x: Q) -> Answer:
        pin = Pin(database_id="db", publication_id="p1", revision="r1", source_snapshot_sha256="s" * 64)
        current_context().sidecar.bind(pin, {"chunk": 1}, text=f"Clause 4. {QUOTE} for either party.", title="Lease")
        text = f'Per the lease, "{QUOTE}" [C1]. Also [C9]. It says "renewal is automatic forever" [C1].'
        return Answer(answer=text)


@pytest.fixture
async def client(tmp_path, monkeypatch):
    monkeypatch.setenv("OPERAD_CASSETTE_DIR", str(tmp_path / "tapes"))
    (tmp_path / "tapes").mkdir()
    (tmp_path / "tapes" / "a.jsonl").write_text(json.dumps({"key": "k1", "kind": "llm", "response": {"x": 1}}) + "\n")
    app = create_app(tmp_path / "data")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def test_ingest_trace_citations_and_grounding_audit(client):
    wf = Sequential(Upper(), Cite())
    out = await wf.invoke(Q(text="lease?"))
    body = {"spec": wf.to_spec().model_dump(mode="json"), "output": out.model_dump(mode="json")}
    run_id = (await client.post("/api/runs", json=body)).json()["run_id"]
    assert [r["run_id"] for r in (await client.get("/api/runs")).json()] == [run_id]
    t = (await client.get(f"/api/runs/{run_id}/trace")).json()
    assert t["status"] == "ok" and len(t["frames"]) == 3 and t["totals"]["cost_microusd"] == 0
    assert {n["path"] for n in t["graph"]["nodes"]} == {"", "0", "1"}
    assert all(e["fired"] for e in t["graph"]["edges"])
    (c1,) = t["citations"]
    assert c1["alias"] == "C1" and c1["handle"].startswith("knowledge-cite-") and c1["receipt"].startswith("[C1] | Lease")
    assert QUOTE in c1["window"]["text"] and c1["quote_verified"] is False and c1["conflict"] is None
    audit = t["grounding_audit"]
    assert audit["verified_markers"] == ["C1"] and audit["unverified_markers"] == ["C9"] and audit["veto"]
    assert audit["quote_mismatches"] == [{"alias": "C1", "quote": "renewal is automatic forever"}]
    assert t["pinned_snapshots"] == [{"database_id": "db", "publication_id": "p1", "revision": "r1", "source_snapshot_sha256": "s" * 64}]
    assert (await client.get(f"/api/runs/{run_id}")).json()["output"]["answer"].startswith("Per the lease")


async def test_run_workflow_streams_sse_node_events(client):
    spec = Sequential(Upper(), Upper()).to_spec().model_dump(mode="json")
    digest = (await client.post("/api/workflows", json={"name": "shout", "spec": spec})).json()["digest"]
    r = await client.post(f"/api/workflows/{digest}/runs", json={"input": {"text": "hi"}})
    assert r.status_code == 202
    run_id = r.json()["run_id"]
    sse = (await client.get(f"/api/runs/{run_id}/events")).text
    events = [(b.split("\n")[0][7:], json.loads(b.split("\n")[1][6:])) for b in sse.strip().split("\n\n")]
    assert [e for e, _ in events].count("node_start") == 3 and events[-1][0] == "run_end"
    assert {d["node_path"] for e, d in events if e == "node_end"} == {"", "0", "1"}
    assert (await client.get(f"/api/runs/{run_id}")).json()["output"] == {"text": "HI"}
    graph = (await client.get(f"/api/runs/{run_id}/trace")).json()["graph"]
    assert graph["nodes"][1]["trace_stats"]["executions"] == 1


async def test_from_intent_registry_promote_and_listing(client, monkeypatch):
    from operad.ir import intent

    async def fake_from_intent(goal, *, knowledge=(), **kw):
        assert goal == "shout it" and list(knowledge) == ["db"]
        return Sequential(Upper(), Upper())

    monkeypatch.setattr(intent, "from_intent", fake_from_intent)
    r = (await client.post("/api/workflows/from_intent", json={"goal": "shout it", "knowledge": ["db"], "name": "w"})).json()
    assert r["name"] == "w" and len(r["graph"]["nodes"]) == 3
    assert (await client.post("/api/workflows/w/promote", json={"ref": "draft"})).json()["digest"] == r["digest"]
    (row,) = (await client.get("/api/workflows")).json()
    assert row["aliases"] == {"draft": r["digest"], "stable": r["digest"]} and row["nodes"] == 3
    detail = (await client.get(f"/api/workflows/{r['digest']}")).json()
    assert detail["mermaid"].startswith("flowchart") and detail["spec"]["spec_digest"] == r["digest"]
    assert (await client.post("/api/workflows/w/promote", json={"ref": "nope"})).status_code == 404


async def test_repair_fit_hooks_and_libraries(client):
    digest = (await client.post("/api/workflows", json={"name": "u", "spec": Upper().to_spec().model_dump(mode="json")})).json()["digest"]
    fit_resp = await client.post(f"/api/workflows/{digest}/fit", json={})
    assert fit_resp.status_code == 202 and "job_id" in fit_resp.json()
    assert (await client.post("/api/runs/x/repair", json={})).status_code == 404
    assert (await client.post("/api/runs/x/blame", json={})).status_code == 501
    assert (await client.get("/api/cassettes")).json()[0]["name"] == "a.jsonl"
    assert (await client.get("/api/cassettes/a.jsonl")).json() == [{"key": "k1", "kind": "llm", "response_preview": '{"x": 1}'}]
    assert (await client.get("/api/health")).json()["ok"] is True
    assert (await client.get("/api/benchmarks")).status_code == 200


async def test_unsafe_names_digests_forged_specs_and_cassette_paths_are_rejected(client):
    spec = Upper().to_spec().model_dump(mode="json")
    for name in ("../x", "a/b", "..", "a..b"):
        assert (await client.post("/api/workflows", json={"name": name, "spec": spec})).status_code == 422
    forged = {**spec, "spec_digest": "0" * 64}
    assert (await client.post("/api/workflows", json={"name": "u", "spec": forged})).status_code == 422
    out = (await Upper().invoke(Q(text="x"))).model_dump(mode="json")
    assert (await client.post("/api/runs", json={"spec": forged, "output": out})).status_code == 422
    assert (await client.post("/api/runs", json={"spec": spec, "output": {"bad": 1}})).status_code == 422
    assert (await client.get("/api/workflows/*")).status_code == 422  # never globbed
    digest = (await client.post("/api/workflows", json={"name": "u", "spec": spec})).json()["digest"]
    run = {"input": {"text": "x"}, "cassette": {"path": "../../escape.jsonl"}}
    assert (await client.post(f"/api/workflows/{digest}/runs", json=run)).status_code == 404
    assert (await client.get("/api/runs")).json() == []


class Slow(Upper):
    async def forward(self, x: Q) -> Q:
        await asyncio.sleep(10)
        return x


async def test_cancelled_run_ends_and_is_not_left_running(client):
    digest = (await client.post("/api/workflows", json={"name": "slow", "spec": Slow().to_spec().model_dump(mode="json")})).json()["digest"]
    run_id = (await client.post(f"/api/workflows/{digest}/runs", json={"input": {"text": "x"}})).json()["run_id"]
    await asyncio.sleep(0.01)
    store = client._transport.app.state.store
    (task,) = store._tasks
    task.cancel()
    sse = (await asyncio.wait_for(client.get(f"/api/runs/{run_id}/events"), 2)).text
    assert "event: run_end" in sse and '"status": "cancelled"' in sse
    assert (await client.get(f"/api/runs/{run_id}")).json()["status"] == "cancelled" and not store.live
