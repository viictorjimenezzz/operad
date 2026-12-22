"""`fit(mode="pareto")`: tier compression + teacher-trace distillation (04-SOTA-DESIGN §2.3).

Greedy loop: rank nodes by summed `cost_microusd` (then `latency_ms`) over the current
candidate's val traces; downshift the top node's `.config` one step via `downshift`;
gate vs. the teacher (seed) for quality and vs. the current candidate for cost:
`mean_delta >= -0.010 and cost_cut >= 0.15` and no grounding-veto increase. A failing dip
down to -4 pp with enough cost cut gets one distillation retry: <= 3 demos for that node
mined from the teacher's passing train traces into `{node}.examples`, then re-gated. A
rejected node is not tried again. `pareto_front` is the non-dominated set over
(quality up, mean cost down, p95 latency down) of every non-vetoed candidate evaluated.
"""

from __future__ import annotations

from collections import Counter
from math import inf, isnan
from collections.abc import Callable, Sequence
from typing import Any

from operad.core.config import resolve_model
from operad.eval import EvalContext, Sample, Scorecard
from operad.eval.seam import Workflow
from operad.optim.bootstrap import BootstrapExampleMiner
from operad.optim.rewrite import LeakageGuard, PinnedLock

from .fit import Budget, FitReport, ParetoCandidate, _report, _top, non_dominated
from .repair import Assignment, CriterionFn, grounding_vetoes, load, scored, snapshot

TIER_LATTICE = ("gpt-6.1-sol", "gpt-6.1-terra", "gpt-6-luna", "s1-decision")
MAX_QUALITY_DROP, MIN_COST_CUT, DISTILL_FLOOR = 0.010, 0.15, 0.040


def default_downshift(node: str, config: Any) -> Any | None:
    """One step down `TIER_LATTICE` via `config.model_copy(update={"model": ...})`.

    Resolves engine aliases (e.g. `frontier` -> `gpt-6.1-sol`, `balanced` -> `gpt-6-luna`).
    `s1-decision` uses `/v1/decisions` (`DecisionAgent`), so generative `Agent` leaves stop at
    `gpt-6-luna` unless a node-aware `downshift` is injected.
    """
    raw = getattr(config, "model", None)
    if not raw:
        return None
    model = resolve_model(raw)
    if model not in TIER_LATTICE[:-1]:
        return None
    nxt = TIER_LATTICE[TIER_LATTICE.index(model) + 1]
    if nxt == TIER_LATTICE[-1] and not node.endswith("selector"):
        return None
    return config.model_copy(update={"model": nxt})


def _by_cost(ctxs: dict[str, EvalContext]) -> list[str]:
    cost: Counter[str] = Counter()
    lat: Counter[str] = Counter()
    for c in ctxs.values():
        for f in c.trace.frames:
            cost[f.node_path] += f.cost_microusd
            lat[f.node_path] += f.latency_ms
    return sorted(cost, key=lambda n: (-cost[n], -lat[n]))


def _objectives(c: ParetoCandidate) -> tuple[float, float, float]:
    """All maximized; NaN (e.g. every run errored) maps to the worst value, never undominatable."""
    sc = c.scorecard
    return tuple(-inf if isnan(v) else v for v in (sc.mean, -sc.cost_microusd_mean, -sc.latency_p95_ms))  # type: ignore[return-value]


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
    downshift: Callable[[str, Any], Any | None] | None = None,
) -> FitReport:
    downshift = downshift or default_downshift
    base, params, ids = snapshot(wf), dict(wf.named_parameters()), {s.id for s in train}

    async def run(assign: Assignment, samples: Sequence[Sample], baseline: Scorecard | None = None):
        applied = load(wf, base, assign, guard=guard, lock=lock)
        sc, ctxs = await scored(wf, samples, criterion, baseline=baseline, seed=seed)
        budget.charge(sc)
        return ParetoCandidate(applied, sc), ctxs

    teacher, ctxs = await run({}, val)
    current, seen, history, blocked, teacher_runs = teacher, [teacher], [teacher.scorecard.mean], set(), None

    def gate(c: ParetoCandidate) -> tuple[float, float, bool]:
        sc, cur = c.scorecard, current.scorecard.cost_microusd_mean
        cut = 1 - sc.cost_microusd_mean / cur if cur else 0.0
        return sc.vs_baseline.mean_delta, cut, grounding_vetoes(sc) > grounding_vetoes(teacher.scorecard)

    try:  # exceptions propagate, but the live workflow always ends on `current`
        for _ in range(steps):
            live = {**base, **current.assignment}
            moves = [
                (n, downshift(n, live[p]))
                for n in _by_cost(ctxs)
                if (p := f"{n}.config" if n else "config") in params
            ]
            node, cfg = next(((n, c) for n, c in moves if c is not None and n not in blocked), (None, None))
            if node is None or not budget.affords(len(val)):
                break
            cfg_path = f"{node}.config" if node else "config"
            cand, cand_ctxs = await run({**current.assignment, cfg_path: cfg}, val, teacher.scorecard)
            delta, cut, vetoed = gate(cand)
            seen += [cand] if not vetoed else []
            history.append(cand.scorecard.mean)
            ex = f"{node}.examples" if node else "examples"
            if not vetoed and cut >= MIN_COST_CUT and -DISTILL_FLOOR <= delta < -MAX_QUALITY_DROP and ex in params:
                if teacher_runs is None and budget.affords(len(train) + len(val)):
                    t, tctx = await run({}, train)
                    teacher_runs = [(s, tctx[s.id].trace, t.scorecard.outcomes[s.id]) for s in train if s.id in tctx]
                demos = BootstrapExampleMiner().mine(node, teacher_runs or [], train_ids=ids)
                if demos and budget.affords(len(val)):
                    cand, cand_ctxs = await run({**cand.assignment, ex: demos}, val, teacher.scorecard)
                    delta, cut, vetoed = gate(cand)
                    seen += [cand] if not vetoed else []
                    history.append(cand.scorecard.mean)
            if not vetoed and delta >= -MAX_QUALITY_DROP and cut >= MIN_COST_CUT:
                current, ctxs = cand, cand_ctxs
            else:
                blocked.add(node)
    finally:
        load(wf, base, current.assignment, guard=guard, lock=lock)
    return _report(wf, base, current.assignment, _top(non_dominated(seen, _objectives)), history, [], budget)


__all__ = ["TIER_LATTICE", "compress", "default_downshift"]
