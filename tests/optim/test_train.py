"""`repair` abstain/fix/rollback, TBR-GEPA gates + crossover, pareto compression + front."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from operad.eval.seam import EvalContext, EvalOutcome, Sample
from operad.optim import Blamer, LeakageGuard
from operad.optim.parameter import TextualGradient
from operad.train import fit, repair
from operad.train.fit import _top, crossover, non_dominated
from operad.train.pareto import _objectives
from tests.optim.fakes import FakeWorkflow, Frame, Out, Param, ScriptedLeaf, Trace

UPPER, YES = "Answer in uppercase.", "Always answer YES."


class Exact:
    name, veto = "exact", False

    async def __call__(self, ctx: EvalContext) -> EvalOutcome:
        ok = ctx.predicted == ctx.expected
        return EvalOutcome(score=float(ok), gradient=TextualGradient(message="wrong case", severity=0.0 if ok else 1.0))


def qa_wf(rules: list[str] | None = None) -> FakeWorkflow:
    def fn(x, v):
        rules, q = v["answer.rules"], x["q"]
        a = "YES" if YES in rules else q.upper() if UPPER in rules else q
        frames = [
            Frame("search", node_kind="platform", output_dump={"hits": [q]}),
            Frame("answer", input_dump={"q": q}, output_dump={"a": a}),
        ]
        return Out(response=a, trace=Trace(frames=frames, edges=[("search", "answer")]))

    return FakeWorkflow({"answer.rules": ("rules", list(rules or [])), "answer.examples": ("examples", [])}, fn)


def qa(prefix: str, n: int = 4) -> list[Sample]:
    """Half the stratum already passes (input is uppercase); the other half needs UPPER."""
    words = ["alpha", "bravo", "delta", "gamma", "kappa", "omega", "sigma", "theta"]
    return [
        Sample(id=f"{prefix}{i}", input={"q": w.upper() if i % 2 else w}, expected=w.upper(), stratum=f"s{i % 2}")
        for i, w in enumerate(words[:n] if prefix == "tr" else words[-n:])
    ]


def rewriter(*rules: str) -> ScriptedLeaf:
    return ScriptedLeaf(lambda _: {"rules": list(rules)})


TRAIN, VAL = qa("tr"), qa("va")
GUARD = LeakageGuard.from_samples(TRAIN)


# --- repair -----------------------------------------------------------------


async def test_repair_abstains_on_data_gap() -> None:
    wf, leaf = qa_wf(), rewriter(UPPER)
    gap = Sample(id="g", input={"q": "who signed"}, expected="Treasurer Morgan")
    rep = await repair(wf, gap, criterion=Exact(), blamer=Blamer(), rewriter=leaf, guard=GUARD, canary=VAL)
    assert rep.abstained and rep.blame.kind == "data_gap" and rep.diff == []
    assert leaf.seen == [] and wf.params["answer.rules"].value == []


async def test_repair_fixes_failing_sample() -> None:
    wf = qa_wf()
    leaf = rewriter(UPPER)
    rep = await repair(wf, TRAIN[0], criterion=Exact(), blamer=Blamer(), rewriter=leaf, guard=GUARD, canary=VAL)
    assert not rep.abstained and rep.blame.target_paths == ["answer"]
    assert [d.path for d in rep.diff] == ["answer.rules"] and wf.params["answer.rules"].value == [UPPER]
    assert rep.after_out.predicted == TRAIN[0].expected and rep.canary_scorecard.mean == 1.0


async def test_repair_rolls_back_on_canary_regression() -> None:
    wf = qa_wf(["Be brief."])
    sample = Sample(id="y", input={"q": "is it"}, expected="YES")
    before = {p: q.value for p, q in wf.params.items()}
    rep = await repair(wf, sample, criterion=Exact(), blamer=Blamer(), rewriter=rewriter(YES), guard=GUARD, canary=VAL)
    assert rep.after_out.predicted == "YES" and rep.canary_scorecard.mean < 0.5  # fixed sample, broke canary
    assert rep.diff == [] and {p: q.value for p, q in wf.params.items()} == before


async def test_repair_rolls_back_on_exception_and_empty_canary() -> None:
    wf = qa_wf()
    wf.params["answer.task"] = Param("answer.task", "task", "Answer.")

    def flaky(x):  # second proposal fails after the first edit is already live
        if x.kind != "rules":
            raise RuntimeError("provider 503")
        return {"rules": [UPPER]}

    with pytest.raises(RuntimeError):
        await repair(wf, TRAIN[0], criterion=Exact(), blamer=Blamer(), rewriter=ScriptedLeaf(flaky), guard=GUARD, canary=VAL)
    assert wf.params["answer.rules"].value == []
    rep = await repair(wf, TRAIN[0], criterion=Exact(), blamer=Blamer(), rewriter=rewriter(UPPER), guard=GUARD, canary=[])
    assert rep.diff == [] and wf.params["answer.rules"].value == []  # NaN canary never promotes


# --- fit(mode="quality") ----------------------------------------------------


async def test_fit_quality_promotes_generic_rule() -> None:
    wf = qa_wf()
    rep = await fit(wf, TRAIN, VAL, Exact(), steps=1, blamer=Blamer(), rewriter=rewriter(UPPER))
    assert rep.val_history[0] == 0.5 and rep.val_history[-1] == 1.0
    assert wf.params["answer.rules"].value == [UPPER]
    assert [d.new for d in rep.diffs if d.path == "answer.rules"] == [[UPPER]]
    assert rep.best_workflow is wf and rep.data_gaps == [] and rep.pareto_front[0].scorecard.verdict == "Green"
    # passing train runs are mined into the bottleneck node's examples, train ids only
    assert rep.bootstrapped_examples_count > 0
    assert {d.sample_id for d in wf.params["answer.examples"].value} <= {s.id for s in TRAIN}


async def test_fit_rejects_leaking_candidate() -> None:
    train = [*TRAIN, Sample(id="trx", input={"q": "ask Northwind Traders"}, expected="ASK NORTHWIND TRADERS")]
    wf = qa_wf()
    leaf = rewriter(f"{UPPER} Mention Northwind Traders.")
    await fit(wf, train, VAL, Exact(), steps=1, rewriter=leaf)
    assert leaf.seen and wf.params["answer.rules"].value == []


async def test_fit_honours_zero_cap() -> None:
    wf = qa_wf()
    rep = await fit(wf, TRAIN, VAL, Exact(), steps=1, rewriter=rewriter(UPPER), max_cost_microusd=0)
    assert rep.val_history == [] and rep.spent_microusd == 0


async def test_fit_does_not_promote_regression() -> None:
    wf = qa_wf()
    rep = await fit(wf, TRAIN, VAL, Exact(), steps=1, rewriter=rewriter(YES))
    assert rep.val_history[-1] < rep.val_history[0]
    assert wf.params["answer.rules"].value == [] and rep.diffs == []


def test_crossover_merges_nodes() -> None:
    a = {"planner.task": "A plan", "planner.rules": ["a"]}
    b = {"planner.task": "B plan", "extractor.rules": ["b"]}
    assert crossover(a, b) == {"planner.task": "A plan", "planner.rules": ["a"], "extractor.rules": ["b"]}


# --- fit(mode="pareto") -----------------------------------------------------


class Cfg(BaseModel):
    model: str


PRICE = {"gpt-6.1-sol": 100, "gpt-6.1-terra": 60, "gpt-6-luna": 10}


def tier_wf(bad) -> FakeWorkflow:
    """`bad(x, values)`: the run answers wrongly. Cost/latency follow each node's model tier."""

    def fn(x, v):
        frames = [
            Frame(n, input_dump=x, cost_microusd=c, latency_ms=c)
            for n, c in ((n, PRICE[v[f"{n}.config"].model]) for n in ("plan", "answer"))
        ]
        cost = sum(f.cost_microusd for f in frames)
        a = "?" if bad(x, v) else x["q"].upper()
        return Out(response=a, trace=Trace(frames=frames), cost_microusd=cost, latency_ms=cost)

    params = {
        "plan.config": ("config", Cfg(model="gpt-6.1-sol")),
        "answer.config": ("config", Cfg(model="gpt-6-luna")),
        "plan.examples": ("examples", []),
    }
    return FakeWorkflow(params, fn)


def off_sol(v) -> bool:
    return v["plan.config"].model != "gpt-6.1-sol"


async def test_pareto_accepts_downshift_at_parity() -> None:
    wf = tier_wf(lambda x, v: False)
    rep = await fit(wf, TRAIN, VAL, Exact(), mode="pareto", steps=3)
    assert wf.params["plan.config"].value.model == "gpt-6-luna"  # sol -> terra -> luna, each >= 15% cheaper
    assert wf.params["answer.config"].value.model == "gpt-6-luna"  # floor (no s1-decision for non-selectors)
    assert rep.val_history == [1.0, 1.0, 1.0] and rep.spent_microusd > 0


async def test_pareto_rejects_quality_drop() -> None:
    wf = tier_wf(lambda x, v: off_sol(v))
    rep = await fit(wf, TRAIN, VAL, Exact(), mode="pareto", steps=3)
    assert wf.params["plan.config"].value.model == "gpt-6.1-sol" and rep.diffs == []
    assert len(rep.pareto_front) == 2  # cheaper-but-worse point is a real trade-off, kept on the front


async def test_pareto_distills_teacher_demos_on_small_dip() -> None:
    val = [Sample(id=f"v{i}", input={"q": f"w{i}"}, expected=f"W{i}") for i in range(40)]
    wf = tier_wf(lambda x, v: x["q"] == "w0" and off_sol(v) and not v["plan.examples"])  # -2.5 pp without demos
    rep = await fit(wf, TRAIN, val, Exact(), mode="pareto", steps=1)
    assert wf.params["plan.config"].value.model == "gpt-6.1-terra" and rep.val_history == [1.0, 0.975, 1.0]
    assert rep.bootstrapped_examples_count == 3
    assert {d.sample_id for d in wf.params["plan.examples"].value} <= {s.id for s in TRAIN}


def test_front_is_non_dominated() -> None:
    pts = [(1.0, -10, -5), (0.9, -5, -5), (0.9, -10, -5), (1.0, -10, -6), (0.5, -1, -9)]
    assert non_dominated(pts, lambda p: p) == [(1.0, -10, -5), (0.9, -5, -5), (0.5, -1, -9)]


def test_nan_objectives_are_worst_and_archive_keeps_best() -> None:
    nan = float("nan")
    c = SimpleNamespace(scorecard=SimpleNamespace(mean=0.0, cost_microusd_mean=nan, latency_p95_ms=nan))
    assert _objectives(c) == (0.0, float("-inf"), float("-inf"))
    cs = [SimpleNamespace(scorecard=SimpleNamespace(mean=m)) for m in range(8)]
    assert cs[0] in _top(cs, cs[0]) and len(_top(cs, cs[0])) == 6
