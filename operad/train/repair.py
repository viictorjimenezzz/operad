"""`repair()`: one failing run -> blame -> patch only the blamed node -> verify + canary gate.

Upstream replay: pass `cassette_path` (to `repair` or `fit`) and the whole call runs inside the
engine's `cassette_context(path, "record_missing", replay_errors=True)`, so effects upstream of the
blamed node replay from the run's cassette at $0 and only the patched node onward re-executes live. A
recorded error envelope replays too (never retried, never overwritten), so reruns stay deterministic.

`on_event` (Studio hooks) receives small JSON-safe dicts `{"type": "blame" | "proposal" |
"candidate" | "promoted" | "rejected" | "done", ...}`; `blame()` is the one-shot verdict hook. Every
edit dropped by the guards (`load`, `apply_rewrite`, `propose`) emits
`{"type": "rejected", "reason": "rewrite", "path": ..., "error": ...}`: no silent drops. A blamer error
(e.g. a `GatewayError` after retries) abstains for that sample only (`external_service`) and emits
`{"type": "rejected", "reason": "blame", "sample": ..., "error": ...}`.

Also home of the candidate helpers shared with `fit`: a candidate is an *assignment*
`{param_path: value}` over a base snapshot of the single live workflow; `load` resets to
the base and writes the assignment through `apply_rewrite` (LeakageGuard, PinnedLock and
the rule cap always hold), `restore` writes an already-accepted snapshot back directly.
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Awaitable, Callable, Collection, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from operad.eval import EvalContext, EvalOutcome, Sample, Scorecard, evaluate
from operad.eval.evaluate import run_samples, scorecard
from operad.eval.grounding import GROUNDING_TAGS
from operad.eval.seam import Leaf, Workflow
from operad.optim.blamer import Blamer, BlameVerdict
from operad.optim.gradient import TextualGradient
from operad.optim.backward import pullback
from operad.optim.rewrite import LeakageGuard, PinnedLock, Rewrite, RewriteRejected, apply_rewrite, proposable, propose
from operad.utils.cassette import cassette_context
from operad.utils.errors import error_text

Assignment = dict[str, Any]
CriterionFn = Callable[[EvalContext], Awaitable[EvalOutcome]]
OnEvent = Callable[[dict[str, Any]], None]


def cassette(path: str | Path | None) -> AbstractContextManager[Any]:
    return cassette_context(path, "record_missing", replay_errors=True) if path else nullcontext()


def calibrated(blamer: Blamer, criterion: Any, pass_threshold: float | None) -> Blamer:
    """`blamer` carrying the run's passing bar: explicit > `criterion.pass_threshold` > the blamer's own."""
    bar = pass_threshold if pass_threshold is not None else getattr(criterion, "pass_threshold", blamer.pass_threshold)
    return replace(blamer, pass_threshold=bar)


def snapshot(wf: Workflow) -> Assignment:
    return {p: copy.deepcopy(q.read()) for p, q in wf.named_parameters()}


def restore(wf: Workflow, snap: Assignment) -> None:
    for p, q in wf.named_parameters():
        if q.read() != snap[p]:
            q.write(copy.deepcopy(snap[p]))


def rejected(path: str, e: Exception) -> dict[str, Any]:
    error = str(e) if isinstance(e, RewriteRejected) else error_text(e)
    return {"type": "rejected", "reason": "rewrite", "path": path, "error": error}


async def proposals(
    rewriter: Leaf, params: dict[str, Any], grads: dict[str, TextualGradient], *, failures: Callable[[str], list[Any]],
    anchors: Sequence[Any], on_event: OnEvent, contrasts: Sequence[tuple[str, int, int]] = (),
) -> Assignment:  # fmt: skip
    """`propose` every proposable gradient concurrently; a rejected proposal or a rewriter error (e.g. a `GatewayError`
    after retries) is emitted (`rejected`, `reason: "rewrite"`) and dropped, as `blames` does for the blamer.
    `failures(path)` gives the failure payloads for that param; `contrasts` as in `propose`."""

    async def one(path: str) -> Any:
        try:
            return await propose(rewriter, params[path], grads[path], failures=failures(path), anchors=anchors,
                                 contrasts=contrasts, path=path)  # fmt: skip
        except Exception as e:  # leaking / over-long / invalid proposal, or the rewriter failed: never crash the run
            return e

    paths = [p for p in grads if proposable(params[p])]  # e.g. `examples`: mined, never rewritten
    out: Assignment = {}
    for path, new in zip(paths, await asyncio.gather(*map(one, paths))):
        if isinstance(new, Exception):
            on_event(rejected(path, new))
        else:
            out[path] = new
    return out


async def blames(
    blamer: Blamer, runs: Sequence[tuple[EvalContext, EvalOutcome]], *, concurrency: int = 8, on_event: OnEvent,
    critique: str | None = None,
) -> list[BlameVerdict]:  # fmt: skip
    """`blamer.blame` every `(ctx, outcome)`, at most `concurrency` at once; a blamer error abstains (module doc)."""
    gate = asyncio.Semaphore(concurrency)

    async def one(ctx: EvalContext, outcome: EvalOutcome) -> BlameVerdict:
        async with gate:
            try:
                return await blamer.blame(ctx, outcome, critique=critique)
            except Exception as e:  # one helper failure must not crash the run (or replay forever from a cassette)
                on_event({"type": "rejected", "reason": "blame", "sample": ctx.sample_id, "error": error_text(e)})
                return BlameVerdict(kind="external_service", failure_tag="external_service", rationale=f"blamer: {error_text(e)}")

    return list(await asyncio.gather(*(one(c, o) for c, o in runs)))


def load(
    wf: Workflow, base: Assignment, assign: Assignment, *, guard: LeakageGuard, lock: PinnedLock,
    on_event: OnEvent | None = None,
) -> Assignment:  # fmt: skip
    """Reset to `base`, write `assign` via `apply_rewrite`; returns the accepted subset."""
    restore(wf, base)
    lock.verify(wf)
    applied: Assignment = {}
    for path, value in assign.items():
        try:
            apply_rewrite(wf, path, value, guard=guard, lock=lock)
        except RewriteRejected as e:
            if on_event is not None:
                on_event(rejected(path, e))
            continue
        applied[path] = value
    return applied


async def scored(
    wf: Workflow, samples: Sequence[Sample], criterion: CriterionFn, *, concurrency: int = 8, **kw: Any
) -> tuple[Scorecard, dict[str, EvalContext]]:
    """`evaluate` that also keeps every run's `EvalContext` (trace, citations, cost; a raised run's
    partial trace with `error` set)."""
    samples = list(samples)
    results = await run_samples(wf, samples, criterion, concurrency=concurrency)
    ctxs = {s.id: c for s, (c, _) in zip(samples, results)}
    return scorecard(samples, results, **kw), ctxs


def grounding_vetoes(sc: Scorecard, ids: Collection[str] | None = None) -> int:
    return sum(
        o.veto and bool(GROUNDING_TAGS.intersection(o.tags)) for i, o in sc.outcomes.items() if ids is None or i in ids
    )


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
    before_out: EvalContext | None  # full-context view of the run (partial trace + `error` if it raised)
    after_out: EvalContext | None  # None when no patch was tried
    canary_scorecard: Scorecard | None  # canary after the patch; None when not reached
    abstained: bool  # structural verdict (data_gap/control_flow/external_service/no_fault)


async def blame(
    wf: Workflow,
    output: Any,
    *,
    input: Any = None,
    expected: Any = None,
    critique: str = "",
    score: float = 0.0,
    blamer: Blamer | None = None,
) -> dict[str, Any]:
    """Studio hook: `BlameVerdict` dump for one finished `WorkflowOutput` (no re-run).

    `wf` is the hook contract's module (unused: the trace already names every node). `input`
    defaults to the first frame's input; `score` (default 0.0: failing) and `critique` stand
    in for a criterion's outcome.
    """
    trace = output.trace
    ctx = EvalContext(
        sample_id=output.run_id,
        input=input if input is not None else (trace.frames[0].input_dump if trace.frames else None),
        predicted=output.response,
        expected=expected,
        trace=trace,
        citations=tuple(output.citations),
        cost_microusd=output.cost_microusd,
        latency_ms=output.latency_ms,
    )
    outcome = EvalOutcome(score=score, gradient=TextualGradient(message=critique))
    return (await (blamer or Blamer()).blame(ctx, outcome)).model_dump(mode="json")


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
    pass_threshold: float | None = None,
    cassette_path: str | Path | None = None,
    on_event: OnEvent | None = None,
) -> RepairReport:
    """Single-trace surgery: patch only the blamed node, then gate on the sample and the canary.

    The patch is promoted only if the sample improves, the canary mean does not drop and no
    grounding veto is added; otherwise (or on any exception) the pre-repair snapshot is restored.
    A NaN canary mean (empty or all-unrated canary) is never promoted. The canary baseline (pre-patch)
    runs only for a patch that improved the sample. Every run re-invokes from `Sample.input`, never from a
    trace's redacted `input_dump`, so image inputs work. `propose` gets no anchors:
    canary runs are typically val, so passing them would leak val into the rewriter; contrastive
    anchors come only from train, in `fit`. `pass_threshold` resolves as in `calibrated`.
    """
    emit = on_event or (lambda _: None)
    with cassette(cassette_path):
        rep = await _repair(wf, sample, criterion, calibrated(blamer, criterion, pass_threshold), rewriter, guard,
                            canary, critique, emit)  # fmt: skip
    emit({"type": "done", "accepted": bool(rep.diff), "abstained": rep.abstained})
    return rep


async def _repair(wf, sample, criterion, blamer, rewriter, guard, canary, critique, emit) -> RepairReport:
    lock, snap = PinnedLock.capture(wf), snapshot(wf)
    sc, ctxs = await scored(wf, [sample], criterion)
    before, outcome = ctxs[sample.id], sc.outcomes[sample.id]
    (verdict,) = await blames(blamer, [(before, outcome)], on_event=emit, critique=critique)  # raised run: partial trace
    emit({"type": "blame", "verdict": verdict.model_dump(mode="json")})
    if verdict.kind != "node":
        return RepairReport(wf, verdict, [], before, None, None, abstained=True)

    params = dict(wf.named_parameters())
    grads = pullback(verdict, before.trace, params)  # sparse: non-target params are never touched
    diff: list[Rewrite] = []
    accepted = False
    try:  # any exception (provider, validation; a rewriter error only drops its proposal) propagates, never a partial patch
        views = lambda p: node_views(before, grads[p].target_paths[0])  # noqa: E731
        for path, new in (await proposals(rewriter, params, grads, failures=views, anchors=[], on_event=emit)).items():
            try:
                diff.append(apply_rewrite(wf, path, new, guard=guard, lock=lock))
                emit({"type": "proposal", "path": path})
            except RewriteRejected as e:
                emit(rejected(path, e))
        if not diff:
            return RepairReport(wf, verdict, [], before, None, None, abstained=False)

        after_sc, after_ctxs = await scored(wf, [sample], criterion)
        improved = _score(after_sc.outcomes[sample.id]) > _score(outcome)
        can_sc = None
        if improved:  # lazy canary baseline: only an improving patch pays for the pre-patch canary run
            patched = snapshot(wf)
            restore(wf, snap)
            base_sc = await evaluate(wf, canary, criterion)
            restore(wf, patched)
            can_sc = await evaluate(wf, canary, criterion)
            # NaN-safe: an empty / all-unrated canary has a NaN mean, which fails `>=` and is rejected.
            accepted = can_sc.mean >= base_sc.mean and grounding_vetoes(can_sc) <= grounding_vetoes(base_sc)
        emit({"type": "promoted" if accepted else "rejected", "paths": [d.path for d in diff], "improved": improved,
              "canary_mean": None if can_sc is None else can_sc.mean})  # fmt: skip
        return RepairReport(wf, verdict, diff if accepted else [], before, after_ctxs.get(sample.id), can_sc, abstained=False)
    finally:
        if not accepted:
            restore(wf, snap)


__all__ = ["RepairReport", "blame", "repair"]
