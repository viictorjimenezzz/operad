"""`fit(mode="pareto")`: $0 calibration + blame-weighted tier compression + distillation (04 §2.3, B3).

1. The teacher (seed) runs once on `val` (cost ranking, quality reference) and, if affordable, once on `train`
   (calibration, blame counts, demos).
2. Calibration: every trainable `confidence_threshold` moves to its `calibrate` value, evaluated once on `val` and
   promoted on the quality half of the step-4 gate alone (escalation is a coverage move: no cost cut needed). A
   promoted assignment also runs on `train` (when the teacher did and the budget affords it), so later cost/latency
   baselines are always the current candidate's own train ∪ val runs.
3. Downshift: nodes rank by `_ranked`. A step takes the param of the first untried `downshift` move (default
   `default_downshift`; `top_k` is never moved) and evaluates its first `ALTERNATIVES` untried moves from the same
   current candidate, each only if the budget affords it at its own `projected_cost` plus the judge's cost per
   sample. A `.config` move carries <= 3 demos mined from the teacher's passing train traces into `{node}.examples`.
4. Advance: `at_parity` vs. the teacher on `val`, no grounding-veto increase, and the current candidate does not
   dominate the move on (mean run cost, p95 `model_latency_ms`): `max(cost_cut, latency_cut) > 0`; a slower move
   also needs a p95 <= `MAX_SLOWDOWN` x the teacher's on the same ids. Cost and p95 cover train ∪ val for a move
   that could pass the quality gate (it also runs on `train`, as in 2), else val only. A rejected move is never
   retried. Chosen (`joint`): the advance with the largest `teacher_cost_cut >= MIN_COST_CUT` that is faster than the
   teacher, else the candidate the search ends on; a step continues from its best advancing alternative by the same rule, and all of
   them stay choosable. `pareto_front`: the non-dominated set (`_objectives`) of the teacher, the calibrated
   candidate and every non-vetoed move cutting cost >= `MIN_COST_CUT` vs. the teacher.

Worked examples and the rationale of each bar: `operad/train/README.md`.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from math import inf, isnan
from typing import Any

from operad.core.config import reasoning_efforts, resolve_model
from operad.eval import EvalContext, Sample, Scorecard
from operad.eval.seam import Leaf, Workflow, WorkflowTrace
from operad.eval.stats import bootstrap_means, quantile
from operad.optim.blamer import Blamer, passed
from operad.optim.bootstrap import BootstrapExampleMiner, decisions, hard_anchors, node_views
from operad.optim.gradient import TextualGradient
from operad.optim.rewrite import LeakageGuard, PinnedLock
from operad.utils.cassette import current_cassette

from .fit import Budget, FitReport, Parity, ParetoCandidate, _node, _report, _top, non_dominated
from .repair import CriterionFn, OnEvent, blames, grounding_vetoes, load, proposals, scored, select_axis, snapshot

TIER_LATTICE = ("gpt-6.1-sol", "gpt-6.1-terra", "gpt-6-luna", "s1-decision")
# Measured live µ$ per call on the `:18443` gateway, keyed by (model, reasoning_effort; None: the gateway default): one
# call per tier with the same tiny structured-output prompt (67 input tokens); `_REFERENCE` fixes the model ranking.
# Complete: every tier `default_downshift` proposes from a listed tier is listed (`s1-decision` is no LLM call).
_REFERENCE = {("gpt-6.1-sol", "low"): 398, ("gpt-6.1-terra", "low"): 189, ("gpt-5.4-nano", "none"): 66,
              ("gpt-6-luna", "none"): 20}  # fmt: skip
LIVE_PRICE = {
    **_REFERENCE,
    ("gpt-6.1-sol", None): 404, ("gpt-6.1-sol", "medium"): 414, ("gpt-6.1-sol", "high"): 894,
    ("gpt-6.1-sol", "xhigh"): 944, ("gpt-6.1-sol", "max"): 2414,
    ("gpt-6.1-terra", None): 197, ("gpt-6.1-terra", "none"): 192, ("gpt-6.1-terra", "medium"): 192,
    ("gpt-6.1-terra", "high"): 197, ("gpt-6.1-terra", "xhigh"): 357, ("gpt-6.1-terra", "max"): 412,
    ("gpt-5.4-mini", None): 186, ("gpt-5.4-mini", "none"): 168, ("gpt-5.4-mini", "low"): 168,
    ("gpt-5.4-mini", "medium"): 289, ("gpt-5.4-mini", "high"): 186, ("gpt-5.4-mini", "xhigh"): 411,
    ("gpt-5.4-nano", None): 56, ("gpt-5.4-nano", "low"): 50, ("gpt-5.4-nano", "medium"): 54,
    ("gpt-5.4-nano", "high"): 53, ("gpt-5.4-nano", "xhigh"): 50,
    ("gpt-6-luna", None): 20, ("gpt-6-luna", "low"): 19, ("gpt-6-luna", "medium"): 20, ("gpt-6-luna", "high"): 31,
    ("gpt-6-luna", "xhigh"): 19, ("gpt-6-luna", "max"): 34,
}  # fmt: skip
_BY_PRICE = sorted(_REFERENCE, key=_REFERENCE.__getitem__)  # the model ranking: one reference tier per model
FAST_TIERS = tuple(m for m, e in _BY_PRICE if e == "none")  # zero-reasoning targets, cheapest first
_GENERATIVE = tuple(m for m, _ in reversed(_BY_PRICE))  # generative models, most expensive first
EFFORT_STEP = {None: "low", "high": "medium", "medium": "low", "low": "none"}
FLOOR_MODEL, FLOOR_EFFORT = "gpt-6-luna", "medium"  # stepping onto luna from default/high effort
SWEEP = (0.55, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90)
MIN_RECALL, MAX_QUALITY_DROP, MIN_COST_CUT = 0.98, 0.010, 0.15
ALTERNATIVES = 2  # a step evaluates up to this many untried moves of the moved param (default: both `FAST_TIERS`)
MAX_SLOWDOWN = 1.5  # a move slower than the current candidate advances only up to this x the teacher's model p95
HIGH_SAVINGS, SMALL_VAL = 0.40, 50
RECOVERY_MIN_CUT, RECOVERY_DROP_LO, RECOVERY_DROP_HI = 0.30, 0.01, 0.04  # 1-step prompt recovery window
NOISY_CI_LOW, NOISY_MEAN_DROP, NOISY_P = 0.030, 0.025, 0.50  # `parity="noisy"` at n >= SMALL_VAL (module doc)
_EPS = 1e-9  # float slack: a delta of exactly -1 pp (e.g. 0.06 - 0.07) is at the bar


def distill_floor(n: int) -> float:
    """Quality drop a distilled high-savings move may take on a small val: one or two flipped samples are noise."""
    return max(0.06, 2.0 / max(1, n))


def at_parity(sc: Scorecard, teacher: Scorecard, n: int, *, distilled: bool, parity: Parity, seed: int) -> bool:
    """Quality half of the step-4 gate: `sc` (evaluated with `baseline=teacher`) keeps parity. n < `SMALL_VAL`:
    `mean_delta >= -MAX_QUALITY_DROP`, or `-distill_floor(n)` for a `distilled` move; else `parity="strict"`
    (deterministic metric): `ci_low >= -MAX_QUALITY_DROP`; `"noisy"` (LLM-judged): `ci_low >= -NOISY_CI_LOW` and
    (P(delta >= -MAX_QUALITY_DROP) >= `NOISY_P` or (`mean_delta >= -NOISY_MEAN_DROP` and `ci_high >= 0`))."""
    b = sc.vs_baseline
    if n < SMALL_VAL:
        return b.mean_delta >= -(distill_floor(n) if distilled else MAX_QUALITY_DROP) - _EPS
    if parity == "strict":
        return b.ci_low >= -MAX_QUALITY_DROP - _EPS
    paired = {**dict.fromkeys(teacher.scores, 0.0), **sc.scores}  # `scorecard`'s pairing: unrated scores 0.0
    means = bootstrap_means(paired, teacher.scores, seed=seed)  # the resamples behind `sc.vs_baseline`
    p = sum(m >= -MAX_QUALITY_DROP - _EPS for m in means) / max(1, len(means))  # P(delta >= -1 pp), ties included
    return b.ci_low >= -NOISY_CI_LOW - _EPS and (p >= NOISY_P or (b.mean_delta >= -NOISY_MEAN_DROP - _EPS and b.ci_high >= 0))


def default_downshift(path: str, value: Any, *, param: Any = None) -> list[Any]:
    """One-step-down alternatives for a `.config` param (or a discrete numeric `HyperParameter` when `param` carries a
    `ChoiceConstraint`), preferred first.

    For `.config` with engine aliases resolved (`frontier` -> `gpt-6.1-sol`), in order: each `FAST_TIERS` model at
    `reasoning_effort="none"` priced below the current model (`LIVE_PRICE`), cheapest first; the next `TIER_LATTICE`
    model (onto `gpt-6-luna` from default/high effort as `luna(medium)`; only selectors step onto `s1-decision`, which
    serves `/v1/decisions`); the next `EFFORT_STEP` the model accepts (decision leaves get none).
    """
    if path.rpartition(".")[2] != "config":
        if getattr(param, "kind", None) == "hyper" and isinstance(value, (int, float)) and not isinstance(value, bool):
            choices = getattr(getattr(param, "constraint", None), "choices", None) or ()
            return sorted(
                (c for c in choices if isinstance(c, (int, float)) and not isinstance(c, bool) and c < value),
                reverse=True,
            )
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
        if nxt != TIER_LATTICE[-1] or _node(path).endswith("selector"):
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
    """Lowest `SWEEP` threshold >= `floor` keeping >= `MIN_RECALL` of `runs` (trace, passed) covered: passing, or some
    decision at `node` escalated (confidence < t; confidence is `confidence`, else `probabilities[choice]`; decisions
    with empty `probabilities` were skipped and are ignored). Escalation grows with t, so this is the lowest-escalation
    qualifying t; t below the current threshold (`floor`) is never vouched for, since the teacher's pass labels already
    include its escalations there. None if no t qualifies."""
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
    """Nodes by `cost / (1 + min(1, blamed / failing))` over `ctxs`, then latency: expensive, rarely-blamed nodes
    compress first, and blame at most halves a node's cost."""
    cost: Counter[str] = Counter()
    lat: Counter[str] = Counter()
    for c in ctxs.values():
        for f in c.trace.frames:
            cost[f.node_path] += f.cost_microusd
            lat[f.node_path] += f.latency_ms
    return sorted(cost, key=lambda n: (-cost[n] / (1 + min(1.0, blamed[n] / max(1, failing))), -lat[n]))


def projected_cost(ctxs: dict[str, EvalContext], node: str, old: Any, new: Any) -> float:
    """Cost per sample of moving `node` from `old` to `new`, projected from the current candidate's runs `ctxs`:
    their mean cost, with the node's share scaled by the `LIVE_PRICE` ratio (capped at 1). An unpriced value (a custom
    `downshift` model, an `s1-decision` selector) keeps ratio 1: the current candidate's full cost, an upper bound for a
    move onto a tier priced at or below the current one, so the fail-closed `Budget` stops early but never overspends."""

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
    rewriter: Leaf | None = None,
    downshift: Callable[[str, Any], list[Any]] | None = None,
    emit: OnEvent = lambda _: None,
    parity: Parity = "strict",
    concurrency: int = 8,
) -> FitReport:
    downshift = downshift or default_downshift
    base, params, ids, bar = snapshot(wf), dict(wf.named_parameters()), {s.id for s in train}, blamer.pass_threshold
    miner = BootstrapExampleMiner(pass_threshold=bar)
    _moves = (lambda p, v: default_downshift(p, v, param=params[p])) if downshift is default_downshift else downshift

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
        and (t := calibrate(_node(p), runs, floor=base[p])) is not None and t != base[p]
    }  # fmt: skip
    current, seen, history, tried, cur_tr = teacher, [(teacher, _model_p95(t_ctxs))], [t_sc.mean], set(), tr_ctx
    t_all = {**tr_ctx, **t_ctxs}  # the teacher's train ∪ val runs: the cost and latency reference of every move
    advanced: list[tuple[float, float, ParetoCandidate]] = []  # (cost cut, model p95 cut) vs. the teacher, candidate
    joint = lambda a: a[0] >= MIN_COST_CUT - _EPS and a[1] > 0  # noqa: E731  # cost target met and faster than the teacher
    drop = lambda x, ref: 1 - x / ref if ref else 0.0  # noqa: E731  # relative cut of `x` vs. `ref`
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
                # later moves compare against the champion's own train runs, never the teacher's
                cur_tr = (await run(train))[1] if cur_tr and budget.affords(len(train)) else {}
                emit({"type": "promoted", "stage": "calibration", "values": applied})
            else:
                emit({"type": "rejected", "stage": "calibration", "delta": delta, "vetoed": vetoed})
        for _ in range(steps):
            live = {**base, **current.assignment}
            ranked = _ranked({**tr_ctx, **cur_tr, **ctxs}, blamed, failing)
            nodes = [*ranked, *(n for n in dict.fromkeys(_node(p) for p in params) if n not in ranked)]
            moves = ((p, v) for n in nodes for p in params if _node(p) == n and params[p].requires_grad
                     for v in _moves(p, live[p]))  # fmt: skip
            path = next((p for p, v in moves if (p, repr(v)) not in tried), None)
            if path is None:
                break
            node, wins, broke = _node(path), [], False
            ex = f"{node}.examples" if node else "examples"
            for value in [v for v in _moves(path, live[path]) if (path, repr(v)) not in tried][:ALTERNATIVES]:
                unit = projected_cost({**cur_tr, **ctxs}, node, live[path], value) + budget.judge_unit  # its own cost
                if broke := not budget.affords(len(val), unit):
                    break
                tried.add((path, repr(value)))
                cand = {**current.assignment, path: value}  # every alternative moves from the same current candidate
                if (path.endswith("config") and ex in params and params[ex].requires_grad
                        and (demos := miner.mine(node, teacher_runs, train_ids=ids))):  # fmt: skip
                    cand[ex] = demos
                applied = load(wf, base, cand, guard=guard, lock=lock, on_event=emit)
                if path not in applied:  # invalid move (constraint / guard): nothing to evaluate
                    continue
                sc, cand_ctxs = await run(val, t_sc)
                delta, vetoed = sc.vs_baseline.mean_delta, grounding_vetoes(sc) > grounding_vetoes(t_sc)
                cand_tr: dict[str, EvalContext] = {}
                if not vetoed and cur_tr and gate(sc, ex in applied) and budget.affords(len(train), unit):  # train ∪ val
                    cand_tr = (await run(train))[1]
                new, old = {**cand_tr, **cand_ctxs}, ({**cur_tr, **ctxs} if cand_tr else ctxs)
                ref = {i: t_all[i] for i in new if i in t_all}  # the teacher on the same ids
                cost, p95 = _cost_mean(new), _model_p95(new)
                cut, lat_cut = drop(cost, _cost_mean(old)), drop(p95, _model_p95(old))
                t_cut, t_lat_cut = drop(cost, _cost_mean(ref)), drop(p95, _model_p95(ref))
                seen += [] if vetoed or t_cut < MIN_COST_CUT else [(ParetoCandidate(applied, sc), _model_p95(cand_ctxs))]
                history.append(sc.mean)
                lats = {"latency_cut": lat_cut, "teacher_cost_cut": t_cut, "teacher_latency_cut": t_lat_cut}
                emit({"type": "candidate", "path": path, "mean": sc.mean, "delta": delta, "cost_cut": cut, **lats, "measured_on": len(new)})
                distilled = ex in applied and cut >= HIGH_SAVINGS
                slow_ok = lat_cut >= 0 or t_lat_cut >= 1 - MAX_SLOWDOWN - _EPS
                if not vetoed and gate(sc, distilled) and max(cut, lat_cut) > 0 and slow_ok:
                    ev = {"path": path, "mean": sc.mean, "cost_cut": cut, **lats}
                    wins.append((t_cut, t_lat_cut, ParetoCandidate(applied, sc), cand_ctxs, cand_tr, ev))
                    continue
                recovered = False
                if (rewriter is not None and not vetoed and cut >= RECOVERY_MIN_CUT - _EPS
                        and RECOVERY_DROP_LO - _EPS <= -delta <= RECOVERY_DROP_HI + _EPS
                        and train and budget.affords(len(train) + len(val), unit)):
                    r_tr_sc, r_tr_ctxs = await run(train)
                    r_fails = [(s, r_tr_ctxs[s.id], r_tr_sc.outcomes[s.id]) for s in train
                               if s.id in r_tr_ctxs and not passed(r_tr_sc.outcomes[s.id], bar)]
                    msg = "\n".join(dict.fromkeys(o.gradient.message for _, _, o in r_fails if o.gradient.message))
                    r_grads = select_axis(
                        {p: TextualGradient(message=msg or f"Recover quality after downshifting {node}.", severity=1.0,
                                            target_paths=[node])
                         for p, q in params.items() if q.requires_grad and _node(p) == node and q.kind in ("rules", "text")},
                        params,
                    )
                    if r_fails and r_grads:
                        f_views = [x for _, c, _ in r_fails[:4] for x in node_views(c.trace, node)]
                        anchors = hard_anchors(node, teacher_runs, [(s, c.trace, o) for s, c, o in r_fails[:4]])
                        r_edits = await proposals(rewriter, params, r_grads, failures=lambda _: f_views,
                                                  anchors=anchors, on_event=emit)  # fmt: skip
                        if r_edits:
                            r_app = load(wf, base, {**applied, **r_edits}, guard=guard, lock=lock, on_event=emit)
                            if set(r_edits) & set(r_app):
                                r_sc, r_ctxs = await run(val, t_sc)
                                r_delta, r_vet = r_sc.vs_baseline.mean_delta, grounding_vetoes(r_sc) > grounding_vetoes(t_sc)
                                r_tr = ((await run(train))[1] if not r_vet and cur_tr and gate(r_sc, distilled)
                                        and budget.affords(len(train), unit) else {})  # fmt: skip
                                r_new, r_old = {**r_tr, **r_ctxs}, ({**cur_tr, **ctxs} if r_tr else ctxs)
                                r_ref = {i: t_all[i] for i in r_new if i in t_all}
                                r_cost, r_p95 = _cost_mean(r_new), _model_p95(r_new)
                                r_cut, r_lat = drop(r_cost, _cost_mean(r_old)), drop(r_p95, _model_p95(r_old))
                                r_tcut, r_tlat = drop(r_cost, _cost_mean(r_ref)), drop(r_p95, _model_p95(r_ref))
                                r_slow = r_lat >= 0 or r_tlat >= 1 - MAX_SLOWDOWN - _EPS
                                seen += [] if r_vet or r_tcut < MIN_COST_CUT else [(ParetoCandidate(r_app, r_sc), _model_p95(r_ctxs))]
                                history.append(r_sc.mean)
                                r_lats = {"latency_cut": r_lat, "teacher_cost_cut": r_tcut, "teacher_latency_cut": r_tlat}
                                emit({"type": "candidate", "stage": "recovery", "path": path,
                                      "recovered_paths": sorted(r_edits), "mean": r_sc.mean, "delta": r_delta,
                                      "cost_cut": r_cut, **r_lats})  # fmt: skip
                                if not r_vet and gate(r_sc, distilled) and max(r_cut, r_lat) > 0 and r_slow:
                                    wins.append((r_tcut, r_tlat, ParetoCandidate(r_app, r_sc), r_ctxs, r_tr,
                                                 {"path": path, "mean": r_sc.mean, "cost_cut": r_cut, **r_lats}))  # fmt: skip
                                    recovered = True
                if not recovered:
                    emit({"type": "rejected", "path": path, "delta": delta, "cost_cut": cut, **lats, "vetoed": vetoed})
            if wins:  # continue from the advancing alternative the `chosen` rule ranks best; all stay choosable
                best = max(wins, key=lambda w: (joint(w), w[0], w[1]))
                current, ctxs, cur_tr = best[2:5]
                advanced += [w[:3] for w in wins]
                for w in wins:
                    emit({"type": "promoted", **w[5]} if w is best else {"type": "skipped", "reason": "alternative", **w[5]})
            if broke:
                break
        current = max(filter(joint, advanced), key=lambda a: a[:2], default=(0, 0, current))[2]
    finally:
        load(wf, base, current.assignment, guard=guard, lock=lock)
    front = [c for c, _ in non_dominated(seen, _objectives)]
    return _report(wf, base, current.assignment, _top(front), history, [], budget)


__all__ = [
    "ALTERNATIVES", "EFFORT_STEP", "FAST_TIERS", "LIVE_PRICE", "MAX_SLOWDOWN", "MIN_RECALL", "SWEEP", "TIER_LATTICE", "at_parity",
    "calibrate", "compress", "default_downshift", "distill_floor", "model_latency_ms", "projected_cost",
]  # fmt: skip
