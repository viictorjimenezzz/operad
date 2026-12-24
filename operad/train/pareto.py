"""`fit(mode="pareto")`: $0 calibration + blame-weighted tier compression + distillation (04 §2.3, B3).

1. The teacher (seed) runs once on `val` (cost ranking, quality reference) and, if affordable,
   once on `train` (calibration, blame counts, demos).
2. Calibration: for every trainable `confidence_threshold` param, `calibrate` sweeps `SWEEP` over
   the teacher's logged train decision frames (confidence = the one the leaf escalates on:
   `confidence`, else `probabilities[choice]`; decisions with empty `probabilities` were skipped, not scored,
   and are ignored) and picks the lowest threshold keeping
   >= `MIN_RECALL` of runs *covered* (gold-passing, or some decision at that node escalated:
   confidence < t). Escalation grows with t, so the lowest qualifying t is the lowest-escalation
   one. Only t >= the current threshold is considered: the teacher's pass labels already include
   its escalations at that threshold, so they cannot vouch for a lower one. The calibrated
   assignment is then evaluated once on `val` and promoted only if it passes the quality half of
   the step-4 gate (`at_parity`, no grounding-veto increase); escalation is a
   coverage move, not a cost move, so no cost cut is required. A promoted assignment also runs on
   `train` (when the teacher did and the budget affords it; else later moves measure on val only), so
   step 4's cost/latency baseline is always the current candidate's own train ∪ val runs.
3. Greedy downshift: nodes rank by `cost / (1 + min(1, blamed / failing))` (cost summed over the
   current candidate's val and train traces, so routed/fallback leaves that rarely fire on val still
   rank; `blamed` counted over the teacher's `failing` train runs, blamed `concurrency` at a time; ties by
   latency): expensive, rarely-blamed nodes compress first, and blame at most halves a node's cost
   (a node holding most of the cost is never buried by its blame count). Each node offers
   `downshift(path, value)` moves for its trainable (`requires_grad`) params, in this order (default):
   a. zero-reasoning `FAST_TIERS`, cheapest live price first (`LIVE_PRICE`: `gpt-6-luna(none)`, then
      `gpt-5.4-nano(none)`), each only onto a model priced below the current one (or the same model
      with reasoning on); no reasoning tokens, so the cheapest and fastest targets: tried first;
   b. the next model tier `sol -> terra -> luna` (onto `gpt-6-luna` from default/high effort as
      `luna(medium)`; only selectors step on to `s1-decision`);
   c. the next `reasoning_effort` `default -> low`, `high -> medium -> low -> none` (only efforts the
      model accepts; decision leaves (`s1-decision`) take none, so they get no effort move).
   `top_k` is never downshifted (it busts the search cache for a few % of cost); the first untried
   move is evaluated if the budget affords it at the move's own `projected_cost` (the current candidate's
   mean run cost, the node's share scaled by the `LIVE_PRICE` ratio of the move) plus the judge's cost per
   sample, never at the teacher's (higher) cost. A `.config` move immediately carries <= 3 tag-diverse
   demos mined from the teacher's passing train traces into `{node}.examples` (teacher-trace distillation).
4. Gate vs. the teacher for quality (`at_parity` on val), vs. the current candidate for cost, and vs.
   the current candidate or the teacher for model latency: `cost_cut >= 0.15`,
   `max(latency_cut, teacher_latency_cut) > MIN_LATENCY_CUT (0)` and no grounding-veto increase, where
   `cost_cut` is the relative drop of the mean run cost and `latency_cut` / `teacher_latency_cut` the
   relative drop of the p95 of `model_latency_ms` vs. the current candidate / the teacher on the same ids
   (a cheaper tier slower than both is no Pareto move; one slower than the previous step but faster than
   the teacher is). All are measured over train ∪ val: a move that could pass the quality gate also runs
   on `train` (when the teacher ran there and the budget affords it), so a leaf that rarely fires on val is
   judged on enough runs, and the p95 rests on twice the tail runs (the statistic Gate 5 checks on the
   holdout, but less sensitive to one slow sample); a move that fails on quality is measured on val only.
   `at_parity`, with n = len(val):
   - n < 50: `mean_delta >= -0.010`; a distilled move (it carries demos) saving `cost_cut >= 0.40` may
     lose up to `distill_floor(n) = max(0.06, 2 / n)`: one or two flipped samples there are noise, and
     the caller still judges the locked holdout.
   - n >= 50, `parity="strict"` (deterministic metric, e.g. t2 `verified_acc`): `ci_low >= -0.010`.
   - n >= 50, `parity="noisy"` (LLM-judged metric): `ci_low >= -0.030` and
     (`P(delta >= -0.010) >= 0.50` or (`mean_delta >= -0.025` and `ci_high >= 0`)).
   A rejected move is never retried. `pareto_front` is the
   non-dominated set over (quality up, mean cost down, val p95 of `model_latency_ms` down; never wall time,
   which a replay cuts to ~0 ms) of the teacher, the calibrated candidate and every non-vetoed downshift
   that cut cost >= 0.15.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from math import inf, isnan
from typing import Any

from operad.core.config import reasoning_efforts, resolve_model
from operad.eval import EvalContext, Sample, Scorecard
from operad.eval.seam import Workflow, WorkflowTrace
from operad.eval.stats import bootstrap_means, quantile
from operad.optim.blamer import Blamer, passed
from operad.optim.bootstrap import BootstrapExampleMiner, decisions
from operad.optim.rewrite import LeakageGuard, PinnedLock
from operad.utils.cassette import current_cassette

from .fit import Budget, FitReport, Parity, ParetoCandidate, _report, _top, non_dominated
from .repair import CriterionFn, OnEvent, blames, grounding_vetoes, load, scored, snapshot

TIER_LATTICE = ("gpt-6.1-sol", "gpt-6.1-terra", "gpt-6-luna", "s1-decision")
# Measured live µ$ per call on the `:18443` gateway (engine Wave 15), keyed by (model, reasoning_effort).
LIVE_PRICE = {("gpt-6.1-sol", "low"): 398, ("gpt-6.1-terra", "low"): 189, ("gpt-5.4-nano", "none"): 66,
              ("gpt-6-luna", "none"): 20}  # fmt: skip
_BY_PRICE = sorted(LIVE_PRICE, key=LIVE_PRICE.__getitem__)
FAST_TIERS = tuple(m for m, e in _BY_PRICE if e == "none")  # zero-reasoning targets, cheapest first
_GENERATIVE = tuple(m for m, _ in reversed(_BY_PRICE))  # generative models, most expensive first
EFFORT_STEP = {None: "low", "high": "medium", "medium": "low", "low": "none"}
FLOOR_MODEL, FLOOR_EFFORT = "gpt-6-luna", "medium"  # stepping onto luna from default/high effort
SWEEP = (0.55, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90)
MIN_RECALL, MAX_QUALITY_DROP, MIN_COST_CUT = 0.98, 0.010, 0.15
MIN_LATENCY_CUT = 0.0  # a move must cut val `model_latency_ms` p95 by more than this fraction
HIGH_SAVINGS, SMALL_VAL = 0.40, 50
NOISY_CI_LOW, NOISY_MEAN_DROP, NOISY_P = 0.030, 0.025, 0.50  # `parity="noisy"` at n >= SMALL_VAL (module doc)
_EPS = 1e-9  # float slack: a delta of exactly -1 pp (e.g. 0.06 - 0.07) is at the bar


def distill_floor(n: int) -> float:
    """Quality drop a distilled high-savings move may take on a small val (module doc, step 4)."""
    return max(0.06, 2.0 / max(1, n))


def at_parity(sc: Scorecard, teacher: Scorecard, n: int, *, distilled: bool, parity: Parity, seed: int) -> bool:
    """Quality half of the step-4 gate: `sc` (evaluated with `baseline=teacher`) keeps parity (module doc)."""
    b = sc.vs_baseline
    if n < SMALL_VAL:
        return b.mean_delta >= -(distill_floor(n) if distilled else MAX_QUALITY_DROP) - _EPS
    if parity == "strict":
        return b.ci_low >= -MAX_QUALITY_DROP - _EPS
    paired = {**dict.fromkeys(teacher.scores, 0.0), **sc.scores}  # `scorecard`'s pairing: unrated scores 0.0
    means = bootstrap_means(paired, teacher.scores, seed=seed)  # the resamples behind `sc.vs_baseline`
    p = sum(m >= -MAX_QUALITY_DROP - _EPS for m in means) / max(1, len(means))  # P(delta >= -1 pp), ties included
    return b.ci_low >= -NOISY_CI_LOW - _EPS and (p >= NOISY_P or (b.mean_delta >= -NOISY_MEAN_DROP - _EPS and b.ci_high >= 0))


def _owner(path: str) -> str:
    return path.rpartition(".")[0]


def default_downshift(path: str, value: Any) -> list[Any]:
    """One-step-down alternatives for the param at `path`, preferred first.

    `.config` (engine aliases resolved, e.g. `frontier` -> `gpt-6.1-sol`), in order: each `FAST_TIERS`
    model at `reasoning_effort="none"` priced below the current model (`LIVE_PRICE`), cheapest first; the
    next `TIER_LATTICE` model (onto `gpt-6-luna` from default/high effort as `luna(medium)`); the next
    `EFFORT_STEP` the model accepts.
    Effort moves need a `reasoning_effort` field and a reasoning model, so decision leaves
    (`s1-decision`: `DecisionAgent`, `DecisionBatchScorer`) get none. `s1-decision` serves
    `/v1/decisions`, so only selectors step onto it. No other param is downshifted.
    """
    if path.rpartition(".")[2] != "config":
        return []
    model = resolve_model(value.model) if getattr(value, "model", None) else None
    effort, has_effort = getattr(value, "reasoning_effort", None), "reasoning_effort" in type(value).model_fields
    efforts = reasoning_efforts(model) if has_effort and model else None
    out = [
        value.model_copy(update={"model": m, "reasoning_effort": "none"}) for m in FAST_TIERS
        if efforts and model in _GENERATIVE
        and (_GENERATIVE.index(model) < _GENERATIVE.index(m) or (model == m and effort != "none"))
    ]  # fmt: skip
    if model in TIER_LATTICE[:-1]:
        nxt = TIER_LATTICE[TIER_LATTICE.index(model) + 1]
        if nxt != TIER_LATTICE[-1] or _owner(path).endswith("selector"):
            mid = has_effort and nxt == FLOOR_MODEL and effort in (None, "high")
            out.append(value.model_copy(update={"model": nxt, **({"reasoning_effort": FLOOR_EFFORT} if mid else {})}))
    if efforts and EFFORT_STEP.get(effort) in efforts:
        out.append(value.model_copy(update={"reasoning_effort": EFFORT_STEP[effort]}))
    return list({repr(v): v for v in out}.values())


def model_latency_ms(trace: WorkflowTrace) -> float:
    """Model latency of one run: over its cognitive (LLM/decision) frames, the gateway `latency_ms` their effects
    recorded in the current cassette (a replay keeps the recorded time), else the frame's own `latency_ms`.
    Summed serially, so it is independent of concurrency and of replay speed."""
    cs, total = current_cassette(), 0.0
    for f in trace.frames:
        if f.node_kind == "cognitive":
            rec = [float(r.get("latency_ms") or 0) for k in getattr(f, "effect_keys", ()) if cs and (r := cs.get(k))]
            total += sum(rec) if rec else f.latency_ms
    return total


def _model_p95(ctxs: dict[str, EvalContext]) -> float:
    return quantile([model_latency_ms(c.trace) for c in ctxs.values()], 0.95) if ctxs else 0.0


def calibrate(node: str, runs: Iterable[tuple[WorkflowTrace, bool]], *, floor: float = 0.0) -> float | None:
    """Lowest `SWEEP` threshold >= `floor` keeping >= `MIN_RECALL` of runs covered (see module doc); None if none does."""
    rows = [
        (ok, [float(d.get("confidence", d["probabilities"].get(d.get("choice"), 0.0))) for f in t.frames
              if f.node_path == node for d in decisions(f.output_dump) if d["probabilities"]])
        for t, ok in runs
    ]  # fmt: skip
    rows = [(ok, cs) for ok, cs in rows if cs]
    if not rows:
        return None
    sweep = (t for t in SWEEP if t >= floor)
    return next((t for t in sweep if sum(ok or min(cs) < t for ok, cs in rows) / len(rows) >= MIN_RECALL), None)


def _cost_mean(ctxs: dict[str, EvalContext]) -> float:
    costs = [c.cost_microusd for c in ctxs.values() if c.error is None]  # as `Scorecard.cost_microusd_mean`
    return sum(costs) / len(costs) if costs else 0.0


def _ranked(ctxs: dict[str, EvalContext], blamed: Counter[str], failing: int) -> list[str]:
    cost: Counter[str] = Counter()
    lat: Counter[str] = Counter()
    for c in ctxs.values():
        for f in c.trace.frames:
            cost[f.node_path] += f.cost_microusd
            lat[f.node_path] += f.latency_ms
    return sorted(cost, key=lambda n: (-cost[n] / (1 + min(1.0, blamed[n] / max(1, failing))), -lat[n]))


def projected_cost(ctxs: dict[str, EvalContext], node: str, old: Any, new: Any) -> float:
    """Cost per sample of moving `node` from `old` to `new`, projected from the current candidate's runs `ctxs`:
    their mean cost, with the node's share scaled by the `LIVE_PRICE` ratio (1 when either value is unpriced)."""

    def price(v: Any) -> int | None:
        return LIVE_PRICE.get((resolve_model(v.model), getattr(v, "reasoning_effort", None))) if getattr(v, "model", None) else None

    p_old, p_new = price(old), price(new)
    ratio = min(1.0, p_new / p_old) if p_old and p_new else 1.0
    ok = [c for c in ctxs.values() if c.error is None]  # as `_cost_mean`
    share = sum(f.cost_microusd for c in ok for f in c.trace.frames if f.node_path == node) / max(1, len(ok))
    return _cost_mean(ctxs) - share * (1 - ratio)


def _objectives(c: tuple[ParetoCandidate, float]) -> tuple[float, float, float]:
    """`(candidate, val model p95)`, all maximized; NaN (e.g. every run errored) maps to the worst value, never
    undominatable. Latency is the replay-invariant `model_latency_ms` p95, never wall time (a replay takes ~0 ms)."""
    sc, p95 = c[0].scorecard, c[1]
    return tuple(-inf if isnan(v) else v for v in (sc.mean, -sc.cost_microusd_mean, -p95))  # type: ignore[return-value]


async def compress(
    wf: Workflow,
    train: Sequence[Sample],
    val: Sequence[Sample],
    criterion: CriterionFn,
    *,
    steps: int,
    seed: int,
    guard: LeakageGuard,
    lock: PinnedLock,
    budget: Budget,
    blamer: Blamer,
    downshift: Callable[[str, Any], list[Any]] | None = None,
    emit: OnEvent = lambda _: None,
    parity: Parity = "strict",
    concurrency: int = 8,
) -> FitReport:
    downshift = downshift or default_downshift
    base, params, ids, bar = snapshot(wf), dict(wf.named_parameters()), {s.id for s in train}, blamer.pass_threshold
    miner = BootstrapExampleMiner(pass_threshold=bar)

    async def run(samples: Sequence[Sample], baseline: Scorecard | None = None):
        sc, ctxs = await scored(wf, samples, criterion, baseline=baseline, seed=seed, concurrency=concurrency)
        budget.charge(ctxs.values())
        return sc, ctxs

    t_sc, ctxs = await run(val)
    t_ctxs, teacher = ctxs, ParetoCandidate({}, t_sc)
    teacher_runs, blamed, failing, tr_ctx = [], Counter(), 0, {}
    if train and budget.affords(len(train)):
        tr_sc, tr_ctx = await run(train)
        teacher_runs = [(s, tr_ctx[s.id].trace, tr_sc.outcomes[s.id]) for s in train if s.id in tr_ctx]
        fails = [(s, o) for s, _, o in teacher_runs if not passed(o, bar)]
        failing = len(fails)
        for v in await blames(blamer, [(tr_ctx[s.id], o) for s, o in fails], concurrency=concurrency, on_event=emit):
            blamed.update(v.target_paths if v.kind == "node" else ())
    runs = [(t, passed(o, bar)) for _, t, o in teacher_runs]
    calib = {
        p: t for p in params
        if p.rpartition(".")[2] == "confidence_threshold" and params[p].requires_grad
        and (t := calibrate(_owner(p), runs, floor=base[p])) is not None and t != base[p]
    }  # fmt: skip
    current, seen, history, tried, cur_tr = teacher, [(teacher, _model_p95(t_ctxs))], [t_sc.mean], set(), tr_ctx
    t_all = {**tr_ctx, **t_ctxs}  # the teacher's train ∪ val runs: the latency reference of every move
    gate = lambda sc, distilled: at_parity(sc, t_sc, len(val), distilled=distilled, parity=parity, seed=seed)  # noqa: E731

    try:  # exceptions propagate, but the live workflow always ends on `current`
        if calib and budget.affords(len(val)) and (applied := load(wf, base, calib, guard=guard, lock=lock)):
            sc, cal_ctxs = await run(val, t_sc)
            delta, vetoed = sc.vs_baseline.mean_delta, grounding_vetoes(sc) > grounding_vetoes(t_sc)
            seen += [] if vetoed else [(ParetoCandidate(applied, sc), _model_p95(cal_ctxs))]
            history.append(sc.mean)
            emit({"type": "candidate", "stage": "calibration", "values": applied, "mean": sc.mean, "delta": delta})
            if not vetoed and gate(sc, False):
                current, ctxs = ParetoCandidate(applied, sc), cal_ctxs
                # F1 compares against the champion's own train runs, never the teacher's
                cur_tr = (await run(train))[1] if cur_tr and budget.affords(len(train)) else {}
                emit({"type": "promoted", "stage": "calibration", "values": applied})
            else:
                emit({"type": "rejected", "stage": "calibration", "delta": delta, "vetoed": vetoed})
        for _ in range(steps):
            live = {**base, **current.assignment}
            moves = ((p, v) for n in _ranked({**tr_ctx, **cur_tr, **ctxs}, blamed, failing) for p in params if _owner(p) == n and params[p].requires_grad
                     for v in downshift(p, live[p]))  # fmt: skip
            path, value = next(((p, v) for p, v in moves if (p, repr(v)) not in tried), (None, None))
            if path is None:
                break
            node = _owner(path)
            unit = projected_cost({**cur_tr, **ctxs}, node, live[path], value) + budget.judge_unit  # the candidate's cost
            if not budget.affords(len(val), unit):
                break
            tried.add((path, repr(value)))
            cand = {**current.assignment, path: value}
            ex = f"{node}.examples" if node else "examples"
            if (path.endswith("config") and ex in params and params[ex].requires_grad
                    and (demos := miner.mine(node, teacher_runs, train_ids=ids))):  # fmt: skip
                cand[ex] = demos
            applied = load(wf, base, cand, guard=guard, lock=lock, on_event=emit)
            if path not in applied:  # invalid move (constraint / guard): nothing to evaluate
                continue
            sc, cand_ctxs = await run(val, t_sc)
            delta, vetoed = sc.vs_baseline.mean_delta, grounding_vetoes(sc) > grounding_vetoes(t_sc)
            cand_tr: dict[str, EvalContext] = {}
            if not vetoed and cur_tr and gate(sc, ex in applied) and budget.affords(len(train), unit):  # F1: train ∪ val
                cand_tr = (await run(train))[1]
            new, old = {**cand_tr, **cand_ctxs}, ({**cur_tr, **ctxs} if cand_tr else ctxs)
            cur, cur_lat, t_lat = _cost_mean(old), _model_p95(old), _model_p95({i: t_all[i] for i in new if i in t_all})
            cut = 1 - _cost_mean(new) / cur if cur else 0.0
            lat_cut = 1 - _model_p95(new) / cur_lat if cur_lat else 0.0
            t_lat_cut = 1 - _model_p95(new) / t_lat if t_lat else 0.0  # vs. the teacher on the same ids
            seen += [] if vetoed or cut < MIN_COST_CUT else [(ParetoCandidate(applied, sc), _model_p95(cand_ctxs))]
            history.append(sc.mean)
            lats = {"latency_cut": lat_cut, "teacher_latency_cut": t_lat_cut}
            emit({"type": "candidate", "path": path, "mean": sc.mean, "delta": delta, "cost_cut": cut, **lats, "measured_on": len(new)})
            distilled = ex in applied and cut >= HIGH_SAVINGS
            if not vetoed and gate(sc, distilled) and cut >= MIN_COST_CUT and max(lat_cut, t_lat_cut) > MIN_LATENCY_CUT:
                current, ctxs, cur_tr = ParetoCandidate(applied, sc), cand_ctxs, cand_tr
                emit({"type": "promoted", "path": path, "mean": sc.mean, "cost_cut": cut, **lats})
            else:
                emit({"type": "rejected", "path": path, "delta": delta, "cost_cut": cut, **lats, "vetoed": vetoed})
    finally:
        load(wf, base, current.assignment, guard=guard, lock=lock)
    front = [c for c, _ in non_dominated(seen, _objectives)]
    return _report(wf, base, current.assignment, _top(front), history, [], budget)


__all__ = [
    "EFFORT_STEP", "FAST_TIERS", "LIVE_PRICE", "MIN_LATENCY_CUT", "MIN_RECALL", "SWEEP", "TIER_LATTICE", "at_parity",
    "calibrate", "compress", "default_downshift", "distill_floor", "model_latency_ms", "projected_cost",
]  # fmt: skip
