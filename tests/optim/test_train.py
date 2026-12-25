"""`repair` abstain/fix/rollback, TBR-GEPA gates + crossover, pareto compression + front."""

from __future__ import annotations

import asyncio
import random
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from operad.core.config import Configuration, reasoning_efforts
from operad.eval.seam import EvalContext, EvalOutcome, Sample
from operad.optim import Blamer, LeakageGuard
from operad.optim.gradient import TextualGradient
from operad.train import blame, calibrate, default_downshift, fit, repair
from operad.train.fit import Budget, _stratified, _top, canary_floor, crossover, non_dominated
from operad.train.pareto import FAST_TIERS, LIVE_PRICE, TIER_LATTICE, _objectives, _ranked, at_parity
from operad.runtime.context import current_context
from operad.runtime.trace import TraceFrame
from operad.utils.cassette import current_cassette
from operad.utils.errors import BudgetExceeded, GatewayError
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
VAL8 = [Sample(id=f"vb{i}", input={"q": w.upper() if i % 2 else w}, expected=w.upper(), stratum=f"s{i % 2}")
        for i, w in enumerate("kappa omega sigma theta lima mike oscar papa".split())]  # 4 fixable: ci_low > 0 possible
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


async def test_repair_drops_failed_proposal_and_promotes_empty_canary() -> None:
    wf = qa_wf()
    wf.params["answer.task"] = Param("answer.task", "text", "Answer.")

    def down(x):
        raise GatewayError(503, "down")

    events = []
    rep = await repair(wf, TRAIN[0], criterion=Exact(), blamer=Blamer(), rewriter=ScriptedLeaf(down), guard=GUARD,
                       canary=VAL, on_event=events.append)  # fmt: skip
    assert rep.diff == [] and wf.params["answer.rules"].value == [] and wf.params["answer.task"].value == "Answer."
    assert {"type": "rejected", "reason": "rewrite", "path": "answer.rules", "error": "GatewayError: gateways_ai 503: down"} in events
    # Empty canary skips canary eval cleanly (no NaN rollback) and promotes when improved without grounding veto
    rep = await repair(wf, TRAIN[0], criterion=Exact(), blamer=Blamer(), rewriter=rewriter(UPPER), guard=GUARD, canary=[])
    assert [d.path for d in rep.diff] == ["answer.rules"] and wf.params["answer.rules"].value == [UPPER]
    assert rep.canary_scorecard is None and wf.params["answer.task"].value == "Answer."  # atomic 1-axis edit


@pytest.mark.parametrize(
    ("exc", "kind", "target"),
    [(BudgetExceeded("spent 5 >= max 1 micro-USD"), "control_flow", ""), (GatewayError(503, "down"), "external_service", "search")],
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
    wf, events = qa_wf(), []
    rep = await fit(wf, TRAIN, VAL8, Exact(), steps=1, blamer=Blamer(), rewriter=rewriter(UPPER), on_event=events.append)
    assert rep.val_history[0] == 0.5 and rep.val_history[-1] == 1.0
    assert wf.params["answer.rules"].value == [UPPER]
    assert [d.new for d in rep.diffs if d.path == "answer.rules"] == [[UPPER]]
    assert rep.best_workflow is wf and rep.data_gaps == [] and rep.val_verdict == "Green" and not rep.abstained
    # demos mined from passing train runs are their own candidate (train ids only): they never ride on the rule
    assert rep.bootstrapped_examples_count == 0 and wf.params["answer.examples"].value == []
    assert [e["path"] for e in events if e["type"] == "proposal"] == ["answer.rules", "answer.examples"]
    assert [e.get("reason") for e in events if e["type"] == "rejected"] == ["cluster_fix_rate"]  # demos fix no failure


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


TOPIC = "Uppercase red answers; lowercase the rest."


async def test_train_canary_rejects_topic_rule_val_misses_and_keeps_general_rule() -> None:
    def fn(x, v):
        rules, q = v["answer.rules"], x["q"]
        a = (q.upper() if x["topic"] == "red" else q.lower()) if TOPIC in rules else q.upper() if UPPER in rules else q
        frames = [Frame("search", node_kind="platform", output_dump={"hits": [q]}), Frame("answer", input_dump=x, output_dump={"a": a})]
        return Out(response=a, trace=Trace(frames=frames, edges=[("search", "answer")]))

    words = iter("alpha bravo delta gamma kappa omega sigma theta zulu papa quebec romeo".split())
    train = [Sample(id=f"{t}{i}", input={"q": w if t == "red" else w.upper(), "topic": t}, expected=w.upper(), stratum=t)
             for t in ("red", "green", "blue") for i, w in zip(range(4), words)]  # fmt: skip
    val = [Sample(id=f"v{i}", input={"q": w, "topic": "red"}, expected=w.upper(), stratum="red") for i, w in enumerate(("lima", "mike"))]

    async def fit_once(rule: str, k: int) -> tuple[list[str], list[str]]:
        wf, events = FakeWorkflow({"answer.rules": ("rules", [])}, fn), []
        await fit(wf, train, val, Exact(), steps=1, minibatch=6, rewriter=rewriter(rule), train_canary=k, on_event=events.append)
        return wf.params["answer.rules"].value, [e.get("reason") for e in events if e["type"] == "rejected"]

    assert await fit_once(TOPIC, 0) == ([TOPIC], [])  # val (red only) promotes the topic rule
    assert await fit_once(TOPIC, 6) == ([], ["train_canary"])  # held out: red +2, green/blue -4: 2 net losses
    assert await fit_once(UPPER, 6) == ([UPPER], [])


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


async def test_fit_canary_covers_worst_strata_strict_promotion_live_budget() -> None:
    val = [Sample(id=f"c{i}", input={"q": "x"}, stratum=f"s{i}") for i in range(10)]
    rank = {f"s{i}": 1.0 - i / 10 for i in range(10)}  # s9 scored worst on the seed
    picked = _stratified(val, 10, random.Random(0), rank)
    assert [s.stratum for s in picked] == [f"s{i}" for i in range(9, -1, -1)]  # every stratum, worst first
    assert canary_floor(8) == -0.125 and canary_floor(40) == -0.03  # one flipped sample is noise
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


async def test_pareto_chooses_an_advance_faster_than_the_teacher_and_ranks_train_only_leaves() -> None:
    wf = tier_wf(lambda x, v: False, lat={"gpt-6.1-sol": 100, "gpt-6.1-terra": 50, "gpt-6-luna": 200})
    rep = await fit(wf, TRAIN, VAL, Exact(), mode="pareto", steps=3)
    assert wf.params["plan.config"].value.model == "gpt-6.1-terra"  # sol -> terra: cheaper and faster; luna: slower
    assert len(rep.val_history) == 3  # terra -> luna advanced (cheaper, 1.33x the teacher's p95), but is not chosen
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


async def test_pareto_front_ranks_latency_by_model_p95_not_wall_time() -> None:
    wf = tier_wf(lambda x, v: False, lat={"gpt-6.1-sol": 100, "gpt-6.1-terra": 50, "gpt-6-luna": 200})
    rep = await fit(wf, TRAIN, VAL, Exact(), mode="pareto", steps=3)  # wall latency = cost: luna would dominate all
    assert sorted(c.assignment["plan.config"].model for c in rep.pareto_front) == ["gpt-6-luna", "gpt-6.1-terra"]


async def test_pareto_accepts_move_slower_than_current_but_faster_than_teacher() -> None:
    wf = tier_wf(lambda x, v: False, lat={"gpt-6.1-sol": 100, "gpt-6.1-terra": 30, "gpt-6-luna": 60})
    events: list[dict] = []
    await fit(wf, TRAIN, VAL, Exact(), mode="pareto", steps=3, on_event=events.append)
    assert wf.params["plan.config"].value.model == "gpt-6-luna"  # model latency 160 (sol) -> 90 (terra) -> 120 (luna)
    luna = [e for e in events if e["type"] == "promoted"][-1]
    assert luna["latency_cut"] < 0 < luna["teacher_latency_cut"] == pytest.approx(0.25)


async def test_pareto_budget_projects_downshift_at_candidate_cost() -> None:
    wf = tier_wf(lambda x, v: False)
    wf.params["plan.config"].value = Configuration(model="gpt-6.1-terra", reasoning_effort="low")
    # teacher val + train: 8 x 70 = 560 spent; at the teacher's 70/sample one more val run (280) needs 840 > 700;
    # terra(low) -> luna(none) projects 70 - 60 * (1 - 20/189) = 16.3/sample
    rep = await fit(wf, TRAIN, VAL, Exact(), mode="pareto", steps=1, max_cost_microusd=700)
    assert (wf.params["plan.config"].value.model, wf.params["plan.config"].value.reasoning_effort) == ("gpt-6-luna", "none")
    assert rep.spent_microusd == 640  # the candidate's val run; its train run (projected 705 > 700) is skipped


def two_node_wf(slow_a: int, cost=None, lat=None) -> FakeWorkflow:
    """`a` and `b` at tier `t`, each with one move to `s`: `a` cuts 80% of the run cost at model p95 500 -> `slow_a` ms,
    `b` cuts 2 µ$ (10% of a `a`-moved run) and 206 ms (20% of a 1,030 ms run). `cost` / `lat` replace the tiers."""
    cost = cost or {"a": {"t": 85, "s": 5}, "b": {"t": 15, "s": 13}}
    lat = lat or {"a": {"t": 500, "s": slow_a}, "b": {"t": 500, "s": 294}}

    def fn(x, v):
        frames = [Frame(n, cost_microusd=cost[n][m], latency_ms=lat[n][m]) for n, m in ((n, v[f"{n}.config"].model) for n in "ab")]
        return Out(response=x["q"].upper(), trace=Trace(frames=frames), cost_microusd=sum(f.cost_microusd for f in frames))

    return FakeWorkflow({"a.config": ("config", Cfg(model="t")), "b.config": ("config", Cfg(model="t"))}, fn)


async def test_pareto_advances_on_non_dominated_moves_and_chooses_the_joint_winner() -> None:
    events: list[dict] = []
    down = lambda p, v: [Cfg(model="s")] if v.model == "t" else []  # noqa: E731
    rep = await fit(two_node_wf(530), TRAIN, VAL, Exact(), mode="pareto", steps=2, downshift=down, on_event=events.append)
    # `a` alone: -80% cost, +3% model p95 vs. the teacher (the old rule rejected it); then `b`: -10% cost, -20% p95
    assert {d.path: d.new.model for d in rep.diffs} == {"a.config": "s", "b.config": "s"}
    a, b = [e for e in events if e["type"] == "promoted"]
    assert a["teacher_latency_cut"] == pytest.approx(-0.03) and a["teacher_cost_cut"] == pytest.approx(0.80)
    assert b["teacher_cost_cut"] == pytest.approx(0.82) and b["teacher_latency_cut"] == pytest.approx(1 - 824 / 1000)
    # a blowup past `MAX_SLOWDOWN` x the teacher's p95 (writer -> nano: +128%) is rejected; `b` alone (-2% cost,
    # -21% p95) advances, but misses the 15% cost target, so it is chosen only by the fallback (the last advance)
    events.clear()
    rep = await fit(two_node_wf(1100), TRAIN, VAL, Exact(), mode="pareto", steps=2, downshift=down, on_event=events.append)
    assert [(e["type"], e["path"]) for e in events if e["type"] in ("promoted", "rejected")] == [
        ("rejected", "a.config"), ("promoted", "b.config")]  # fmt: skip
    assert [d.path for d in rep.diffs] == ["b.config"]


async def test_pareto_step_evaluates_alternatives_and_continues_from_the_joint_winner() -> None:
    # `a`'s cheapest alternative `s1` advances (-80% cost) but is 3% slower than the teacher; the pricier `s2`
    # (-70% cost, -10% p95) is a joint winner: the step continues from `s2`, and `b` then moves on top of it
    cost = {"a": {"t": 85, "s1": 5, "s2": 15}, "b": {"t": 15, "s": 13}}
    lat = {"a": {"t": 500, "s1": 530, "s2": 400}, "b": {"t": 500, "s": 480}}
    down = lambda p, v: ([Cfg(model="s1"), Cfg(model="s2")] if p == "a.config" else [Cfg(model="s")]) if v.model == "t" else []  # noqa: E731
    events: list[dict] = []
    rep = await fit(two_node_wf(0, cost, lat), TRAIN, VAL, Exact(), mode="pareto", steps=2, downshift=down, on_event=events.append)
    assert [(e["type"], e["path"]) for e in events if e["type"] in ("promoted", "skipped")] == [
        ("skipped", "a.config"), ("promoted", "a.config"), ("promoted", "b.config")]  # fmt: skip
    assert {d.path: d.new.model for d in rep.diffs} == {"a.config": "s2", "b.config": "s"}  # -72% cost, -12% p95
    assert len(rep.val_history) == 4 and len(rep.pareto_front) == 2  # teacher, s1, s2, s2 + b; s1 and s2 + b on the front


def test_front_is_non_dominated() -> None:
    pts = [(1.0, -10, -5), (0.9, -5, -5), (0.9, -10, -5), (1.0, -10, -6), (0.5, -1, -9)]
    assert non_dominated(pts, lambda p: p) == [(1.0, -10, -5), (0.9, -5, -5), (0.5, -1, -9)]


def test_nan_objectives_are_worst_and_archive_keeps_best() -> None:
    nan = float("nan")
    c = SimpleNamespace(scorecard=SimpleNamespace(mean=0.0, cost_microusd_mean=nan))
    assert _objectives((c, nan)) == (0.0, float("-inf"), float("-inf"))
    cs = [SimpleNamespace(scorecard=SimpleNamespace(mean=m)) for m in range(8)]
    assert cs[0] in _top(cs, cs[0]) and len(_top(cs, cs[0])) == 6


# --- B1 canary gate, hooks, metering, B3 calibration -----------------------


def val16() -> list[Sample]:
    return [Sample(id=f"v{i:02}", input={"q": f"WORD{i}" if i % 2 else f"word{i}"}, expected=f"WORD{i}", stratum=f"s{i % 2}")
            for i in range(16)]  # fmt: skip


async def test_canary_fast_reject_saves_val_rest_and_survivor_gates_on_full_val(tmp_path) -> None:
    wf, val = qa_wf(), val16()
    wf.params["answer.examples"].requires_grad = False
    await fit(wf, TRAIN, val, Exact(), steps=1, rewriter=rewriter(YES), train_canary=0)
    assert wf.calls == 16 + 4 + 8  # seed val + minibatch + canary8; B1 saves the 8 val_rest calls
    wf, events, modes = qa_wf(), [], []
    fn = wf.fn
    wf.fn = lambda x, v: modes.append((current_cassette().mode, current_cassette().replay_errors)) or fn(x, v)
    costly = _async(lambda x: SimpleNamespace(response={"rules": [UPPER]}, cost_microusd=7))
    rep = await fit(wf, TRAIN, val, Exact(), steps=1, rewriter=costly, on_event=events.append, train_canary=0,
                    cassette_path=tmp_path / "c.jsonl")  # fmt: skip
    assert wf.calls == 16 + 4 + 8 + 8 + 8 and set(modes) == {("record_missing", True)}  # recorded errors replay
    assert rep.pareto_front[0].scorecard.vs_baseline.n == 16 and rep.val_history == [0.5, 1.0]
    assert rep.spent_microusd == 7  # rewriter spend metered into the Budget
    assert [e["type"] for e in events] == ["blame", "proposal", "proposal", "candidate", "candidate", "promoted",
                                           "candidate", "rejected", "done"]  # the demos-only candidate loses the canary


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
    assert wf.calls == 2 * (len(VAL) + len(TRAIN)) and [d.path for d in rep.diffs] == ["screen.confidence_threshold"]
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
    skipped = {"choice": "a", "confidence": 1.0, "probabilities": {}}  # a skipped decision: never scored
    assert calibrate("s", [(Trace(frames=[Frame("s", output_dump=skipped)]), False)]) is None
    ctxs = {"a": SimpleNamespace(trace=Trace(frames=[Frame("big", cost_microusd=100), Frame("small", cost_microusd=60)]))}
    assert _ranked(ctxs, Counter(), 0) == ["big", "small"] and _ranked(ctxs, Counter(big=3), 3) == ["small", "big"]
    ctxs["b"] = SimpleNamespace(trace=Trace(frames=[Frame("big", cost_microusd=100)]))
    assert _ranked(ctxs, Counter(big=37), 37) == ["big", "small"]  # blame at most halves a node's cost
    def moves(model: str, effort: str | None = None) -> list[tuple[str, str | None]]:
        return [(c.model, c.reasoning_effort) for c in default_downshift("w.config", Configuration(model=model, reasoning_effort=effort))]

    luna0, nano0 = ("gpt-6-luna", "none"), ("gpt-5.4-nano", "none")  # zero-reasoning tiers first, then tier, then effort
    assert FAST_TIERS == ("gpt-6-luna", "gpt-5.4-nano")  # derived from LIVE_PRICE: cheapest first (F2)
    assert moves("gpt-6.1-terra") == [luna0, nano0, ("gpt-6-luna", "medium"), ("gpt-6.1-terra", "low")]
    assert moves("gpt-6-luna", "medium") == [luna0, ("gpt-6-luna", "low")]  # nano is priced above luna: never a fast move
    assert moves("gpt-6-luna", "low") == [luna0] and moves("gpt-6-luna", "none") == []
    assert moves("gpt-5.4-nano") == [luna0, nano0, ("gpt-5.4-nano", "low")] and moves("gpt-5.4-nano", "none") == [luna0]
    assert moves("gpt-6.1-sol", "low") == [luna0, nano0, ("gpt-6.1-terra", "low")]
    assert moves("decision") == []  # L1: decision leaves (s1-decision) take no effort move
    llms = (*TIER_LATTICE[:-1], "gpt-5.4-nano", "gpt-5.4-mini")  # LIVE_PRICE is complete: every accepted effort + default
    assert set(LIVE_PRICE) == {(m, e) for m in llms for e in (None, *reasoning_efforts(m))}
    for m, e in LIVE_PRICE:  # and closed: every default move from a priced tier lands on a priced tier (or s1-decision)
        for path in ("w.config", "w.selector.config"):
            cfgs = default_downshift(path, Configuration(model=m, reasoning_effort=e))
            assert all((c.model, c.reasoning_effort) in LIVE_PRICE for c in cfgs if c.model != "s1-decision")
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


# --- Wave 5: lazy canary, raw inputs, concurrency, metering, F1/F3 ----------


def _gauged(responder):
    """Async helper leaf that records the peak number of overlapping calls."""
    live, peak = [0], [0]

    async def call(x):
        live[0] += 1
        peak[0] = max(peak[0], live[0])
        await asyncio.sleep(0)
        live[0] -= 1
        return SimpleNamespace(response=responder(x))

    return call, peak


async def test_repair_reinvokes_raw_input_proposes_one_axis_and_runs_canary_lazily() -> None:
    def fn(x, v):  # only the raw `Sample.input` carries the image bytes; the trace keeps a redacted blob_ref
        q = x["image"].decode()
        a = q.upper() if UPPER in v["answer.rules"] else q
        return Out(response=a, trace=Trace(frames=[Frame("answer", input_dump={"image": {"blob_ref": "sha256:0"}})]))

    def img(i: str, w: str) -> Sample:
        return Sample(id=i, input={"image": w.encode()}, expected=w.upper())

    canary = [img("c0", "kappa"), img("c1", "OMEGA")]
    for rules, promoted, calls in (([UPPER], True, 2 + 2 * len(canary)), (["Be brief."], False, 2)):
        wf = FakeWorkflow({"answer.rules": ("rules", []), "answer.task": ("text", "Answer.")}, fn)
        leaf, peak = _gauged(lambda x, r=rules: {"rules": r} if x.kind == "rules" else {"text": "Answer briefly."})
        rep = await repair(wf, img("s", "alpha"), criterion=Exact(), blamer=Blamer(), rewriter=leaf, guard=GUARD, canary=canary)
        assert peak[0] == 1 and bool(rep.diff) is promoted  # atomic 1-axis edit: never mutates rules + task together
        assert wf.params["answer.task"].value == "Answer."
        assert wf.calls == calls  # no improvement: the canary (baseline and patched) never runs
        assert (rep.canary_scorecard is not None) is promoted and wf.params["answer.rules"].value == (rules if promoted else [])


async def test_fit_meters_live_judge_and_helper_spend_and_reseeds_minibatch_per_step() -> None:
    class Judged(Exact):  # a `RubricJudgeLoss`-shaped criterion: its `judge` leaf costs 5, 3 of it replayed
        def __init__(self) -> None:
            self.judge = _async(lambda x: SimpleNamespace(response=None, cost_microusd=5,
                                                          trace=SimpleNamespace(replayed_cost_microusd=3)))  # fmt: skip

        async def __call__(self, ctx: EvalContext) -> EvalOutcome:
            await self.judge(ctx)
            return await super().__call__(ctx)

    from operad.optim.losses import CompositeCriterion

    crit = CompositeCriterion([Judged()])
    judge = crit.criteria[0].judge
    rep = await fit(qa_wf(), TRAIN, VAL, crit, steps=1, rewriter=rewriter(YES))
    assert rep.spent_microusd == 2 * (4 + 4 + 4)  # seed val + minibatch + canary judged runs, 2 live µ$ each
    assert crit.criteria[0].judge is judge  # the caller's criterion is not mutated
    budget = Budget(None)
    out = await budget.meter(judge)(None)
    assert out.cost_microusd == 5 and budget.spent == 2  # replayed helper spend is $0 live
    strata = [Sample(id=f"m{i}", input={"q": "x"}, stratum=f"s{i}") for i in range(6)]
    batches = [{s.stratum for s in _stratified(strata, 2, random.Random(f"0:{step}"))} for step in range(10)]
    assert len(set().union(*batches)) == 6 and len({frozenset(b) for b in batches}) > 1  # fresh strata per step
    assert batches == [{s.stratum for s in _stratified(strata, 2, random.Random(f"0:{step}"))} for step in range(10)]


async def test_pareto_measures_cost_cut_on_train_union_val() -> None:
    wf, train_qs = tier_wf(lambda x, v: False), {s.input["q"] for s in TRAIN}
    wf.params["plan.config"].requires_grad = False
    wf.params["routed.config"] = Param("routed.config", "config", Cfg(model="gpt-6.1-sol"))
    fn = wf.fn

    def routed(x, v):  # `routed` fires on train only: a val-only measurement sees a 0% cut (F1)
        out, m = fn(x, v), v["routed.config"].model
        out.trace.frames += [Frame("routed", cost_microusd=3 * PRICE[m], latency_ms=3 * PRICE[m])] if x["q"] in train_qs else []
        out.cost_microusd = sum(f.cost_microusd for f in out.trace.frames)
        return out

    wf.fn = routed
    rep = await fit(wf, TRAIN, VAL, Exact(), mode="pareto", steps=1)
    assert wf.params["routed.config"].value.model == "gpt-6.1-terra" and [d.path for d in rep.diffs] == ["routed.config"]
    assert wf.calls == 2 * (len(VAL) + len(TRAIN))  # teacher val + train, candidate val + train


def test_parity_gate_is_ci_aware_at_n_ge_50_and_strict_for_deterministic_metrics() -> None:
    from operad.eval.evaluate import scorecard

    def card(scores: list[float], base=None):
        samples = [Sample(id=f"p{i:02}", input={}) for i in range(len(scores))]
        return scorecard(samples, [(None, EvalOutcome(score=s)) for s in scores], baseline=base)

    teacher = card([1.0] * 60)
    one_miss = card([0.0] + [1.0] * 59, teacher)  # -1.7 pp, ci_low -5 pp: a single judged answer
    small = card([0.965] * 60, teacher)  # -3.5 pp on every sample: below the noisy CI floor
    for sc, strict, noisy in ((one_miss, False, False), (small, False, False), (card([0.995] * 60, teacher), True, True),
                              (card([0.96] * 12 + [1.0] * 48, teacher), False, True)):  # -0.8 pp, ci_low -1.2 pp; fmt: skip
        assert at_parity(sc, teacher, 60, distilled=False, parity="strict", seed=0) is strict
        assert at_parity(sc, teacher, 60, distilled=False, parity="noisy", seed=0) is noisy
    assert at_parity(card([0.0] + [1.0] * 23, card([1.0] * 24)), card([1.0] * 24), 24, distilled=True, parity="strict", seed=0)
    on_bar = card([0.07] * 60)  # 0.06 - 0.07 is -1 pp up to float rounding: on the noisy bar, never below it
    assert at_parity(card([0.06] * 60, on_bar), on_bar, 60, distilled=False, parity="noisy", seed=0)


async def test_pareto_promoted_calibration_is_the_train_cost_baseline() -> None:
    conf = dict(zip((s.input["q"] for s in [*TRAIN, *VAL]), (0.95, 0.9, 0.6, 0.93, 0.97, 0.91, 0.99, 0.88)))
    fn = screen_wf(conf, 0.55).fn

    def escalating(x, v):  # below the threshold, `screen` escalates to a costly `verify` (train only here)
        out, m = fn(x, v), v["verify.config"].model
        if conf[x["q"]] < v["screen.confidence_threshold"]:
            out = replace(out, response=x["q"].upper())
            out.trace.frames.append(Frame("verify", cost_microusd=PRICE[m], latency_ms=PRICE[m]))
        out.trace.frames[0].cost_microusd, out.trace.frames[0].latency_ms = 1, 1
        out.cost_microusd = sum(f.cost_microusd for f in out.trace.frames)
        return out

    wf = screen_wf(conf, 0.55)
    wf.fn, wf.params["verify.config"] = escalating, Param("verify.config", "config", Cfg(model="gpt-6.1-sol"))
    rep = await fit(wf, TRAIN, VAL, Exact(), mode="pareto", steps=1)
    # vs. the teacher's escalation-free train runs, sol -> terra would look like a cost increase
    assert [d.path for d in rep.diffs] == ["screen.confidence_threshold", "verify.config"]
    assert wf.params["verify.config"].value.model == "gpt-6.1-terra" and wf.calls == 3 * (len(VAL) + len(TRAIN))


async def test_blamer_errors_abstain_per_sample_at_bounded_concurrency() -> None:
    def decide(x):  # the helper is down for one failing sample (a `GatewayError` after retries)
        if "alpha" in x.input:
            raise GatewayError(503, "down")
        return {"kind": "node", "node_path": "answer", "critique": "answer in uppercase"}

    for mode in ("quality", "pareto"):
        leaf, peak = _gauged(decide)
        wf, events = (qa_wf() if mode == "quality" else tier_wf(lambda x, v: x["q"].islower())), []
        rep = await fit(wf, qa("tr", 6), VAL8, Exact(), mode=mode, steps=1, blamer=Blamer(llm=leaf), rewriter=rewriter(UPPER),
                        concurrency=1, on_event=events.append)  # fmt: skip
        assert peak[0] == 1 and [e["sample"] for e in events if e.get("reason") == "blame"] == ["tr0"]
        assert mode == "pareto" or "answer.rules" in {d.path for d in rep.diffs}  # the other 2 failures still blame
    rep = await repair(qa_wf(), TRAIN[0], criterion=Exact(), blamer=Blamer(llm=leaf), rewriter=rewriter(UPPER), guard=GUARD,
                       canary=VAL)  # fmt: skip
    assert rep.abstained and rep.blame.kind == "external_service" and rep.diff == []
    down, events = ScriptedLeaf(lambda x: decide(SimpleNamespace(input="alpha"))), []  # the rewriter is down: no crash
    rep = await fit(qa_wf(), TRAIN, VAL8, Exact(), steps=1, rewriter=down, on_event=events.append)
    assert rep.diffs == [] and "GatewayError: gateways_ai 503: down" in [e.get("error") for e in events]


# --- Wave 7: Gate 4 fixes (12-GATE4-FORENSICS) --------------------------------


def lower_wf(fixed=lambda q: True, raises=lambda q: False) -> FakeWorkflow:
    """`qa_wf` whose UPPER rule fixes only the questions `fixed` accepts; a question `raises` accepts gets a 503."""

    def fn(x, v):
        if raises(x["q"]):
            raise GatewayError(503, "down")
        a = x["q"].upper() if UPPER in v["answer.rules"] and fixed(x["q"]) else x["q"]
        return Out(response=a, trace=Trace(frames=[Frame("answer", input_dump=x, output_dump={"a": a})]))

    return FakeWorkflow({"answer.rules": ("rules", [])}, fn)


async def test_fit_abstains_to_seed_when_val_confirm_is_not_green() -> None:
    from operad.train.fit import _split

    val = [Sample(id=f"v{i:02}", input={"q": f"w{i}"}, expected=f"W{i}") for i in range(50)]
    dev, confirm = _split(val, random.Random("0:split"))
    assert (len(dev), len(confirm)) == (30, 20)
    wf, events = lower_wf(fixed=lambda q: q not in {s.input["q"] for s in confirm}), []  # a dev-only "win"
    rep = await fit(wf, TRAIN, val, Exact(), steps=1, rewriter=rewriter(UPPER), on_event=events.append)
    assert [e["paths"] for e in events if e["type"] == "promoted"] == [["answer.rules"]]  # Green on val_dev
    assert (rep.abstained, rep.abstain_reason, rep.val_verdict, rep.diffs) == (True, "val_confirm: Yellow", "Yellow", [])
    assert wf.params["answer.rules"].value == [] and any(e["type"] == "abstained" for e in events)
    assert {} in [c.assignment for c in rep.pareto_front]


async def test_fit_drops_outage_pairs_instead_of_scoring_them_zero() -> None:
    val, down = [Sample(id=f"o{i}", input={"q": f"W{i}"}, expected=f"W{i}") for i in range(10)], {"W0", "W1"}
    wf, events = lower_wf(raises=lambda q: q in down and not down.discard(q)), []  # the seed run's 503s only
    await fit(wf, TRAIN, val, Exact(), steps=1, rewriter=rewriter(UPPER), on_event=events.append)
    (cand,) = [e for e in events if e.get("stage") == "val"]
    assert cand["delta"] == 0.0 and wf.params["answer.rules"].value == []  # not +20 pp from two ghost 503 lifts


async def test_fit_needs_two_blamed_failures_accumulated_across_steps() -> None:
    wf, events, leaf = qa_wf(), [], rewriter(UPPER)
    await fit(wf, TRAIN, VAL8, Exact(), steps=4, minibatch=2, rewriter=leaf, on_event=events.append)  # 1 failure per batch
    kinds = [e["type"] for e in events if e["type"] in ("blame", "skipped")]
    assert kinds[0] == "skipped" and "blame" in kinds and [e["blamed"] for e in events if e["type"] == "blame"][0] == 2
    assert wf.params["answer.rules"].value == [UPPER]


async def test_fit_proposes_one_axis_with_contrasts_and_rejects_prompt_growth() -> None:
    wf, events = qa_wf(), []
    wf.params["answer.task"] = Param("answer.task", "text", "Answer.")
    leaf = ScriptedLeaf(lambda x: {"rules": [UPPER]} if x.kind == "rules" else {"text": "Answer in uppercase."})
    await fit(wf, TRAIN, VAL8, Exact(), steps=1, rewriter=leaf)
    assert [x.kind for x in leaf.seen] == ["rules"] and wf.params["answer.task"].value == "Answer."  # never task + rules
    assert leaf.seen[0].contrasts and "failure output" in leaf.seen[0].contrasts[0]
    assert "At most 840 characters in all rules together" in leaf.seen[0].constraint  # rules=(): 3-rule floor fits
    text = "Check each step twice before you answer, and keep the wording plain and short. " * 4
    filler, more = text[:280], text[:257]
    wf = qa_wf()  # 20 + 1 + 280 + 1 + 280 + 1 + 257 = 840 item chars (its JSON is more)
    await fit(wf, TRAIN, VAL8, Exact(), steps=1, rewriter=rewriter(UPPER, filler, filler, more))
    assert wf.params["answer.rules"].value == [UPPER, filler, filler, more]  # item text, not JSON, is measured
    wf, grow = qa_wf(), rewriter(UPPER, filler, filler, more + "!")  # 841 > 840: 1 shrink-retry per step, cluster kept
    await fit(wf, TRAIN, VAL8, Exact(), steps=2, rewriter=grow, on_event=events.append)
    assert wf.params["answer.rules"].value == [] and len(grow.seen) == 4  # 2 steps x (1 draft + 1 shrink-retry)
    assert any("prompt growth" in e.get("error", "") for e in events)


async def test_train_canary_holds_out_when_failures_span_every_stratum_and_needs_fixes() -> None:
    words = "alpha bravo delta gamma kappa omega sigma theta zulu lima mike oscar papa".split()
    train = [Sample(id=f"a{i}", input={"q": w}, expected=w.upper(), stratum="a") for i, w in enumerate(words[:2])]
    train += [Sample(id=f"b{i}", input={"q": w.upper()}, expected=w.upper(), stratum="b") for i, w in enumerate(words[2:])]
    train += [Sample(id=f"b_mixed{i}", input={"q": q}, expected=q, stratum="b") for i, q in enumerate(("MiXeD", "CaSe"))]
    assert not {"b_mixed0", "b_mixed1"} & {s.id for s in _stratified(train, 4, random.Random("0:0"))}  # held out at step 0
    wf, events = lower_wf(), []
    await fit(wf, train, VAL, Exact(), steps=1, minibatch=4, rewriter=rewriter(UPPER), on_event=events.append)
    (t,) = [e for e in events if e.get("stage") == "train" and e["type"] == "candidate"]
    assert t["delta"] == -2 / 11  # UPPER breaks the 2 mixed-case samples: 2 net losses, below the -1/11 floor
    assert [e.get("reason") for e in events if e["type"] == "rejected"] == ["train_canary"]
    assert wf.params["answer.rules"].value == []
    wf, events = lower_wf(), []  # one net loss (-1/10) is within the floor: on to the val canary
    await fit(wf, train[:-1], VAL8, Exact(), steps=1, minibatch=4, rewriter=rewriter(UPPER), on_event=events.append)
    assert "train_canary" not in [e.get("reason") for e in events] and wf.params["answer.rules"].value == [UPPER]
    wf, events = qa_wf(), []  # a no-op rule fixes none of the blamed failures: rejected before any val run
    await fit(wf, TRAIN, VAL, Exact(), steps=1, rewriter=rewriter("Be brief."), on_event=events.append)
    assert "cluster_fix_rate" in [e.get("reason") for e in events] and wf.calls == 4 + 4 + 2 + 2


async def test_length_inflation_without_gain_is_rejected() -> None:
    class Prefix(Exact):
        async def __call__(self, ctx: EvalContext) -> EvalOutcome:
            ok = str(ctx.predicted).startswith(ctx.expected)
            return EvalOutcome(score=float(ok), gradient=TextualGradient(message="wrong case", severity=0.0 if ok else 1.0))

    def fn(x, v):
        a = x["q"].upper() if UPPER in v["answer.rules"] else x["q"]
        a += " because the evidence says so" if UPPER in v["answer.rules"] else ""
        return Out(response=a, trace=Trace(frames=[Frame("answer", input_dump=x, output_dump={"a": a})]))

    val = [Sample(id=f"p{i}", input={"q": f"W{i}"}, expected=f"W{i}") for i in range(8)]  # already passing
    wf, events = FakeWorkflow({"answer.rules": ("rules", [])}, fn), []
    await fit(wf, TRAIN, val, Prefix(), steps=1, rewriter=rewriter(UPPER), on_event=events.append, train_canary=0)
    assert [(e["stage"], e["reason"]) for e in events if e["type"] == "rejected"] == [("canary", "length")]


async def test_fit_reserves_the_confirm_runs_and_counts_judge_spend_per_sample() -> None:
    val = [Sample(id=f"v{i:02}", input={"q": f"w{i}"}, expected=f"W{i}") for i in range(50)]
    wf = lower_wf()
    fn = wf.fn
    wf.fn = lambda x, v: replace(fn(x, v), cost_microusd=1)  # 1 µ$ per run
    # seed val_dev 30 + minibatch 4 + cluster 2 + canary 8 + rest 22 = 66; val_confirm 2 x 20 = 40
    rep = await fit(wf, TRAIN, val, Exact(), steps=3, minibatch=4, rewriter=rewriter(UPPER), max_cost_microusd=106)
    assert (rep.abstained, rep.val_verdict, rep.spent_microusd) == (False, "Green", 106)  # step 1 would eat the reserve
    budget = Budget(None)
    judge = budget.meter(_async(lambda x: SimpleNamespace(cost_microusd=4)), per_run=True)
    await judge(None), await judge(None)
    budget.charge([SimpleNamespace(cost_microusd=1, trace=SimpleNamespace(replayed_cost_microusd=0))] * 2)
    assert (budget.spent, budget.unit) == (10, 5.0)  # the per-sample unit includes the judge's 4 µ$


async def test_demos_are_never_mined_from_the_candidates_held_out_canary_ids(monkeypatch) -> None:
    import importlib

    from operad.optim.bootstrap import BootstrapExampleMiner

    mod, offered = importlib.import_module("operad.train.fit"), []

    class Spy(BootstrapExampleMiner):
        def mine(self, node_path, runs, *, train_ids):
            runs = list(runs)
            offered.append({s.id for s, _, _ in runs})
            return super().mine(node_path, runs, train_ids=train_ids)

    passing = [s for s in TRAIN if s.input["q"].isupper()]  # passing train wins, here also the held-out slice
    monkeypatch.setattr(mod, "BootstrapExampleMiner", Spy)
    monkeypatch.setattr(mod, "_held_out", lambda *a: passing)
    await fit(qa_wf(), TRAIN, VAL8, Exact(), steps=1, rewriter=rewriter(UPPER))
    assert offered == [set()]  # every win is held out for this step's canary: none may become a demo


async def test_anchors_never_come_from_the_held_out_canary_ids(monkeypatch) -> None:
    import importlib

    passing = [s for s in TRAIN if s.input["q"].isupper()]  # the only passing train wins, all held out this step
    monkeypatch.setattr(importlib.import_module("operad.train.fit"), "_held_out", lambda *a: passing)
    leaf = rewriter(UPPER)
    await fit(qa_wf(), TRAIN, VAL8, Exact(), steps=1, rewriter=leaf)
    assert leaf.seen and leaf.seen[0].anchors == []  # the canary must not grade the rewriter's own anchors


async def test_two_wins_no_losses_at_n24_never_promote() -> None:
    val = [Sample(id=f"u{i:02}", input={"q": f"WORD{i}" if i > 1 else f"word{i}"}, expected=f"WORD{i}") for i in range(24)]
    wf = qa_wf()
    rep = await fit(wf, TRAIN, val, Exact(), steps=1, rewriter=rewriter(UPPER))
    assert rep.val_history[:2] == [22 / 24, 1.0]  # +2/-0 (+8.3 pp, P ~ 0.94, ci_low 0): strict final abstains!
    assert wf.params["answer.rules"].value == [] and rep.diffs == [] and rep.abstained and rep.abstain_reason == "val: Green"


# --- Wave A: repair ergonomics, quality breakthroughs A-D, pareto & capacity ---


async def test_repair_reuses_before_output_and_blame_and_supports_defaults() -> None:
    from operad.optim import BlameVerdict

    wf = qa_wf()
    before_out = wf.fn(TRAIN[0].input, {"answer.rules": []})
    blamer_leaf = ScriptedLeaf(lambda _: (_ for _ in ()).throw(AssertionError("blamer must not run")))
    verdict = BlameVerdict(kind="node", target_paths=["answer"], targeted_critiques={"answer": "uppercase"}, severity=1.0)
    rep = await repair(
        wf, TRAIN[0], criterion=Exact(), blamer=Blamer(llm=blamer_leaf), rewriter=rewriter(UPPER),
        before_output=before_out, blame=verdict,
    )
    assert wf.calls == 1 and [d.path for d in rep.diff] == ["answer.rules"]  # 0 pre-patch live calls, 1 post-patch verify
    assert blamer_leaf.seen == [] and rep.canary_scorecard is None
    # Default criterion (CitationGroundingLoss), guard, blamer, empty canary work without boilerplate
    from tests.optim.fakes import Cite

    def cited_fn(x, v):
        txt = "Fee applies [C1]." if "Only cite provided markers." in v["answer.rules"] else "Fee applies [C9]."
        return Out(response=txt, citations=[Cite("C1", "h1", "Fee applies.")],
                   trace=Trace(frames=[Frame("answer", input_dump=x, output_dump={"a": txt})]))

    cwf = FakeWorkflow({"answer.rules": ("rules", [])}, cited_fn)
    crep = await repair(cwf, Sample(id="c0", input={"q": "fee?"}), rewriter=rewriter("Only cite provided markers."))
    assert [d.path for d in crep.diff] == ["answer.rules"] and crep.after_out.predicted == "Fee applies [C1]."
    # Empty canary still rejects when a patch introduces a grounding veto
    class VetoAfter:
        name, veto = "va", False

        async def __call__(self, ctx: EvalContext) -> EvalOutcome:
            return (EvalOutcome(score=0.8, veto=True, tags=["fabricated_citation"]) if ctx.predicted == "ALPHA"
                    else EvalOutcome(score=0.0, gradient=TextualGradient(message="bad", severity=1.0)))

    vwf = qa_wf()
    vrep = await repair(vwf, TRAIN[0], criterion=VetoAfter(), rewriter=rewriter(UPPER))
    assert vrep.diff == [] and vwf.params["answer.rules"].value == []


async def test_continuous_train_gate_and_auto_calibrated_bar() -> None:
    # Continuous scorer: seed scores ~0.25..0.65 (below 0.80); patched scores rise 0.25 -> 0.65 (still < 0.80!)
    class Continuous:
        name, veto = "cont", False

        async def __call__(self, ctx: EvalContext) -> EvalOutcome:
            s = float(ctx.predicted["score"])
            return EvalOutcome(score=s, gradient=TextualGradient(message=f"recall={s:.2f}", severity=1.0 - s))

    def fn(x, v):
        base_s = x["base"]
        s = min(0.75, base_s + 0.40) if UPPER in v["answer.rules"] else base_s
        return Out(response={"score": s}, trace=Trace(frames=[Frame("answer", input_dump=x, output_dump={"score": s})]))

    train = [Sample(id=f"ct{i}", input={"q": f"q{i}", "base": 0.25 if i % 2 == 0 else 0.65}, expected="ok") for i in range(6)]
    val = [Sample(id=f"cv{i}", input={"q": f"v{i}", "base": 0.25 if i < 6 else 0.65}, expected="ok") for i in range(10)]
    wf, leaf = FakeWorkflow({"answer.rules": ("rules", []), "answer.examples": ("examples", [])}, fn), rewriter(UPPER)
    rep = await fit(wf, train, val, Continuous(), steps=1, minibatch=6, rewriter=leaf)
    # Auto-calibrated bar (~0.65) unlocked passing anchors (base=0.65) AND continuous train_gate passed 0.25 -> 0.65!
    assert leaf.seen and len(leaf.seen[0].anchors) > 0
    assert wf.params["answer.rules"].value == [UPPER] and rep.val_history[-1] > rep.val_history[0]
    assert "recall=0.25" in leaf.seen[0].contrasts[0]  # diagnostic outcome.gradient.message included in contrasts


async def test_node_level_blame_fallback_and_bank_preserved_on_rejection() -> None:
    tags = iter(["retrieval_miss", "precision_spill", "authority_or_vintage", "schema_or_math"])
    blamer = Blamer(llm=ScriptedLeaf(lambda _: {"kind": "node", "node_path": "answer", "failure_tag": next(tags), "critique": "fix"}))
    # 2 failures with DIFFERENT tags on the same node -> node-level pooling makes it ripe on step 0!
    wf, events = qa_wf(), []
    await fit(wf, TRAIN, VAL8, Exact(), steps=1, blamer=blamer, rewriter=rewriter(UPPER), on_event=events.append)
    assert any(e["type"] == "blame" and e["node"] == "answer" and e["blamed"] == 2 for e in events)
    assert wf.params["answer.rules"].value == [UPPER]
    # Single unique failing train sample: skips twice, then >= 1 fallback fires on step 2 (no infinite skipped:blame!)
    one_fail_train = [TRAIN[0], TRAIN[1], TRAIN[3]]
    wf2, events2 = qa_wf(), []
    await fit(wf2, one_fail_train, VAL8, Exact(), steps=3, minibatch=3, rewriter=rewriter(UPPER), on_event=events2.append)
    assert [e["type"] for e in events2 if e["type"] in ("skipped", "blame")][:3] == ["skipped", "skipped", "blame"]
    assert wf2.params["answer.rules"].value == [UPPER]


async def test_axis_rotation_active_replay_and_bank_preservation() -> None:
    from operad.train.fit import _active_batch

    # Active failure replay reserves up to 50% for previously-failing / unseen train IDs
    pool = [Sample(id=f"t{i}", input={"q": f"q{i}"}, stratum=f"s{i % 2}") for i in range(10)]
    batch = _active_batch(pool, 4, random.Random(0), seen={f"t{i}" for i in range(10)}, failed={"t0", "t1"})
    assert {"t0", "t1"} <= {s.id for s in batch} and len(batch) == 4

    # Axis rotation: step 0 tries rules (rejected -> bank preserved!), step 1 rotates to text and succeeds!
    def fn(x, v):
        q = x["q"]
        a = q.upper() if v["answer.task"] == "UPPERCASE" else q
        return Out(response=a, trace=Trace(frames=[Frame("answer", input_dump=x, output_dump={"a": a})]))

    wf = FakeWorkflow({"answer.rules": ("rules", []), "answer.task": ("text", "Answer.")}, fn)
    leaf = ScriptedLeaf(lambda x: {"rules": ["No-op rule."]} if x.kind == "rules" else {"text": "UPPERCASE"})
    rep = await fit(wf, TRAIN, VAL8, Exact(), steps=2, rewriter=leaf)
    assert [x.kind for x in leaf.seen] == ["rules", "text"]
    assert wf.params["answer.task"].value == "UPPERCASE" and [d.path for d in rep.diffs] == ["answer.task"]


async def test_decoupled_in_loop_stacking_passes_strict_final_certification() -> None:
    # Two nodes (`a`, `b`): each fixes 2 of 24 val samples (+2/-0 = Green in-loop, ci_low=0 alone; stacked +4/-0 -> ci_low > 0!)
    def fn(x, v):
        i, q = x["i"], x["q"]
        if i in (0, 1):
            a = q.upper() if "FIX_A" in v["a.rules"] else q
        elif i in (2, 3):
            a = q.upper() if "FIX_B" in v["b.rules"] else q
        else:
            a = q.upper()
        frames = [Frame("a", input_dump=x, output_dump={"a": a}), Frame("b", input_dump=x, output_dump={"b": a})]
        return Out(response=a, trace=Trace(frames=frames, edges=[("a", "b")]))

    train = [
        Sample(id="ta0", input={"i": 0, "q": "alpha"}, expected="ALPHA"),
        Sample(id="ta1", input={"i": 1, "q": "bravo"}, expected="BRAVO"),
        Sample(id="tb0", input={"i": 2, "q": "delta"}, expected="DELTA"),
        Sample(id="tb1", input={"i": 3, "q": "gamma"}, expected="GAMMA"),
    ]
    val = [Sample(id=f"u{i:02}", input={"i": i, "q": f"w{i}"}, expected=f"W{i}") for i in range(24)]
    blamer = Blamer(llm=ScriptedLeaf(lambda x: {"kind": "node", "node_path": "a" if '"i": 0' in x.input or '"i": 1' in x.input else "b",
                                                "critique": "fix"}))
    leaf = ScriptedLeaf(lambda x: {"rules": ["FIX_A"]} if x.parameter == "a.rules" else {"rules": ["FIX_B"]})
    wf = FakeWorkflow({"a.rules": ("rules", []), "b.rules": ("rules", [])}, fn)
    rep = await fit(wf, train, val, Exact(), steps=2, minibatch=4, blamer=blamer, rewriter=leaf, train_canary=0)
    assert not rep.abstained and rep.val_verdict == "Green"
    assert wf.params["a.rules"].value == ["FIX_A"] and wf.params["b.rules"].value == ["FIX_B"]


async def test_pareto_hyperparam_downshift_prompt_recovery_and_quality_capacity_step_up() -> None:
    from operad.core.parameters import ChoiceConstraint

    # 1. default_downshift sweeps discrete numeric HyperParameters when param has ChoiceConstraint
    tk = Param("search.top_k", "hyper", 16, constraint=ChoiceConstraint(choices=(4, 8, 16, 32)))
    assert default_downshift("search.top_k", 16, param=tk) == [8, 4]

    def hyper_fn(x, v):
        k = v["search.top_k"]
        return Out(response=x["q"].upper(), trace=Trace(frames=[Frame("search", node_kind="platform", cost_microusd=k * 10, latency_ms=k * 5)]),
                   cost_microusd=k * 10, latency_ms=k * 5)

    hwf = FakeWorkflow({"search.top_k": ("hyper", 16)}, hyper_fn)
    hwf.params["search.top_k"].constraint = ChoiceConstraint(choices=(4, 8, 16))
    hrep = await fit(hwf, TRAIN, VAL, Exact(), mode="pareto", steps=2)
    assert hwf.params["search.top_k"].value == 4 and [d.path for d in hrep.diffs] == ["search.top_k"]

    # 2. 1-step prompt recovery in pareto mode rescues a >=30% cost cut with 2 pp val drop
    val50 = [Sample(id=f"pv{i:02}", input={"q": f"w{i}"}, expected=f"W{i}") for i in range(50)]
    train4 = [Sample(id=f"pt{i}", input={"q": f"t{i}"}, expected=f"T{i}") for i in range(4)]

    def rec_fn(x, v):
        m, rules = v["plan.config"].model, v["plan.rules"]
        # Downshift sol->terra cuts 40% cost, drops 1/50 = 2 pp on val + 1 on train, rescued by prompt rule!
        bad = m != "gpt-6.1-sol" and x["q"] in ("w0", "t0") and "RECOVER" not in rules
        return Out(response="?" if bad else x["q"].upper(),
                   trace=Trace(frames=[Frame("plan", input_dump=x, output_dump={"a": "?" if bad else x["q"].upper()},
                                             cost_microusd=PRICE[m], latency_ms=PRICE[m])]),
                   cost_microusd=PRICE[m], latency_ms=PRICE[m])

    rwf = FakeWorkflow({"plan.config": ("config", Cfg(model="gpt-6.1-sol")), "plan.rules": ("rules", [])}, rec_fn)
    rrep = await fit(rwf, train4, val50, Exact(), mode="pareto", steps=1, rewriter=rewriter("RECOVER"))
    assert rwf.params["plan.config"].value.model == "gpt-6.1-terra" and rwf.params["plan.rules"].value == ["RECOVER"]
    assert {d.path for d in rrep.diffs} == {"plan.config", "plan.rules"}

    # 3. Quality-mode `capacity` blame steps up trainable `.config` when budgeted
    def cap_fn(x, v):
        m = v["answer.config"].model
        a = x["q"].upper() if m != "gpt-6-luna" else x["q"]
        return Out(response=a, trace=Trace(frames=[Frame("answer", input_dump=x, output_dump={"a": a})]))

    cwf = FakeWorkflow({"answer.config": ("config", Cfg(model="gpt-6-luna")), "answer.rules": ("rules", [])}, cap_fn)
    cap_blamer = Blamer(llm=ScriptedLeaf(lambda _: {"kind": "node", "node_path": "answer", "failure_tag": "capacity", "critique": "too shallow"}))
    crep = await fit(cwf, TRAIN, VAL8, Exact(), steps=1, blamer=cap_blamer, rewriter=rewriter("No-op."))
    assert cwf.params["answer.config"].value.model == "gpt-6.1-terra" and [d.path for d in crep.diffs] == ["answer.config"]
