"""`fit()`: dataset-level optimization of one live workflow (04-SOTA-DESIGN §2.2-2.4).

`mode="quality"` runs TBR-GEPA (below); `mode="pareto"` runs tier compression +
teacher-trace distillation (`operad.train.pareto`). Candidates are assignments over the
seed snapshot (see `operad.train.repair`), evaluated one at a time on `val`.

TBR-GEPA step: parent <- archive; stratified train minibatch; blame failures (`data_gap`
ids are recorded, never edited for); bottleneck node v* = argmax summed severity over
node verdicts; merged pullback gradients for v*'s params -> `propose` with the failure
cluster + <= 3 passing same-stratum anchors at v*; v*.examples <- demos mined from passing
train runs; candidate = parent + edits; optional module-level crossover of the two best
archive members. Each candidate is gated on `val`: a grounding-veto increase vs. best
rejects it outright; Green paired bootstrap (B=2000: mean_delta > 0, P(delta >= 0) >= 0.85)
promotes it to best; the per-stratum non-dominated archive keeps <= 6 members.
"""

from __future__ import annotations

import asyncio
import random
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from itertools import zip_longest
from typing import Any, Literal

from operad.eval import Sample, Scorecard, assert_disjoint
from operad.eval.seam import Leaf, Workflow
from operad.optim.blamer import Blamer, passed
from operad.optim.bootstrap import BootstrapExampleMiner
from operad.optim.gradient import TextualGradient
from operad.optim.pullback import pullback
from operad.optim.rewrite import LeakageGuard, PinnedLock, Rewrite, RewriteRejected, propose

from .repair import Assignment, CriterionFn, grounding_vetoes, load, node_views, scored, snapshot

ARCHIVE = 6


@dataclass(frozen=True)
class ParetoCandidate:
    assignment: Assignment  # param path -> value over the seed workflow
    scorecard: Scorecard  # on val


@dataclass(frozen=True)
class FitReport:
    best_workflow: Workflow  # the input workflow, left with the best assignment applied
    pareto_front: list[ParetoCandidate]
    val_history: list[float]  # val mean of every evaluated candidate, seed first
    diffs: list[Rewrite]  # seed -> best
    bootstrapped_examples_count: int
    data_gaps: list[str]  # train ids blamed as `data_gap`
    spent_microusd: int


@dataclass
class Budget:
    """Fail-closed cap: an evaluation starts only if its cost, projected from the highest
    observed per-sample cost, fits, so the loop stops as soon as `spent > cap`. The cap is
    checked after each evaluation: the first (probe) evaluation is unprojected and the
    projection is an estimate, so overshoot is bounded by one evaluation's cost, not zero.
    `fit` skips even the probe when `cap <= 0`. Helper-LLM (blamer, rewriter) spend is not
    visible through `Leaf` outputs and is not counted."""

    cap: int | None
    spent: int = 0
    unit: float = 0.0

    def affords(self, n: int) -> bool:
        return self.cap is None or self.spent + n * self.unit <= self.cap

    def charge(self, sc: Scorecard) -> None:
        self.spent += sc.cost_microusd_total
        self.unit = max(self.unit, sc.cost_microusd_total / max(1, sc.n))


def non_dominated[T](cands: Sequence[T], key: Callable[[T], tuple[float, ...]]) -> list[T]:
    """Members no other member weakly beats on every objective (all maximized)."""
    ks = [key(c) for c in cands]
    return [c for c, k in zip(cands, ks) if not any(o != k and all(a >= b for a, b in zip(o, k)) for o in ks)]


def _node(path: str) -> str:
    return path.rpartition(".")[0]


def crossover(a: Assignment, b: Assignment) -> Assignment:
    """Module-level merge: every node `a` edited, plus the nodes only `b` edited (A.planner + B.extractor)."""
    mine = {_node(p) for p in a}
    return {**{p: v for p, v in b.items() if _node(p) not in mine}, **a}


def _top(front: list[ParetoCandidate], keep: ParetoCandidate | None = None) -> list[ParetoCandidate]:
    """Best `ARCHIVE` by val mean, always retaining `keep`."""
    top = sorted(front, key=lambda c: -c.scorecard.mean)[:ARCHIVE]
    return top if keep is None or keep in top else [*top[: ARCHIVE - 1], keep]


def _archive(cands: list[ParetoCandidate], best: ParetoCandidate) -> list[ParetoCandidate]:
    strata = sorted({k for c in cands for k in c.scorecard.per_stratum})
    front = non_dominated(cands, lambda c: tuple(c.scorecard.per_stratum.get(k, 0.0) for k in strata))
    return _top(front, best)


def _stratified(train: Sequence[Sample], k: int, rng: random.Random) -> list[Sample]:
    groups: dict[str, list[Sample]] = defaultdict(list)
    for s in train:
        groups[s.stratum].append(s)
    shuffled = [rng.sample(g, len(g)) for _, g in sorted(groups.items())]
    return [s for row in zip_longest(*shuffled) for s in row if s is not None][:k]


def _merge(grads: Iterable[dict[str, TextualGradient]]) -> dict[str, TextualGradient]:
    by: dict[str, list[TextualGradient]] = defaultdict(list)
    for g in grads:
        for p, t in g.items():
            by[p].append(t)
    return {
        p: TextualGradient(
            message="\n".join(dict.fromkeys(t.message for t in ts)),
            severity=max(t.severity for t in ts),
            target_paths=ts[0].target_paths,
        )
        for p, ts in by.items()
    }


def _report(wf: Workflow, base: Assignment, best: Assignment, front, history, gaps, budget: Budget) -> FitReport:
    kinds = {p: q.kind for p, q in wf.named_parameters()}
    n_demos = sum(len(v) for p, v in best.items() if kinds[p] == "examples")
    diffs = [Rewrite(p, base[p], v) for p, v in best.items()]
    return FitReport(wf, front, history, diffs, n_demos, gaps, budget.spent)


async def fit(
    wf: Workflow,
    train: Iterable[Sample],
    val: Iterable[Sample],
    criterion: CriterionFn,
    *,
    mode: Literal["quality", "pareto"] = "quality",
    steps: int,
    blamer: Blamer | None = None,
    rewriter: Leaf | None = None,
    minibatch: int = 8,
    seed: int = 0,
    max_cost_microusd: int | None = None,
    downshift: Callable[[str, Any], Any | None] | None = None,
) -> FitReport:
    """`blamer`/`rewriter` drive quality mode (no `rewriter`: example mining only); `downshift`
    is pareto-only (default `operad.train.pareto.default_downshift`)."""
    train, val = list(train), list(val)
    assert_disjoint(train=[s.id for s in train], val=[s.id for s in val])
    guard, lock, budget = LeakageGuard.from_samples(train), PinnedLock.capture(wf), Budget(max_cost_microusd)
    if max_cost_microusd is not None and max_cost_microusd <= 0:  # nothing affordable: not even the seed eval
        return FitReport(wf, [], [], [], 0, [], 0)
    if mode == "pareto":
        from .pareto import compress  # lazy: pareto imports this module

        return await compress(
            wf, train, val, criterion, steps=steps, seed=seed, guard=guard, lock=lock, budget=budget,
            downshift=downshift,
        )  # fmt: skip
    blamer = blamer or Blamer()
    rng, base, params, ids = random.Random(seed), snapshot(wf), dict(wf.named_parameters()), {s.id for s in train}

    async def run(samples: Sequence[Sample], baseline: Scorecard | None = None):
        sc, ctxs = await scored(wf, samples, criterion, baseline=baseline, seed=seed)
        budget.charge(sc)
        return sc, ctxs

    best = ParetoCandidate({}, (await run(val))[0])
    archive, history, tried, gaps, wins = [best], [best.scorecard.mean], [{}], [], {}
    try:  # exceptions propagate, but the live workflow always ends on `best`
        for _ in range(steps):
            if not budget.affords(minibatch + len(val)):
                break
            parent = rng.choice(archive)
            load(wf, base, parent.assignment, guard=guard, lock=lock)
            batch = _stratified(train, minibatch, rng)
            sc, ctxs = await run(batch)
            runs = [(s, ctxs[s.id], sc.outcomes[s.id]) for s in batch if s.id in ctxs]
            wins.update({s.id: (s, c.trace, o) for s, c, o in runs if passed(o)})
            failing = [(s, c, o) for s, c, o in runs if not passed(o)]
            verdicts = await asyncio.gather(*(blamer.blame(c, o) for _, c, o in failing))
            gaps += [s.id for (s, _, _), v in zip(failing, verdicts) if v.kind == "data_gap" and s.id not in gaps]
            impact: Counter[str] = Counter()
            for v in verdicts:
                for t in v.target_paths if v.kind == "node" else ():
                    impact[t] += v.severity
            if not impact:
                continue
            node = max(impact, key=impact.__getitem__)
            hit = [(s, c, v) for (s, c, _), v in zip(failing, verdicts) if v.kind == "node" and node in v.target_paths]
            strata = {s.stratum for s, _, _ in hit}
            anchors = [x for s, c, o in runs if passed(o) and s.stratum in strata for x in node_views(c, node)][:3]
            notes = [(c, v.targeted_critiques.get(node, "")) for _, c, v in hit]
            failures = [{**x, "critique": note} for c, note in notes for x in node_views(c, node)]
            edits: Assignment = {}
            grads = _merge(pullback(v, c.trace, params) for _, c, v in hit) if rewriter is not None else {}
            for path, grad in grads.items():
                try:
                    edits[path] = await propose(rewriter, params[path], grad, failures=failures, anchors=anchors, path=path)
                except RewriteRejected:  # non-textual kind
                    continue
            ex = f"{node}.examples" if node else "examples"
            if ex in params and params[ex].requires_grad and (
                demos := BootstrapExampleMiner().mine(node, wins.values(), train_ids=ids)
            ):
                edits[ex] = demos
            cands = [{**parent.assignment, **edits}]
            if len(archive) >= 2:
                cands.append(crossover(archive[0].assignment, archive[1].assignment))
            for cand in cands:
                applied = load(wf, base, cand, guard=guard, lock=lock)  # drops leaking edits
                if applied in tried or not budget.affords(len(val)):
                    continue
                tried.append(applied)
                sc, _ = await run(val, baseline=best.scorecard)
                history.append(sc.mean)
                if grounding_vetoes(sc) > grounding_vetoes(best.scorecard):
                    continue
                new = ParetoCandidate(applied, sc)
                best = new if sc.verdict == "Green" else best
                archive = _archive([*archive, new], best)
    finally:
        load(wf, base, best.assignment, guard=guard, lock=lock)
    return _report(wf, base, best.assignment, archive, history, gaps, budget)


__all__ = ["Budget", "FitReport", "ParetoCandidate", "crossover", "fit", "non_dominated"]
