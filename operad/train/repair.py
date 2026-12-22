"""`repair()`: one failing run -> blame -> patch only the blamed node -> verify + canary gate.

Upstream replay: wrap the call in the engine's `cassette_context(mode="record_missing")` so
frames upstream of the blamed node replay from the run's cassette at $0 and only the patched
node onward re-executes live. This module does not depend on cassettes itself.

Also home of the candidate helpers shared with `fit`: a candidate is an *assignment*
`{param_path: value}` over a base snapshot of the single live workflow; `load` resets to
the base and writes the assignment through `apply_rewrite` (LeakageGuard, PinnedLock and
the rule cap always hold), `restore` writes an already-accepted snapshot back directly.
"""

from __future__ import annotations

import copy
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from operad.eval import EvalContext, EvalOutcome, Sample, Scorecard, evaluate
from operad.eval.grounding import GROUNDING_TAGS
from operad.eval.seam import Leaf, Workflow
from operad.optim.blamer import Blamer, BlameVerdict
from operad.optim.pullback import pullback
from operad.optim.rewrite import LeakageGuard, PinnedLock, Rewrite, RewriteRejected, apply_rewrite, propose

Assignment = dict[str, Any]
CriterionFn = Callable[[EvalContext], Awaitable[EvalOutcome]]


def snapshot(wf: Workflow) -> Assignment:
    return {p: copy.deepcopy(q.read()) for p, q in wf.named_parameters()}


def restore(wf: Workflow, snap: Assignment) -> None:
    for p, q in wf.named_parameters():
        if q.read() != snap[p]:
            q.write(copy.deepcopy(snap[p]))


def load(wf: Workflow, base: Assignment, assign: Assignment, *, guard: LeakageGuard, lock: PinnedLock) -> Assignment:
    """Reset to `base`, write `assign` via `apply_rewrite`; returns the accepted subset."""
    restore(wf, base)
    lock.verify(wf)
    applied: Assignment = {}
    for path, value in assign.items():
        try:
            apply_rewrite(wf, path, value, guard=guard, lock=lock)
        except RewriteRejected:
            continue
        applied[path] = value
    return applied


async def scored(
    wf: Workflow, samples: Sequence[Sample], criterion: CriterionFn, **kw: Any
) -> tuple[Scorecard, dict[str, EvalContext]]:
    """`evaluate` that also keeps every non-errored run's `EvalContext` (trace, citations, cost)."""
    ctxs: dict[str, EvalContext] = {}

    async def keep(ctx: EvalContext) -> EvalOutcome:
        ctxs[ctx.sample_id] = ctx
        return await criterion(ctx)

    return await evaluate(wf, samples, keep, **kw), ctxs


def grounding_vetoes(sc: Scorecard) -> int:
    return sum(o.veto and bool(GROUNDING_TAGS.intersection(o.tags)) for o in sc.outcomes.values())


def node_views(ctx: EvalContext, node: str) -> list[dict[str, Any]]:
    """`(input, output)` of every frame of `node` in one run: failure/anchor payloads for `propose`."""
    return [{"input": f.input_dump, "output": f.output_dump} for f in ctx.trace.frames if f.node_path == node]


def _score(o: EvalOutcome) -> float:
    return 0.0 if o.veto else o.score


@dataclass(frozen=True)
class RepairReport:
    patched_workflow: Workflow  # the input workflow, patched in place (or rolled back)
    blame: BlameVerdict
    diff: list[Rewrite]  # applied edits; [] on abstention, no viable edit, or rollback
    before_out: EvalContext | None  # full-context view of the run; None if it raised
    after_out: EvalContext | None  # None when no patch was tried
    canary_scorecard: Scorecard | None  # canary after the patch; None when not reached
    abstained: bool  # structural verdict (data_gap/control_flow/external_service/no_fault)


async def repair(
    wf: Workflow,
    sample: Sample,
    *,
    criterion: CriterionFn,
    blamer: Blamer,
    rewriter: Leaf,
    guard: LeakageGuard,
    canary: Sequence[Sample],
    critique: str | None = None,
) -> RepairReport:
    """Single-trace surgery: patch only the blamed node, then gate on the sample and the canary.

    The patch is promoted only if the sample improves, the canary mean does not drop and no
    grounding veto is added; otherwise (or on any exception) the pre-repair snapshot is restored.
    A NaN canary mean (empty or all-unrated canary) is never promoted. `propose` gets no anchors:
    canary runs are typically val, so passing them would leak val into the rewriter; contrastive
    anchors come only from train, in `fit`.
    """
    lock, snap = PinnedLock.capture(wf), snapshot(wf)
    sc, ctxs = await scored(wf, [sample], criterion)
    before, outcome = ctxs.get(sample.id), sc.outcomes[sample.id]
    if before is None:  # the run raised before producing a trace
        verdict = BlameVerdict(kind="external_service", rationale=outcome.gradient.message, severity=1.0)
    else:
        verdict = await blamer.blame(before, outcome, critique=critique)
    if verdict.kind != "node":
        return RepairReport(wf, verdict, [], before, None, None, abstained=True)

    params = dict(wf.named_parameters())
    grads = pullback(verdict, before.trace, params)  # sparse: non-target params are never touched
    base_sc, _ = await scored(wf, canary, criterion) if grads else (None, {})
    diff: list[Rewrite] = []
    accepted = False
    try:  # any exception (rewriter, provider, validation) propagates, but never leaves a partial patch live
        for path, grad in grads.items():
            node = grad.target_paths[0]
            try:
                new = await propose(rewriter, params[path], grad, failures=node_views(before, node), anchors=[], path=path)
                diff.append(apply_rewrite(wf, path, new, guard=guard, lock=lock))
            except RewriteRejected:  # non-textual kind, or leaking / over-long proposal
                continue
        if not diff:
            return RepairReport(wf, verdict, [], before, None, None, abstained=False)

        after_sc, after_ctxs = await scored(wf, [sample], criterion)
        improved = _score(after_sc.outcomes[sample.id]) > _score(outcome)
        can_sc = await evaluate(wf, canary, criterion) if improved else None
        # NaN-safe: an empty / all-unrated canary has a NaN mean, which fails `>=` and is rejected.
        accepted = improved and can_sc.mean >= base_sc.mean and grounding_vetoes(can_sc) <= grounding_vetoes(base_sc)
        return RepairReport(wf, verdict, diff if accepted else [], before, after_ctxs.get(sample.id), can_sc, abstained=False)
    finally:
        if not accepted:
            restore(wf, snap)


__all__ = ["RepairReport", "repair"]
