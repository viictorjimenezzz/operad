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
    out.trace.prompt_registry, out.trace.frames[1].prompt_cache_key, out.trace.frames[1].rendered_prompt = {"k": "pre"}, "k", "suf"
    body = {"spec": wf.to_spec().model_dump(mode="json"), "output": out.model_dump(mode="json")}
    run_id = (await client.post("/api/runs", json=body)).json()["run_id"]
    assert [r["run_id"] for r in (await client.get("/api/runs")).json()] == [run_id]
    t = (await client.get(f"/api/runs/{run_id}/trace")).json()
    assert t["status"] == "ok" and len(t["frames"]) == 3 and t["totals"]["cost_microusd"] == 0
    assert "full_prompt" not in t["frames"][1]  # fetched lazily, one frame at a time
    prompts = [(await client.get(f"/api/runs/{run_id}/frames/{i}/prompt")).json()["full_prompt"] for i in range(3)]
    assert prompts == [None, "pre\n\nsuf", None] and (await client.get(f"/api/runs/{run_id}/frames/3/prompt")).status_code == 404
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


async def test_libraries_benchmarks_and_knowledge_databases(client, tmp_path, monkeypatch):
    import operad_dashboard.app as studio

    root = tmp_path / "bench"
    (root / "baselines").mkdir(parents=True)
    (root / "results").mkdir()
    a = {"split": "val", "n": 2, "primary_metric": "fact_score", "primary_mean": 0.7, "by_stratum": {"basic": 0.5},
         "citation_grounding_rate": 1.0, "mean_cost_microusd": 650.0, "p50_latency_ms": 30, "p95_latency_ms": 40}  # fmt: skip
    (root / "baselines" / "day0_monolithic.json").write_text(json.dumps({"enterpriserag": a}))
    card = {"n": 2, "mean": 0.9, "per_stratum": {"basic": 1.0}, "citation_grounding_rate": None,
            "cost_microusd_mean": 120.0, "latency_p50_ms": 9.0, "latency_p95_ms": 11.0}  # fmt: skip
    (root / "results" / "fit_quality.enterpriserag.val.json").write_text(json.dumps(card))
    (root / "results" / "junk.json").write_text("[1]")
    monkeypatch.setenv("OPERAD_BENCHMARKS_DIR", str(root))
    b = (await client.get("/api/benchmarks")).json()
    (suite,) = b["suites"]
    assert (suite["suite"], suite["split"], suite["primary_metric"]) == ("enterpriserag", "val", "fact_score")
    base, fitted = suite["arms"]
    assert base == {"arm": "baseline_a", "n": 2, "primary_mean": 0.7, "by_stratum": {"basic": 0.5}, "citation_grounding_rate": 1.0,
                    "mean_cost_microusd": 650.0, "p50_latency_ms": 30, "p95_latency_ms": 40, "source": "baselines/day0_monolithic.json"}  # fmt: skip
    assert (fitted["arm"], fitted["primary_mean"], fitted["p95_latency_ms"]) == ("fit_quality", 0.9, 11.0)
    assert [e["file"] for e in b["errors"]] == ["results/junk.json"]

    monkeypatch.setenv("KNOWLEDGE_QUERY_URL", "http://127.0.0.1:9")  # nothing listens: graceful []
    assert (await client.get("/api/knowledge/databases")).json() == []
    health = {"corpora": ["t2", "t2-ragbench", "bright", 7], "tabular_tables": ["t2_ragbench_financials", "t2_x", "frames_x", None]}

    async def fake_healthz():
        return health

    monkeypatch.setattr(studio, "_healthz", fake_healthz)
    dbs = (await client.get("/api/knowledge/databases")).json()
    assert dbs == [{"id": "t2", "tables": ["t2_x"]}, {"id": "t2-ragbench", "tables": ["t2_ragbench_financials"]},
                   {"id": "bright", "tables": []}]  # longest matching prefix owns a table; non-str entries dropped
    assert (await client.get("/api/cassettes")).json()[0]["name"] == "a.jsonl"
    assert (await client.get("/api/cassettes/a.jsonl")).json() == [{"key": "k1", "kind": "llm", "response_preview": '{"x": 1}'}]
    assert (await client.get("/api/health")).json()["knowledge_url"] == "http://127.0.0.1:9"


FIX = "Cite only provided markers."


class Fixable(Cite):
    """Grounded once its task carries the fix the (fake) rewriter proposes."""

    async def forward(self, x: Q) -> Answer:
        if FIX not in self.task:
            return await super().forward(x)
        pin = Pin(database_id="db", publication_id="p1", revision="r1", source_snapshot_sha256="s" * 64)
        current_context().sidecar.bind(pin, {"chunk": 1}, text=QUOTE, title="Lease")
        return Answer(answer=f'"{QUOTE}" [C1].')


class Fake:  # an LLM helper leaf: `await leaf(x)` -> `.response`
    def __init__(self, response: BaseModel) -> None:
        self.response, self.seen = response, []

    async def __call__(self, x: BaseModel) -> Fake:
        self.seen.append(x)
        return self


async def job_result(client, job_id: str) -> dict:
    for _ in range(500):
        if (job := (await client.get(f"/api/jobs/{job_id}")).json())["status"] != "running":
            assert job["status"] == "ok", job["error"]
            return job
        await asyncio.sleep(0.01)
    raise AssertionError("job did not finish")


async def test_blame_repair_fit_adapt_stored_runs_to_operad_train(client, monkeypatch):
    from operad_dashboard import optimize

    from operad.optim import BlameDecision, BlamerAgent, RewriteAgent, RewriteOutput
    from operad.optim.losses import JudgeOutput, RubricJudge

    fakes = {BlamerAgent: Fake(BlameDecision(kind="node", node_path="1", critique="Use only real markers.")),
             RewriteAgent: Fake(RewriteOutput(text=FIX)), RubricJudge: Fake(JudgeOutput(score=0.2, critique="bad"))}  # fmt: skip
    monkeypatch.setattr(optimize, "llm", fakes.__getitem__)
    wf = Sequential(Upper(), Fixable())
    spec = wf.to_spec().model_dump(mode="json")
    runs = []
    for text in ("lease?", "rent?"):
        body = {"spec": spec, "output": (await wf.invoke(Q(text=text))).model_dump(mode="json"), "name": "lease"}
        runs.append((await client.post("/api/runs", json=body)).json()["run_id"])

    verdict = (await client.post(f"/api/runs/{runs[0]}/blame", json={"critique": "Fabricated [C9]."})).json()
    assert verdict["kind"] == "node" and verdict["target_paths"] == ["1"] and verdict["severity"] == 1.0
    assert verdict["targeted_critiques"] == {"1": "Use only real markers."}
    assert fakes[RubricJudge].seen[0].rubric == "Fabricated [C9]." and fakes[BlamerAgent].seen[0].input == '{"text": "lease?"}'

    body = {"trainable": ["1.task"], "canary_run_ids": [runs[1]]}
    r = await client.post(f"/api/runs/{runs[0]}/repair", json=body)
    assert r.status_code == 202
    job = await job_result(client, r.json()["job_id"])
    res = job["result"]
    assert res["blame"]["kind"] == "node" and not res["abstained"] and res["canary"]["mean"] == 1.0
    assert [(d["path"], d["new"]) for d in res["diff"]] == [("1.task", FIX)] and res["after"]["predicted"]["answer"].endswith("[C1].")
    assert {"event": "node_end", "node_class": "Sequential", "status": "ok"}.items() <= job["events"][0].items()
    (row,) = [w for w in (await client.get("/api/workflows")).json() if w["digest"] == res["digest"]]
    assert row["aliases"] == {"repair": res["digest"]}

    digest = spec["spec_digest"]
    assert (await client.post(f"/api/workflows/{digest}/fit", json={})).status_code == 400
    both = {"train_run_ids": runs[:1], "val_run_ids": runs[:1]}
    assert (await client.post(f"/api/workflows/{digest}/fit", json=both)).status_code == 400
    body = {"train_run_ids": runs[:1], "val_run_ids": runs[1:], "steps": 1, "trainable": ["1.task"]}
    res = (await job_result(client, (await client.post(f"/api/workflows/{digest}/fit", json=body)).json()["job_id"]))["result"]
    assert res["val_history"] == [0.0, 1.0] and [d["path"] for d in res["diffs"]] == ["1.task"] and res["digest"] != digest
    best = next(c for c in res["candidates"] if c["digest"] == res["digest"])
    assert best["quality"] == 1.0 and best["cost_microusd"] == 0 and len(best["ci"]) == 2 and "p95_ms" in best
    assert (await client.post("/api/runs/x/blame", json={})).status_code == 404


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


async def test_jobs_are_spend_capped_bounded_one_per_kind_and_judged_per_sample(client, monkeypatch):
    from operad_dashboard import optimize

    from operad.eval import EvalContext
    from operad.optim.losses import JudgeOutput

    judge, gate, caps = Fake(JudgeOutput(score=0.5, critique="meh")), asyncio.Event(), []
    monkeypatch.setattr(optimize, "llm", lambda cls: judge)
    crit, ctx = optimize.StudioCriterion(None), lambda e: EvalContext(sample_id="s", input={}, predicted="x", expected=e)
    assert (await crit(ctx(None))).score == 1.0 and not judge.seen  # unlabeled + no critique: grounding only
    assert (await crit(ctx("y"))).score == 0.5 and judge.seen[0].rubric == optimize.EXPECTED_RUBRIC

    async def held(*a, **kw):
        caps.append(current_context().budget.max_cost_microusd)
        await gate.wait()
        raise RuntimeError("stop")

    monkeypatch.setattr(optimize, "repair", held)
    wf = Sequential(Upper(), Cite())
    body = {"spec": wf.to_spec().model_dump(mode="json"), "output": (await wf.invoke(Q(text="q"))).model_dump(mode="json")}
    run = (await client.post("/api/runs", json=body)).json()["run_id"]
    job = (await client.post(f"/api/runs/{run}/repair", json={})).json()["job_id"]
    assert (await client.post(f"/api/runs/{run}/repair", json={})).status_code == 409
    assert (await client.post(f"/api/runs/{run}/repair", json={"canary_run_ids": [run] * 17})).status_code == 422
    fit = {"train_run_ids": ["a"], "val_run_ids": ["b"], "steps": 21}
    assert (await client.post(f"/api/workflows/{body['spec']['spec_digest']}/fit", json=fit)).status_code == 422
    gate.set()
    while (await client.get(f"/api/jobs/{job}")).json()["status"] == "running":
        await asyncio.sleep(0.01)
    job = (await client.post(f"/api/runs/{run}/repair", json={"max_cost_microusd": 5})).json()["job_id"]
    while (await client.get(f"/api/jobs/{job}")).json()["status"] == "running":
        await asyncio.sleep(0.01)
    assert caps == [optimize.DEFAULT_CAP, 5]
