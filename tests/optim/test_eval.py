"""Structural invariants for `operad.eval` (bootstrap, split guard, `evaluate`)."""

from __future__ import annotations

import pytest

import math

from operad.eval import EvalContext, EvalOutcome, Sample, SplitIntegrityError, assert_disjoint, evaluate, paired_bootstrap
from operad.eval.evaluate import scorecard
from operad.optim.losses import CitationGroundingLoss, CompositeCriterion

from .fakes import Cite, FakeWorkflow, Out, Trace


def test_paired_bootstrap_deterministic_and_signed() -> None:
    a = {f"s{i}": 0.6 + 0.01 * (i % 5) for i in range(30)}
    b = {f"s{i}": 0.5 for i in range(30)} | {"only_b": 0.0}
    up = paired_bootstrap(a, b, B=500, seed=1)
    assert up == paired_bootstrap(a, b, B=500, seed=1)
    assert up.n == 30 and up.mean_delta > 0 and up.ci_low > 0 and up.verdict == "Green"
    assert paired_bootstrap(b, a, B=500).verdict == "Red"
    one = {f"s{i}": 0.0 for i in range(100)}
    assert paired_bootstrap(one | {"s0": 1.0}, one).verdict == "Yellow"  # ties count half
    assert paired_bootstrap({"x": 1.0}, {"y": 0.0}).n == 0
    with pytest.raises(ValueError, match="B must be positive"):
        paired_bootstrap(a, b, B=0)


def test_assert_disjoint_names_pair_and_ids() -> None:
    assert_disjoint(train=["a"], val=["b"], holdout=["c"])
    with pytest.raises(SplitIntegrityError, match=r"'val' and 'holdout'.*'x'"):
        assert_disjoint(train=["a"], val=["b", "x"], holdout=["x"])


class Exact:
    name, veto = "exact", False

    async def __call__(self, c: EvalContext) -> EvalOutcome:
        return EvalOutcome(score=float(c.predicted.startswith(c.expected)))


def _wf(fabricate_odd: bool) -> FakeWorkflow:
    def fn(x: str, _: dict) -> Out:
        if x == "boom":
            raise RuntimeError("503 upstream")
        n = int(x[1:])
        marker = "[C7]" if fabricate_odd and n % 2 else "[C1]"
        return Out(f"{x} {marker}", Trace([], run_id=x), [Cite("C1", "h", "src")], latency_ms=float(n), cost_microusd=10)

    return FakeWorkflow({}, fn)


async def test_evaluate_scorecard_and_baseline() -> None:
    samples = [Sample(id=f"x{i}", input=f"x{i}", expected=f"x{i}", stratum="even" if i % 2 == 0 else "odd")
               for i in range(1, 21)] + [Sample(id="boom", input="boom", expected="")]  # fmt: skip
    crit = CompositeCriterion([CitationGroundingLoss(), Exact()])
    base = await evaluate(_wf(fabricate_odd=True), samples, crit, concurrency=4)  # odd samples vetoed to 0
    card = await evaluate(_wf(fabricate_odd=False), samples, crit, baseline=base, B=500, concurrency=4)

    assert card.n == 21 and card.outcomes["boom"].tags == ["error"] and card.scores["boom"] == 0.0
    assert card.per_stratum == {"even": 1.0, "odd": 1.0, "all": 0.0}
    assert card.latency_p50_ms == 10.5 and card.latency_p95_ms == pytest.approx(19.05)
    assert card.cost_microusd_total == 200 and card.cost_microusd_mean == 10
    assert card.citation_grounding_rate == 1.0 and base.citation_grounding_rate == 0.5
    assert base.veto_rate == pytest.approx(10 / 21) and base.per_stratum["odd"] == 0.0
    assert card.vs_baseline is not None and card.vs_baseline.mean_delta > 0 and card.verdict == "Green"
    assert base.verdict is None


async def test_evaluate_keeps_cost_when_criterion_crashes() -> None:
    async def crash(ctx: EvalContext) -> EvalOutcome:
        raise RuntimeError("judge 503")

    card = await evaluate(_wf(fabricate_odd=False), [Sample(id="x1", input="x1", expected="x1")], crash)
    assert card.outcomes["x1"].tags == ["error"] and card.cost_microusd_total > 0


def test_total_cost_counts_errored_runs_but_means_do_not() -> None:
    S = [Sample(id=i, input=i) for i in ("ok", "err")]
    ctxs = [EvalContext(sample_id=i, input=i, predicted=None, cost_microusd=c, error=e)
            for i, c, e in (("ok", 10, None), ("err", 5000, "RuntimeError: 503"))]  # fmt: skip
    card = scorecard(S, [(c, EvalOutcome(score=1.0)) for c in ctxs])
    assert card.cost_microusd_total == 5010 and card.cost_microusd_mean == 10


def test_unrated_candidate_cannot_hide_regression_from_baseline() -> None:
    S = [Sample(id=f"s{i}", input={}) for i in range(10)]
    champ = scorecard(S, [(None, EvalOutcome(score=1.0 if i < 5 else 0.5)) for i in range(10)])
    cand = scorecard(S, [(None, EvalOutcome(score=math.nan if i < 5 else 0.6)) for i in range(10)], baseline=champ)
    assert champ.mean == 0.75 and cand.mean == pytest.approx(0.6) and len(cand.scores) == 5
    assert cand.vs_baseline.n == 10 and cand.verdict == "Red"  # unrated where the champion rated -> 0.0
