"""Structural invariants for `operad.optim.losses` criteria."""

from __future__ import annotations

import json
import math

from operad.eval import EvalContext, EvalOutcome, matches_quote
from operad.optim.losses import CitationGroundingLoss, CompositeCriterion, HumanFeedbackLoss, RubricJudgeLoss
from operad.optim.losses.judge import JudgeInput, JudgeOutput

from .fakes import Cite, Frame, ScriptedLeaf, Trace

CITES = (Cite("C1", "knowledge-cite-a", "A late fee of $100 applies after 30 days."),)


def ctx(text: str, run_id: str = "run", sid: str = "s1") -> EvalContext:
    return EvalContext(sample_id=sid, input="q", predicted=text, citations=CITES, trace=Trace([], run_id=run_id))


def test_matches_quote_numeric_boundaries() -> None:
    src = "Fee of $100, or 1,000 units at $10.5 each."
    assert matches_quote("fee of $100", src) and matches_quote("1000 units", src)
    assert not matches_quote("$10", "fee of $100") and not matches_quote("$10", "fee of $10.5")
    assert matches_quote("fee ... 1000 units", src) and matches_quote("fee … 1000 units", src)
    assert matches_quote("−5%", "fell -5%") and not matches_quote("1000 units ... fee", src)


async def test_grounding_adjacent_markers_and_unparseable_brackets() -> None:
    cites = (*CITES, Cite("C2", "knowledge-cite-b", "Other text."))
    c = EvalContext(sample_id="s", input="q", predicted='"a late fee of $100 applies" [C2][C1]', citations=cites)
    assert not (await CitationGroundingLoss()(c)).veto
    c = EvalContext(sample_id="s", input="q", predicted='"a late fee of $100 applies" [C2, C1]', citations=cites)
    assert not (await CitationGroundingLoss()(c)).veto
    assert (await CitationGroundingLoss()(ctx("Fees [C1–C9]; [c9]."))).veto


async def test_grounding_vetoes_fabricated_and_drifted_quotes() -> None:
    loss = CitationGroundingLoss(veto=True)
    fab = await loss(ctx("Fees apply [C9]."))
    assert fab.veto and "fabricated_citation" in fab.tags and "[C9]" in fab.gradient.message
    drift = await loss(ctx('The doc says "a late fee of $10" [C1].'))
    assert drift.veto and drift.tags == ["quote_mismatch"]
    good = await loss(ctx('The doc says "A late fee of $100 applies" [C1].'))
    assert not good.veto and good.score == 1.0 and good.gradient.severity == 0.0


class Const:
    veto = False
    name = "const"

    def __init__(self, score: float) -> None:
        self.score = score

    async def __call__(self, c: EvalContext) -> EvalOutcome:
        return EvalOutcome(score=self.score)


async def test_composite_veto_loses_lexicographically() -> None:
    comp = CompositeCriterion([CitationGroundingLoss(), Const(0.9), Const(0.5)], weights=[1, 3, 1])
    clean, vetoed = await comp(ctx("Fees apply [C1].")), await comp(ctx("Fees apply [C9]."))
    assert math.isclose(clean.score, (0.9 * 3 + 0.5) / 4) and not clean.veto
    assert vetoed.veto and vetoed.score == 0.0 and "fabricated_citation" in vetoed.tags


async def test_human_feedback_falls_back_to_sample_id(tmp_path) -> None:
    path = tmp_path / "ratings.jsonl"
    path.write_text(json.dumps({"sample_id": "s1", "trace_id": "epoch1", "rating": 0.4, "rationale": "vague"}) + "\n")
    loss = HumanFeedbackLoss(path)
    first = await loss(ctx("answer A", run_id="epoch1"))
    second = await loss(ctx("a different answer", run_id="epoch2"))  # new trace id + new output
    assert first.score == second.score == 0.4 and "vague" in second.gradient.message
    unrated = await loss(ctx("answer A", sid="s2"))
    assert math.isnan(unrated.score) and unrated.tags == ["unrated"]


async def test_rubric_judge_sees_evidence_and_trace() -> None:
    judge = ScriptedLeaf(lambda x: JudgeOutput(score=0.3, critique="cite the fee", tags=["missing_fee"]))
    c = EvalContext(sample_id="s", input="q", predicted="x", expected="y", citations=CITES,
                    trace=Trace([Frame("wf.search", output_dump={"hits": 3})]))  # fmt: skip
    out = await RubricJudgeLoss(judge, "Mention the fee.")(c)
    seen: JudgeInput = judge.seen[0]
    assert "$100" in seen.evidence[0] and "wf.search" in seen.trace and seen.expected == "y"
    assert out.score == 0.3 and out.gradient.message == "cite the fee" and out.tags == ["missing_fee"]


async def test_composite_unrated_non_veto_falls_back_to_veto_scores() -> None:
    class Fixed:
        def __init__(self, score: float, veto: bool) -> None:
            self.name, self.score, self.veto = "f", score, veto

        async def __call__(self, ctx: EvalContext) -> EvalOutcome:
            return EvalOutcome(score=self.score)

    out = await CompositeCriterion([Fixed(1.0, True), Fixed(math.nan, False)])(ctx("x"))
    assert out.score == 1.0
    assert math.isnan((await CompositeCriterion([Fixed(math.nan, True)])(ctx("x"))).score)
