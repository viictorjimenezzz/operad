"""`Workflow.from_intent` (respx + fake architect): enum-grounded digest, macro-archetype compile, repair, run."""

from __future__ import annotations

import json

import pytest
import respx

from operad.agents.patterns import HybridTabularRetrieve, SearchScreenRead, VerifiedSynthesizer
from operad.core.agent import Agent
from operad.core.build import Workflow
from operad.core.llm import LLMResponse
from operad.ir.intent import TASK_MAX, WorkflowPlanSpec, catalog_digest, compile_plan
from operad.ir.spec import from_spec
from operad.platform import knowledge
from operad.utils.errors import BuildError
from tests.engine.test_knowledge_modules import DB, HEAD, URL, hits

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


def _plan(*steps, output="answer"):
    fields = [{"name": "question", "type": "str", "description": "The question."}]
    return WorkflowPlanSpec.model_validate({"rationale": "", "input_fields": fields, "steps": steps, "output_step": output})


def test_compile_macro_archetypes_verified_round_trip():
    plan = _plan(
        _step("screen", "SearchScreenRead", [("query", "input.question")], database=DB),
        _step("hybrid", "HybridTabularRetrieve", [("query", "input.question")], database=FIN),
        _step("answer", "Agent", [("windows", "screen.windows"), ("table", "hybrid.table")], task="x" * 400,
              outputs=["answer"]),
    )  # fmt: skip
    wf = compile_plan(plan, {DB: "", FIN: "  table t2_ragbench_financials: company"})
    assert isinstance(wf.screen, SearchScreenRead) and isinstance(wf.hybrid, HybridTabularRetrieve)
    assert isinstance(wf.answer, VerifiedSynthesizer) and len(wf.answer.loop.body.writer.task) == TASK_MAX
    assert wf.hybrid.planner.context.startswith("  table t2_ragbench_financials")
    back = from_spec(wf.to_spec())
    assert back.spec_digest == wf.spec_digest and isinstance(back.answer, VerifiedSynthesizer)
    with pytest.raises(BuildError, match="has no tables"):
        compile_plan(_plan(_step("t", "HybridTabularRetrieve", [("query", "input.question")], database=DB), output="t"), {DB: ""})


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
            return LLMResponse(text=plan.model_dump_json(), model="fake")
        return LLMResponse(text=json.dumps({"answer": "60 days [C1]."}), model="fake")

    monkeypatch.setattr(Agent, "_generate", fake_generate)
    wf = await Workflow.from_intent("Answer contract questions with citations", knowledge=[DB])
    assert len(requests) == 2 and "IntentIn has no field 'nope'" in requests[1].messages[1]["content"]
    back = from_spec(wf.to_spec())
    assert back.spec_digest == wf.spec_digest and back.answer.loop.body.writer.task == "Answer with [C#] citations."
    out = await back.invoke({"question": "Notice period?"})
    assert out.response.answer == "60 days [C1]." and len(requests) == 3  # clean audit: fast-finalize, 1 call
    assert "Clause 0" in requests[2].messages[1]["content"] and "retrieve" in back.to_mermaid()
