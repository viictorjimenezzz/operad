"""Offline tests for Wave 13 workflow variants (`graphrag_medical`, `frames`, `enterprise`, `t2`) and default digests."""

from __future__ import annotations

import asyncio
from unittest import mock


from benchmarks.foundry_workflows.workflows import enterprise, frames, graphrag_medical, t2
from operad.agents.leaves import DecisionOut, MultiHopAudit, ScoredBatchOut, ScoredItem
from operad.agents.retrieval import DecomposedQueries, ParallelMultiHopRetrieve
from operad.platform.knowledge import Evidence, EvidenceSet, TableOut, VerbatimSet, empty_table
from operad.platform.sidecar import Pin
from tests.engine.conftest import FakeLeaf

PIN = Pin(database_id="db", publication_id="pub", revision="rev", source_snapshot_sha256="sha")

DEFAULT_DIGESTS = {
    "graphrag": "ba3825a1eb2063005407ce4aac64786e42183e746488973099774889c954efc4",
    "frames": "0c67ff6e398a9674d74ee56d997ba2f874ba4843977864ba6109cacb29d68ff7",
    "enterprise_v2": "ce50d460cbe8845c2ea8618cad1199d557967044d4dec150a1ccbdbba8ad002a",
    "enterprise_min": "38a0eecb92e6b0f56a80e5fa694ec4ceb9da67b7f17f255653416043e93eae06",
    "enterprise_gen": "d63ba5e968a47f4896abadfb49ca13614681e1fedceaea8529083e93b12dec52",
    "t2_v2": "81fbed3ae6cee9642ff5816d4a834cc97bdfff0badd2e3b62d28303da3d64478",
    "t2_gen": "1c0395d3e40e72194a9ef98ce48bbb4efad0a9504d1601ccb95749fe83358ce7",
}


def test_default_variant_spec_digests_unchanged() -> None:
    wfs = {
        "graphrag": graphrag_medical.GraphRAGMedicalWorkflow(),
        "frames": frames.FramesWorkflow(),
        "enterprise_v2": enterprise.EnterprisePolicyWorkflow(),
        "enterprise_min": enterprise.EnterprisePolicyWorkflow(variant="minimal"),
        "enterprise_gen": enterprise.EnterprisePolicyWorkflow(variant="generic"),
        "t2_v2": t2.T2FinancialWorkflow(),
        "t2_gen": t2.T2FinancialWorkflow(variant="generic"),
    }
    for name, wf in wfs.items():
        wf.build()
        assert wf._digest() == DEFAULT_DIGESTS[name], f"{name} digest changed"


def test_new_variants_build_cleanly() -> None:
    for wf in (
        graphrag_medical.GraphRAGMedicalWorkflow(variant="v2"),
        frames.FramesWorkflow(variant="v2"),
        enterprise.EnterprisePolicyWorkflow(variant="mapreduce"),
        enterprise.EnterprisePolicyWorkflow(variant="mapreduce_wide"),
        t2.T2FinancialWorkflow(variant="v3"),
    ):
        wf.build()
        assert wf.to_spec().spec_digest == wf._digest()


def test_frames_v2_wires_parallel_multihop_and_runs_offline() -> None:
    wf = frames.FramesWorkflow(variant="v2")
    assert isinstance(wf.retrieve, ParallelMultiHopRetrieve)
    assert wf.retrieve.parallel_queries is True
    assert wf.retrieve.snippet_first is True
    assert wf.retrieve.selective_expand is True
    assert wf.retrieve.digest_chars == 1200
    wf.build()

    # Replace leaves with offline doubles and invoke end-to-end without touching any provider.
    wf.retrieve.decompose = FakeLeaf(
        lambda x: DecomposedQueries(queries=["Alpha bridge", "Beta year"]),
        input=wf.retrieve.decompose.input, output=wf.retrieve.decompose.output,
    )

    async def fake_search(self, x):
        from operad.runtime.context import current_context

        sc = current_context().sidecar
        b = sc.bind(PIN, {"id": f"doc_{x.query}", "id_datasource": "ds1"}, text=f"Evidence for {x.query}: 1999.", title="Wiki")
        ev = Evidence(alias=b.alias, handle=b.handle, title=b.title, receipt=sc.receipt(b.alias))
        return EvidenceSet(items=[ev], receipts=[ev.receipt])

    async def fake_screen(self, x):
        d = DecisionOut(choice="relevant", confidence=0.95, probabilities={"relevant": 0.95, "irrelevant": 0.05}, entropy=0.1, needs_escalation=False)
        return ScoredBatchOut(items=[ScoredItem(index=i, scores={"relevance": d}) for i in range(len(x.items))])

    async def fake_audit(self, x):
        return MultiHopAudit(missing_bridge="", sufficient=True, next_queries=[], expand_aliases=[])

    wf.answer.loop.body.writer = FakeLeaf(
        lambda x: frames.Answer(answer="Final answer: 1999 [C1]."),
        input=wf.answer.loop.body.writer.input, output=wf.answer.loop.body.writer.output,
    )
    wf.build()

    async def run():
        with (
            mock.patch.object(type(wf.retrieve.loop.body.search.body), "forward", fake_search),
            mock.patch.object(type(wf.retrieve.loop.body.screen), "forward", fake_screen),
            mock.patch.object(type(wf.retrieve.loop.body.audit.otherwise.auditor), "forward", fake_audit),
        ):
            return await wf.invoke(frames.Question(question="What year did Alpha meet Beta?"))

    out = asyncio.run(run())
    assert "Final answer: 1999" in out.response.answer
    assert out.citations


def test_t2_v3_deepen_top3_and_sql_fallback_offline() -> None:
    wf = t2.T2FinancialWorkflow(variant="v3")
    assert isinstance(wf.deepen.otherwise, t2.DeepenV3)
    assert wf.deepen.otherwise.expand.max_docs == 3
    wf.build()

    expanded_requests: list[list[str]] = []
    sql_called = {"n": 0}

    async def fake_retrieve(self, x, path=""):
        from operad.runtime.context import current_context

        sc = current_context().sidecar
        ws = []
        for idx, ds in enumerate(("ds1", "ds1", "ds2", "ds3", "ds4"), 1):
            b = sc.bind(PIN, {"identity": {"id": f"e{idx}", "id_datasource": ds}}, text=f"Doc {ds} revenue 100 million.", title=f"Title {ds}")
            ws.append(sc.window(b.alias, x.query))
        return t2.HybridEvidence(evidence=VerbatimSet(windows=ws), table=empty_table())

    async def fake_expand(self, req):
        expanded_requests.append(list(req.aliases))
        return VerbatimSet(windows=[])

    async def fake_sql(self, x, path=""):
        from operad.runtime.context import current_context

        sql_called["n"] += 1
        sc = current_context().sidecar
        t = sc.add_table(PIN, "SELECT company, value_numeric FROM t", [["Acme", 250.0]], ["company", "value_numeric"])
        return TableOut(alias=t.alias, columns=list(t.columns), rows=[list(r) for r in t.rows], truncated=False)

    # First solve returns found_all=False; DeepenV3 re-solve returns found_all=True.
    wf.solve.loop.body.writer = FakeLeaf(
        lambda x: t2.Solution(
            reasoning="Missing figure",
            operands=[t2.Operand(name="a", label="rev", value="100", scale="millions", source="[C1]")],
            expression="a", result_kind="amount", found_all=False,
        ),
        input=wf.solve.loop.body.writer.input, output=wf.solve.loop.body.writer.output,
    )
    wf.deepen.otherwise.solve.loop.body.writer = FakeLeaf(
        lambda x: t2.Solution(
            reasoning="Found in SQL",
            operands=[t2.Operand(name="a", label="rev", value="250", scale="millions", source="[T1]")],
            expression="a", result_kind="amount", found_all=True,
        ),
        input=wf.deepen.otherwise.solve.loop.body.writer.input, output=wf.deepen.otherwise.solve.loop.body.writer.output,
    )
    wf.build()

    async def run():
        with (
            mock.patch.object(type(wf.retrieve), "_forward", fake_retrieve),
            mock.patch.object(type(wf.deepen.otherwise.expand), "forward", fake_expand),
            mock.patch.object(type(wf.deepen.otherwise.table.otherwise), "_forward", fake_sql),
            mock.patch.object(t2, "_titles", lambda: {}),
        ):
            return await wf.invoke(t2.Question(question="What was Acme revenue?"))

    out = asyncio.run(run())
    # Top-3 distinct docs: C1 (ds1), C3 (ds2), C4 (ds3) — skips duplicate ds1 (C2) and stops at 3!
    assert expanded_requests == [["C1", "C3", "C4"]]
    assert sql_called["n"] == 1
    assert "250 million" in out.response.answer


def test_graphrag_v2_scope_router_branches_offline() -> None:
    wf = graphrag_medical.GraphRAGMedicalWorkflow(variant="v2")
    wf.build()

    async def fake_retrieve(self, x, path=""):
        from operad.runtime.context import current_context

        sc = current_context().sidecar
        b = sc.bind(PIN, {"id": "g1", "id_datasource": "ds1"}, text="Translocation t(9;22) creates BCR::ABL1.", title="CML")
        return VerbatimSet(windows=[sc.window(b.alias, x.query)])

    wf.answer.direct_qa.loop.body.writer = FakeLeaf(
        lambda x: graphrag_medical.Answer(answer="Chromosomes 9 and 22 [C1]."),
        input=graphrag_medical.WriteIn, output=graphrag_medical.Answer,
    )
    wf.answer.requested_artifact.loop.body.writer = FakeLeaf(
        lambda x: graphrag_medical.Answer(answer="Discharge summary: BCR::ABL1 positive [C1]."),
        input=graphrag_medical.WriteIn, output=graphrag_medical.Answer,
    )
    wf.build()

    async def run(choice: str):
        async def fake_decide(self, x):
            return DecisionOut(choice=choice, confidence=0.95, probabilities={choice: 0.95}, entropy=0.1, needs_escalation=False)

        with (
            mock.patch.object(type(wf.retrieve), "_forward", fake_retrieve),
            mock.patch.object(type(wf.answer.selector.decide), "forward", fake_decide),
        ):
            return await wf.invoke(graphrag_medical.Question(question="test"))

    out_direct = asyncio.run(run("direct_qa"))
    out_artifact = asyncio.run(run("requested_artifact"))
    assert "Chromosomes 9 and 22 [C1]." == out_direct.response.answer
    assert "Discharge summary:" in out_artifact.response.answer


def test_enterprise_mapreduce_sanitizer_strips_invalid_markers() -> None:
    dossier = enterprise.Dossier(documents=[
        enterprise.Document(source="Policy v3 | active", passages=[
            enterprise.Passage(alias="C1", text="Retention is 120 days."),
            enterprise.Passage(alias="C2", text="Audit logs are 365 days."),
        ]),
        enterprise.Document(source="Unrelated | closed", passages=[
            enterprise.Passage(alias="C3", text="Office snacks."),
        ]),
    ])
    extracted = enterprise.MapOut[enterprise.DocExtractOut](items=[
        enterprise.DocExtractOut(relevant=True, facts=["Retention is 120 days [C1, C2] [C99]."]),
        enterprise.DocExtractOut(relevant=False, facts=[]),
    ])
    reduced = enterprise.assemble_extracted(enterprise.ReduceIn(dossier=dossier, extracted=extracted))
    assert len(reduced.documents) == 1
    assert reduced.documents[0].facts == ["Retention is 120 days [C1] [C2] ."]
