"""Knowledge platform nodes (respx-mocked), WorkflowRegistry, and `Workflow.from_intent` with a fake architect."""

from __future__ import annotations

import asyncio
import json

import pytest
import respx

from operad.agents.leaves import DecisionBatchScorer, ScoredBatchOut
from operad.core.agent import Agent
from operad.core.build import Workflow
from operad.core.llm import LLMResponse
from operad.ir.spec import from_spec
from operad.platform import knowledge
from operad.platform.knowledge import (
    AskQuery,
    KnowledgeAsk,
    KnowledgeQuery,
    KnowledgeRead,
    KnowledgeRetrieve,
    KnowledgeSearch,
    KnowledgeTabular,
    ReadRequest,
)
from operad.platform.registry import WorkflowRegistry
from operad.platform.sidecar import citation_handle
from operad.runtime.context import run_context

URL, DB = "http://kn.test", "legalbench-rag"
RELEASE = {"revision": "rev1", "source_snapshot_sha256": "snap1"}
HEAD = {"scope": {"publication": {"database_id": "uuid-1", "publication_id": "pub-1", "release": RELEASE}}}


def ref(i: int) -> dict:
    return {"model": "m.Claim", "identity": {"id_datasource": "ds", "id": f"obj-{i}"}}


def obj(i: int) -> dict:
    return {"reference": ref(i), "content": f"Clause {i}: notice period is {i * 30} days. " + "Filler text. " * 40}


def hits(*ids: int) -> dict:
    return {**RELEASE, "objects": [obj(i) for i in ids]}


@pytest.fixture
def kn(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_QUERY_URL", URL)
    monkeypatch.setenv("KNOWLEDGE_HARNESS_URL", URL)
    monkeypatch.setattr(knowledge, "_CLIENTS", {})
    with respx.mock(base_url=URL, assert_all_called=False) as mock:
        mock.get(f"/knowledge/databases/{DB}/head").respond(200, json=HEAD)
        yield mock


async def test_search_binds_receipts_only_and_pins_once(kn):
    search = kn.post("/knowledge/search").mock(
        side_effect=[respx.MockResponse(200, json=hits(0, 1, 2)), respx.MockResponse(200, json=hits(2, 3))]
    )
    a, b = KnowledgeSearch(DB, mode="lexical"), KnowledgeSearch(DB, top_k=4)
    async with run_context() as ctx:
        ra, rb = await asyncio.gather(a.invoke(KnowledgeQuery(query="q1")), b.invoke(KnowledgeQuery(query="q2")))
    assert kn.calls.call_count == 3 and search.call_count == 2  # one head for two concurrent searches
    sc = ctx.sidecar
    assert [b.alias for b in sc.citations()] == ["C1", "C2", "C3", "C4"]  # obj-2 reused, not re-minted
    for b in sc.citations():
        assert b.handle == citation_handle("rev1", "snap1", b.reference) and sc.get(b.alias) is sc.get(b.handle)
    items = ra.response.items + rb.response.items
    assert all(len(e.receipt) <= 250 and e.receipt.startswith(f"[{e.alias}]") for e in items)
    dumped = ra.response.model_dump_json() + rb.response.model_dump_json()
    assert not any(b.text in dumped for b in sc.citations())  # Tier-1 never carries the full text
    minted = {f.node_path: f.minted_citations for f in ctx.trace.frames}
    assert minted[""] and set(minted[""]) <= {b.handle for b in sc.citations()}
    assert json.loads(search.calls[0].request.content)["publication_id"] == "pub-1"


async def test_aliases_follow_call_start_order_not_completion(kn):
    async def slow_first(request):
        q = json.loads(request.content)["query"]
        await asyncio.sleep(0.05 if q == "first" else 0)
        return respx.MockResponse(200, json=hits(0) if q == "first" else hits(1))

    kn.post("/knowledge/search").mock(side_effect=slow_first)
    s = KnowledgeSearch(DB)
    async with run_context() as ctx:
        first, second = await asyncio.gather(*(s.invoke(KnowledgeQuery(query=q)) for q in ("first", "second")))
    assert [e.alias for e in first.response.items + second.response.items] == ["C1", "C2"]
    assert ctx.sidecar.get("C1").reference == ref(0) and first.response.receipts == [first.response.items[0].receipt]
    assert "receipts" not in first.response.model_dump()  # Tier-1 dumps carry each receipt once


def test_evidence_receipts_wire_into_batch_scorer():
    class Triage(Workflow):
        input, output = KnowledgeQuery, ScoredBatchOut

        def __init__(self) -> None:
            super().__init__()
            self.search, self.score = KnowledgeSearch(DB), DecisionBatchScorer()

        def forward(self, x):
            return self.score(items=self.search(x).receipts, context=x.query)

    Triage().build()


async def test_read_is_sidecar_only_and_retrieve_returns_windows(kn):
    kn.post("/knowledge/search").respond(200, json=hits(0, 1))
    async with run_context() as ctx:
        got = await KnowledgeRetrieve(DB).invoke(KnowledgeQuery(query="notice period"))
        n = kn.calls.call_count
        read = await KnowledgeRead(DB).invoke(ReadRequest(aliases=["C2", "C2", "C9"], focus="30 days"))
    assert [w.alias for w in got.response.windows] == ["C1", "C2"]
    assert kn.calls.call_count == n  # bound aliases: zero network
    (w,) = read.response.windows
    assert w.text == ctx.sidecar.get("C2").text[w.offset : w.offset + len(w.text)] and "30 days" in w.text


async def test_ask_hydrates_once_and_remaps_markers(kn, monkeypatch):
    monkeypatch.setattr(knowledge, "POLL_S", 0)
    kn.post("/knowledge/search").respond(200, json=hits(0))
    kn.post("/harness/sessions").respond(201, json={"session_id": "s"})
    kn.post("/harness/runs").respond(202, json={"status": "completed"})
    resolutions = [
        {"marker": "C1", "status": "resolved", "binding": {"handle": "h", **RELEASE, "reference": ref(7)}},
        {"marker": "C2", "status": "unresolved", "binding": {"handle": "h2", **RELEASE, "reference": ref(8)}},
    ]
    result = {"text": "90 days [C1]; maybe [C2]. See [C1, C2].", "citations": {"resolutions": resolutions}}
    kn.get(url__regex=r"/harness/runs/\w+/result$").respond(200, json=result)
    read = kn.post("/knowledge/read-objects").respond(200, json=hits(7))
    ask = KnowledgeAsk(DB)
    async with run_context() as ctx:
        await KnowledgeSearch(DB).invoke(KnowledgeQuery(query="q"))  # takes C1: harness markers must shift
        outs = await asyncio.gather(*(ask.invoke(AskQuery(question="Notice?")) for _ in range(2)))
    assert read.call_count == 1  # concurrent duplicate hydration coalesced
    assert outs[0].response.text == "90 days [C2]; maybe . See [C2]." and outs[0].response.aliases == ["C2"]
    assert ctx.sidecar.get("C2").text == obj(7)["content"]  # bound with hydrated full text


async def test_tabular_registers_table(kn):
    payload = {"sql": "SELECT 1", "columns": [{"name": "x"}], "rows": [[1]], "truncated": False}
    kn.post("/knowledge/tabular/query").respond(200, json=payload)
    out = await KnowledgeTabular(DB, max_rows=50).invoke({"sql": "SELECT 1"})
    assert out.response.alias == "T1" and out.response.rows == [[1]]


def test_zero_prompt_params_and_spec_round_trip():
    nodes = [KnowledgeSearch(DB, top_k=16, mode="lexical"), KnowledgeRetrieve(DB), KnowledgeRead(DB),
             KnowledgeTabular(DB), KnowledgeAsk(DB, depth="standard")]  # fmt: skip
    for m in nodes:
        assert m.node_kind == "platform" and all(p.kind == "hyper" for p in m.parameters())
        back = from_spec(m.to_spec())
        assert type(back) is type(m) and back.database == DB and back.spec_digest == m.spec_digest
    assert KnowledgeRead(DB).parameters() == [] and from_spec(nodes[0].to_spec()).top_k == 16


def test_registry_publish_promote_load(tmp_path):
    reg = WorkflowRegistry(tmp_path)
    d1 = reg.publish("qa", KnowledgeSearch(DB))
    assert reg.promote("qa") == d1
    d2 = reg.publish("qa", KnowledgeSearch(DB, top_k=32).to_spec())
    assert reg.versions("qa") == [d1, d2] and reg.resolve("qa", "draft") == d2
    assert reg.load("qa").top_k == 8 and reg.load("qa", "draft").top_k == 32 and reg.load("qa", d1).spec_digest == d1
    assert not list(tmp_path.rglob("*.tmp")) and not list(tmp_path.rglob("*.pkl"))
    with pytest.raises(KeyError):
        reg.resolve("qa", "nope")


def plan(source: str) -> str:
    return json.dumps({
        "rationale": "retrieve then answer",
        "input_fields": [{"name": "question", "type": "str", "description": "A contract question."}],
        "steps": [
            {"id": "retrieve", "archetype": "KnowledgeRetrieve", "database": DB, "task": None,
             "inputs": [{"field": "query", "source": "input.question"}], "output_fields": []},
            {"id": "answer", "archetype": "Agent", "database": None, "task": "Answer with [C#] citations.",
             "inputs": [{"field": "question", "source": source}, {"field": "evidence", "source": "retrieve.windows"}],
             "output_fields": [{"name": "answer", "type": "str", "description": "Cited answer."}]},
        ],
        "output_step": "answer",
    })  # fmt: skip


async def test_from_intent_compiles_builds_and_repairs_once(kn, monkeypatch):
    kn.get(url__regex=r"/knowledge/tabular/").respond(404)
    kn.post("/knowledge/search").respond(200, json=hits(0))
    requests = []

    async def fake_generate(self, req):
        requests.append(req)
        if req.schema_name == "WorkflowPlanSpec":
            return LLMResponse(text=plan("input.nope" if len(requests) == 1 else "input.question"), model="fake")
        return LLMResponse(text=json.dumps({"answer": "60 days [C1]."}), model="fake")

    monkeypatch.setattr(Agent, "_generate", fake_generate)
    wf = await Workflow.from_intent("Answer contract questions with citations", knowledge=[DB])
    assert len(requests) == 2 and "IntentIn has no field 'nope'" in requests[1].messages[1]["content"]
    assert f"- {DB} (revision rev1): text objects only" in requests[0].messages[1]["content"]
    back = from_spec(wf.to_spec())
    assert back.spec_digest == wf.spec_digest and back.answer.task == "Answer with [C#] citations."
    out = await back.invoke({"question": "Notice period?"})
    assert out.response.answer == "60 days [C1]." and len(requests) == 3 and "Clause 0" in requests[2].messages[1]["content"]
    assert "retrieve" in back.to_mermaid()
