"""`Workflow.from_intent` (respx + fake architect): enum-grounded digest, macro-archetype compile, repair, run."""

from __future__ import annotations

import json

import pytest
import respx

from operad.agents.patterns import VerifiedSynthesizer
from operad.agents.retrieval import HybridEvidence, HybridTabularRetrieve, IterativeRetrieve, SearchScreenRead
from operad.core.agent import Agent
from operad.core.build import Workflow
from operad.core.llm import LLMResponse
from operad.ir.intent import (
    ANSWER_RULE, CALC_RULE, HOP_RULE, SYNTHESIS_CONFIG, TASK_MAX, IntentArchitect, WorkflowPlanSpec, catalog_digest, compile_plan, lint_plan,
)  # fmt: skip
from operad.ir import intent
from operad.ir.spec import from_spec
from operad.platform import knowledge
from operad.tools.calc import NumericCalcTool
from operad.runtime.context import run_context
from operad.utils.errors import BuildError, KnowledgeError
from tests.engine.test_knowledge_modules import DB, HEAD, URL, hits
from tests.engine.test_patterns import _screen

FIN = "t2-ragbench"
COLS = [("company", "VARCHAR"), ("statement_type", "VARCHAR"), ("unit_scale", "VARCHAR"), ("fiscal_year", "INTEGER")]
SCHEMA = {
    "metadata": {"default_table": "t2_ragbench_financials"},
    "tables": [
        {"name": "t2_ragbench_financials", "columns": [{"name": n, "data_type": t} for n, t in COLS]},
        {"name": "enterpriserag_operations", "columns": [{"name": "tool", "data_type": "VARCHAR"}]},  # other corpus
    ],
}


@pytest.fixture
def kn(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_QUERY_URL", URL)
    monkeypatch.setattr(knowledge, "_CLIENTS", {})
    with respx.mock(base_url=URL, assert_all_called=False) as mock:
        for db in (DB, FIN):
            mock.get(f"/knowledge/databases/{db}/head").respond(200, json=HEAD)
        yield mock


async def test_catalog_digest_enum_values_and_failure_tolerance(kn):
    kn.get("/knowledge/tabular/schema", params={"database_id": FIN}).respond(200, json=SCHEMA)
    kn.get("/knowledge/tabular/schema", params={"database_id": DB}).respond(404)
    kn.get("/knowledge/tabular/overview").respond(200, json={"tables": [{"name": "t2_ragbench_financials", "row_count": 7}]})

    def values(request):
        column = json.loads(request.content)["target"]["column"]
        if column == "unit_scale":
            return respx.MockResponse(500)
        return respx.MockResponse(200, json={"items": [{"value": "other_schedule", "count": 7}], "distinct_count": 3})

    kn.post("/knowledge/tabular/values").mock(side_effect=values)
    digest = await catalog_digest([FIN, DB])
    assert "table t2_ragbench_financials (7 rows): company, statement_type, unit_scale, fiscal_year:int" in digest
    assert "statement_type values: 'other_schedule' (+2 more)" in digest and "unit_scale values: ?" in digest
    assert "company values" not in digest and "enterpriserag_operations" not in digest
    assert f"- {DB} (revision rev1): text objects only" in digest


def _step(id, archetype, inputs, database=None, task=None, outputs=()):
    return {"id": id, "archetype": archetype, "database": database, "task": task,
            "inputs": [{"field": f, "source": s} for f, s in inputs],
            "output_fields": [{"name": n, "type": "str", "description": ""} for n in outputs]}  # fmt: skip


def _plan(*steps, output="answer", calc=False):
    fields = [{"name": "question", "type": "str", "description": "The question."}]
    plan = {"rationale": "", "input_fields": fields, "steps": steps, "output_step": output, "needs_calc": calc}
    return WorkflowPlanSpec.model_validate(plan)


def test_compile_macro_archetypes_verified_round_trip():
    plan = _plan(
        _step("screen", "SearchScreenRead", [("query", "input.question")], database=DB),
        _step("hybrid", "HybridTabularRetrieve", [("query", "input.question")], database=FIN),
        _step("answer", "Agent", [("windows", "screen.windows"), ("table", "hybrid.table")], task="x" * 400,
              outputs=["answer"]),
    )  # fmt: skip
    tables = {DB: "", FIN: "  table t2_ragbench_financials: company"}
    wf = compile_plan(plan, tables, goal="Which policy applies?")
    assert isinstance(wf.screen, SearchScreenRead) and isinstance(wf.hybrid, HybridTabularRetrieve)
    assert isinstance(wf.answer, VerifiedSynthesizer) and len(wf.answer.loop.body.writer.task) == TASK_MAX
    assert wf.hybrid.tabular_mode == "routed" and wf.hybrid.table.tabular.planner.context.startswith("  table t2_")
    back = from_spec(wf.to_spec())
    assert back.spec_digest == wf.spec_digest and isinstance(back.answer, VerifiedSynthesizer)
    assert not wf.answer.loop.body.writer.tools and list(wf.screen.screen.axes) == ["relevance", "authority_or_exception"]
    assert list(compile_plan(plan, tables, goal="Which regulation applies?").screen.screen.axes) == ["relevance"]  # tabular flags
    assert wf.screen.expand and back.answer.loop.body.writer.config.reasoning_effort == "low"
    assert back.answer.loop.body.writer.config.max_output_tokens == SYNTHESIS_CONFIG.max_output_tokens == 3072
    with pytest.raises(BuildError, match="has no tables"):
        compile_plan(_plan(_step("t", "HybridTabularRetrieve", [("query", "input.question")], database=DB), output="t"), {DB: ""})


@pytest.mark.parametrize("goal, calc", [("What was the YoY revenue growth in %?", False), ("Summarize the filing", True)])
def test_compile_attaches_calc_tool_and_exception_axis(goal, calc):
    plan = _plan(_step("screen", "SearchScreenRead", [("query", "input.question")], database=DB),
                 _step("answer", "Agent", [("windows", "screen.windows")], task="Answer [C#].", outputs=["answer"]),
                 calc=calc)  # fmt: skip
    wf = compile_plan(plan, {DB: ""}, goal=goal)
    writer = wf.answer.loop.body.writer
    assert writer.tools == [NumericCalcTool] and {CALC_RULE, ANSWER_RULE} <= set(writer.pinned_rules)
    back = from_spec(wf.to_spec())
    assert back.spec_digest == wf.spec_digest and back.answer.loop.body.writer.tools == [NumericCalcTool]
    legal = compile_plan(plan, {DB: ""}, goal="Which policy applies when two policies conflict?")
    assert legal.screen.exceptions and "authority_or_exception" in from_spec(legal.to_spec()).screen.screen.axes
    assert legal.screen.expand and from_spec(legal.to_spec()).screen.expand and not wf.screen.expand
    assert legal.screen.deep and from_spec(legal.to_spec()).screen.deep and not wf.screen.deep  # reads around hits
    assert not compile_plan(plan, {DB: ""}, goal="Extract the policy clause verbatim").screen.deep  # spans stay hit-level


def test_lint_flags_each_violation():
    q = [("query", "input.question")]
    ans = _step("answer", "Agent", [("w", "r.windows")], task="Answer with [C#] citations.", outputs=["answer"])
    clean = _plan(_step("r", "SearchScreenRead", q, database=DB), ans)
    assert lint_plan(clean, {DB: ""}, "Extract the termination clause") == []
    cases = {
        "compress it": _plan(_step("r", "SearchScreenRead", q, database=DB), {**ans, "task": "x" * 301}),
        "step-by-step": _plan(_step("r", "SearchScreenRead", q, database=DB), {**ans, "task": "1. a\n2. b\n3. c\n4. d"}),
        "final VerifiedSynthesizer": _plan(_step("r", "SearchScreenRead", q, database=DB), output="r"),
        "never add an Agent after": _plan(_step("r", "SearchScreenRead", q, database=DB),
                                          {**ans, "id": "v", "archetype": "VerifiedSynthesizer"}, ans),
        "retrieves from them": _plan({**ans, "inputs": [{"field": "q", "source": "input.question"}]}),
    }  # fmt: skip
    for want, plan in cases.items():
        assert any(want in e for e in lint_plan(plan, {DB: ""}, "Answer the question")), want
    assert "HybridTabularRetrieve on" in lint_plan(clean, {DB: "  table t"}, "How many tickets breached SLA?")[0]
    for goal in ("What does the indemnity clause mean?", "Which country is the vendor based in?", "List all parties to the contract"):
        assert not any("HybridTabularRetrieve" in e for e in lint_plan(clean, {DB: "  table t"}, goal)), goal
    plain = _plan(_step("r", "KnowledgeRetrieve", q, database=DB), ans)
    assert "replace the single KnowledgeRetrieve" in lint_plan(plain, {DB: ""}, "Compare both contracts")[0]


def test_multi_hop_goal_selects_iterative_retrieve_never_a_fixed_chain():
    goal = "Answer multi-hop questions that combine facts from several Wikipedia articles"
    q = [("query", "input.question")]
    binds = [("question", "input.question"), ("w", "hop.evidence"), ("t", "hop.table")]
    ans = _step("answer", "Agent", binds, task="Answer [C#].", outputs=["answer"])
    chain = _plan(_step("r1", "SearchScreenRead", q, database=DB),
                  _step("bridge", "Agent", [("w", "r1.windows")], task="Name the bridge entity.", outputs=["entity"]),
                  _step("hop", "SearchScreenRead", [("query", "bridge.entity")], database=DB),
                  {**ans, "inputs": ans["inputs"][:2]})  # fmt: skip
    assert "IterativeRetrieve" in IntentArchitect.task
    assert any("(hop read earlier steps)" in e for e in lint_plan(chain, {DB: ""}, goal))
    assert not any("multi-hop" in e for e in lint_plan(chain, {DB: ""}, "Answer it"))
    single = _plan(_step("hop", "SearchScreenRead", q, database=DB), {**ans, "inputs": ans["inputs"][:1]})
    assert any("ONE IterativeRetrieve" in e for e in lint_plan(single, {DB: ""}, goal))
    for multi_doc in ("Answer questions combining information from multiple documents", "Assess bridging loans",
                      "Combine information from the tables and text of each 10-K filing",
                      "Compare obligations across different articles of the GDPR"):  # multi-document, not multi-hop
        assert not any("multi-hop" in e for e in lint_plan(single, {DB: ""}, multi_doc)), multi_doc
    plan = _plan(_step("hop", "IterativeRetrieve", q, database=DB), ans)
    assert lint_plan(plan, {DB: ""}, goal) == []
    wf = compile_plan(plan, {DB: ""}, goal=goal)
    assert isinstance(wf.hop, IterativeRetrieve) and isinstance(wf.answer, VerifiedSynthesizer) and wf.hop.loop.max_iter == 3
    writer = wf.answer.loop.body.writer  # direct multi-hop synthesis: bridge facts + exact date/count arithmetic
    assert {HOP_RULE, CALC_RULE} <= set(writer.pinned_rules) and writer.tools == [NumericCalcTool]
    back = from_spec(wf.to_spec())
    assert back.spec_digest == wf.spec_digest and back.hop.loop.body.search.fail_soft and back.hop.loop.body.read.fail_soft
    assert compile_plan(plan, {DB: ""}, goal=goal, straggler_grace_s=0.5).hop.loop.body.read.grace_s == 0.5
    tab = _plan(_step("hop", "IterativeRetrieve", q, database=FIN), ans)
    tables, goal = {FIN: "  table t2_ragbench_financials (9 rows): company"}, "How many years apart? " + goal
    assert lint_plan(tab, tables, goal) == []  # tabular corpus, numeric goal: routed SQL rows satisfy the lint
    wf = compile_plan(tab, tables, goal=goal)
    assert wf.hop.output is HybridEvidence and wf.hop.tabular_mode == "routed"  # same port on every db
    assert from_spec(wf.to_spec()).spec_digest == wf.spec_digest and wf.answer.loop.body.writer.tools == [NumericCalcTool]
    wf = compile_plan(tab, tables, goal="Who directed it? " + goal.removeprefix("How many years apart? "))
    assert wf.hop.tabular_mode == "fallback"  # not numeric: SQL only when hop 1 finds no relevant text
    assert wf.hop.table.otherwise.planner.context == tables[FIN]


def test_reasoning_goal_selects_mechanism_retrieval_only_there():
    q = [("query", "input.question")]
    ans = _step("answer", "Agent", [("w", "r.windows")], task="Answer [C#].", outputs=["answer"])
    plan = _plan(_step("r", "SearchScreenRead", q, database=DB), ans)
    goal = "Retrieve the documents that help solve reasoning-intensive questions: coding problems, theorems, scientific laws"
    wf = compile_plan(plan, {DB: ""}, goal=goal)
    assert wf.r.reasoning and wf.r.expand and from_spec(wf.to_spec()).r.reasoning and not wf.r.exceptions
    assert wf.r.merge.screen_k == 16 and from_spec(wf.to_spec()).r.merge.screen_k == 16  # fused screen cap
    graced = compile_plan(plan, {DB: ""}, goal=goal, straggler_grace_s=0.5)  # caller latency policy, never planned
    assert from_spec(graced.to_spec()).r.straggler_grace_s == 0.5 and graced.spec_digest != wf.spec_digest
    for other in ("Answer financial questions over 10-K tables and text, computing the requested values",
                  "Answer enterprise questions from internal policies, procedures and tickets",
                  "Answer multi-hop questions that combine facts from several Wikipedia articles"):
        assert not compile_plan(plan, {DB: ""}, goal=other).r.reasoning, other
    for weak in ("Answer questions on the TV programming schedule", "Explain the algorithmic trading policy",
                 "Describe the problem-solving training program",
                 "Apply the underlying principles of our code of conduct policy"):  # weak cues: not reasoning goals
        assert not compile_plan(plan, {DB: ""}, goal=weak).r.reasoning, weak
    hop = _plan(_step("r", "IterativeRetrieve", q, database=DB), {**ans, "inputs": [{"field": "w", "source": "r.evidence"}]})
    assert any("reasoning-intensive" in e for e in lint_plan(hop, {DB: ""}, goal)) and lint_plan(plan, {DB: ""}, goal) == []


async def test_from_intent_repairs_once_and_runs_verified(kn, monkeypatch):
    kn.get(url__regex=r"/knowledge/tabular/").respond(404)
    kn.post("/knowledge/search").respond(200, json=hits(0))
    requests = []

    async def fake_generate(self, req):
        requests.append(req)
        if req.schema_name == "WorkflowPlanSpec":
            source = "input.nope" if len(requests) == 1 else "input.question"
            plan = _plan(_step("retrieve", "KnowledgeRetrieve", [("query", "input.question")], database=DB),
                         _step("answer", "Agent", [("question", source), ("evidence", "retrieve.windows")],
                               task="Answer with [C#] citations.", outputs=["answer"]))  # fmt: skip
            return req, LLMResponse(text=plan.model_dump_json(), model="fake")
        return req, LLMResponse(text=json.dumps({"answer": "60 days [C1]."}), model="fake")

    monkeypatch.setattr(Agent, "_generate", fake_generate)
    wf = await Workflow.from_intent("Answer contract questions with citations", knowledge=[DB])
    assert len(requests) == 2 and "IntentIn has no field 'nope'" in requests[1].messages[1]["content"]
    back = from_spec(wf.to_spec())
    assert back.spec_digest == wf.spec_digest and back.answer.loop.body.writer.task == "Answer with [C#] citations."
    out = await back.invoke({"question": "Notice period?"})
    assert out.response.answer == "60 days [C1]." and len(requests) == 3  # clean audit: fast-finalize, 1 call
    assert "Clause 0" in requests[2].messages[1]["content"] and "retrieve" in back.to_mermaid()


@pytest.mark.parametrize(("names", "databases"), [(DB, [DB]), (" ", []), ((DB,), [DB])])
async def test_from_intent_takes_a_str_as_one_database_name(monkeypatch, names, databases):
    seen = []

    async def catalog(dbs):  # records the databases, then stops before the architect call
        seen.append(dbs)
        raise LookupError

    monkeypatch.setattr(intent, "_catalog", catalog)
    with pytest.raises(LookupError):
        await Workflow.from_intent("Answer it", knowledge=names)
    assert seen == [databases]


@pytest.mark.parametrize("fix, kept", [("Fixed [C#].", "Fixed [C#]."), ("x" * 301, "Answer [C#].")])
async def test_from_intent_lint_errors_get_exactly_one_repair(kn, monkeypatch, fix, kept):
    kn.get(url__regex=r"/knowledge/tabular/").respond(404)
    requests = []

    async def fake_generate(self, req):  # always a plain-RAG chain: lint fails on both plans
        requests.append(req)
        task = "Answer [C#]." if len(requests) == 1 else fix
        plan = _plan(_step("retrieve", "KnowledgeRetrieve", [("query", "input.question")], database=DB),
                     _step("answer", "Agent", [("evidence", "retrieve.windows")], task=task, outputs=["answer"]))
        return req, LLMResponse(text=plan.model_dump_json(), model="fake")  # fmt: skip

    monkeypatch.setattr(Agent, "_generate", fake_generate)
    wf = await Workflow.from_intent("Compare the notice periods across both contracts", knowledge=[DB])
    assert len(requests) == 2 and "replace the single KnowledgeRetrieve" in requests[1].messages[1]["content"]
    assert isinstance(wf.answer, VerifiedSynthesizer)  # no 2nd repair; a repair that lints worse keeps the original
    assert wf.answer.loop.body.writer.task == kept[:TASK_MAX]


@pytest.mark.parametrize("down", [{"C"}, {"q", "L", "C"}])  # 1 of 3 fan-out searches fails (primary + retry), or all
async def test_compiled_fan_out_degrades_on_failed_searches_and_abstains_when_all_fail(kn, monkeypatch, down):
    monkeypatch.setattr(knowledge, "COLD_START_BUDGET_S", 0.0)  # a 503 is terminal at once
    _screen(monkeypatch)

    def search(r):
        q = json.loads(r.content)["query"]  # every mode: the primary and its lexical retry
        ok = {"q": (0, 1), "L": (1, 2)}
        return respx.MockResponse(503, text="throttled") if q in down else respx.MockResponse(200, json=hits(*ok[q]))

    async def fake_generate(self, req):
        if req.schema_name == "Queries":
            return req, LLMResponse(text=json.dumps({"lexical": "L", "conceptual": "C"}), model="fake")
        prompt = " ".join(str(m["content"]) for m in req.messages)
        text = "60 days [C1]; 90 days [C3]." if "Clause" in prompt else "60 days [C1]."  # no evidence: a fabricated [C1]
        if "unknown citation" in prompt:  # the $0 audit flagged it: the patch abstains
            text = "Not in the evidence."
        return req, LLMResponse(text=json.dumps({"answer": text}), model="fake")

    kn.post("/knowledge/search").mock(side_effect=search)
    monkeypatch.setattr(Agent, "_generate", fake_generate)
    plan = _plan(_step("screen", "SearchScreenRead", [("query", "input.question")], database=DB),
                 _step("answer", "Agent", [("w", "screen.windows")], task="Answer [C#].", outputs=["answer"]))
    wf = compile_plan(plan, {DB: ""}, goal="Compare the notice periods across both contracts")
    back = from_spec(wf.to_spec())
    assert wf.screen.expand and back.screen.search.body.fail_soft and back.spec_digest == wf.spec_digest
    async with run_context() as ctx:
        out = await back.invoke({"question": "q"})
    failed = [f for f in out.trace.frames if (f.error or "").startswith("external_service: KnowledgeError: knowledge 503")]
    assert [f.node_path for f in failed] == ["screen.search.body"] * len(down)
    answer, bound = out.response.answer, [b.alias for b in ctx.sidecar.citations()]
    assert bound == (["C1", "C2", "C3"] if len(down) == 1 else []) and ctx.sidecar.unknown_markers(answer) == []
    assert answer == ("60 days [C1]; 90 days [C3]." if len(down) == 1 else "Not in the evidence.")
    kn.post("/knowledge/search").respond(400, text="bad filter")
    with pytest.raises(KnowledgeError, match="knowledge 400"):  # a client error is a defect, never soft
        await back.invoke({"question": "q"})
