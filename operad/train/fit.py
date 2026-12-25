"""`fit()`: dataset-level optimization of one live workflow (04-SOTA-DESIGN §2.2-2.4).

`mode="quality"` runs TBR-GEPA (below); `mode="pareto"` runs `operad.train.pareto`. Candidates are assignments over
the seed snapshot (see `operad.train.repair`), evaluated one at a time. A `val` of >= `SPLIT_MIN` samples splits once
(`_split`) into `val_dev` (every in-loop selection) and `val_confirm` (only the final check); else all is `val_dev`.

Step: parent <- archive; blame the failures of a stratified train minibatch seeded by `(seed, step)` (`data_gap` ids
are recorded, never edited for). Node verdicts accumulate per `(node, failure_tag)` cluster by train id (a later pass
drops the id); the ripe cluster (>= `MIN_BLAMED` ids, highest summed severity) yields one-axis candidates: its merged
gradient on one param (`_axis`) with anchors and contrasts from the cumulative bank of passing train runs, the node's
mined demos, and a crossover of the two best archive members. Anchors and demos never come from the step's held-out
train ids. A cluster is consumed once it yields a text edit.

Gates, cheapest first (`paired` deltas drop ids where either run hit an upstream outage): the train canary
(`train_gate`: `train_canary` held-out train samples plus the cluster's failures), the val canary (`gate`: a
stratified slice of `val_dev`, worst seed stratum first, floor `canary_floor`), then full `val_dev`, where promotion
needs `supported`; a grounding-veto increase rejects at every gate. The final `best` must again be `supported` vs.
the seed on `val_confirm` (or the full `val`), else `fit` abstains back to the seed; every in-loop budget check
reserves those runs. Rationale, rejection reasons and event shapes: `operad/train/README.md`.
"""

from __future__ import annotations

import copy
import random
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import zip_longest
from pathlib import Path
from typing import Any, Literal

from operad.eval import Sample, Scorecard, assert_disjoint
from operad.eval.evaluate import scorecard
from operad.eval.seam import EvalContext, EvalOutcome, Leaf, Workflow, as_text
from operad.eval.stats import Bootstrap, Verdict, paired_bootstrap, quantile
from operad.optim.backward import pullback, step_up_config
from operad.optim.blamer import Blamer, _external, passed
from operad.optim.bootstrap import BootstrapExampleMiner, hard_anchors, node_views
from operad.optim.gradient import TextualGradient
from operad.optim.rewrite import GROWTH, LeakageGuard, PinnedLock, Rewrite

from .repair import (Assignment, CriterionFn, OnEvent, blames, calibrated, cassette, grounding_vetoes, load, proposals,
                     scored, select_axis, snapshot)  # fmt: skip

Parity = Literal["strict", "noisy"]  # pareto quality gate: deterministic vs. LLM-judged metric
Runs = dict[str, tuple[EvalContext | None, EvalOutcome]]
ARCHIVE, CANARY, MIN_BLAMED, CLUSTER_RETRIES = 6, 8, 2, 3
SPLIT_MIN, DEV_FRAC = 50, 0.6  # val_dev / val_confirm split (module doc)


def canary_floor(n: int) -> float:
    """Fast-reject below this val canary mean delta: one flipped sample (or 3 pp) is noise."""
    return -max(0.03, 1.0 / max(1, n))


def supported(b: Bootstrap) -> bool:
    """Promotion and the final check, at every n: P(delta >= 0) >= 0.90 and ci_low > 0 (never a bare mean bump)."""
    return b.p_ge_zero >= 0.90 and b.ci_low > 0


def paired(a: Scorecard, b: Scorecard, seed: int = 0) -> Bootstrap:
    """`a - b` on `b`'s rated ids that `a` ran (unrated in `a`: 0.0, as `Scorecard.vs_baseline`); an id where either
    run raised an upstream outage is unpaired (dropped), not a 0.0."""
    out = {i for sc in (a, b) for i, o in sc.outcomes.items() if "error" in o.tags and _external(o.gradient.message)}
    mine = {i: a.scores.get(i, 0.0) for i in b.scores if i in a.outcomes and i not in out}
    return paired_bootstrap(mine, {i: b.scores[i] for i in mine}, seed=seed)


def _answer_len(ctx: EvalContext | None) -> int | None:
    return None if ctx is None or ctx.error is not None else len(as_text(ctx.predicted))


def inflated(cand: Mapping[str, EvalContext | None], ref: Mapping[str, EvalContext | None]) -> bool:
    """Mean answer length (chars of `ctx.predicted`) over the ids both runs answered grew > 20%."""
    lens = [(_answer_len(c), _answer_len(ref.get(i))) for i, c in cand.items()]
    lens = [(x, y) for x, y in lens if x is not None and y is not None]
    return bool(lens) and sum(x for x, _ in lens) > GROWTH * sum(y for _, y in lens)


@dataclass(frozen=True)
class ParetoCandidate:
    assignment: Assignment  # param path -> value over the seed workflow
    scorecard: Scorecard  # on val_dev (quality) / val (pareto); `vs_baseline`: vs. the champion it was gated against


@dataclass(frozen=True)
class FitReport:
    best_workflow: Workflow  # the input workflow, left with the best assignment applied
    pareto_front: list[ParetoCandidate]
    val_history: list[float]  # val_dev mean of every fully evaluated candidate, seed first
    diffs: list[Rewrite]  # seed -> best; [] on abstention
    bootstrapped_examples_count: int
    data_gaps: list[str]  # train ids blamed as `data_gap`
    spent_microusd: int
    val_verdict: Verdict | None = None  # final best vs. seed on val_confirm (or full val); None: nothing promoted
    abstained: bool = False  # a promoted best failed the final check: reverted to the seed
    abstain_reason: str | None = None  # e.g. "val_confirm: Yellow", "val: Green" (P < 0.90 or ci_low <= 0), "val_confirm: budget"


@dataclass
class Budget:
    """Fail-closed cap: an evaluation starts only if its cost, projected from the highest observed per-sample cost,
    fits; overshoot is bounded by one evaluation (the first is unprojected). Only live spend counts: a run's cost minus
    `trace.replayed_cost_microusd`. Helper-LLM spend (blamer, rewriter, a criterion's `judge` leaf) counts through
    `meter`; judge spend (`per_run`) also counts toward the next `charge`'s per-sample `unit`."""

    cap: int | None
    spent: int = 0
    unit: float = 0.0
    judged: int = 0  # `per_run` (judge) spend since the last `charge`
    judge_unit: float = 0.0  # highest per-sample `per_run` (judge) spend of one `charge`

    def affords(self, n: int, unit: float | None = None) -> bool:
        """`unit`: the projected cost per sample (default `self.unit`, the highest observed one)."""
        return self.cap is None or self.spent + n * (self.unit if unit is None else unit) <= self.cap

    def charge(self, ctxs: Collection[EvalContext]) -> None:
        live = sum(c.cost_microusd - c.trace.replayed_cost_microusd for c in ctxs)
        self.spent += live
        self.unit = max(self.unit, (live + self.judged) / max(1, len(ctxs)))
        self.judge_unit = max(self.judge_unit, self.judged / max(1, len(ctxs)))
        self.judged = 0

    def meter(self, leaf: Leaf | None, *, per_run: bool = False) -> Leaf | None:
        if leaf is None:
            return None

        async def call(x: Any) -> Any:
            out = await leaf(x)
            replayed = getattr(getattr(out, "trace", None), "replayed_cost_microusd", 0)
            live = (getattr(out, "cost_microusd", 0) or 0) - (replayed or 0)
            self.spent += live
            self.judged += live if per_run else 0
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
            criterion.judge = self.meter(judge, per_run=True)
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


def _split(val: Sequence[Sample], rng: random.Random) -> tuple[list[Sample], list[Sample]]:
    """`(val_dev, val_confirm)`: `DEV_FRAC` of each stratum (seeded shuffle) to dev, once `len(val) >= SPLIT_MIN`."""
    if len(val) < SPLIT_MIN:
        return list(val), []
    groups: dict[str, list[Sample]] = defaultdict(list)
    for s in val:
        groups[s.stratum].append(s)
    dev = {s.id for g in sorted(groups) for s in rng.sample(groups[g], len(groups[g]))[: round(DEV_FRAC * len(groups[g]))]}
    return [s for s in val if s.id in dev], [s for s in val if s.id not in dev]


def _held_out(train: Sequence[Sample], skip: Collection[str], cluster: Collection[str], k: int,
              rng: random.Random) -> list[Sample]:  # fmt: skip
    """`k` train samples outside `skip` ids, round-robin over strata (random order, `cluster` strata last)."""
    pool = [s for s in train if s.id not in skip]
    strata = rng.sample(sorted({s.stratum for s in pool}), len({s.stratum for s in pool}))
    order = sorted(strata, key=lambda g: g in cluster)  # stable: the random order within each side
    return _stratified(pool, k, rng, {g: i for i, g in enumerate(order)})


def _active_batch(
    train: Sequence[Sample], k: int, rng: random.Random, seen: set[str], failed: set[str]
) -> list[Sample]:
    """Stratified minibatch reserving up to 50% of slots for previously-failing or unseen train IDs."""
    if not seen or len(train) <= k:
        return _stratified(train, k, rng)
    priority = [s for s in train if s.id in failed or s.id not in seen]
    if not priority:
        return _stratified(train, k, rng)
    head = _stratified(priority, min(len(priority), k // 2), rng)
    hids = {s.id for s in head}
    return head + _stratified([s for s in train if s.id not in hids], k - len(head), rng)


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


def _runs(sc: Scorecard, ctxs: Mapping[str, EvalContext]) -> Runs:
    return {i: (ctxs.get(i), o) for i, o in sc.outcomes.items()}


def _report(wf: Workflow, base: Assignment, best: Assignment, front, history, gaps, budget: Budget,
            verdict: Verdict | None = None, abstain: str | None = None) -> FitReport:  # fmt: skip
    kinds = {p: q.kind for p, q in wf.named_parameters()}
    n_demos = sum(len(v) for p, v in best.items() if kinds[p] == "examples")
    diffs = [Rewrite(p, base[p], v) for p, v in best.items()]
    return FitReport(wf, front, history, diffs, n_demos, gaps, budget.spent, verdict, abstain is not None, abstain)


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
    train_canary: int = 12,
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
                         rewriter, minibatch, seed, max_cost_microusd, downshift, parity, emit, concurrency, train_canary,
                         pass_threshold is None)  # fmt: skip
    emit({"type": "done", "val_history": rep.val_history, "spent_microusd": rep.spent_microusd,
          "diffs": [d.path for d in rep.diffs], "abstained": rep.abstained})  # fmt: skip
    return rep


async def _fit(wf, train, val, criterion, mode, steps, blamer, rewriter, minibatch, seed, cap, downshift, parity, emit,
               concurrency, train_canary, auto_bar) -> FitReport:  # fmt: skip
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
            downshift=downshift, parity=parity, blamer=blamer, rewriter=rewriter, emit=emit, concurrency=concurrency,
        )  # fmt: skip
    rng, base, params, ids = random.Random(seed), snapshot(wf), dict(wf.named_parameters()), {s.id for s in train}

    async def run(samples: Sequence[Sample]):
        sc, ctxs = await scored(wf, samples, criterion, seed=seed, concurrency=concurrency)
        budget.charge(ctxs.values())
        return sc, ctxs

    dev, confirm = _split(val, random.Random(f"{seed}:split"))
    seed_sc, seed_ctxs = await run(dev)
    if auto_bar and seed_sc.scores:  # auto-calibrate `bar` from the seed's score distribution
        bar = min(0.8, max(0.45, quantile(seed_sc.scores.values(), 0.70)))
        blamer = replace(blamer, pass_threshold=bar)
    k = min(len(dev), max(CANARY, len({s.stratum for s in dev})))
    canary = _stratified(dev, k, random.Random(seed), seed_sc.per_stratum)
    cids = {s.id for s in canary}
    rest = [s for s in dev if s.id not in cids]
    affords = lambda n: budget.affords(n + 2 * len(confirm))  # noqa: E731  # in-loop checks reserve the final check
    best_runs: Runs = _runs(seed_sc, seed_ctxs)  # `best`'s runs on val_dev and train ids: every gate's reference

    def longer(ctxs: Mapping[str, EvalContext | None], delta: float) -> bool:
        return delta <= 0 and inflated(ctxs, {i: best_runs[i][0] for i in ctxs if i in best_runs})

    async def gate(champ: Scorecard) -> tuple[Scorecard, Runs] | None:
        """Canary first; the full val_dev scorecard (canary + rest) and runs for survivors, else None."""
        c_sc, c_ctxs = await run(canary)
        delta = paired(c_sc, champ, seed).mean_delta
        emit({"type": "candidate", "stage": "canary", "mean": c_sc.mean, "delta": delta})
        if (long := longer(c_ctxs, delta)) or grounding_vetoes(c_sc) > grounding_vetoes(champ, cids) \
                or delta < canary_floor(len(canary)) or not affords(len(rest)):  # fmt: skip
            emit({"type": "rejected", "stage": "canary", "reason": "length" if long else "canary", "delta": delta})
            return None
        r_sc, r_ctxs = await run(rest)
        runs = {**_runs(c_sc, c_ctxs), **_runs(r_sc, r_ctxs)}
        return scorecard(dev, [runs[s.id] for s in dev], seed=seed), runs

    async def train_gate(
        applied: Assignment, held: list[Sample], fix: list[Sample], fix_outcomes: Mapping[str, EvalOutcome]
    ) -> Runs | None:
        """`applied` (loaded) on `held` vs. `best` on the same ids, and on the blamed failures `fix`; its runs, else None."""
        if miss := [s for s in held if s.id not in best_runs]:
            load(wf, base, best.assignment, guard=guard, lock=lock)
            best_runs.update(_runs(*await run(miss)))
            load(wf, base, applied, guard=guard, lock=lock)
        sc, ctxs = await run([*held, *fix])
        ref = scorecard(held, [best_runs[s.id] for s in held], seed=seed)
        delta = paired(sc, ref, seed).mean_delta
        fixed = sum(passed(sc.outcomes[s.id], bar) for s in fix) / len(fix) if fix else 1.0
        cluster_delta = (
            paired(sc, scorecard(fix, [best_runs.get(s.id, (None, fix_outcomes[s.id])) for s in fix], seed=seed), seed).mean_delta
            if fix else 0.0
        )
        cluster_ok = not fix or cluster_delta > 0 or (delta >= 0.02 and cluster_delta >= 0)
        emit({"type": "candidate", "stage": "train", "delta": delta, "cluster_delta": cluster_delta,
              "cluster_fix_rate": fixed, "strata": len({s.stratum for s in held})})  # fmt: skip
        reason = ("train_canary" if grounding_vetoes(sc, ref.outcomes) > grounding_vetoes(ref) or delta < -1 / max(1, len(held))
                  else "length" if longer({s.id: ctxs.get(s.id) for s in held}, delta)
                  else "cluster_fix_rate" if not cluster_ok else None)  # fmt: skip
        if reason:
            emit({"type": "rejected", "stage": "train", "reason": reason, "delta": delta, "cluster_delta": cluster_delta,
                  "cluster_fix_rate": fixed})  # fmt: skip
            return None
        return _runs(sc, ctxs)

    seed_cand = best = ParetoCandidate({}, seed_sc)
    archive, history, tried, gaps, wins = [best], [best.scorecard.mean], [{}], [], {}
    bank: dict[tuple[str, str], dict[str, tuple[Any, Any, EvalContext]]] = defaultdict(dict)  # (node, tag) -> id -> blame
    retries: dict[tuple[str, str], int] = defaultdict(int)
    axis_idx: dict[str, int] = defaultdict(int)
    seen_train: set[str] = set()
    failed_train: set[str] = set()
    blame_skips = 0
    verdict = abstain = None
    try:  # exceptions propagate, but the live workflow always ends on `best`
        for step in range(steps):
            if not affords(minibatch + len(dev)):
                break
            parent = rng.choice(archive)
            load(wf, base, parent.assignment, guard=guard, lock=lock)
            batch = _active_batch(train, minibatch, random.Random(f"{seed}:{step}"), seen_train, failed_train)
            sc, ctxs = await run(batch)
            seen_train.update(s.id for s in batch)
            if parent.assignment == best.assignment:
                best_runs.update(_runs(sc, ctxs))
            runs = [(s, ctxs[s.id].trace, sc.outcomes[s.id]) for s in batch if s.id in ctxs]
            failing = [r for r in runs if not passed(r[2], bar)]
            for r in runs:
                if passed(r[2], bar):
                    wins[r[0].id] = r
                    failed_train.discard(r[0].id)
                    for c in bank.values():
                        c.pop(r[0].id, None)
                else:
                    failed_train.add(r[0].id)
            verdicts = await blames(blamer, [(ctxs[s.id], o) for s, _, o in failing], concurrency=concurrency, on_event=emit)
            for (s, _, _), v in zip(failing, verdicts):
                if v.kind == "data_gap":
                    failed_train.discard(s.id)
                    if s.id not in gaps:
                        gaps.append(s.id)
            for r, v in zip(failing, verdicts):
                for t in v.target_paths if v.kind == "node" else ():
                    bank[(t, v.failure_tag)][r[0].id] = (r, v, ctxs[r[0].id])
            need = min(MIN_BLAMED, len(train))  # a 1-sample train: 1
            ripe = sorted(k for k, c in bank.items() if len(c) >= need)
            if ripe:
                node, tag = key = max(ripe, key=lambda k: sum(v.severity for _, v, _ in bank[k].values()))
                used_keys, hit = [key], list(bank[key].values())
            else:  # node-level pooling fallback across tags (drops to >= 1 after 2 consecutive blame skips)
                by_node: dict[str, dict[str, tuple[Any, Any, EvalContext]]] = defaultdict(dict)
                node_keys: dict[str, list[tuple[str, str]]] = defaultdict(list)
                for (n, t), items in bank.items():
                    if items:
                        node_keys[n].append((n, t))
                        for sid, item in items.items():
                            if sid not in by_node[n] or item[1].severity > by_node[n][sid][1].severity:
                                by_node[n][sid] = item
                pool_need = 1 if blame_skips >= 2 else need
                ripe_nodes = sorted(n for n, c in by_node.items() if len(c) >= pool_need)
                if not ripe_nodes:
                    blame_skips += 1
                    emit({"type": "skipped", "stage": "blame", "reason": "min_blamed", "failing": len(failing)})
                    continue
                node = max(ripe_nodes, key=lambda n: sum(v.severity for _, v, _ in by_node[n].values()))
                used_keys = node_keys[node]
                tag = max(used_keys, key=lambda k: sum(v.severity for _, v, _ in bank[k].values()))[1]
                key, hit = (node, "*"), list(by_node[node].values())
            blame_skips = 0
            emit({"type": "blame", "node": node, "tag": tag, "failing": len(failing), "blamed": len(hit), "data_gaps": len(gaps)})
            fix = [r[0] for r, _, _ in hit]
            fix_outcomes = {r[0].id: r[2] for r, _, _ in hit}
            held = _held_out(train, {s.id for s in [*batch, *fix]}, {s.stratum for s in fix}, train_canary,
                             random.Random(f"{seed}:{step}:train"))  # fmt: skip
            hids = {s.id for s in held}
            seen = [r for i, r in wins.items() if i not in hids]  # anchors and demos never come from the canary's ids
            anchors = hard_anchors(node, seen, [r for r, _, _ in hit])
            a_len = round(sum(len(as_text(a["output"])) for a in anchors) / len(anchors)) if anchors else 0
            failures, contrasts = [], []
            for r, v, c in hit:
                nc = v.targeted_critiques.get(node, "").strip()
                diag = r[2].gradient.message.strip()
                full = f"{nc} | eval: {diag}" if diag and diag != nc and diag not in nc else (nc or diag)
                for x in node_views(c.trace, node):
                    failures.append({**x, "critique": nc})
                    contrasts.append((full, len(as_text(x["output"])), a_len))
            merged = _merge(pullback(v, r[1], params) for r, v, _ in hit)
            edits: Assignment = {}
            cfg_path = next((p for p in merged if params[p].kind == "config"), None)
            if cfg_path is not None:
                live_cfg = parent.assignment.get(cfg_path, base[cfg_path])
                if affords(len(dev)) and (up := step_up_config(live_cfg)) is not None:
                    edits[cfg_path] = up
                else:  # at tier/effort ceiling or unbudgeted: fall back to the node's prompt params
                    merged = {p: merged[cfg_path] for p, q in params.items()
                              if q.requires_grad and _node(p) == node and q.kind in ("rules", "text")}
            if rewriter is not None:
                grads = select_axis(merged, params, axis_idx[node])
                if grads:
                    axis_idx[node] += 1
                edits = {**edits, **(await proposals(rewriter, params, grads, failures=lambda _: failures, anchors=anchors,
                                                     contrasts=contrasts, on_event=emit))}  # fmt: skip
            ex = f"{node}.examples" if node else "examples"
            if ex in params and params[ex].requires_grad and (
                demos := BootstrapExampleMiner(pass_threshold=bar).mine(node, seen, train_ids=ids)
            ):
                edits = {**edits, ex: demos}
            for path in edits:
                emit({"type": "proposal", "path": path})
            cands = [({**parent.assignment, p: v}, fix) for p, v in edits.items()]  # one axis each: demos stand alone
            if len(archive) >= 2:
                cands.append((crossover(archive[0].assignment, archive[1].assignment), []))
            promoted_step = False
            for cand, cluster in cands:
                applied = load(wf, base, cand, guard=guard, lock=lock, on_event=emit)  # drops leaking edits
                if applied in tried or not affords(len(canary)):
                    emit({"type": "skipped", "stage": "candidate", "reason": "duplicate" if applied in tried else "budget"})
                    continue
                tried.append(applied)
                t_runs: Runs = {}
                if train_canary and (held or cluster) and not affords(2 * len(held) + len(cluster) + len(canary)):
                    emit({"type": "skipped", "stage": "train", "reason": "budget"})
                    continue
                if train_canary and (held or cluster) and (t_runs := await train_gate(applied, held, cluster, fix_outcomes)) is None:  # type: ignore[assignment]
                    continue
                if (res := await gate(best.scorecard)) is None:
                    continue
                sc, v_runs = res
                b = paired(sc, best.scorecard, seed)
                sc = sc.model_copy(update={"vs_baseline": b})
                history.append(sc.mean)
                emit({"type": "candidate", "stage": "val", "mean": sc.mean, "delta": b.mean_delta, "verdict": b.verdict})
                if grounding_vetoes(sc) > grounding_vetoes(best.scorecard):
                    emit({"type": "rejected", "stage": "val", "reason": "grounding_veto"})
                    continue
                new = ParetoCandidate(applied, sc)
                if b.verdict == "Green":  # in-loop hill-climbing: mean_delta > 0 and p_ge_zero >= 0.85
                    best, best_runs, promoted_step = new, {**v_runs, **t_runs}, True
                    emit({"type": "promoted", "mean": sc.mean, "verdict": b.verdict, "paths": sorted(applied)})
                archive = _archive([*archive, new], best)
            if promoted_step:
                for k in used_keys:
                    bank.pop(k, None)
                    retries.pop(k, None)
                retries.pop(key, None)
            else:
                retries[key] += 1
                if retries[key] >= CLUSTER_RETRIES:
                    for k in used_keys:
                        bank.pop(k, None)
                        retries.pop(k, None)
                    retries.pop(key, None)
        if best.assignment:  # final check (module doc)
            split, final = ("val_confirm", None) if confirm else ("val", paired(best.scorecard, seed_sc, seed))
            if confirm and budget.affords(2 * len(confirm)):
                load(wf, base, {}, guard=guard, lock=lock)
                seed_c = (await run(confirm))[0]
                load(wf, base, best.assignment, guard=guard, lock=lock)
                final = paired((await run(confirm))[0], seed_c, seed)
            verdict = None if final is None else final.verdict
            if final is None or not supported(final):
                abstain = f"{split}: {verdict or 'budget'}"
                emit({"type": "abstained", "reason": abstain, "paths": sorted(best.assignment)})
                best = seed_cand
                archive = _top([*archive, best] if best not in archive else archive, best)
    finally:
        load(wf, base, best.assignment, guard=guard, lock=lock)
    return _report(wf, base, best.assignment, archive, history, gaps, budget, verdict, abstain)


__all__ = ["Budget", "FitReport", "ParetoCandidate", "crossover", "fit", "non_dominated"]
