"""ApprovalGate: pause, cassette-backed $0 resume, reject, override, propagation, stream, envelope, spec."""

from __future__ import annotations

import pytest
from pydantic import BaseModel

from operad.core.build import Workflow
from operad.core.operators import ApprovalGate, Fn, Map, Parallel
from operad.ir.spec import from_spec
from operad.platform.knowledge import EvidenceSet, KnowledgeSearch, KnowledgeTabular, TableOut
from operad.runtime.context import run_context
from operad.utils.cassette import cassette_context
from operad.utils.errors import ApprovalRejected, BuildError, WorkflowPaused
from tests.engine.test_knowledge_modules import DB, hits, kn  # noqa: F401  # `kn`: the respx Knowledge fixture

CALLS: list[str] = []


class Q(BaseModel):
    question: str
    sql: str


class Draft(BaseModel):
    evidence: EvidenceSet
    table: TableOut


class Answer(BaseModel):
    text: str


def _write(d: Draft) -> Answer:
    CALLS.append("write")
    return Answer(text=" ".join(e.alias for e in d.evidence.items) + f" {d.table.alias}")


def _echo(a: Answer) -> Answer:
    return a


class Twice(Workflow[Answer, Answer]):  # one gate, two calls: one node_path
    def __init__(self) -> None:
        super().__init__()
        self.gate = ApprovalGate(Answer)

    def forward(self, x):
        return self.gate(self.gate(x))


class Flow(Workflow[Q, Answer]):
    def __init__(self) -> None:
        super().__init__()
        self.search, self.table = KnowledgeSearch(DB), KnowledgeTabular(DB)
        self.gate, self.write = ApprovalGate(Draft, prompt="Ship?"), Fn(_write, input=Draft, output=Answer)

    def forward(self, q):
        return self.write(self.gate(evidence=self.search(query=q.question), table=self.table(sql=q.sql)))


async def test_pause_then_resume_replays_prefix_at_zero_and_rejects_fail_closed(kn, tmp_path):  # noqa: F811
    kn.post("/knowledge/search").respond(200, json=hits(0, 1))
    table = {"sql": "S", "columns": [{"name": "x"}], "rows": [[1]], "truncated": False}
    kn.post("/knowledge/tabular/query").respond(200, json=table)
    flow, q, cas, CALLS[:] = Flow(), Q(question="q", sql="S"), tmp_path / "run.jsonl", []
    with cassette_context(cas, "record"), pytest.raises(WorkflowPaused) as paused:
        await flow.invoke(q)
    p, live = paused.value, kn.calls.call_count
    assert (p.node_path, p.prompt, p.payload["table"]["alias"]) == ("gate", "Ship?", "T1") and not CALLS and live == 3
    assert [c.alias for c in p.partial.citations] == ["C1", "C2"]
    assert p.partial.trace.by_path("gate")[0].status == "paused"
    with cassette_context(cas, "record_missing"):
        async with run_context(approvals={"gate": {"approved": True, "checkpoint_id": p.checkpoint_id}}):
            out = await flow.invoke(q)
        async with run_context(approvals={"gate": {"approved": True, "checkpoint_id": "stale"}}):
            with pytest.raises(WorkflowPaused):  # another payload than the one approved: pause again
                await flow.invoke(q)
        async with run_context(approvals={"gate": {"approved": False, "comment": "no"}}):
            with pytest.raises(ApprovalRejected, match="gate rejected: no"):
                await flow.invoke(q)
    assert kn.calls.call_count == live and CALLS == ["write"]  # $0 prefix, downstream once
    assert out.response.text == "C1 C2 T1" and out.citations == p.partial.citations
    assert out.artifacts == p.partial.artifacts and out.artifacts["tables"][0].alias == "T1"


async def test_override_parallel_stream_build_envelope_and_spec():
    gate = ApprovalGate(Answer)
    async with run_context(approvals={"": {"approved": True, "override": {"text": "edited"}}}):
        assert (await gate.invoke(Answer(text="draft"))).response.text == "edited"
    for bad in ({"text": 3}, {"txt": "typo"}):  # an unknown field is never silently dropped
        async with run_context(approvals={"": {"approved": True, "override": bad}}):
            with pytest.raises(ValueError):
                await gate.invoke(Answer(text="draft"))
            async with run_context():  # approvals belong to the run that set them
                with pytest.raises(WorkflowPaused):
                    await gate.invoke(Answer(text="draft"))
    par = Parallel(a=ApprovalGate(Answer), b=Fn(_echo, input=Answer, output=Answer))
    with pytest.raises(WorkflowPaused) as paused:  # never an ExceptionGroup
        await par.invoke(Answer(text="x"))
    assert paused.value.node_path == "a"
    events = [ev async for ev in par.stream(Answer(text="x"))]
    assert events[-1]["type"] == "run_paused" and events[-1]["checkpoint"]["node_path"] == "a"
    async with run_context():  # nested in a run: the pause propagates after `run_paused`
        with pytest.raises(WorkflowPaused):
            [ev async for ev in par.stream(Answer(text="x"))]
    for twice in (Map(gate), Twice()):
        with pytest.raises(BuildError, match="Map / Loop body or a twice-called graph child"):
            twice.build()
    assert Flow().envelope().has_checkpoints and not par.b.envelope().has_checkpoints
    loaded = from_spec(ApprovalGate(Draft, prompt="Ship?").to_spec())
    assert (loaded.input, loaded.output, loaded.prompt) == (Draft, Draft, "Ship?")
