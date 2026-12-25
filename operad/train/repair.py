"""`repair()`: one failing run -> blame -> patch only the blamed node -> verify + canary gate.

`cassette_path` (on `repair` or `fit`) runs the call in `cassette_context(path, "record_missing", replay_errors=True)`:
upstream effects (and recorded errors) replay at $0; only the patched node onward re-executes live.

`on_event` (Studio hooks) receives small JSON-safe dicts `{"type": ..., ...}` (shapes: `operad/train/README.md`);
`blame()` is the one-shot verdict hook. Every edit a guard drops (`load`, `apply_rewrite`, `propose`) emits
`rejected` with `reason: "rewrite"`; a blamer error abstains for that sample only (`external_service`) and emits
`rejected` with `reason: "blame"`: no silent drops.

Also home of the candidate helpers shared with `fit`: a candidate is an *assignment* `{param_path: value}` over a
base snapshot of the single live workflow; `load` resets to the base and writes the assignment through
`apply_rewrite`, `restore` writes an already-accepted snapshot back directly.
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from operad.eval import EvalContext, EvalOutcome, Sample, Scorecard, evaluate
from operad.eval.evaluate import run_samples, scorecard
from operad.eval.grounding import GROUNDING_TAGS
from operad.eval.seam import Leaf, Workflow, WorkflowOutput
from operad.optim.backward import pullback, step_up_config
from operad.optim.blamer import Blamer, BlameVerdict
from operad.optim.bootstrap import node_views
from operad.optim.gradient import TextualGradient
from operad.optim.losses.grounding import CitationGroundingLoss
from operad.optim.rewrite import (
    LeakageGuard,
    PinnedLock,
    Rewrite,
    RewriteAgent,
    RewriteRejected,
    apply_rewrite,
    proposable,
    propose,
)
from operad.utils.cassette import cassette_context
from operad.utils.errors import error_text

Assignment = dict[str, Any]
CriterionFn = Callable[[EvalContext], Awaitable[EvalOutcome]]
OnEvent = Callable[[dict[str, Any]], None]
AXES = ("rules", "text", "criteria", "hyper")  # 1-axis proposal priority order


def select_axis(
    grads: Mapping[str, TextualGradient], params: Mapping[str, Any], offset: int = 0
) -> dict[str, TextualGradient]:
    """Pick one proposable gradient in `AXES` order (`rules -> text -> criteria -> hyper`), rotated by `offset`."""
    rank = lambda p: (AXES.index(params[p].kind) if params[p].kind in AXES else len(AXES), p)  # noqa: E731
    ordered = sorted((p for p in grads if proposable(params[p])), key=rank)
    return {} if not ordered else {(p := ordered[offset % len(ordered)]): grads[p]}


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

    `wf` is the hook contract's module (unused: the trace names every node). `input` defaults to the first frame's
    input; `score` (default 0.0: failing) and `critique` stand in for a criterion's outcome."""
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
    critique: str | None = None,
    criterion: CriterionFn | None = None,
    blamer: Blamer | None = None,
    rewriter: Leaf | None = None,
    guard: LeakageGuard | None = None,
    canary: Sequence[Sample] = (),
    before_output: WorkflowOutput | None = None,
    blame: BlameVerdict | None = None,
    pass_threshold: float | None = None,
    cassette_path: str | Path | None = None,
    on_event: OnEvent | None = None,
) -> RepairReport:
    """Single-trace surgery: patch one parameter axis of the blamed node, then gate on the sample and optional canary.

    When `before_output` is given, it is scored directly without re-running `wf`; when `blame` is given, `blamer` is
    skipped. The patch is promoted only if the sample improves and (when `canary` is non-empty) the canary mean does
    not drop without adding grounding vetoes, or (when `canary` is empty) no grounding veto is added on the sample.
    Otherwise (or on any exception) the pre-repair snapshot is restored. Runs re-invoke from `Sample.input`, never a
    redacted `input_dump`. `propose` gets no anchors: canary runs are typically val, which must not leak into the
    rewriter. `pass_threshold` resolves as in `calibrated`.
    """
    emit = on_event or (lambda _: None)
    crit_fn = criterion or CitationGroundingLoss()
    blamer_eff = calibrated(blamer or Blamer(), crit_fn, pass_threshold)
    rewriter_eff = rewriter or RewriteAgent().build()
    guard_eff = guard or LeakageGuard.from_samples([sample])
    with cassette(cassette_path):
        rep = await _repair(wf, sample, crit_fn, blamer_eff, rewriter_eff, guard_eff, canary, critique, before_output,
                            blame, emit)  # fmt: skip
    emit({"type": "done", "accepted": bool(rep.diff), "abstained": rep.abstained})
    return rep


async def _score_output(sample: Sample, out: WorkflowOutput, criterion: CriterionFn) -> tuple[Scorecard, EvalContext, EvalOutcome]:
    arts = getattr(out, "artifacts", None)
    tables = None if arts is None else tuple(arts.get("tables", ()))
    ctx = EvalContext(
        sample_id=sample.id, input=sample.input, predicted=out.response, expected=sample.expected, trace=out.trace,
        citations=tuple(out.citations), tables=tables, cost_microusd=out.cost_microusd, latency_ms=out.latency_ms,
    )
    try:
        outcome = await criterion(ctx)
    except Exception as e:
        outcome = EvalOutcome(score=0.0, tags=["error"], gradient=TextualGradient(message=error_text(e), severity=0.0))
    return scorecard([sample], [(ctx, outcome)]), ctx, outcome


async def _repair(wf, sample, criterion, blamer, rewriter, guard, canary, critique, before_output, verdict, emit) -> RepairReport:
    lock, snap = PinnedLock.capture(wf), snapshot(wf)
    if before_output is not None:
        sc, before, outcome = await _score_output(sample, before_output, criterion)
    else:
        sc, ctxs = await scored(wf, [sample], criterion)
        before, outcome = ctxs[sample.id], sc.outcomes[sample.id]
    if verdict is None:
        (verdict,) = await blames(blamer, [(before, outcome)], on_event=emit, critique=critique)  # raised run: partial trace
    emit({"type": "blame", "verdict": verdict.model_dump(mode="json")})
    if verdict.kind != "node":
        return RepairReport(wf, verdict, [], before, None, None, abstained=True)

    params = dict(wf.named_parameters())
    raw_grads = pullback(verdict, before.trace, params)  # sparse: non-target params are never touched
    grads = select_axis(raw_grads, params)  # atomic 1-axis edit matching fit.py priority
    diff: list[Rewrite] = []
    accepted = False
    try:  # any exception (provider, validation; a rewriter error only drops its proposal) propagates, never a partial patch
        cfg_path = None if grads else next((p for p in raw_grads if params[p].kind == "config"), None)
        if cfg_path is not None and (up := step_up_config(params[cfg_path].read())) is not None:
            try:
                diff.append(apply_rewrite(wf, cfg_path, up, guard=guard, lock=lock))
                emit({"type": "proposal", "path": cfg_path})
            except RewriteRejected as e:
                emit(rejected(cfg_path, e))
        else:
            if cfg_path is not None:  # at ceiling: fall back to the node's prompt params
                node = raw_grads[cfg_path].target_paths[0]
                grads = select_axis(
                    {p: raw_grads[cfg_path] for p, q in params.items()
                     if q.requires_grad and p.rpartition(".")[0] == node and q.kind in ("rules", "text")},
                    params,
                )
            views = lambda p: node_views(before.trace, grads[p].target_paths[0])  # noqa: E731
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
        if improved:
            if not canary:  # empty canary: skip canary eval cleanly (avoid NaN >= NaN rollback)
                accepted = grounding_vetoes(after_sc) <= grounding_vetoes(sc)
            else:  # lazy canary baseline: only an improving patch pays for the pre-patch canary run
                patched = snapshot(wf)
                restore(wf, snap)
                base_sc = await evaluate(wf, canary, criterion)
                restore(wf, patched)
                can_sc = await evaluate(wf, canary, criterion)
                accepted = can_sc.mean >= base_sc.mean and grounding_vetoes(can_sc) <= grounding_vetoes(base_sc)
        emit({"type": "promoted" if accepted else "rejected", "paths": [d.path for d in diff], "improved": improved,
              "canary_mean": None if can_sc is None else can_sc.mean})  # fmt: skip
        return RepairReport(wf, verdict, diff if accepted else [], before, after_ctxs.get(sample.id), can_sc, abstained=False)
    finally:
        if not accepted:
            restore(wf, snap)


__all__ = ["RepairReport", "blame", "repair"]
