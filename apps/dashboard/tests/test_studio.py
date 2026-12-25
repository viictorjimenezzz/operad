"""Offline Studio API: ingest + trace evidence, live run + SSE, from_intent, registry, optimizer jobs, bundles."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from operad_dashboard.app import create_app
from pydantic import BaseModel

from operad import Agent, ImagePart, Module, Sequential, WorkflowSpec
from operad.core.build import coerce
from operad.ir.spec import allow_imports
from operad.platform.sidecar import Pin
from operad.runtime.context import current_context
from operad.utils.errors import GatewayError

allow_imports(__name__)  # test-local workflow classes round-trip through the Studio registry
JSON = {"content-type": "application/json"}

QUOTE = "The notice period is thirty days"


class Q(BaseModel):
    text: str


class Answer(BaseModel):
    answer: str


class Upper(Agent):  # FakeLeaf-style: never touches a provider
    input, output = Q, Q

    async def forward(self, x: Q) -> Q:
        return coerce(self.output, {"text": x.text.upper()})


class Tenant(Agent):  # answers with the run's tenant; spends nothing, but a 0 cap trips the budget check
    input, output = Q, Q

    async def forward(self, x: Q) -> Q:
        current_context().budget.check()
        return coerce(self.output, {"text": str(current_context().tenant)})


class Boom(Agent):  # fails during the run
    input, output = Q, Q

    async def forward(self, x: Q) -> Q:
        raise ValueError("bad schema") if x.text == "value" else GatewayError(503, "down")


class Pic(BaseModel):
    photo: ImagePart


class Look(Agent):
    input, output = Pic, Q

    async def forward(self, x: Pic) -> Q:
        return coerce(self.output, {"text": "seen"})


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
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://localhost") as c:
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
    assert c1["alias"] == "C1" and c1["handle"].startswith("knowledge-cite-") and c1["receipt"].startswith("Lease | ")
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
    (rs,) = (await client.get(f"/api/runs/{run_id}/otel")).json()["resourceSpans"]
    (scope,) = rs["scopeSpans"]
    assert rs["resource"]["attributes"] == [{"key": "service.name", "value": {"stringValue": "operad"}}]
    root, *kids = scope["spans"]
    assert root["traceId"] == run_id and "parentSpanId" not in root and {k["parentSpanId"] for k in kids} == {root["spanId"]}
    assert (await client.get("/api/runs/nope/otel")).status_code == 404


async def test_invoke_is_synchronous_persisted_and_tenant_scoped(client):
    digest = (await client.post("/api/workflows", json={"name": "who", "spec": Tenant().to_spec().model_dump(mode="json")})).json()["digest"]
    url, tenant = f"/api/workflows/{digest}/invoke", {"X-Uthereal-Tenant": "t-a"}
    r = await client.post(url, json={"input": {"text": "hi"}}, headers=tenant)
    run_id = r.headers["x-operad-run-id"]
    assert r.status_code == 200 and r.json()["response"] == {"text": "t-a"} and r.json()["run_id"] == run_id
    assert r.headers["x-uth-cost-microusd"] == "0" and (await client.get(f"/api/runs/{run_id}")).json()["status"] == "ok"
    assert (await client.get(f"/api/runs/{run_id}/otel")).status_code == 200
    assert (await client.post(url, json={"input": {"text": "hi"}})).json()["response"] == {"text": "None"}  # local default
    queued = (await client.post(f"/api/workflows/{digest}/runs", json={"input": {"text": "hi"}}, headers=tenant)).json()
    await client.get(f"/api/runs/{queued['run_id']}/events")
    assert (await client.get(f"/api/runs/{queued['run_id']}")).json()["output"] == {"text": "t-a"}
    r = await client.post(url, json={"input": {"text": "hi"}, "max_cost_microusd": 0})
    assert r.status_code == 402 and r.json()["run_id"] == r.headers["x-operad-run-id"]
    assert (await client.get(f"/api/runs/{r.json()['run_id']}")).json()["status"] == "error"
    for body, headers in (({"input": {"nope": 1}}, {}), ({"input": {"text": "hi"}}, {"X-Uthereal-Tenant": "t;operation=x"})):
        r = await client.post(url, json=body, headers=headers)  # rejected requests: 422, no run
        assert r.status_code == 422 and "x-operad-run-id" not in r.headers
    assert (await client.post(url, json={"input": {"text": "hi"}}, headers={"X-Uthereal-Tenant": ""})).json()["response"] == {"text": "None"}
    assert (await client.post(f"/api/workflows/{'0' * 64}/invoke", json={})).status_code == 404
    digest = (await client.post("/api/workflows", json={"name": "boom", "spec": Boom().to_spec().model_dump(mode="json")})).json()["digest"]
    for text, status in (("value", 500), ("gateway", 502)):  # failures during the run: model/schema fault, service
        assert (await client.post(f"/api/workflows/{digest}/invoke", json={"input": {"text": text}})).status_code == status
    gone = json.loads(json.dumps(Upper().to_spec().model_dump(mode="json")).replace(f"{__name__}:Upper", f"{__name__}:Gone"))
    gone["spec_digest"] = ""
    digest = (await client.post("/api/workflows", json={"name": "gone", "spec": gone})).json()["digest"]
    r = await client.post(f"/api/workflows/{digest}/invoke", json={"input": {"text": "hi"}})
    assert r.status_code == 422 and "invalid_spec" in r.json()["detail"]  # an unloadable stored spec, never a 500


async def test_runs_list_filters_by_stored_or_request_tenant(client):
    digest = (await client.post("/api/workflows", json={"name": "who", "spec": Tenant().to_spec().model_dump(mode="json")})).json()["digest"]
    ids = {}
    for t in ("t-a", "t-b", None):
        r = await client.post(f"/api/workflows/{digest}/invoke", json={"input": {"text": "hi"}}, headers={"X-Uthereal-Tenant": t} if t else {})
        ids[t] = r.headers["x-operad-run-id"]

    async def listed(query: str = "", **headers: str) -> set[str]:
        return {r["run_id"] for r in (await client.get(f"/api/runs{query}", headers=headers)).json()}

    assert await listed() == set(ids.values()) == await listed("?scoped=false")  # default: every run
    assert await listed("?tenant=t-a") == {ids["t-a"]} and await listed("?tenant=nobody") == set()
    assert await listed("?scoped=true", **{"X-Uthereal-Tenant": "t-b"}) == {ids["t-b"]} and await listed("?scoped=true") == {ids[None]}
    for bad in ("?tenant=a;b", "?tenant=", "?scoped=true&tenant=t-a"):
        assert (await client.get(f"/api/runs{bad}")).status_code == 422


async def test_reruns_use_the_raw_input_under_the_runs_tenant(client, monkeypatch):
    from operad_dashboard import optimize

    from operad import WorkflowOutput

    seen = []

    async def blame(s, out, body):
        seen.append((current_context().tenant, s.input))
        return {}

    monkeypatch.setattr(optimize, "blame", blame)
    digest = (await client.post("/api/workflows", json={"name": "look", "spec": Look().to_spec().model_dump(mode="json")})).json()["digest"]
    x = {"photo": {"data_base64": "iVBORw0KGgo="}}
    r = await client.post(f"/api/workflows/{digest}/invoke", json={"input": x}, headers={"X-Uthereal-Tenant": "t-a"})
    run_id = r.json()["run_id"]
    assert (await client.get(f"/api/runs/{run_id}")).json()["tenant"] == "t-a"
    assert (await client.post(f"/api/runs/{run_id}/blame", json={})).status_code == 200 and seen == [("t-a", x)]
    redacted = optimize.sample(run_id, {}, WorkflowOutput.model_validate(r.json())).input  # an ingested run's input
    with pytest.raises(ValueError, match="not image data"):
        ImagePart.model_validate(redacted["photo"])


async def test_from_intent_registry_promote_and_listing(client, monkeypatch):
    from operad.ir import intent

    async def fake_from_intent(goal, *, knowledge=(), **kw):
        assert goal == "shout it" and list(knowledge) == ["db"] and current_context().tenant == "t-x"
        return Sequential(Upper(), Upper())

    monkeypatch.setattr(intent, "from_intent", fake_from_intent)
    r = (await client.post("/api/workflows/from_intent", json={"goal": "shout it", "knowledge": ["db"], "name": "w"}, headers={"X-Uthereal-Tenant": "t-x"})).json()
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
                    "mean_cost_microusd": 650.0, "p50_latency_ms": 30, "p95_latency_ms": 40, "source": "baselines/day0_monolithic.json",
                    "secondary": {}, "errors": None, "metric": "fact_score"}  # fmt: skip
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
    assert (await client.get("/api/cassettes/a.jsonl")).json() == [{
        "key": "k1", "kind": "llm", "model": None, "cost_microusd": None, "latency_ms": None,
        "request": None, "response": {"x": 1}, "response_preview": '{"x": 1}',
    }]
    assert (await client.get("/api/health")).json()["knowledge_url"] == "http://127.0.0.1:9"


async def test_benchmarks_wave3_results_vision_gates_1_to_5(client, tmp_path, monkeypatch):
    """Trimmed real-shaped Wave 3 files (benchmarks/foundry_workflows/results/w3_*): the latest wave's evidence wins."""
    root = tmp_path / "b"
    (root / "baselines").mkdir(parents=True)
    (root / "results").mkdir()
    put = lambda name, doc: (root / name).write_text(json.dumps(doc))  # noqa: E731
    card = lambda mean, cost, **kw: {"n": 66, "mean": mean, "cost_microusd_mean": cost, "grounding_vetoes": 0, "errors": 0, **kw}  # noqa: E731
    boot = lambda d, lo, hi, v: {"mean_delta": d, "ci_low": lo, "ci_high": hi, "p_ge_zero": 0.8, "n": 66, "verdict": v}  # noqa: E731
    a = {"split": "val", "n": 24, "primary_metric": "numerical_accuracy_tol", "primary_mean": 0.7083, "secondary": {"verified_acc": 0.9565},
         "by_stratum": {}, "citation_grounding_rate": 1.0, "mean_cost_microusd": 652.7, "p50_latency_ms": 30269, "errors": 0}  # fmt: skip
    put("baselines/day0_monolithic.json", {"t2-ragbench": a})
    summary = lambda name, mean, cost, p50, **kw: {"name": name, "suite": "t2-ragbench", "split": "val", "n": 24, "primary_metric": "verified_acc",  # noqa: E731
                                                   "primary_mean": mean, "per_stratum": {}, "citation_grounding_rate": 1.0, "errors": 0,
                                                   "cost_microusd_mean": cost, "latency_p50_ms": p50, **kw}  # fmt: skip
    put("results/b2_seed.t2-ragbench.val.json", summary("b2_seed", 1.0, 291.5, 2372, secondary={"numerical_accuracy_tol": 0.75, "verified_acc": 0.99}))
    put("results/b_seed.t2-ragbench.val.json", summary("b_seed", 1.0, 1.0, 1, secondary={"verified_acc": 1.0}))  # older generation: not Gate 1's arm
    put("results/w3_pareto_front1.t2-ragbench.val.json", summary("w3_pareto_front1", 1.0, 290.0, 15))  # replay latency: not a Gate 1 arm
    luna = {"solve.writer.config": {"model": "gpt-6-luna"}}
    put("results/w3_pareto_fit.t2-ragbench.json", {"suite": "t2-ragbench", "mode": "pareto", "steps": 6, "front": [{"values": {}}, {"values": luna}],
                                                   "chosen": {"values": luna, "mean": 0.9583}, "chosen_vs_teacher_val": boot(-0.04, -0.12, 0, "Yellow"),
                                                   "leak_check": {"solve.writer.rules": ["gold number '2019'"]}})  # fmt: skip
    put("results/w3_fit_quality.enterpriserag.json", {"suite": "enterpriserag", "mode": "quality", "val": {"fit_vs_seed": boot(0.064, 0.003, 0.144, "Green")},
                                                      "diffs": [{"path": "w.task"}], "leak_check": {"plan.rules": ["gold number '25'"]}, "leak_check_edited": {"w.task": []}})  # fmt: skip
    put("results/gate3_report.json", {"all": {"n": 41, "top1_pct": 87.5, "gate_kinds_dg_cf_nf": {"precision_pct": 80.0}}})  # Wave 2: superseded
    kinds = {k: {"tp": tp, "predicted": p} for k, tp, p in (("data_gap", 5, 5), ("control_flow", 6, 6), ("no_fault", 8, 9))}
    put("results/w3_gate3_report.after_fix.json", {"all": {"n": 59, "top1_pct": 86.7, "abstention_per_kind": kinds,
                                                           "abstention_pooled_4_kinds": {"precision_pct": 96.3, "recall_pct": 89.7}},
                                                   "repair": {"n": 16, "collateral_edits": 0, "pinned_intact": "16/16"}})  # fmt: skip
    put("results/w3_holdout_gate4.enterpriserag.json", {"suite": "enterpriserag", "seed": card(0.7435, 699.2), "fit_quality": card(0.7532, 709.8),
                                                        "fit_vs_seed": boot(0.0098, -0.042, 0.058, "Yellow")})  # fmt: skip
    put("results/w3_holdout_gate5.t2-ragbench.json", {"suite": "t2-ragbench", "teacher": card(0.9697, 2781.9), "candidate": card(0.9848, 564.2),
                                                      "candidate_vs_teacher": boot(0.0152, 0, 0.045, "Yellow"), "cost_cut": 0.7972,
                                                      "wall_p95_cut": 0.2199, "model_latency_p95_cut": -0.3294})  # fmt: skip
    put("results/w3_replay_parity.h7.t2-ragbench.json", {"suite": "t2-ragbench", "name": "holdout_pareto_candidate", "traces": 66,
                                                         "traces_replayed": 66, "trace_digest_mismatches": [], "scorecard_identical": True,
                                                         "pythonhashseed": "7", "recorded_pythonhashseed": "1", "cassette_misses": {},
                                                         "replay_live_spend": {"microusd": 0}})  # fmt: skip
    for sidecar in ("w3_gate3_cases.json", "w3_replay_holdout_pareto_candidate.h7.t2-ragbench.holdout.json", "b2_seed.t2-ragbench.val.traces.json"):
        put(f"results/{sidecar}", {"x": 1})
    put("results/w3_holdout_gate5.enterpriserag.json", {"suite": "enterpriserag"})  # truncated -> error
    put("results/w3_replay_parity.h4242.t2-ragbench.json", {"traces": 1, "traces_replayed": 1, "trace_digest_mismatches": [],
                                                            "scorecard_identical": True})  # no suite -> error, never a 500  # fmt: skip
    put("results/holdout_gate5.t2-ragbench.json", {"suite": "t2-ragbench"})  # older wave, malformed -> error only
    monkeypatch.setenv("OPERAD_BENCHMARKS_DIR", str(root))
    b = (await client.get("/api/benchmarks")).json()
    assert [e["file"] for e in b["errors"]] == ["results/holdout_gate5.t2-ragbench.json", "results/w3_holdout_gate5.enterpriserag.json",
                                               "results/w3_replay_parity.h4242.t2-ragbench.json"]  # fmt: skip
    (suite,) = b["suites"]
    assert (suite["primary_metric"], suite["gate_metric"]) == ("numerical_accuracy_tol", "verified_acc") and [x["arm"] for x in suite["arms"]] == ["baseline_a", "b2_seed", "b_seed", "w3_pareto_front1"]
    seed = suite["arms"][1]  # Wave 3 primary metric verified_acc re-keyed under the suite's raw primary
    assert (seed["metric"], seed["primary_mean"], seed["secondary"]["verified_acc"]) == ("verified_acc", 0.75, 1.0)
    (fit,) = suite["fits"]
    assert (fit["chosen"], fit["leaks"]) == ("w3_pareto_front1", 1)
    g1, g2, g3, g4, g5 = b["gates"]
    assert [g["status"] for g in b["gates"]] == ["pending", "pending", "pass", "fail", "fail"]
    assert [(c["label"], c["ok"]) for c in g1["checks"]] == [("t2-ragbench val verified_acc (b2_seed)", None), ("t2-ragbench val cost µUSD", True),
                                                             ("t2-ragbench val p50 ms", True), ("t2-ragbench val p95 ms", None)]  # no bootstrap / no A p95  # fmt: skip
    assert [c["ok"] for c in g2["checks"]] == [None, True, True, None, None, None]  # build rejection, abstention, termination, Baseline C unmeasured
    assert [c["value"] for c in g3["checks"]] == [59, 86.7, 95.0, "96.3 / 89.7", 0, "16/16"]
    assert [c["ok"] for c in g4["checks"]] == [False, None, True, True, None]  # holdout Yellow (val Green: text), no baseline_c / canary
    assert "(val +6.4 pp" in g4["checks"][0]["value"]
    assert [(c["value"], c["ok"]) for c in g5["checks"]] == [("-79.7% (2,782 → 564 µUSD)", True),
                                                             ("0.970 → 0.985 (+1.5 pp [+0.0 pp, +4.5 pp] Yellow)", True),
                                                             ("+32.9% / -22.0%", False), ("66/66 traces × 1 replays", True)]  # fmt: skip
    assert [(c["threshold"], c["evidence"]) for c in (g1["checks"][1], g3["checks"][0], g5["checks"][-1])] == [  # each criterion's threshold + files
        ("< A", ["results/b2_seed.t2-ragbench.val.json", "baselines/day0_monolithic.json"]), (">= 40", ["results/w3_gate3_report.after_fix.json"]),
        ("all identical, cross-seed, 0 misses, $0", ["results/w3_replay_parity.h7.t2-ragbench.json"])]  # fmt: skip
    assert (g2["checks"][0]["threshold"], g2["checks"][0]["evidence"]) == ("all rejected, 0 provider calls", [])  # unmeasured



def test_gates_per_suite_latest_wave_gate5_any_suite_and_guarded():
    from operad_dashboard.scorecards import gates

    boot = lambda d, lo: {"mean_delta": d, "ci_low": lo, "ci_high": 0.1, "verdict": "Yellow"}  # noqa: E731
    card = {"mean": 0.9, "cost_microusd_mean": 100, "grounding_vetoes": 0}
    g5 = lambda s, lo: {"suite": s, "teacher": card, "candidate": card, "candidate_vs_teacher": boot(0.0, lo), "cost_cut": 0.5, "wall_p95_cut": 0.1}  # noqa: E731
    parity = lambda s: {"suite": s, "name": "holdout_pareto_candidate", "traces": 2, "traces_replayed": 2, "trace_digest_mismatches": [],  # noqa: E731
                        "scorecard_identical": True, "pythonhashseed": "7", "recorded_pythonhashseed": "1", "replay_live_spend": {"microusd": 0}}  # fmt: skip
    g4 = lambda s, v: {"suite": s, "fit_vs_seed": {**boot(0.05, 0.01), "verdict": v}, "fit_quality": card}  # noqa: E731
    ev = {"holdout_gate5": [((3, False, "w3_", True, 0), g5("a", 0.0)), ((3, False, "w3_", True, 0), g5("b", -0.02))],  # b: mean +0.0 but CI low -2 pp
          "replay_parity": [((3, False, "w3_", True, 0), parity("a")), ((3, False, "w3_", True, 0), parity("b"))],
          "holdout_gate4": [((1, False, "w1_", True, 0), g4("a", "Green")), ((2, False, "w2_", True, 0), g4("a", "Red")), ((0, False, "", True, 0), g4("b", "Green"))]}  # fmt: skip
    _, _, _, gate4, gate5 = gates([], {}, ev, {})
    assert [c["label"] for c in gate4["checks"] if c["ok"] is False] == ["a holdout fit vs Day-0 seed"]  # a: wave 2; b: its own wave 0
    assert len(gate4["checks"]) == 10 and gate5["status"] == "pass"  # suite a meets every Gate 5 criterion
    assert [c["ok"] for c in gate5["checks"] if "quality" in c["label"]] == [True, False]
    broken = gates([{"suite": "s", "split": "val", "gate_metric": "m", "primary_metric": "m",
                     "arms": [{"arm": "baseline_a", "n": 1}, {"arm": "b_seed"}]}], {}, {}, {})  # a malformed arm  # fmt: skip
    assert broken[0]["status"] == "pending" and broken[0]["checks"][0]["label"] == "evaluation error"


def test_benchmarks_wave4_val60_beats_wave3_and_gate5_passes(tmp_path):
    """Real-shaped orch-optim Wave 4 files (`w4_*`, enterpriserag `val60` pareto fit) supersede failing Wave 3 evidence."""
    from operad_dashboard.scorecards import benchmarks

    (tmp_path / "results").mkdir()
    put = lambda name, doc: (tmp_path / "results" / name).write_text(json.dumps(doc))  # noqa: E731
    card = lambda mean, cost, p95: {"n": 60, "mean": mean, "per_stratum": {"basic": mean}, "cost_microusd_mean": cost, "latency_p50_ms": 1900,  # noqa: E731
                                    "latency_p95_ms": 5100, "grounding_vetoes": 0, "errors": 0, "model_latency_ms": {"p50": 1800, "p95": p95}}  # fmt: skip
    boot = lambda d, lo, hi: {"mean_delta": d, "ci_low": lo, "ci_high": hi, "p_ge_zero": 0.6, "n": 60, "verdict": "Yellow"}  # noqa: E731
    spend = {"microusd": 0, "new_effects": {}, "search_lexical_fallbacks": 0}
    parity = lambda seed, bad: {"suite": "enterpriserag", "name": "holdout_pareto_candidate", "excluded_fields": ["latency_p50_ms", "latency_p95_ms"],  # noqa: E731
                                "pythonhashseed": seed, "recorded_pythonhashseed": "1", "summary_identical": not bad, "scorecard_identical": not bad,
                                "traces": 60, "traces_replayed": 60, "trace_digest_mismatches": ["qst_0195"] * bad, "summary_field_diffs": [],
                                "cassette_misses": {}, "replay_live_spend": spend}  # fmt: skip
    gate5 = lambda cost_cut, p95_cut, b, cand: {"suite": "enterpriserag", "teacher": card(0.7435, 2950.0, 4600), "candidate": cand,  # noqa: E731
                                                "candidate_vs_teacher": b, "candidate_values": {"answer.config": {"model": "gpt-6-luna"}}, "cost_cut": cost_cut,
                                                "wall_p95_cut": 0.31, "model_latency_p95_cut": p95_cut, "model_latency_p50_cut": 0.2,
                                                "live_spend": {"teacher": spend, "candidate": spend}, "judge_cost_microusd": {"teacher": 0, "candidate": 0}}  # fmt: skip
    put("w3_holdout_gate5.enterpriserag.json", gate5(0.0, 0.0, boot(0.0, 0.0, 0.0), card(0.7435, 2950.0, 4600)))  # Wave 3: no cut
    put("w3_replay_parity.holdout_pareto_teacher.h7.enterpriserag.json", parity("7", True))  # Wave 3: 59/60
    put("w4_holdout_gate5.enterpriserag.json", gate5(0.6812, 0.3043, boot(0.0, -0.0083, 0.0167), card(0.7435, 940.4, 3200)))
    for seed in ("7", "4242"):  # cross-PYTHONHASHSEED replays of the recorded (seed 1) holdout run
        put(f"w4_replay_parity.h{seed}.enterpriserag.json", parity(seed, False))
    front = [{"values": {}, "mean": 0.70}, {"values": {"answer.config": {"model": "gpt-6-luna"}}, "mean": 0.69}]
    put("w4_pareto_fit.enterpriserag.json", {"suite": "enterpriserag", "mode": "pareto", "steps": 6, "front": front, "chosen": front[1],
                                            "chosen_vs_teacher_val": boot(-0.01, -0.04, 0.02), "live_spend": {"microusd": 51000}, "leak_check": {}})  # fmt: skip
    put("w4_pareto_front1.enterpriserag.val60.json", {"name": "w4_pareto_front1", "suite": "enterpriserag", "split": "val60", "n": 60,
                                                     "primary_metric": "fact_score", "primary_mean": 0.69, "citation_grounding_rate": 1.0,
                                                     "errors": 0, "cost_microusd_mean": 950.0, "latency_p95_ms": 3300})  # fmt: skip
    b = benchmarks(tmp_path)
    assert b["errors"] == []
    (row,) = b["suites"]
    assert (row["split"], [a["arm"] for a in row["arms"]], [f["chosen"] for f in row["fits"]]) == ("val60", ["w4_pareto_front1"], ["w4_pareto_front1"])
    g5 = b["gates"][4]
    assert g5["status"] == "pass" and [c["value"] for c in g5["checks"]] == [
        "-68.1% (2,950 → 940 µUSD)", "0.744 → 0.744 (+0.0 pp [-0.8 pp, +1.7 pp] Yellow)", "-30.4% / -31.0%", "60/60 traces × 2 replays"]
    put("w4_replay_parity.h1.enterpriserag.json", parity("1", False))  # replayed under the recording's own seed: no evidence
    g5 = benchmarks(tmp_path)["gates"][4]
    assert g5["status"] == "fail" and (g5["checks"][-1]["value"], g5["checks"][-1]["ok"]) == ("60/60 traces × 3 replays", False)


def test_benchmarks_wave4b_variant_prefix_val_split_and_skipped_records(tmp_path):
    """Real-shaped orch-optim W4/W4b names: `w4b_axes_` evidence pairs with its own fit run, `val_split` attaches the
    fit to `val60`, a `.blocked.json` fit record (no frames row here) and a `_probe.json` service log are not errors; a multi-segment
    run variant parses, and `w4b_` ranks after `w4_`."""
    from operad_dashboard.scorecards import _stem, _wave, benchmarks

    (tmp_path / "results").mkdir()
    put = lambda name, doc: (tmp_path / "results" / name).write_text(json.dumps(doc))  # noqa: E731
    boot = lambda d: {"mean_delta": d, "ci_low": d - 0.1, "ci_high": d + 0.1, "p_ge_zero": 0.8, "n": 20, "verdict": "Yellow"}  # noqa: E731
    fit = lambda suite, split, d: {"suite": suite, "mode": "quality", "steps": 8, "val_split": split, "val": {"fit_vs_seed": boot(d)},  # noqa: E731
                                   "diffs": [], "leak_check_edited": {}, "canary_rejections": 0}  # fmt: skip
    card = {"n": 40, "mean": 0.725, "per_stratum": {}, "cost_microusd_mean": 1100.2, "grounding_vetoes": 0, "errors": 1}
    put("w4b_axes_holdout_gate4.frames.json", {"suite": "frames", "n": 40, "seed": card, "fit_quality": card, "fit_vs_seed": boot(0.0)})
    put("w4b_axes_fit_quality.frames.json", fit("frames", "val", 0.1))
    put("w4b_run1_fit_quality.frames.json", fit("frames", "val", 0.0))  # same wave, another run: not the gate's fit
    put("w4_fit_quality.enterpriserag.json", fit("enterpriserag", "val60", 0.174))
    put("w4_fit_seed.enterpriserag.val60.json", {"name": "w4_fit_seed", "suite": "enterpriserag", "split": "val60", "n": 60,
                                                 "primary_metric": "fact_score", "primary_mean": 0.5567})  # fmt: skip
    put("w4_fit_quality.frames.blocked.json", {"suite": "frames", "mode": "quality", "status": "blocked: 0 proposals", "val": {}})
    put("w4_legal_probe.json", {"rounds": 13, "healthy": False, "probes": []})
    b = benchmarks(tmp_path)
    assert b["errors"] == []
    (row,) = b["suites"]
    assert (row["split"], [f["source"] for f in row["fits"]]) == ("val60", ["results/w4_fit_quality.enterpriserag.json"])
    (frames,) = [c for c in b["gates"][3]["checks"] if c["label"] == "frames holdout fit vs Day-0 seed"]
    assert "(val +10.0 pp" in frames["value"]
    assert _stem("w4b_axes_v2_holdout_gate4.frames.json")[0] == "w4b_axes_v2_"
    assert _wave("w4_holdout_gate4.x.json") < _wave("w4b_holdout_gate4.x.json") == _wave("w4b_axes_holdout_gate4.x.json")


def test_benchmarks_wave5_gate1_and_gate2_evidence(tmp_path):
    """Real-shaped orch-optim Wave 5 `evidence/w5_gate*` envelopes (`gates.py`): Gate 1 passes on a Green paired
    bootstrap vs Baseline A at lower cost / p50 / p95; Gate 2 passes with all four files and is pending without
    Baseline C; `w5_` supersedes `w4b_`, a `gate1_probe` is skipped, and the `pass` field is never trusted."""
    from operad_dashboard.scorecards import _wave, benchmarks

    for sub in ("baselines", "results", "evidence"):
        (tmp_path / sub).mkdir()
    put = lambda name, doc: (tmp_path / name).write_text(json.dumps({"wave": 5, **doc}))  # noqa: E731
    boot = lambda d, n, v: {"B": 2000, "seed": 0, "mean_delta": d, "ci_low": d - 0.05, "ci_high": d + 0.05, "p_ge_zero": 0.9, "n": n, "verdict": v}  # noqa: E731
    arm = lambda name, n, mean, cost, p50, p95: {"arm": name, "n": n, "errors": 0, "mean": mean, "cost_microusd_mean": cost,  # noqa: E731
                                                 "p50_latency_ms": p50, "p95_latency_ms": p95}  # fmt: skip
    a = {"split": "val", "n": 24, "primary_metric": "verified_acc", "primary_mean": 0.9, "citation_grounding_rate": 1.0, "mean_cost_microusd": 653.0}
    put("baselines/day0_monolithic.json", {"t2-ragbench": a})  # its point-means row is superseded by the evidence below
    put("results/w5_seed_v2.t2-ragbench.val.json", {"suite": "t2-ragbench", "split": "val", "n": 24, "primary_metric": "verified_acc",
                                                    "primary_mean": 0.99, "citation_grounding_rate": 1.0, "errors": 0})  # fmt: skip
    put("results/w5_holdout_gate4.frames.json", {"suite": "frames", "seed": {"grounding_vetoes": 0}, "fit_quality": {"grounding_vetoes": 0},
                                                 "fit_vs_seed": boot(0.0, 40, "Yellow")})  # fmt: skip
    g1 = lambda v: {"gate": 1, "check": "seed_vs_baseline_a", "suite": "t2-ragbench", "split": "val", "metric": "verified_acc", "pass": False,  # noqa: E731
                    "bootstrap": boot(0.09, 23, v), "seed": arm("w5_seed_v2", 24, 0.99, 306, 19274, 39281), "baseline_a": arm("baseline_a", 23, 0.9, 653, 31076, 42959)}  # fmt: skip
    put("evidence/w4b_gate1_seed_vs_a.t2-ragbench.val.json", g1("Yellow"))  # older wave: superseded
    put("evidence/w5_gate1_seed_vs_a.t2-ragbench.val.json", g1("Green"))  # `pass` False: Studio re-derives (23 paired of A's 23)
    put("evidence/w5_gate1_probe.legalbench-rag.json", {"gate": 1, "check": "knowledge_probe", "suite": "legalbench-rag", "pass": False, "status": 503})
    put("evidence/w5_gate2_build_rejection.json", {"gate": 2, "check": "build_rejection", "pass": True, "rejected": 21, "total": 21, "provider_calls": 0})
    put("evidence/w5_gate2_abstention.json", {"gate": 2, "check": "abstention", "pass": True, "clean_abstentions": 22, "unrecorded": 22,
                                              "fabricated_markers": 0, "answerable_controls": 8, "controls_answered": 8})  # fmt: skip
    put("evidence/w5_gate2_bounded_termination.json", {"gate": 2, "check": "bounded_termination", "pass": True, "bounded": 10, "total": 10, "provider_calls": 0})
    b = benchmarks(tmp_path)
    assert b["errors"] == [] and [g["status"] for g in b["gates"][:2]] == ["pass", "pending"]
    assert [c["value"] for c in b["gates"][0]["checks"]] == ["0.990 vs 0.900 (+9.0 pp [+4.0 pp, +14.0 pp] Green, n 23/24)",
                                                             "306 vs A 653", "19,274 vs A 31,076", "39,281 vs A 42,959"]  # fmt: skip
    assert [c["ok"] for c in b["gates"][1]["checks"]] == [True, True, True, True, True, True, True, None]  # no Baseline C yet
    model = lambda p50, p95: {"p50": p50, "p95": p95}  # noqa: E731
    card = lambda name, cost, lat, veto: {"arm": name, "mean": 0.73, "cost_microusd_mean": cost, "model_latency_ms": lat, "veto_rate": veto}  # noqa: E731
    put("evidence/w5_gate2_baseline_c.enterpriserag.val.json", {"gate": 2, "check": "baseline_c_ablation", "suite": "enterpriserag", "split": "val",
                                                                "verified": card("w5_seed_v2", 655, model(9000, 15000), 0.0),
                                                                "blind": card("w5_baseline_c", 900, model(12000, 21000), 0.1), "bootstrap": boot(-0.02, 30, "Yellow")})  # fmt: skip
    g2 = benchmarks(tmp_path)["gates"][1]
    assert g2["status"] == "pass" and [c["value"] for c in g2["checks"][-4:]] == ["655 vs blind 900", "9,000 / 15,000 vs blind 12,000 / 21,000",
                                                                                  "0% vs blind 10%", "0.730 vs 0.730 (-2.0 pp [-7.0 pp, +3.0 pp] Yellow)"]  # fmt: skip
    put("evidence/w5_gate2_bounded_termination.json", {"gate": 2, "check": "bounded_termination", "pass": True, "bounded": 9, "total": 10, "provider_calls": 0})
    put("evidence/w5_gate1_seed_vs_a.t2-ragbench.val.json", {**g1("Green"), "baseline_a": arm("baseline_a", 24, 0.9, 653, 31076, 42959)})  # 1 A sample unpaired
    b = benchmarks(tmp_path)
    assert [g["status"] for g in b["gates"][:2]] == ["pending", "fail"]
    assert b["gates"][0]["checks"][0]["value"] == "incomplete: 23 paired of A 24, 0 seed errors (+9.0 pp [+4.0 pp, +14.0 pp] Green)"
    assert _wave("w4b_gate1_seed_vs_a.x.json") < _wave("w5_gate1_seed_vs_a.x.json")


def test_gate2_abstention_needs_answered_controls_and_a_stale_duplicate_never_decides(tmp_path):
    from operad_dashboard.scorecards import benchmarks

    for sub in ("results", "evidence"):
        (tmp_path / sub).mkdir()
    put = lambda name, answered, controls=8: (tmp_path / name).write_text(json.dumps({  # noqa: E731
        "gate": 2, "check": "abstention", "clean_abstentions": 22, "unrecorded": 22, "fabricated_markers": 0,
        "answerable_controls": controls, "controls_answered": answered}))  # fmt: skip
    check = lambda: next(c for c in benchmarks(tmp_path)["gates"][1]["checks"] if c["label"] == "answerable controls answered")  # noqa: E731
    put("evidence/w5_gate2_abstention.json", 0)  # always abstains: fails
    assert check()["ok"] is False and check()["value"] == "0/8"
    put("evidence/w5_gate2_abstention.json", 0, 0)
    assert check()["ok"] is None  # no controls: pending
    put("evidence/w5_gate2_abstention.json", 8)
    put("results/w5_gate2_abstention.json", 0)  # a stale copy of one wave's file: evidence/ wins
    put("evidence/w5_axes_gate2_abstention.json", 8)  # a run variant of the wave: the newest file wins
    assert check()["ok"] is True and len([c for c in benchmarks(tmp_path)["gates"][1]["checks"] if c["label"] == check()["label"]]) == 1


def test_gate1_latest_wave_per_suite_and_meta_bootstrap_row(tmp_path):
    """Wave 6 Finding #4: a suite's newer-wave `gate1_seed_vs_a` drops all its older-wave splits (no point-means row
    either); a suite with only older evidence keeps it; a `gate1_meta_bootstrap` file (`gates.py meta`) adds one pooled row."""
    from operad_dashboard.scorecards import benchmarks

    for sub in ("baselines", "results", "evidence"):
        (tmp_path / sub).mkdir()
    put = lambda name, doc: (tmp_path / name).write_text(json.dumps(doc))  # noqa: E731
    boot = {"mean_delta": 0.02, "ci_low": -0.03, "ci_high": 0.07, "n": 10, "verdict": "Yellow"}
    arm = {"arm": "seed", "n": 10, "errors": 0, "mean": 0.7, "cost_microusd_mean": 300, "p50_latency_ms": 2000, "p95_latency_ms": 5000}
    a = {**arm, "arm": "baseline_a", "mean": 0.68, "cost_microusd_mean": 900, "p50_latency_ms": 3000, "p95_latency_ms": 9000}
    g1 = lambda suite, split: {"suite": suite, "split": split, "metric": "m", "bootstrap": boot, "seed": arm, "baseline_a": a}  # noqa: E731
    put("baselines/day0_monolithic.json", {"x": {"split": "val", "n": 10, "primary_metric": "m", "primary_mean": 0.6}})
    put("results/w5_seed_v2.x.val.json", {"suite": "x", "split": "val", "n": 10, "primary_metric": "m", "primary_mean": 0.7, "errors": 0})
    for name in ("w5_gate1_seed_vs_a.x.val", "w5_gate1_seed_vs_a.x.holdout", "w6_gate1_seed_vs_a.x.holdout_fresh", "w5_gate1_seed_vs_a.y.val"):
        put(f"evidence/{name}.json", g1(*name.split(".")[1:]))
    labels = lambda: [c["label"] for c in benchmarks(tmp_path)["gates"][0]["checks"] if c["label"].endswith("vs A")]  # noqa: E731
    assert sorted(labels()) == ["x holdout_fresh m (seed) vs A", "y val m (seed) vs A"]
    assert len(benchmarks(tmp_path)["gates"][0]["checks"]) == 8
    suites = [{"suite": "x", "split": "holdout_fresh", "n_paired": 10}, {"suite": "y", "split": "val", "n_paired": 10}]
    cuts = {"cost": 0.6541, "model_p50": 0.5591, "model_p95": 0.7355, "wall_p50_n_weighted_mean_of_suite_cuts": 0.3864,
            "wall_p95_n_weighted_mean_of_suite_cuts": 0.4417}  # fmt: skip
    meta = lambda v: {"gate": 1, "pooled": {"n_weighted": {**boot, "n": 20, "verdict": v}}, "pooled_cuts": cuts, "suites": suites}  # noqa: E731
    put("evidence/w7_gate1_meta_bootstrap.json", meta("Yellow"))  # `gates.py meta`
    b = benchmarks(tmp_path)
    assert b["errors"] == [] and labels()[-1] == "pooled meta-bootstrap (2 suites, n-weighted) vs A"
    assert (b["gates"][0]["checks"][-1]["ok"], b["gates"][0]["checks"][-1]["value"]) == (False,  # Yellow fails, as a per-suite row
        "+2.0 pp [-3.0 pp, +7.0 pp] Yellow, n 20 (x holdout_fresh n 10, y val n 10); cost -65.4%, wall p50 / p95 -38.6% / -44.2% (model -55.9% / -73.6%)")
    put("evidence/w7_gate1_meta_bootstrap.json", meta("Green"))
    b = benchmarks(tmp_path)
    assert b["gates"][0]["checks"][-1]["ok"] is True and b["gates"][0]["status"] == "fail"  # the per-suite quality rows stay Yellow


def test_gate4_newer_seed_ending_fit_supersedes_its_holdout_and_keeps_abstained(tmp_path):
    """A suite's newer-wave `fit_quality` that ended on the seed (no diff, or abstained) replaces its older holdout rows by
    one neutral row; a newer fit that shipped a diff keeps them. Gate 4 passes on one Green holdout at 0 vetoes / leaks and
    fails while a latest-wave row fails."""
    from operad_dashboard.scorecards import benchmarks

    (tmp_path / "results").mkdir()
    put = lambda name, doc: (tmp_path / "results" / name).write_text(json.dumps(doc))  # noqa: E731
    boot = lambda v: {"mean_delta": 0.1 if v == "Green" else -0.1, "ci_low": -0.2, "ci_high": 0.2, "p_ge_zero": 0.5, "n": 20, "verdict": v}  # noqa: E731
    holdout = lambda s, v: {"suite": s, "seed": {"grounding_vetoes": 0}, "fit_quality": {"grounding_vetoes": 0}, "fit_vs_seed": boot(v)}  # noqa: E731
    fit = lambda s, diffs, why=None: {"suite": s, "mode": "quality", "val": {"fit_vs_seed": boot("Yellow")}, "diffs": [{"path": p} for p in diffs],  # noqa: E731
                                      "leak_check_edited": {}, "canary_rejections": 0, "abstained": why is not None, "abstain_reason": why}  # fmt: skip
    put("w5_holdout_gate4.a.json", holdout("a", "Red"))
    put("w5_fit_quality.a.json", fit("a", ["w.task"]))
    put("w7_fit_quality.a.json", fit("a", []))  # newer, on the seed: supersedes the w5 Red
    put("w7_holdout_gate4.b.json", holdout("b", "Green"))
    put("w7_fit_quality.b.json", fit("b", ["w.examples"]))
    put("w5_holdout_gate4.c.json", holdout("c", "Red"))
    put("w7_fit_quality.c.json", fit("c", [], "confirm Red"))
    put("w7_fit_seed.c.val.json", {"suite": "c", "split": "val", "n": 20, "primary_mean": 0.5})
    b = benchmarks(tmp_path)
    g4 = b["gates"][3]
    assert b["errors"] == [] and g4["status"] == "pass"
    assert [(c["label"], c["value"], c["ok"]) for c in g4["checks"] if c["label"].endswith("(w7)")] == [
        ("a fit (w7)", "no change shipped (0 promotions; holdout preserved)", None), ("c fit (w7)", "abstained: confirm Red", None)]
    assert [c["ok"] for c in g4["checks"] if c["label"].startswith("b ")] == [True, None, True, True, None]
    (f,) = b["suites"][0]["fits"]
    assert (f["abstained"], f["abstain_reason"], f["diffs"]) == (True, "confirm Red", [])
    put("w5_holdout_gate4.d.json", holdout("d", "Red"))
    put("w7_fit_quality.d.json", fit("d", ["w.rules"]))  # newer, but shipped a diff: d keeps its latest holdout rows
    g4 = benchmarks(tmp_path)["gates"][3]
    assert g4["status"] == "fail" and [c["label"] for c in g4["checks"] if c["ok"] is False] == ["d holdout fit vs Day-0 seed"]


def test_gate4_baseline_c_row_bootstraps_fit_minus_blind_scores(tmp_path):
    """A `baseline_c_blind.<suite>.<split>` arm pairs its `scores` with the Gate 4 prefix's `holdout_fit_quality` arm on
    that split: fit - blind Green is an ok row with both files; without the arm the row stays pending."""
    from operad_dashboard.scorecards import benchmarks

    (tmp_path / "results").mkdir()
    put = lambda name, doc: (tmp_path / "results" / name).write_text(json.dumps(doc))  # noqa: E731
    arm = lambda name, xs: {"name": name, "suite": "t2", "split": "holdout", "n": len(xs), "primary_mean": sum(xs) / len(xs),  # noqa: E731
                            "scores": {f"s{i}": x for i, x in enumerate(xs)}}  # fmt: skip
    boot = {"mean_delta": 0.5, "ci_low": 0.3, "ci_high": 0.6, "p_ge_zero": 1.0, "n": 5, "verdict": "Green"}
    put("w7_holdout_gate4.t2.json", {"suite": "t2", "seed": {"grounding_vetoes": 0}, "fit_quality": {"grounding_vetoes": 0}, "fit_vs_seed": boot})
    put("w7_holdout_fit_quality.t2.holdout.json", arm("w7_holdout_fit_quality", [1, 1, 1, 1, 0]))
    row = lambda: benchmarks(tmp_path)["gates"][3]["checks"][1]  # noqa: E731
    assert (row()["label"], row()["value"], row()["ok"]) == ("t2 holdout fit vs blind rewrite (baseline_c)", "no holdout run", None)
    put("w8_baseline_c_blind.t2.holdout.json", arm("w8_baseline_c_blind", [0, 0, 1, 0, 0]))
    assert (row()["value"], row()["ok"], row()["evidence"]) == ("+60.0 pp [+20.0 pp, +100.0 pp] Green", True, [
        "results/w7_holdout_fit_quality.t2.holdout.json", "results/w8_baseline_c_blind.t2.holdout.json"])  # fmt: skip


def test_gate2_grounding_is_scoped_to_the_latest_wave_per_suite_and_split(tmp_path):
    """An older-wave arm below 1.0 is superseded by a newer arm of its (suite, split); another split keeps its own latest
    wave; the worst latest-wave rate shows with its file."""
    from operad_dashboard.scorecards import benchmarks

    (tmp_path / "results").mkdir()
    put = lambda name, split, rate: (tmp_path / "results" / f"{name}.x.{split}.json").write_text(json.dumps(  # noqa: E731
        {"suite": "x", "split": split, "n": 20, "primary_mean": 0.7, "citation_grounding_rate": rate}))  # fmt: skip
    row = lambda: next(c for c in benchmarks(tmp_path)["gates"][1]["checks"] if c["label"].startswith("citation grounding"))  # noqa: E731
    put("w5_seed", "val", 0.9)
    put("w7_seed", "val", 1.0)
    assert (row()["label"], row()["value"], row()["ok"]) == ("citation grounding rate (min of 1 latest-wave val/holdout arms)", 1.0, True)
    put("w6_seed", "holdout_fresh", 0.9875)  # no newer arm on holdout_fresh: it stays
    assert (row()["value"], row()["ok"], row()["evidence"]) == (0.9875, False, ["results/w6_seed.x.holdout_fresh.json"])
    put("w7_fit_quality_best", "val", 0.97)
    assert (row()["value"], row()["ok"], row()["evidence"]) == (0.97, False, ["results/w7_fit_quality_best.x.val.json"])


def test_gate2_w6_build_rejection_supersedes_w5_and_flips_gate2(tmp_path):
    """Real W5 Gate 2 (build rejection 20/21, 1 provider call: fail, the rest pass) until a `w6_gate2_build_rejection`
    with 21/21 lands: it replaces the W5 row, and Gate 2 passes. `w5a_` ranks after `w5_`, before `w6_`."""
    from operad_dashboard.scorecards import _stem, _wave, benchmarks

    for sub in ("results", "evidence"):
        (tmp_path / sub).mkdir()
    put = lambda name, doc: (tmp_path / "evidence" / name).write_text(json.dumps({"gate": 2, "pass": True, **doc}))  # noqa: E731
    boot = {"mean_delta": -0.017, "ci_low": -0.067, "ci_high": 0.027, "n": 30, "verdict": "Yellow"}
    (tmp_path / "results/w5_seed_v2.enterpriserag.val.json").write_text(json.dumps({"suite": "enterpriserag", "split": "val", "n": 30,
                                                                                    "primary_mean": 0.73, "citation_grounding_rate": 1.0}))  # fmt: skip
    (tmp_path / "results/w5_holdout_gate4.enterpriserag.json").write_text(json.dumps({"suite": "enterpriserag", "seed": {"grounding_vetoes": 0},
                                                                                     "fit_quality": {"grounding_vetoes": 0}, "fit_vs_seed": boot}))  # fmt: skip
    build = lambda wave, n, calls: {"wave": wave, "check": "build_rejection", "rejected": n, "total": 21, "provider_calls": calls}  # noqa: E731
    put("w5_gate2_build_rejection.json", build(5, 20, 1))
    put("w5_gate2_abstention.json", {"wave": 5, "check": "abstention", "clean_abstentions": 22, "unrecorded": 22, "fabricated_markers": 0,
                                     "answerable_controls": 8, "controls_answered": 8})  # fmt: skip
    put("w5_gate2_bounded_termination.json", {"wave": 5, "check": "bounded_termination", "bounded": 10, "total": 10, "provider_calls": 0})
    card = lambda cost, p, veto: {"mean": 0.73, "cost_microusd_mean": cost, "model_latency_ms": {"p50": p, "p95": 2 * p}, "veto_rate": veto}  # noqa: E731
    put("w5_gate2_baseline_c.enterpriserag.val.json", {"wave": 5, "check": "baseline_c_ablation", "suite": "enterpriserag", "split": "val",
                                                       "verified": card(655, 4910, 0.0), "blind": card(770, 7714, 0.0),
                                                       "bootstrap": boot})  # fmt: skip
    builds = lambda g: [c for c in g["checks"] if c["label"].startswith("build()")]  # noqa: E731
    g2 = benchmarks(tmp_path)["gates"][1]
    assert g2["status"] == "fail" and [(c["value"], c["ok"]) for c in builds(g2)] == [("20/21 before a provider call, 1 provider calls", False)]
    put("w6_gate2_build_rejection.json", build(6, 21, 0))
    b = benchmarks(tmp_path)
    (row,) = builds(b["gates"][1])
    assert b["errors"] == [] and b["gates"][1]["status"] == "pass"
    assert (row["value"], row["ok"], row["evidence"]) == ("21/21 before a provider call, 0 provider calls", True, ["evidence/w6_gate2_build_rejection.json"])
    assert _stem("w5a_fit_quality.graphrag-medical.json") == ("w5a_", "fit_quality.graphrag-medical.json")
    assert _wave("w5_x.json") < _wave("w5a_x.json") < _wave("w6_x.json")


def test_benchmarks_blocked_fit_row_is_not_gate_evidence(tmp_path):
    """A `.blocked.json` fit record lists on its suite's split as a `blocked` fit with its reason; the gates are the same
    with or without it (a blocked fit is not evidence)."""
    from operad_dashboard.scorecards import benchmarks

    (tmp_path / "results").mkdir()
    put = lambda name, doc: (tmp_path / "results" / name).write_text(json.dumps(doc))  # noqa: E731
    card = {"n": 20, "mean": 0.6, "per_stratum": {}, "cost_microusd_mean": 1062.3, "grounding_vetoes": 0, "errors": 0}
    boot = {"mean_delta": 0.0, "ci_low": -0.1, "ci_high": 0.1, "p_ge_zero": 0.5, "n": 20, "verdict": "Yellow"}
    put("w4_b_seed.frames.val.json", {"suite": "frames", "split": "val", "n": 20, "primary_metric": "mean", "primary_mean": 0.6})
    put("w4_holdout_gate4.frames.json", {"suite": "frames", "n": 20, "seed": card, "fit_quality": card, "fit_vs_seed": boot})
    before = benchmarks(tmp_path)["gates"]
    put("w4_fit_quality.frames.blocked.json", {"suite": "frames", "mode": "quality", "status": "blocked: 0 proposals in 8 steps",
                                               "steps": 8, "val_split": "val", "val": {"fit_internal_seed_mean": 0.7}})  # fmt: skip
    b = benchmarks(tmp_path)
    assert b["errors"] == [] and b["gates"] == before
    (fit,) = b["suites"][0]["fits"]
    assert (fit["blocked"], fit["steps"], fit["source"]) == ("0 proposals in 8 steps", 8, "results/w4_fit_quality.frames.blocked.json")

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
    wf = Sequential(Upper(), Fixable(pinned_rules=["Never invent markers."]))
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
    assert any({"event": "node_end", "node_class": "Sequential", "status": "ok"}.items() <= e.items() for e in job["events"])
    assert res["pinned_rules"]["intact"] and list(res["pinned_rules"]["after"]) == ["1"] and res["grounding_vetoes"] == 0
    assert res["delta"] == {"metric": "canary", "before": 0.0, "after": 1.0} and res["cap_microusd"] == optimize.DEFAULT_CAP
    sse = (await client.get(f"/api/jobs/{job['job_id']}/events")).text  # finished job: full replay, then `job_end`
    assert "event: node_end\n" in sse and sse.rstrip().endswith('"status": "ok", "error": null}')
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
    assert res["delta"] == {"metric": "val", "before": 0.0, "after": 1.0} and res["pinned_rules"]["intact"]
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
    assert (await client.get(f"/api/runs/{run_id}/otel")).status_code == 409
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
    live = asyncio.create_task(client.get(f"/api/jobs/{job}/events"))  # subscribed while the job is running
    assert (await client.post(f"/api/runs/{run}/repair", json={})).status_code == 409
    assert (await client.post(f"/api/runs/{run}/repair", json={"canary_run_ids": [run] * 17})).status_code == 422
    fit = {"train_run_ids": ["a"], "val_run_ids": ["b"], "steps": 21}
    assert (await client.post(f"/api/workflows/{body['spec']['spec_digest']}/fit", json=fit)).status_code == 422
    gate.set()
    assert (await asyncio.wait_for(live, 2)).text == f'event: job_end\ndata: {{"job_id": "{job}", "status": "error", "error": "RuntimeError: stop"}}\n\n'
    assert (await client.get("/api/jobs/nope/events")).status_code == 404
    job = (await client.post(f"/api/runs/{run}/repair", json={"max_cost_microusd": 5})).json()["job_id"]
    while (await client.get(f"/api/jobs/{job}")).json()["status"] == "running":
        await asyncio.sleep(0.01)
    assert caps == [optimize.DEFAULT_CAP, 5]


async def test_workflow_node_params_cassette_metadata_ratings_and_blobs(client, tmp_path):
    from operad.optim.losses import HumanFeedbackLoss
    from operad.eval import EvalContext
    from operad.utils.hashing import sha256_hex

    # 1. Node parameter values & input_schema on GET /api/workflows/{digest}
    wf = Sequential(
        Upper(task="Uppercase the text.", rules=["Keep punctuation."], pinned_rules=["Never drop words."]),
        Cite(),
    )
    wf.mark_trainable("0.task")
    digest = (await client.post("/api/workflows", json={"name": "rich", "spec": wf.to_spec().model_dump(mode="json")})).json()["digest"]
    detail = (await client.get(f"/api/workflows/{digest}")).json()
    n0 = next(n for n in detail["graph"]["nodes"] if n["path"] == "0")
    assert n0["task"] == "Uppercase the text." and n0["rules"] == ["Keep punctuation."]
    assert n0["pinned_rules"] == ["Never drop words."] and "task" in n0["requires_grad"]
    assert n0["params"]["task"]["value"] == "Uppercase the text." and "properties" in detail["input_schema"]

    # 2. Full cassette metadata (model, cost_microusd, latency_ms, request, >240-char response up to 8 KB)
    long_text = "A" * 1000
    (tmp_path / "tapes" / "rich.jsonl").write_text(json.dumps({
        "key": "k_rich",
        "kind": "llm",
        "request": {"model": "gpt-5.4-nano", "messages": [{"role": "user", "content": "hi"}]},
        "response": {"text": long_text, "cost_microusd": 420, "latency_ms": 123.5},
    }) + "\n")
    (entry,) = (await client.get("/api/cassettes/rich.jsonl")).json()
    assert (entry["key"], entry["kind"], entry["model"], entry["cost_microusd"], entry["latency_ms"]) == (
        "k_rich", "llm", "gpt-5.4-nano", 420, 123.5,
    )
    assert entry["request"]["model"] == "gpt-5.4-nano" and len(entry["response"]["text"]) == 1000
    assert len(entry["response_preview"]) > 1000

    # 3. Ratings persisted to ratings.jsonl (compatible with HumanFeedbackLoss)
    r = await client.post(f"/api/workflows/{digest}/invoke", json={"input": {"text": "hello"}})
    run_id = r.json()["run_id"]
    assert (await client.get(f"/api/runs/{run_id}/rating")).json()["score"] is None
    rated = (await client.post(f"/api/runs/{run_id}/rating", json={"score": 0.9, "note": "accurate"})).json()
    assert rated["score"] == 0.9 and rated["note"] == "accurate"
    assert (await client.get(f"/api/runs/{run_id}/rating")).json()["score"] == 0.9
    assert (await client.post(f"/api/runs/{run_id}/rating", json={"score": 1.5})).status_code == 422
    assert (await client.get("/api/runs/missing/rating")).status_code == 404
    loss = HumanFeedbackLoss(tmp_path / "data" / "ratings.jsonl")
    assert (await loss(EvalContext(sample_id=run_id, input={}, predicted="x"))).score == 0.9

    # 4. Redacted ImagePart blobs captured & served safely via GET /api/blobs/{sha256}
    look_d = (await client.post("/api/workflows", json={"name": "look", "spec": Look().to_spec().model_dump(mode="json")})).json()["digest"]
    b64 = "iVBORw0KGgo="
    res = await client.post(f"/api/workflows/{look_d}/invoke", json={"input": {"photo": {"data_base64": b64, "media_type": "image/png"}}})
    assert res.status_code == 200
    expected_sha = sha256_hex(f"data:image/png;base64,{b64}")
    blob_res = await client.get(f"/api/blobs/{expected_sha}")
    assert blob_res.status_code == 200 and blob_res.headers["content-type"] == "image/png" and len(blob_res.content) > 0
    assert (await client.get("/api/blobs/not-a-sha")).status_code == 422
    assert (await client.get(f"/api/blobs/{'f' * 64}")).status_code == 404


async def test_persisted_jobs_pareto_candidate_digests_draft_rubric_and_workflow_repair(client, tmp_path, monkeypatch):
    from operad_dashboard import optimize
    from operad_dashboard.store import Store

    from operad.optim import BlameDecision, BlamerAgent, RewriteAgent, RewriteOutput
    from operad.optim.losses import JudgeOutput, RubricDraft, RubricDrafter, RubricJudge

    fakes = {
        BlamerAgent: Fake(BlameDecision(kind="node", node_path="1", critique="Use only real markers.")),
        RewriteAgent: Fake(RewriteOutput(text=FIX)),
        RubricJudge: Fake(JudgeOutput(score=0.2, critique="bad")),
        RubricDrafter: Fake(RubricDraft(rubric="1. Cite only verified clauses.")),
    }
    monkeypatch.setattr(optimize, "llm", fakes.__getitem__)
    wf = Sequential(Upper(), Fixable(pinned_rules=["Never invent markers."]))
    spec = wf.to_spec().model_dump(mode="json")
    runs = []
    for text in ("lease?", "rent?"):
        body = {"spec": spec, "output": (await wf.invoke(Q(text=text))).model_dump(mode="json"), "name": "lease"}
        runs.append((await client.post("/api/runs", json=body)).json()["run_id"])

    digest = spec["spec_digest"]
    # Draft rubric endpoint
    dr = (await client.post(f"/api/workflows/{digest}/draft_rubric", json={"run_ids": runs[:1]})).json()
    assert dr["rubric"] == "1. Cite only verified clauses."

    # Fit job publishes EVERY Pareto front candidate with real digest & diffs, and persists to disk
    real_fit = optimize.fit

    async def fit_two_candidates(wf_in, train, val, crit, **kw):
        rep = await real_fit(wf_in, train, val, crit, **kw)
        # Ensure at least 2 distinct Pareto front candidates (seed + best) to test non-best candidate publishing
        if len(rep.pareto_front) == 1:
            from dataclasses import replace as dc_replace
            from operad.train.fit import ParetoCandidate

            seed_cand = ParetoCandidate({}, rep.pareto_front[0].scorecard)
            rep = dc_replace(rep, pareto_front=[seed_cand, rep.pareto_front[0]])
        return rep

    monkeypatch.setattr(optimize, "fit", fit_two_candidates)
    body = {"train_run_ids": runs[:1], "val_run_ids": runs[1:], "steps": 1, "trainable": ["1.task"], "draft_rubric": True}
    fit_id = (await client.post(f"/api/workflows/{digest}/fit", json=body)).json()["job_id"]
    fit_job = await job_result(client, fit_id)
    cands = fit_job["result"]["candidates"]
    assert len(cands) == 2 and all(isinstance(c["digest"], str) and len(c["digest"]) == 64 for c in cands)
    assert len({c["digest"] for c in cands}) == 2
    assert any(c["diffs"] for c in cands) and fit_job["result"]["rubric"] == "1. Cite only verified clauses."
    for c in cands:  # every candidate digest is resolvable in the registry
        assert (await client.get(f"/api/workflows/{c['digest']}")).status_code == 200

    # Workflow-level repair endpoint accepts run_id + Step 1 blame (reuses verdict without re-calling BlamerAgent)
    verdict = (await client.post(f"/api/runs/{runs[0]}/blame", json={"critique": "Fabricated [C9]."})).json()
    blamer_calls_before = len(fakes[BlamerAgent].seen)
    rep_r = await client.post(f"/api/workflows/{digest}/repair", json={"run_id": runs[0], "blame": verdict, "trainable": ["1.task"], "canary_run_ids": [runs[1]]})
    assert rep_r.status_code == 202
    rep_id = rep_r.json()["job_id"]
    await job_result(client, rep_id)
    assert len(fakes[BlamerAgent].seen) == blamer_calls_before  # Step 1 blame reused!

    # GET /api/jobs lists persisted jobs and survives a fresh Store reload
    listed = (await client.get("/api/jobs")).json()
    assert {j["job_id"] for j in listed} >= {fit_id, rep_id}
    fresh = Store(tmp_path / "data")
    assert fresh.job(fit_id)["status"] == "ok" and {j["job_id"] for j in fresh.list_jobs()} >= {fit_id, rep_id}


async def test_bundle_export_import_round_trip_and_rejections(client, tmp_path):
    spec = Upper().to_spec().model_dump(mode="json")
    digest = (await client.post("/api/workflows", json={"name": "u", "spec": spec})).json()["digest"]
    res = await client.get(f"/api/workflows/{digest}/bundle")
    assert f'u-{digest[:12]}.json' in res.headers["content-disposition"]
    bundle = res.json()
    assert {"operad_version", "created_at", "name"} <= bundle["metadata"].keys()
    (tmp_path / "b.json").write_text(res.text)
    assert Module.load(tmp_path / "b.json").to_spec().spec_digest == digest  # `operad.load` loads the download
    assert (await client.post("/api/workflows/import", json=bundle, params={"name": "copy"})).json() == {"name": "copy", "digest": digest}
    tampered = {**bundle, "spec": {**bundle["spec"], "root": "other:Root"}}
    bad = await client.post("/api/workflows/import", json=tampered)
    assert bad.status_code == 422 and "schema_drift" in bad.json()["detail"]
    spec_json = json.dumps(bundle["spec"]).replace(f"{__name__}:Upper", "evil_pkg:Upper")
    rogue = {**bundle, "spec": json.loads(spec_json)}
    rogue["spec"]["spec_digest"] = WorkflowSpec.model_validate(rogue["spec"]).compute_digest()
    untrusted = await client.post("/api/workflows/import", json=rogue)
    assert untrusted.status_code == 422 and "allow_imports" in untrusted.json()["detail"]
    missing = json.loads(spec_json.replace("evil_pkg:Upper", f"{__name__}:Missing"))
    missing["spec_digest"] = WorkflowSpec.model_validate(missing).compute_digest()
    assert (await client.post("/api/workflows/import", json={**bundle, "spec": missing})).status_code == 422
    big = await client.post("/api/workflows/import", content=b" " * (6 << 20), headers=JSON)
    assert big.status_code == 413


async def test_studio_answers_local_hosts_and_json_posts_with_bounded_bodies(client, tmp_path, monkeypatch):
    from operad.platform import service

    assert (await client.get("/api/health", headers={"host": "evil.example"})).status_code == 400  # DNS rebinding
    assert [(await client.get("/api/health", headers={"host": h})).status_code for h in ("127.0.0.1:7860", "[::1]:7860")] == [200] * 2
    body = json.dumps({"name": "u", "spec": Upper().to_spec().model_dump(mode="json")})
    for headers in ({"content-type": "text/plain"}, {}, {"content-type": "application/x-www-form-urlencoded"}):  # CSRF-able
        assert (await client.post("/api/workflows", content=body, headers=headers)).status_code == 415
    digest = (await client.post("/api/workflows", content=body, headers=JSON)).json()["digest"]
    monkeypatch.setattr(service, "INVOKE_MAX_BYTES", 1024)
    assert (await client.post(f"/api/workflows/{digest}/runs", json={"input": {"text": "x" * 2048}})).status_code == 413
    monkeypatch.setenv("OPERAD_STUDIO_HOSTS", "studio.lan")
    lan = httpx.AsyncClient(transport=httpx.ASGITransport(app=create_app(tmp_path / "lan", hosts=("box",))), base_url="http://studio.lan")
    async with lan:
        assert [(await lan.get("/api/health", headers={"host": h})).status_code for h in ("studio.lan", "box:1", "t")] == [200, 200, 400]


async def test_import_names_are_suggestions_and_exports_name_any_script(client, monkeypatch):
    spec = Upper().to_spec().model_dump(mode="json")
    digest = (await client.post("/api/workflows", json={"name": "工作流", "spec": spec})).json()["digest"]
    res = await client.get(f"/api/workflows/{digest}/bundle")
    disposition = res.headers["content-disposition"]
    assert f'filename="___-{digest[:12]}.json"' in disposition and "filename*=UTF-8''%E5%B7%A5" in disposition
    bundle = res.json()
    for bad in ("..", ".", ["x"]):  # unsafe or non-str metadata names: the root class (generics stripped) names it
        bundle["metadata"]["name"] = bad
        assert (await client.post("/api/workflows/import", json=bundle)).json()["name"] == "Upper"
    other = {**bundle, "spec": Upper(task="Shout.").to_spec().model_dump(mode="json")}
    assert (await client.post("/api/workflows/import", json=other)).status_code == 409  # "Upper" holds another digest
    assert (await client.post("/api/workflows/import", json=other, params={"name": "u2"})).json()["name"] == "u2"
    import operad_dashboard.app as studio

    monkeypatch.setattr(studio, "from_spec", lambda spec: None)  # a generic root class, loadable or not
    generic = {**spec, "root": f"{__name__}:MapIn[{__name__}:Q]"}
    generic["spec_digest"] = WorkflowSpec.model_validate(generic).compute_digest()
    assert (await client.post("/api/workflows/import", json={"spec": generic})).json()["name"] == "MapIn"
