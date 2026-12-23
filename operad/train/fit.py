"""`fit()`: dataset-level optimization of one live workflow (04-SOTA-DESIGN §2.2-2.4).

`mode="quality"` runs TBR-GEPA (below); `mode="pareto"` runs tier compression +
teacher-trace distillation (`operad.train.pareto`). Candidates are assignments over the
seed snapshot (see `operad.train.repair`), evaluated one at a time on `val`.

TBR-GEPA step: parent <- archive; stratified train minibatch (its RNG is seeded by `(seed, step)` and
visits the strata in a random order, so each step samples fresh strata, deterministically); blame failures
(`data_gap` ids are recorded, never edited for); bottleneck node v* = argmax summed severity over
node verdicts; merged pullback gradients for v*'s params -> concurrent `propose` with the failure
cluster + the hardest passing same-stratum anchors at v* (`bootstrap.hard_anchors`);
v*.examples <- demos mined from passing train runs; candidate = parent + edits; optional
module-level crossover of the two best archive members.

Multi-fidelity gate (B1): after the seed's val run, `val` splits once into a seed-deterministic
stratified `canary` and `val_rest`. The canary covers every stratum (`max(8, n_strata)` samples,
capped by `len(val)`), round-robin from the seed's worst stratum, so extra slots go to failing
strata. A candidate runs the canary first and is fast-rejected on any grounding-veto increase or
`canary_delta < -max(0.03, 1 / len(canary))` vs. best on the same ids (noise-aware: one flipped
sample is tolerated, judge-scored metrics move several pp per changed answer); survivors run
`val_rest`, and the gate sees the full val (canary + rest scores, paired on the champion's ids).

Train canary (opt-in, `train_canary=k`): before the val canary, a candidate runs `k` held-out train samples (outside
the step's minibatch; seeded by `(seed, step)`), round-robin over strata with the strata of the blamed failure cluster
last, so the slice spans >= 2 strata, not all of them the cluster's. It is rejected (`reason: "train_canary"`) on the
val canary's rule (grounding-veto increase or delta below `canary_floor(k)`) vs. `best` on the same ids: a rule fitted
to the failing topic must not cost other topics. `best`'s train outcomes are kept (minibatch runs of `best`, and a
promoted candidate's own slice), so only ids it has not run yet run again. A slice that cannot span 2 strata outside the
cluster skips the check (`skipped` event).

Selection is lenient in the loop, strict in the report. In the loop a grounding-veto increase
rejects, and a candidate becomes `best` when `mean > best.mean` and (`P(delta >= 0) >= 0.70` or
`mean_delta >= 0.005`): on a small val (n = 24..30) a clean +1/-0 step is only Yellow under the
strict test, and discarding it starves the search. `FitReport.val_verdict` is the strict B=2000
paired bootstrap of best vs. the seed on val (Green: mean_delta > 0, P(delta >= 0) >= 0.85); the
caller judges the final val and the locked holdout. The per-stratum non-dominated archive keeps
<= 6 members. `val_history` lists full-val means only.
"""

from __future__ import annotations

import copy
import random
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import zip_longest
from typing import Any, Literal

from dataclasses import replace
from pathlib import Path

from operad.eval import Sample, Scorecard, assert_disjoint
from operad.eval.evaluate import scorecard
from operad.eval.stats import Verdict, paired_bootstrap
from operad.eval.seam import EvalContext, EvalOutcome, Leaf, Workflow
from operad.optim.blamer import Blamer, passed
from operad.optim.bootstrap import BootstrapExampleMiner, hard_anchors
from operad.optim.gradient import TextualGradient
from operad.optim.backward import pullback
from operad.optim.rewrite import LeakageGuard, PinnedLock, Rewrite

from .repair import (Assignment, CriterionFn, OnEvent, blames, calibrated, cassette, grounding_vetoes, load, node_views,
                     proposals, scored, snapshot)  # fmt: skip

Parity = Literal["strict", "noisy"]  # pareto quality gate: deterministic vs. LLM-judged metric
ARCHIVE, CANARY = 6, 8
PROMOTE_P, PROMOTE_DELTA = 0.70, 0.005  # lenient in-loop promotion (module doc)


def canary_floor(n: int) -> float:
    """Fast-reject below this canary mean delta: one flipped sample (or 3 pp) is noise."""
    return -max(0.03, 1.0 / max(1, n))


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
    val_verdict: Verdict | None = None  # strict B=2000 paired bootstrap, best vs. seed on val (quality mode)


@dataclass
class Budget:
    """Fail-closed cap: an evaluation starts only if its cost, projected from the highest
    observed per-sample cost, fits, so the loop stops as soon as `spent > cap`. The cap is
    checked after each evaluation: the first (probe) evaluation is unprojected and the
    projection is an estimate, so overshoot is bounded by one evaluation's cost, not zero.
    `fit` skips even the probe when `cap <= 0`. Only live spend counts: each run is charged its cost
    minus `trace.replayed_cost_microusd` (cassette replays are $0). Helper-LLM (blamer, rewriter, and a
    criterion's `judge` leaf, e.g. `RubricJudgeLoss`) spend is counted the same way through `meter`, from each
    `WorkflowOutput`."""

    cap: int | None
    spent: int = 0
    unit: float = 0.0

    def affords(self, n: int) -> bool:
        return self.cap is None or self.spent + n * self.unit <= self.cap

    def charge(self, ctxs: Collection[EvalContext]) -> None:
        live = sum(c.cost_microusd - c.trace.replayed_cost_microusd for c in ctxs)
        self.spent += live
        self.unit = max(self.unit, live / max(1, len(ctxs)))

    def meter(self, leaf: Leaf | None) -> Leaf | None:
        if leaf is None:
            return None

        async def call(x: Any) -> Any:
            out = await leaf(x)
            replayed = getattr(getattr(out, "trace", None), "replayed_cost_microusd", 0)
            self.spent += (getattr(out, "cost_microusd", 0) or 0) - (replayed or 0)
            return out

        return call

    def metered(self, criterion: Any) -> Any:
        """A copy of `criterion` whose `judge` leaf (`RubricJudgeLoss`), and every member's
        (`CompositeCriterion.criteria`), is metered; other criteria are returned as is."""
        judge, members = getattr(criterion, "judge", None), getattr(criterion, "criteria", None)
        if judge is None and members is None:
            return criterion
        criterion = copy.copy(criterion)
        if judge is not None:
            criterion.judge = self.meter(judge)
        if members is not None:
            criterion.criteria = [self.metered(c) for c in members]
        return criterion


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


def _stratified(train: Sequence[Sample], k: int, rng: random.Random, rank: Mapping[str, float] | None = None) -> list[Sample]:
    """Round-robin over strata, lowest `rank` (e.g. seed score) first, then by name; no `rank`: a random order."""
    groups: dict[str, list[Sample]] = defaultdict(list)
    for s in train:
        groups[s.stratum].append(s)
    order = sorted(groups, key=lambda g: (rank.get(g, 0.0), g)) if rank is not None else rng.sample(sorted(groups), len(groups))
    shuffled = [rng.sample(groups[g], len(groups[g])) for g in order]
    return [s for row in zip_longest(*shuffled) for s in row if s is not None][:k]


def _held_out(train: Sequence[Sample], batch: Sequence[Sample], cluster: Collection[str], k: int,
              rng: random.Random) -> list[Sample]:  # fmt: skip
    """`k` train samples outside `batch`, round-robin over strata (random order, `cluster` strata last); [] unless they
    span >= 2 strata, not all in `cluster`."""
    ids = {s.id for s in batch}
    pool = [s for s in train if s.id not in ids]
    strata = rng.sample(sorted({s.stratum for s in pool}), len({s.stratum for s in pool}))
    order = sorted(strata, key=lambda g: g in cluster)  # stable: the random order within each side
    held = _stratified(pool, k, rng, {g: i for i, g in enumerate(order)})
    spanned = {s.stratum for s in held}
    return held if len(spanned) >= 2 and not spanned <= set(cluster) else []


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


def _report(wf: Workflow, base: Assignment, best: Assignment, front, history, gaps, budget: Budget,
            verdict: Verdict | None = None) -> FitReport:  # fmt: skip
    kinds = {p: q.kind for p, q in wf.named_parameters()}
    n_demos = sum(len(v) for p, v in best.items() if kinds[p] == "examples")
    diffs = [Rewrite(p, base[p], v) for p, v in best.items()]
    return FitReport(wf, front, history, diffs, n_demos, gaps, budget.spent, verdict)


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
    downshift: Callable[[str, Any], list[Any]] | None = None,
    parity: Parity = "strict",
    pass_threshold: float | None = None,
    cassette_path: str | Path | None = None,
    on_event: OnEvent | None = None,
    concurrency: int = 8,
    train_canary: int = 0,
) -> FitReport:
    """`blamer`/`rewriter` drive quality mode (no `rewriter`: example mining only); `downshift` and `parity`
    are pareto-only (default `operad.train.pareto.default_downshift`; `parity="noisy"` for LLM-judged
    metrics, `"strict"` for deterministic ones: see `operad.train.pareto.at_parity`). `pass_threshold` resolves
    as in `repair.calibrated`; `cassette_path` / `on_event` as documented in `operad.train.repair`;
    `concurrency` bounds every workflow evaluation (`evaluate`'s semaphore) and blame batch (`repair.blames`);
    `train_canary` (quality mode; 0: off) is the held-out-train slice size (module doc)."""
    emit = on_event or (lambda _: None)
    with cassette(cassette_path):
        rep = await _fit(wf, list(train), list(val), criterion, mode, steps, calibrated(blamer or Blamer(), criterion, pass_threshold),
                         rewriter, minibatch, seed, max_cost_microusd, downshift, parity, emit, concurrency, train_canary)  # fmt: skip
    emit({"type": "done", "val_history": rep.val_history, "spent_microusd": rep.spent_microusd,
          "diffs": [d.path for d in rep.diffs]})  # fmt: skip
    return rep


async def _fit(wf, train, val, criterion, mode, steps, blamer, rewriter, minibatch, seed, cap, downshift, parity, emit,
               concurrency, train_canary) -> FitReport:  # fmt: skip
    assert_disjoint(train=[s.id for s in train], val=[s.id for s in val])
    guard, lock, budget = LeakageGuard.from_samples(train), PinnedLock.capture(wf), Budget(cap)
    if cap is not None and cap <= 0:  # nothing affordable: not even the seed eval
        return FitReport(wf, [], [], [], 0, [], 0)
    blamer, rewriter, bar = replace(blamer, llm=budget.meter(blamer.llm)), budget.meter(rewriter), blamer.pass_threshold
    criterion = budget.metered(criterion)
    if mode == "pareto":
        from .pareto import compress  # lazy: pareto imports this module

        return await compress(
            wf, train, val, criterion, steps=steps, seed=seed, guard=guard, lock=lock, budget=budget,
            downshift=downshift, parity=parity, blamer=blamer, emit=emit, concurrency=concurrency,
        )  # fmt: skip
    rng, base, params, ids = random.Random(seed), snapshot(wf), dict(wf.named_parameters()), {s.id for s in train}

    async def run(samples: Sequence[Sample], baseline: Scorecard | None = None):
        sc, ctxs = await scored(wf, samples, criterion, baseline=baseline, seed=seed, concurrency=concurrency)
        budget.charge(ctxs.values())
        return sc, ctxs

    seed_sc = (await run(val))[0]
    k = min(len(val), max(CANARY, len({s.stratum for s in val})))
    canary = _stratified(val, k, random.Random(seed), seed_sc.per_stratum)
    cids = {s.id for s in canary}
    rest = [s for s in val if s.id not in cids]

    async def gate(champ: Scorecard) -> Scorecard | None:
        """Canary first; the full-val scorecard (canary + rest) for survivors, else None."""
        c_sc, c_ctxs = await run(canary, baseline=champ)
        delta = c_sc.vs_baseline.mean_delta
        emit({"type": "candidate", "stage": "canary", "mean": c_sc.mean, "delta": delta})
        if grounding_vetoes(c_sc) > grounding_vetoes(champ, cids) or delta < canary_floor(len(canary)) or not budget.affords(len(rest)):
            emit({"type": "rejected", "stage": "canary", "delta": delta})
            return None
        r_sc, r_ctxs = await run(rest)
        ctxs, outs = {**c_ctxs, **r_ctxs}, {**c_sc.outcomes, **r_sc.outcomes}
        return scorecard(val, [(ctxs.get(s.id), outs[s.id]) for s in val], baseline=champ, seed=seed)

    best_train: dict[str, EvalOutcome] = {}  # `best`'s outcomes on train ids: the train canary's reference

    async def train_gate(applied: Assignment, held: list[Sample]) -> Scorecard | None:
        """`applied` (loaded) on `held` vs. `best` on the same ids; its scorecard, else None (rejected)."""
        if miss := [s for s in held if s.id not in best_train]:
            load(wf, base, best.assignment, guard=guard, lock=lock)
            best_train.update((await run(miss))[0].outcomes)
            load(wf, base, applied, guard=guard, lock=lock)
        ref = scorecard(held, [(None, best_train[s.id]) for s in held], seed=seed)
        sc = (await run(held, baseline=ref))[0]
        delta = sc.vs_baseline.mean_delta
        emit({"type": "candidate", "stage": "train", "mean": sc.mean, "delta": delta, "strata": len({s.stratum for s in held})})
        if grounding_vetoes(sc) > grounding_vetoes(ref) or delta < canary_floor(len(held)):
            emit({"type": "rejected", "stage": "train", "reason": "train_canary", "delta": delta})
            return None
        return sc

    best = ParetoCandidate({}, seed_sc)
    archive, history, tried, gaps, wins = [best], [best.scorecard.mean], [{}], [], {}
    try:  # exceptions propagate, but the live workflow always ends on `best`
        for step in range(steps):
            if not budget.affords(minibatch + len(val)):
                break
            parent = rng.choice(archive)
            load(wf, base, parent.assignment, guard=guard, lock=lock)
            batch = _stratified(train, minibatch, random.Random(f"{seed}:{step}"))
            sc, ctxs = await run(batch)
            if parent.assignment == best.assignment:
                best_train.update(sc.outcomes)
            runs = [(s, ctxs[s.id].trace, sc.outcomes[s.id]) for s in batch if s.id in ctxs]
            wins.update({r[0].id: r for r in runs if passed(r[2], bar)})
            failing = [r for r in runs if not passed(r[2], bar)]
            verdicts = await blames(blamer, [(ctxs[s.id], o) for s, _, o in failing], concurrency=concurrency, on_event=emit)
            gaps += [s.id for (s, _, _), v in zip(failing, verdicts) if v.kind == "data_gap" and s.id not in gaps]
            impact: Counter[str] = Counter()
            for v in verdicts:
                for t in v.target_paths if v.kind == "node" else ():
                    impact[t] += v.severity
            if not impact:
                continue
            node = max(impact, key=impact.__getitem__)
            hit = [(r, v) for r, v in zip(failing, verdicts) if v.kind == "node" and node in v.target_paths]
            emit({"type": "blame", "node": node, "failing": len(failing), "blamed": len(hit), "data_gaps": len(gaps)})
            anchors = hard_anchors(node, [r for r in runs if passed(r[2], bar)], [r for r, _ in hit])
            failures = [{**x, "critique": v.targeted_critiques.get(node, "")} for (s, _, _), v in hit for x in node_views(ctxs[s.id], node)]
            grads = _merge(pullback(v, t, params) for (_, t, _), v in hit) if rewriter is not None else {}
            edits = await proposals(rewriter, params, grads, failures=lambda _: failures, anchors=anchors, on_event=emit)
            ex = f"{node}.examples" if node else "examples"
            if ex in params and params[ex].requires_grad and (
                demos := BootstrapExampleMiner(pass_threshold=bar).mine(node, wins.values(), train_ids=ids)
            ):
                edits[ex] = demos
            for path in edits:
                emit({"type": "proposal", "path": path})
            cluster = {s.stratum for (s, _, _), _ in hit}
            held = _held_out(train, batch, cluster, train_canary, random.Random(f"{seed}:{step}:train")) if train_canary else []
            cands = [{**parent.assignment, **edits}]
            if len(archive) >= 2:
                cands.append(crossover(archive[0].assignment, archive[1].assignment))
            for cand in cands:
                applied = load(wf, base, cand, guard=guard, lock=lock, on_event=emit)  # drops leaking edits
                if applied in tried or not budget.affords(len(canary)):
                    continue
                tried.append(applied)
                t_sc = None
                if train_canary and not held:
                    emit({"type": "skipped", "stage": "train", "reason": "train_canary_strata"})
                elif held and (not budget.affords(2 * len(held) + len(canary)) or (t_sc := await train_gate(applied, held)) is None):
                    continue
                if (sc := await gate(best.scorecard)) is None:
                    continue
                history.append(sc.mean)
                emit({"type": "candidate", "stage": "val", "mean": sc.mean, "verdict": sc.verdict})
                if grounding_vetoes(sc) > grounding_vetoes(best.scorecard):
                    emit({"type": "rejected", "stage": "val", "reason": "grounding_veto"})
                    continue
                new, b = ParetoCandidate(applied, sc), sc.vs_baseline
                if sc.mean > best.scorecard.mean and (b.p_ge_zero >= PROMOTE_P or b.mean_delta >= PROMOTE_DELTA):
                    best = new
                    best_train.clear()
                    best_train.update(t_sc.outcomes if t_sc is not None else {})
                    emit({"type": "promoted", "mean": sc.mean, "verdict": sc.verdict, "paths": sorted(applied)})
                archive = _archive([*archive, new], best)
    finally:
        load(wf, base, best.assignment, guard=guard, lock=lock)
    verdict = paired_bootstrap(best.scorecard.scores, seed_sc.scores, seed=seed).verdict if best.assignment else None
    return _report(wf, base, best.assignment, archive, history, gaps, budget, verdict)


__all__ = ["Budget", "FitReport", "ParetoCandidate", "crossover", "fit", "non_dominated"]
