"""ParallelMultiHopRetrieve, StorageFileVersionRef [F#], from_intent expansions, MCP tools, and CLI run/from-intent/--trust."""

from __future__ import annotations

import json
from typing import Any
import textwrap

import httpx
import pytest
import respx

from operad.agents.leaves import MultiHopAudit, MultiHopAuditor
from operad.agents.patterns import ConfidenceCascade
from operad.agents.retrieval import (
    DecomposedQueries, IterativeRetrieve, ParallelMultiHopRetrieve, QuestionDecomposer,
)
from operad.cli import main as cli_main
from operad.core.agent import Agent
from operad.core.build import Workflow
from operad.core.llm import LLMResponse
from operad.core.operators import ApprovalGate
from operad.ir.intent import WorkflowPlanSpec, compile_plan
from operad.ir.spec import from_spec
from operad.platform import knowledge
from operad.platform.foundry import OfficeNode, PredictNode, SolveNode
from operad.platform.knowledge import KnowledgeQuery, KnowledgeRead
from operad.platform.sidecar import ArtifactSidecar, Pin, StorageFileVersionRef
from operad.runtime.context import run_context
from operad.tools import tool
from operad.tools.mcp import MCPClient, MCPTool, tools_from_mcp_definitions
from operad.utils.cassette import cassette_context
from operad.utils.errors import WorkflowPaused
from tests.engine.conftest import FakeLeaf
from tests.engine.test_knowledge_modules import DB, HEAD, RELEASE, URL, hits
from tests.engine.test_patterns import _screen


# -- 1. ParallelMultiHopRetrieve / IterativeRetrieve upgraded mode -----------------------------
async def test_parallel_snippet_first_and_selective_expand(monkeypatch, tmp_path):
    monkeypatch.setenv("KNOWLEDGE_QUERY_URL", URL)
    monkeypatch.setattr(knowledge, "_CLIENTS", {})
    _screen(monkeypatch, "relevant")

    # Hop-1 decomposer emits 2 parallel entity queries
    async def decompose(self, x):
        return DecomposedQueries(queries=["entity alpha", "entity beta"])

    audits: list[Any] = []

    async def multi_audit(self, x):
        audits.append(x)
        if len(audits) == 1:
            return MultiHopAudit(
                missing_bridge="gamma link", sufficient=False,
                next_queries=["gamma bridge", "entity alpha"],  # duplicate filtered out
                expand_aliases=["C1"],
            )
        return MultiHopAudit(missing_bridge="", sufficient=True, next_queries=[], expand_aliases=[])

    monkeypatch.setattr(QuestionDecomposer, "forward", decompose)
    monkeypatch.setattr(MultiHopAuditor, "forward", multi_audit)

    long_doc = "Alpha intro. " + ("Detail sentence about alpha and beta. " * 25) + "End."
    search_calls: list[dict[str, Any]] = []

    with respx.mock(base_url=URL, assert_all_called=False) as mock:
        mock.get(f"/knowledge/databases/{DB}/head").respond(200, json=HEAD)

        def on_search(r):
            body = json.loads(r.content)
            search_calls.append(body)
            if body.get("source"):  # selective KnowledgeExpand call
                return respx.MockResponse(200, json={**RELEASE, "objects": [
                    {"reference": {"model": "m", "identity": {"id": "exp-1", "id_database": DB, "id_datasource": "ds1"}},
                     "content": "Expanded full table row for Alpha."}
                ]})
            q = body["query"]
            if q == "entity alpha":
                return respx.MockResponse(200, json={**RELEASE, "objects": [
                    {"reference": {"model": "m", "identity": {"id": "ko-1", "id_database": DB, "id_datasource": "ds1"}},
                     "content": long_doc}
                ]})
            if q == "entity beta":
                return respx.MockResponse(200, json=hits(2))
            return respx.MockResponse(200, json=hits(3))

        mock.post("/knowledge/search").mock(side_effect=on_search)
        m = ParallelMultiHopRetrieve(DB, max_hops=3)
        assert isinstance(m.loop.body.read, KnowledgeRead) and m.digest_chars == 1200
        out = await m.invoke(KnowledgeQuery(query="Complex multi-hop question"))

    # Hop 1 searched 2 parallel queries, Hop 2 searched only the 1 non-duplicate query, plus 1 selective expand
    non_source_queries = [c["query"] for c in search_calls if "source" not in c]
    source_queries = [c for c in search_calls if "source" in c]
    assert sorted(non_source_queries[:2]) == ["entity alpha", "entity beta"]
    assert non_source_queries[2:] == ["gamma bridge"]
    assert len(source_queries) >= 1  # selective final expand fired once for flagged C1
    # Auditor received >300-char rich digest with [C1] alias prefix
    assert audits[0].evidence.startswith("[C1] ") and len(audits[0].evidence) > 400
    assert any("Expanded full table row" in w.text for w in out.response.evidence.windows)
    # Spec round-trip preserves flags and digest
    back = Workflow.load(m.save(tmp_path / "pmh.json"))
    assert back.spec_digest == m.spec_digest and back.parallel_queries and back.snippet_first and back.selective_expand

    # When auditor flags no expand_aliases, selective expand is skipped (0 source-filtered searches!)
    search_calls.clear()

    async def sufficient_no_expand(self, x):
        return MultiHopAudit(missing_bridge="", sufficient=True, next_queries=[], expand_aliases=[])

    monkeypatch.setattr(MultiHopAuditor, "forward", sufficient_no_expand)
    with respx.mock(base_url=URL, assert_all_called=False) as mock:
        mock.get(f"/knowledge/databases/{DB}/head").respond(200, json=HEAD)
        mock.post("/knowledge/search").mock(side_effect=on_search)
        out2 = await ParallelMultiHopRetrieve(DB, max_hops=2).invoke(KnowledgeQuery(query="Simple multi-hop"))
    assert not any("source" in c for c in search_calls)
    assert out2.trace.by_path("evidence")[0].fired_branches == ["otherwise"]


def test_default_iterative_retrieve_spec_attrs_unchanged():
    base = IterativeRetrieve(DB)
    spec = base.to_spec()
    assert spec.nodes[0].attrs == {"database": DB, "tabular_mode": "fallback"}


# -- 2. StorageFileVersionRef [F#] ------------------------------------------------------------
async def test_storage_file_version_ref_binding_verification_and_artifacts():
    sc = ArtifactSidecar()
    f1 = sc.add_file("file-1", "v1", "abc123", filename="report.pdf", content_type="application/pdf", size_bytes=1024)
    f2 = sc.add_file("file-2", "v3", "def456", filename="sheet.xlsx")
    assert sc.add_file("file-1", "v1", "abc123") is f1  # idempotent
    assert (f1.alias, f2.alias) == ("F1", "F2") and f1.handle.startswith("storage-file-")
    assert sc.file("F1") is sc.file(f1.handle) is f1
    assert sc.verify_file("F1") is f1 and sc.verify_file(f1) is f1
    assert sc.is_file_bound("F1") and not sc.is_file_bound("F9")
    assert sc.unknown_markers("See [F1] and [F2], not [F9].") == ["F9"]
    assert sc.expand(Pin(database_id="[F1-F2]", publication_id="p", revision="r", source_snapshot_sha256="s")).database_id == "[F1] [F2]"
    with pytest.raises(ValueError, match="unknown file"):
        sc.verify_file("F9")
    forged = StorageFileVersionRef(**{**f1.model_dump(), "sha256": "tampered"})
    with pytest.raises(ValueError, match="differs"):
        sc.verify_file(forged)

    class BindFile(FakeLeaf):
        input = output = KnowledgeQuery

        async def forward(self, x: KnowledgeQuery) -> KnowledgeQuery:
            from operad.runtime.context import current_context

            current_context().sidecar.add_file("file-9", "v1", "999", filename="a.txt")
            return x

    out = await BindFile().invoke(KnowledgeQuery(query="q"))
    assert len(out.artifacts["files"]) == 1 and out.artifacts["files"][0].alias == "F1"


# -- 3. Workflow.from_intent / compile_plan extensions ----------------------------------------
@tool
def lookup_rate(code: str) -> float:
    """Return a fixed exchange rate for `code`."""
    return 1.25


def _plan(*steps, output="answer", calc=False):
    fields = [{"name": "question", "type": "str", "description": "The question."}]
    return WorkflowPlanSpec.model_validate({
        "rationale": "", "input_fields": fields, "steps": steps, "output_step": output, "needs_calc": calc,
    })


def _step(id, archetype, inputs, database=None, task=None, outputs=()):
    return {"id": id, "archetype": archetype, "database": database, "task": task,
            "inputs": [{"field": f, "source": s} for f, s in inputs],
            "output_fields": [{"name": n, "type": "str", "description": ""} for n in outputs]}  # fmt: skip


async def test_compile_plan_tools_approval_cascade_and_foundry(monkeypatch):
    plan = _plan(
        _step("r", "SearchScreenRead", [("query", "input.question")], database=DB),
        _step("answer", "Agent", [("windows", "r.windows")], task="Answer with [C#].", outputs=["answer"]),
    )
    # Custom tool + approval gate + confidence cascade
    wf = compile_plan(plan, {DB: ""}, goal="Summarize contract", tools=[lookup_rate], approval=True, cascade=True)
    assert isinstance(wf.answer, ConfidenceCascade)
    assert isinstance(wf.approval_gate, ApprovalGate)
    assert lookup_rate in wf.answer.fast.loop.body.writer.tools
    env = wf.envelope()
    assert env.has_tools and env.has_checkpoints and env.has_cascades
    back = from_spec(wf.to_spec())
    assert back.spec_digest == wf.spec_digest

    # ApprovalGate pauses before final output and resumes when approved
    simple = _plan(_step("answer", "Agent", [("q", "input.question")], task="Answer.", outputs=["answer"]))
    gated = compile_plan(simple, {}, goal="Answer", approval=True)
    monkeypatch.setattr(Agent, "_generate", lambda self, req: _fake_reply(req, {"answer": "42"}))
    with pytest.raises(WorkflowPaused) as paused:
        await gated.invoke({"question": "life"})
    assert paused.value.node_path == "approval_gate" and paused.value.payload == {"answer": "42"}
    async with run_context(approvals={"approval_gate": {"approved": True}}):
        resumed = await gated.invoke({"question": "life"})
    assert resumed.response.answer == "42"

    # Foundry nodes: auto-appended OfficeNode via foundry kwarg + explicit PredictNode/SolveNode steps
    office_wf = compile_plan(simple, {}, goal="Draft memo", foundry=("office:pptx",))
    assert isinstance(office_wf.office, OfficeNode) and office_wf.office_input.kind == "slides"
    assert from_spec(office_wf.to_spec()).spec_digest == office_wf.spec_digest

    pred_plan = _plan(
        _step("prep", "Agent", [("q", "input.question")], task="Prep.", outputs=["val"]),
        _step("pred", "PredictNode", [("inputs", "input.rows")], database="ep-42"),
        output="pred",
    )
    pred_plan.input_fields.append({"name": "rows", "type": "list[str]", "description": "rows"})
    solve_plan = WorkflowPlanSpec.model_validate({
        "rationale": "", "input_fields": [{"name": "question", "type": "str", "description": "q"}],
        "steps": [
            _step("p", "PredictNode", [], database="ep-1"),
            _step("s", "SolveNode", [], database="snap-9"),
        ],
        "output_step": "s", "needs_calc": False,
    })
    assert isinstance(PredictNode("ep-1"), PredictNode) and isinstance(SolveNode("snap-9"), SolveNode)
    # Direct node creation via _node check
    from operad.ir.intent import _node
    assert isinstance(_node(solve_plan.steps[0], {}, {}, {"straggler_grace_s": None}, verify=False, calc=False, hop=False, numeric=False), PredictNode)
    assert isinstance(_node(solve_plan.steps[1], {}, {}, {"straggler_grace_s": None}, verify=False, calc=False, hop=False, numeric=False), SolveNode)


async def _fake_reply(req, payload):
    return req, LLMResponse(text=json.dumps(payload), model="fast")


# -- 4. MCP Tool Adapter (operad/tools/mcp.py) ------------------------------------------------
async def test_mcp_client_tools_schema_and_cassette_replay(tmp_path):
    calls: list[dict[str, Any]] = []
    defs = [{
        "name": "weather_lookup",
        "description": "Get forecast for a city.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "City name"},
                "units": {"type": "string", "enum": ["c", "f"], "default": "c"},
                "days": {"type": "integer"},
            },
            "required": ["city"],
        },
    }]

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        if body["method"] == "tools/list":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": {"tools": defs}})
        if body["method"] == "tools/call":
            args = body["params"]["arguments"]
            return httpx.Response(200, json={
                "jsonrpc": "2.0", "id": body["id"],
                "result": {"content": [{"type": "text", "text": f"{args['city']}: 22{args.get('units', 'c')}"}]}
            })
        return httpx.Response(404)

    cas = tmp_path / "mcp.jsonl"
    client = MCPClient("http://mcp.local/rpc", transport=httpx.MockTransport(handler))
    with cassette_context(cas, "record"):
        tools = await client.tools()
        assert len(tools) == 1 and isinstance(tools[0], MCPTool)
        t = tools[0]
        assert t.name == "weather_lookup" and "city" in t.args.model_fields
        out = await t.run({"city": "Madrid"})
        assert out.result == "Madrid: 22c"
    assert len(calls) == 2

    # Replay at $0 with zero network hits
    calls.clear()
    with cassette_context(cas, "replay"):
        tools_r = await client.tools()
        out_r = await tools_r[0].run({"city": "Madrid"})
        assert out_r.result == "Madrid: 22c"
    assert calls == []

    # Standalone tools_from_mcp_definitions with custom async caller + validation error in respond()
    async def fake_caller(name: str, args: dict[str, Any]) -> Any:
        return {"structuredContent": {"tool": name, "args": args}}

    t2 = tools_from_mcp_definitions(defs, caller=fake_caller)[0]
    assert (await t2.respond({"city": "Paris", "units": "f"}))["result"] == {"tool": "weather_lookup", "args": {"city": "Paris", "units": "f", "days": None}}
    assert "error" in await t2.respond({"city": "Paris", "units": "kelvin"})


# -- 5. CLI: operad run, operad from-intent, and operad check --trust CWD ---------------------
def test_cli_run_from_intent_and_check_trust_cwd(tmp_path, capsys, monkeypatch):
    # 5a. operad run with record + replay cassette
    from tests.engine.test_cli import Fetch

    bundle = Fetch().save(tmp_path / "wf.json")
    cas = tmp_path / "run.jsonl"
    assert cli_main(["run", str(bundle), "--input", '{"text": "ok"}', "--cassette", str(cas), "--mode", "record", "--json"]) == 0
    rec = json.loads(capsys.readouterr().out)
    assert rec["response"] == {"text": "OK"} and rec["cost_microusd"] == 7 and cas.is_file()
    assert cli_main(["run", str(bundle), "--input", '{"text": "ok"}', "--cassette", str(cas), "--mode", "replay", "--json"]) == 0
    rep = json.loads(capsys.readouterr().out)
    assert rep["response"] == {"text": "OK"} and rep["replayed_cost_microusd"] == 7

    # 5b. operad from-intent --goal ... --knowledge ... --out ...
    async def fake_from_intent(goal, **kw):
        assert goal == "Answer policy questions" and kw["knowledge"] == ["legal-db"]
        return Fetch().build()

    monkeypatch.setattr("operad.ir.intent.from_intent", fake_from_intent)
    out_bundle = tmp_path / "intent.json"
    assert cli_main(["from-intent", "--goal", "Answer policy questions", "--knowledge", "legal-db", "--out", str(out_bundle), "--json"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["ok"] is True and out_bundle.is_file() and info["digest"] == Fetch().spec_digest

    # 5c. operad check --trust adds CWD to sys.path so local packages resolve
    pkg_dir = tmp_path / "localproj"
    pkg_dir.mkdir()
    (pkg_dir / "mywf.py").write_text(textwrap.dedent("""
        from pydantic import BaseModel
        from operad.core.module import Module

        class InM(BaseModel):
            x: str

        class OutM(BaseModel):
            y: str

        class LocalMod(Module):
            input, output = InM, OutM
            async def forward(self, m):
                return OutM(y=m.x)
    """), encoding="utf-8")
    monkeypatch.chdir(pkg_dir)
    import sys
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != str(pkg_dir)])
    # Import once temporarily just to save the bundle, then remove from sys.modules & sys.path
    sys.path.insert(0, str(pkg_dir))
    import mywf  # type: ignore[import-not-found]
    local_bundle = mywf.LocalMod().save(tmp_path / "local.json")
    del sys.modules["mywf"]
    sys.path.remove(str(pkg_dir))
    assert cli_main(["check", str(local_bundle), "--trust", "mywf"]) == 0
    checked = json.loads(capsys.readouterr().out)
    assert checked["ok"] is True and checked["name"] == "LocalMod"
