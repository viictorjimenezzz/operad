"""`repair` abstain/fix/rollback, TBR-GEPA gates + crossover, pareto compression + front."""

from __future__ import annotations

import asyncio
import random
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from operad.core.config import Configuration
from operad.eval.seam import EvalContext, EvalOutcome, Sample
from operad.optim import Blamer, LeakageGuard
from operad.optim.gradient import TextualGradient
from operad.train import blame, calibrate, default_downshift, fit, repair
from operad.train.fit import Budget, _stratified, _top, canary_floor, crossover, non_dominated
from operad.train.pareto import _objectives, _ranked
from operad.runtime.context import current_context
from operad.runtime.trace import TraceFrame
from operad.utils.cassette import current_cassette
from operad.utils.errors import BudgetExceeded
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
    wf.params["answer.task"] = Param("answer.task", "text", "Answer.")

    def flaky(x):  # second proposal fails after the first edit is already live
        if x.kind != "rules":
            raise RuntimeError("provider 503")
        return {"rules": [UPPER]}

    with pytest.raises(RuntimeError):
        await repair(wf, TRAIN[0], criterion=Exact(), blamer=Blamer(), rewriter=ScriptedLeaf(flaky), guard=GUARD, canary=VAL)
    assert wf.params["answer.rules"].value == []
    rep = await repair(wf, TRAIN[0], criterion=Exact(), blamer=Blamer(), rewriter=rewriter(UPPER), guard=GUARD, canary=[])
    assert rep.diff == [] and wf.params["answer.rules"].value == []  # NaN canary never promotes


@pytest.mark.parametrize(
    ("exc", "kind", "target"),
    [(BudgetExceeded("spent 5 >= max 1 micro-USD"), "control_flow", ""), (RuntimeError("HTTP 503"), "external_service", "search")],
)
async def test_repair_blames_raised_run_from_partial_trace(exc: Exception, kind: str, target: str) -> None:
    def fn(x, v):  # records engine frames (parents first, error re-raised by the root), then raises
        err = f"{type(exc).__name__}: {exc}"
        current_context().trace.frames += [
            TraceFrame(node_path="", node_kind="composite", composite_kind="sequential", node_class="Wf", error=err),
            TraceFrame(node_path="search", node_kind="platform", node_class="Search", error=err),
        ]
        raise exc

    wf, leaf = FakeWorkflow({"answer.rules": ("rules", [])}, fn), rewriter(UPPER)
    rep = await repair(wf, TRAIN[0], criterion=Exact(), blamer=Blamer(), rewriter=leaf, guard=GUARD, canary=VAL)
    assert (rep.blame.kind, rep.blame.target_paths, rep.abstained) == (kind, [target], True) and leaf.seen == []
    assert rep.before_out.error.startswith(type(exc).__name__) and len(rep.before_out.trace.frames) == 2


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
    assert rep.val_history == [0.5]  # fast-rejected on the canary: no full-val evaluation
    assert wf.params["answer.rules"].value == [] and rep.diffs == []


@pytest.mark.parametrize(("mode", "concurrency"), [("quality", 1), ("quality", 8), ("pareto", 2)])
async def test_fit_passes_concurrency_to_every_evaluation(mode: str, concurrency: int) -> None:
    wf = qa_wf() if mode == "quality" else tier_wf(lambda x, v: False)
    inner, live, peak = type(wf).__call__, [0], [0]

    async def gauged(self, x):  # yields once, so concurrent runs overlap up to the semaphore
        live[0] += 1
        peak[0] = max(peak[0], live[0])
        await asyncio.sleep(0)
        live[0] -= 1
        return await inner(self, x)

    wf.__class__ = type("Gauged", (type(wf),), {"__call__": gauged})
    await fit(wf, TRAIN, VAL, Exact(), mode=mode, steps=1, rewriter=rewriter(UPPER), concurrency=concurrency)
    assert peak[0] == min(concurrency, len(VAL))


async def test_fit_canary_covers_worst_strata_lenient_promotion_strict_report_live_budget() -> None:
    val = [Sample(id=f"c{i}", input={"q": "x"}, stratum=f"s{i}") for i in range(10)]
    rank = {f"s{i}": 1.0 - i / 10 for i in range(10)}  # s9 scored worst on the seed
    picked = _stratified(val, 10, random.Random(0), rank)
    assert [s.stratum for s in picked] == [f"s{i}" for i in range(9, -1, -1)]  # every stratum, worst first
    assert canary_floor(8) == -0.125 and canary_floor(40) == -0.03  # one flipped sample is noise
    val = [Sample(id=f"u{i:02}", input={"q": f"WORD{i}" if i else "word0"}, expected=f"WORD{i}") for i in range(24)]
    wf = qa_wf()
    rep = await fit(wf, TRAIN, val, Exact(), steps=1, rewriter=rewriter(UPPER))
    assert wf.params["answer.rules"].value == [UPPER] and rep.val_history == [23 / 24, 1.0]
    assert rep.val_verdict == "Yellow"  # +1/-0 on n=24: promoted in the loop, strict report stays Yellow
    budget, replay = Budget(None), SimpleNamespace(cost_microusd=10, trace=SimpleNamespace(replayed_cost_microusd=10))
    budget.charge([replay, SimpleNamespace(cost_microusd=6, trace=SimpleNamespace(replayed_cost_microusd=0))])
    assert (budget.spent, budget.unit) == (6, 3.0)  # cassette replays are $0 live


def test_crossover_merges_nodes() -> None:
    a = {"planner.task": "A plan", "planner.rules": ["a"]}
    b = {"planner.task": "B plan", "extractor.rules": ["b"]}
    assert crossover(a, b) == {"planner.task": "A plan", "planner.rules": ["a"], "extractor.rules": ["b"]}


# --- fit(mode="pareto") -----------------------------------------------------


class Cfg(BaseModel):
    model: str


PRICE = {"gpt-6.1-sol": 100, "gpt-6.1-terra": 60, "gpt-6-luna": 10}


def tier_wf(bad, lat: dict[str, int] = PRICE) -> FakeWorkflow:
    """`bad(x, values)`: the run answers wrongly. Cost follows each node's model tier, latency `lat` (default: cost)."""

    def fn(x, v):
        frames = [
            Frame(n, input_dump=x, cost_microusd=PRICE[m], latency_ms=lat[m])
            for n, m in ((n, v[f"{n}.config"].model) for n in ("plan", "answer"))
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


async def test_pareto_distills_teacher_demos_into_downshifted_student() -> None:
    val = [Sample(id=f"v{i}", input={"q": f"w{i}"}, expected=f"W{i}") for i in range(40)]
    wf = tier_wf(lambda x, v: x["q"] == "w0" and off_sol(v) and not v["plan.examples"])  # -2.5 pp without demos
    rep = await fit(wf, TRAIN, val, Exact(), mode="pareto", steps=1)
    assert wf.params["plan.config"].value.model == "gpt-6.1-terra" and rep.val_history == [1.0, 1.0]
    assert rep.bootstrapped_examples_count == 3
    assert {d.sample_id for d in wf.params["plan.examples"].value} <= {s.id for s in TRAIN}


async def test_pareto_only_moves_and_distills_trainable_params() -> None:
    wf = tier_wf(lambda x, v: False)
    wf.params["plan.examples"].requires_grad = False
    rep = await fit(wf, TRAIN, VAL, Exact(), mode="pareto", steps=1)
    assert wf.params["plan.config"].value.model == "gpt-6.1-terra" and wf.params["plan.examples"].value == []
    assert rep.bootstrapped_examples_count == 0
    wf = tier_wf(lambda x, v: False)
    wf.params["plan.config"].requires_grad = False
    await fit(wf, TRAIN, VAL, Exact(), mode="pareto", steps=3)
    assert wf.params["plan.config"].value.model == "gpt-6.1-sol"


async def test_pareto_needs_model_latency_cut_and_ranks_train_only_leaves() -> None:
    wf = tier_wf(lambda x, v: False, lat={"gpt-6.1-sol": 100, "gpt-6.1-terra": 50, "gpt-6-luna": 200})
    rep = await fit(wf, TRAIN, VAL, Exact(), mode="pareto", steps=3)
    assert wf.params["plan.config"].value.model == "gpt-6.1-terra"  # sol -> terra: cheaper and faster; luna: slower
    assert len(rep.val_history) == 3  # terra -> luna was evaluated and rejected on latency alone
    wf, events, train_qs = tier_wf(lambda x, v: False), [], {s.input["q"] for s in TRAIN}
    wf.params["plan.config"].requires_grad = False
    wf.params["routed.config"] = Param("routed.config", "config", Cfg(model="gpt-6.1-sol"))
    fn = wf.fn

    def routed(x, v):  # `routed` fires on train only: ranked from the teacher's train traces (L2)
        out = fn(x, v)
        out.trace.frames += [Frame("routed", cost_microusd=9)] if x["q"] in train_qs else []
        return out

    wf.fn = routed
    await fit(wf, TRAIN, VAL, Exact(), mode="pareto", steps=1, on_event=events.append)
    assert [e["path"] for e in events if e["type"] == "candidate"] == ["routed.config"]


def test_front_is_non_dominated() -> None:
    pts = [(1.0, -10, -5), (0.9, -5, -5), (0.9, -10, -5), (1.0, -10, -6), (0.5, -1, -9)]
    assert non_dominated(pts, lambda p: p) == [(1.0, -10, -5), (0.9, -5, -5), (0.5, -1, -9)]


def test_nan_objectives_are_worst_and_archive_keeps_best() -> None:
    nan = float("nan")
    c = SimpleNamespace(scorecard=SimpleNamespace(mean=0.0, cost_microusd_mean=nan, latency_p95_ms=nan))
    assert _objectives(c) == (0.0, float("-inf"), float("-inf"))
    cs = [SimpleNamespace(scorecard=SimpleNamespace(mean=m)) for m in range(8)]
    assert cs[0] in _top(cs, cs[0]) and len(_top(cs, cs[0])) == 6


# --- B1 canary gate, hooks, metering, B3 calibration -----------------------


def val16() -> list[Sample]:
    return [Sample(id=f"v{i:02}", input={"q": f"WORD{i}" if i % 2 else f"word{i}"}, expected=f"WORD{i}", stratum=f"s{i % 2}")
            for i in range(16)]  # fmt: skip


async def test_canary_fast_reject_saves_val_rest_and_survivor_gates_on_full_val(tmp_path) -> None:
    wf, val = qa_wf(), val16()
    await fit(wf, TRAIN, val, Exact(), steps=1, rewriter=rewriter(YES))
    assert wf.calls == 16 + 4 + 8  # seed val + minibatch + canary8; B1 saves the 8 val_rest calls
    wf, events, modes = qa_wf(), [], []
    fn = wf.fn
    wf.fn = lambda x, v: modes.append(current_cassette().mode) or fn(x, v)
    costly = _async(lambda x: SimpleNamespace(response={"rules": [UPPER]}, cost_microusd=7))
    rep = await fit(wf, TRAIN, val, Exact(), steps=1, rewriter=costly, on_event=events.append,
                    cassette_path=tmp_path / "c.jsonl")  # fmt: skip
    assert wf.calls == 16 + 4 + 8 + 8 and set(modes) == {"record_missing"}
    assert rep.pareto_front[0].scorecard.vs_baseline.n == 16 and rep.val_history == [0.5, 1.0]
    assert rep.spent_microusd == 7  # rewriter spend metered into the Budget
    assert [e["type"] for e in events] == ["blame", "proposal", "proposal", "candidate", "candidate", "promoted", "done"]


def _async(fn):
    async def call(x):
        return fn(x)

    return call


async def test_blame_hook_and_repair_events() -> None:
    wf, events = qa_wf(), []
    out = wf.fn({"q": "alpha"}, {"answer.rules": []})
    v = await blame(wf, out, expected="ALPHA", critique="answer kept lowercase")
    assert v["kind"] == "node" and v["target_paths"] == ["answer"] and v["failure_tag"] == "no_fault"
    await repair(wf, TRAIN[0], criterion=Exact(), blamer=Blamer(), rewriter=rewriter(UPPER), guard=GUARD, canary=VAL,
                 on_event=events.append)  # fmt: skip
    assert [e["type"] for e in events] == ["blame", "proposal", "promoted", "done"] and events[-1]["accepted"]


def screen_wf(conf: dict[str, float], t: float = 0.7) -> FakeWorkflow:
    """`screen` logs a decision; the run fails gold exactly when the screen's confidence is below 0.62."""

    def fn(x, v):
        c = conf[x["q"]]
        d = {"choice": "yes", "confidence": c, "probabilities": {"yes": c, "no": 1 - c}, "entropy": 0.5}
        frames = [Frame("screen", node_kind="cognitive", output_dump=d), Frame("answer", input_dump=x)]
        return Out(response=x["q"].upper() if c >= 0.62 else "?", trace=Trace(frames=frames))

    return FakeWorkflow({"screen.confidence_threshold": ("float", t)}, fn)


async def test_pareto_calibrates_threshold_through_val_gate_and_ranks_by_blame() -> None:
    conf = dict(zip((s.input["q"] for s in [*TRAIN, *VAL]), (0.95, 0.9, 0.6, 0.93, 0.97, 0.91, 0.99, 0.88)))
    wf = screen_wf(conf, 0.55)
    rep = await fit(wf, TRAIN, VAL, Exact(), mode="pareto", steps=3)
    assert wf.params["screen.confidence_threshold"].value == 0.65  # lowest t escalating the 0.6 failure
    assert wf.calls == 2 * len(VAL) + len(TRAIN) and [d.path for d in rep.diffs] == ["screen.confidence_threshold"]
    wf = screen_wf(conf, 0.55)  # calibrated threshold breaks val: the gate keeps the teacher
    fn = wf.fn
    wf.fn = lambda x, v: replace(fn(x, v), response="?") if v["screen.confidence_threshold"] > 0.6 else fn(x, v)
    assert (await fit(wf, TRAIN, VAL, Exact(), mode="pareto", steps=3)).diffs == []
    wf = screen_wf(conf, 0.55)
    wf.params["screen.confidence_threshold"].requires_grad = False  # frozen: never calibrated
    await fit(wf, TRAIN, VAL, Exact(), mode="pareto", steps=3)
    assert wf.params["screen.confidence_threshold"].value == 0.55 and wf.calls == len(VAL) + len(TRAIN)
    runs = [(Trace(frames=[Frame("s", output_dump={"choice": "a", "probabilities": {"a": p}})]), ok)
            for p, ok in ((0.95, True), (0.99, False))]  # fmt: skip
    assert calibrate("s", runs) is None and calibrate("s", runs[:1]) == 0.55
    assert calibrate("s", runs[:1], floor=0.7) == 0.7  # never below the threshold the pass labels were made at
    leaf = {"choice": "a", "confidence": 0.6, "probabilities": {"a": 0.99}}  # the leaf escalates on `confidence`
    assert calibrate("s", [(Trace(frames=[Frame("s", output_dump=leaf)]), False)]) == 0.65
    ctxs = {"a": SimpleNamespace(trace=Trace(frames=[Frame("big", cost_microusd=100), Frame("small", cost_microusd=60)]))}
    assert _ranked(ctxs, Counter(), 0) == ["big", "small"] and _ranked(ctxs, Counter(big=3), 3) == ["small", "big"]
    ctxs["b"] = SimpleNamespace(trace=Trace(frames=[Frame("big", cost_microusd=100)]))
    assert _ranked(ctxs, Counter(big=37), 37) == ["big", "small"]  # blame at most halves a node's cost
    def moves(model: str, effort: str | None = None) -> list[tuple[str, str | None]]:
        return [(c.model, c.reasoning_effort) for c in default_downshift("w.config", Configuration(model=model, reasoning_effort=effort))]

    luna0, nano0 = ("gpt-6-luna", "none"), ("gpt-5.4-nano", "none")  # zero-reasoning tiers first, then tier, then effort
    assert moves("gpt-6.1-terra") == [luna0, nano0, ("gpt-6-luna", "medium"), ("gpt-6.1-terra", "low")]
    assert moves("gpt-6-luna", "medium") == [luna0, nano0, ("gpt-6-luna", "low")]
    assert moves("gpt-6-luna", "low") == [luna0, nano0] and moves("gpt-6-luna", "none") == [nano0]
    assert moves("gpt-5.4-nano", "none") == [] and moves("gpt-6.1-sol", "low") == [luna0, nano0, ("gpt-6.1-terra", "low")]
    assert moves("decision") == []  # L1: decision leaves (s1-decision) take no effort move
    assert default_downshift("search.top_k", 16) == []  # never bust the search cache


async def test_pareto_small_val_distilled_high_savings_and_front_excludes_low_cut() -> None:
    val = [Sample(id=f"v{i:02}", input={"q": f"w{i}"}, expected=f"W{i}") for i in range(24)]
    for frozen in (False, True):  # terra -> luna cuts 71% at one flipped sample (-4.2 pp): ok only when distilled
        wf = tier_wf(lambda x, v: x["q"] == "w0" and v["plan.config"].model == "gpt-6-luna")
        wf.params["plan.config"].value, wf.params["plan.examples"].requires_grad = Cfg(model="gpt-6.1-terra"), not frozen
        await fit(wf, TRAIN, val, Exact(), mode="pareto", steps=1)
        assert wf.params["plan.config"].value.model == ("gpt-6.1-terra" if frozen else "gpt-6-luna")
    same = lambda p, v: [Cfg(model=v.model)] if p == "plan.config" else []  # noqa: E731  # 0% cost cut
    rep = await fit(tier_wf(lambda x, v: False), TRAIN, VAL, Exact(), mode="pareto", steps=1, downshift=same)
    assert len(rep.pareto_front) == 1 and rep.diffs == [] and rep.val_history == [1.0, 1.0]
