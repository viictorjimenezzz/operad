"""Studio records -> `operad.train` / `operad.optim`: stored runs become `Sample`s and `EvalContext`s.

A run's input is its stored raw request input (ingested runs: the root frame's redacted `input_dump`); its
`EvalContext` is rebuilt from the stored `WorkflowOutput` (response, trace, citations, cost, latency). The
criterion is built per sample (`StudioCriterion`). Every job runs under a hard spend cap (`max_cost_microusd`,
else `DEFAULT_CAP`) and as the stored runs' tenant.
"""

from __future__ import annotations

import inspect
import statistics
from collections import defaultdict
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field

from operad import WorkflowOutput
from operad.core.module import Module
from operad.eval import EvalContext, EvalOutcome, Sample, Scorecard
from operad.optim.blamer import Blamer, BlamerAgent, BlameVerdict
from operad.optim.losses import (
    CitationGroundingLoss,
    CompositeCriterion,
    RubricDrafter,
    RubricJudge,
    RubricJudgeLoss,
    draft_rubric_loss,
)
from operad.optim.rewrite import LeakageGuard, RewriteAgent
from operad.platform.sidecar import VerifiedCitationBinding
from operad.runtime.context import run_context
from operad.train import fit, repair
from operad.train.repair import grounding_vetoes, restore, snapshot
from operad.utils.hashing import sha256_hex
from operad_dashboard.store import jsonable

EXPECTED_RUBRIC = "Score 1.0 only when the answer agrees with the expected answer; penalize unsupported claims."
DEFAULT_CAP = 2_000_000  # micro-USD ($2): hard spend cap of one repair/fit job whose body sets none
TRAINABLE = ("task", "rules", "*.task", "*.rules")  # root + nested; pinned_rules are not Parameters, stay locked
Emit = Callable[[dict[str, Any]], None]
Publish = Callable[[Module], str]


class RepairBody(BaseModel):
    run_id: str | None = None
    blame: dict[str, Any] | None = None
    critique: str | None = None
    expected: Any = None
    canary_run_ids: list[str] = Field(default_factory=list, max_length=16)
    max_cost_microusd: int | None = None
    trainable: list[str] = Field(default_factory=lambda: list(TRAINABLE))  # fnmatch param paths to unfreeze


class FitBody(BaseModel):
    train_run_ids: list[str] = Field(default_factory=list)
    val_run_ids: list[str] = Field(default_factory=list)
    expected: dict[str, Any] = Field(default_factory=dict)  # run_id -> expected answer
    critique: str | None = None
    draft_rubric: bool = False
    mode: Literal["quality", "pareto"] = "quality"
    steps: int = Field(1, ge=1, le=20)
    max_cost_microusd: int | None = None
    trainable: list[str] = Field(default_factory=lambda: list(TRAINABLE))


class DraftRubricBody(BaseModel):
    run_ids: list[str] = Field(default_factory=list)
    expected: dict[str, Any] = Field(default_factory=dict)


def llm(cls: type[Module]) -> Any:
    """Helper LLM leaf (blamer, rewriter, judge) on its default configuration; tests swap in fakes."""
    return cls().build()


class StudioCriterion:
    """`CitationGroundingLoss` (veto) + a per-sample rubric: the critique for every sample, the expected-answer
    rubric only for samples that carry an expected answer (an unlabeled canary/val run is never judged against
    an answer it does not have); an unlabeled sample with no critique is scored on grounding alone."""

    name, veto = "studio", True

    def __init__(self, critique: str | None) -> None:
        self.seen: defaultdict[str, list[float]] = defaultdict(list)  # sample id -> scores, in call order
        grounding, judge = CitationGroundingLoss(), llm(RubricJudge)
        judged = lambda rubric: CompositeCriterion([grounding, RubricJudgeLoss(judge, rubric)])  # noqa: E731
        self.labeled = judged(" ".join(filter(None, (critique, EXPECTED_RUBRIC))))
        self.unlabeled = judged(critique) if critique else grounding

    async def __call__(self, ctx: EvalContext) -> EvalOutcome:
        out = await (self.unlabeled if ctx.expected is None else self.labeled)(ctx)
        self.seen[ctx.sample_id].append(0.0 if out.veto else out.score)
        return out


def sample(run_id: str, doc: Mapping[str, Any], out: WorkflowOutput, expected: Any = None) -> Sample:
    """The stored run doc's raw `input`; without one (ingested), the root `input_dump`: trace dumps redact image
    data, so re-running an ingested image run fails loudly (`ImagePart` rejects a `blob_ref`)."""
    x = doc.get("input")
    if x is None:
        root = next((f for f in out.trace.frames if f.node_path == ""), None)
        if root is None or root.input_dump is None:
            raise HTTPException(400, f"run {run_id} has no recorded input (root frame input_dump)")
        x = root.input_dump
    return Sample(id=run_id, input=x, expected=expected)


def samples(
    run_ids: Iterable[str], load: Callable[[str], tuple[dict[str, Any], WorkflowOutput]], expected: Mapping[str, Any]
) -> list[Sample]:
    """`load`: run id -> (stored run doc, output)."""
    return [sample(r, *load(r), expected.get(r)) for r in run_ids]


def context(s: Sample, out: WorkflowOutput) -> EvalContext:
    cites = tuple(VerifiedCitationBinding.model_validate(c) for c in out.citations)
    return EvalContext(sample_id=s.id, input=s.input, predicted=out.response, expected=s.expected, trace=out.trace,
                       citations=cites, cost_microusd=out.cost_microusd, latency_ms=out.latency_ms)  # fmt: skip


def _observe(emit: Emit) -> Callable[[dict[str, Any]], None]:
    """One job event per finished top-level invocation (each evaluated sample and each helper-LLM call)."""

    def observe(ev: dict[str, Any]) -> None:
        f = ev["frame"]
        if ev["type"] == "node_end" and f.node_path == "":
            emit({"event": "node_end", "node_class": f.node_class, "status": f.status,
                  "latency_ms": f.latency_ms, "cost_microusd": f.cost_microusd})  # fmt: skip

    return observe


def _card(sc: Scorecard | None) -> dict[str, Any] | None:
    keys = ("n", "mean", "per_stratum", "citation_grounding_rate", "cost_microusd_mean", "latency_p50_ms", "latency_p95_ms", "verdict")
    return None if sc is None else {k: getattr(sc, k) for k in keys}


def _ctx(c: EvalContext | None) -> dict[str, Any] | None:
    return None if c is None else {"predicted": c.predicted, "cost_microusd": c.cost_microusd, "latency_ms": c.latency_ms}


def _diff(diff: list[Any]) -> list[dict[str, Any]]:
    return [{"path": d.path, "old": d.old, "new": d.new} for d in diff]


def _pins(wf: Module) -> dict[str, str]:
    """node path -> SHA-256 of its `pinned_rules` (as `to_io_graph` badges them)."""
    return {n.path: sha256_hex(list(n.pinned_rules)) for n in wf.to_spec().nodes if n.pinned_rules}


def _verify(pins: dict[str, str], wf: Module, metric: str, before: Any, sc: Scorecard | None, ctx: Any, body: Any) -> dict[str, Any]:
    """Drawer facts shared by repair and fit: pinned-rules integrity, before/after mean, vetoes, spend."""
    after = _pins(wf)
    return {
        "pinned_rules": {"intact": after == pins, "before": pins, "after": after},
        "delta": {"metric": metric, "before": before, "after": sc and sc.mean},
        "grounding_vetoes": sc and grounding_vetoes(sc), "cost_spent_microusd": ctx.budget.spent_microusd, "cap_microusd": _cap(body),
    }  # fmt: skip


def _hooks(fn: Callable[..., Any], emit: Emit) -> dict[str, Any]:
    """Live optimizer progress (`on_event`, `{"type": ...}` dicts) when the installed `operad.train` offers it."""
    return {"on_event": lambda ev: emit({"event": "optim", **ev})} if "on_event" in inspect.signature(fn).parameters else {}


async def blame(s: Sample, out: WorkflowOutput, body: RepairBody) -> dict[str, Any]:
    ctx = context(s, out)
    outcome = await StudioCriterion(body.critique)(ctx)
    return (await Blamer(llm=llm(BlamerAgent)).blame(ctx, outcome, critique=body.critique)).model_dump(mode="json")


async def draft_rubric(wf: Module, samples_: Iterable[Sample]) -> str:
    """Draft a grading rubric for `wf` from its node task descriptions and representative samples."""
    spec = wf.to_spec()
    tasks = [p["value"] for n in spec.nodes for k, p in n.params.items() if k == "task" and p.get("value")]
    task_desc = "\n".join(str(t) for t in tasks) or f"Workflow {spec.root}"
    loss = await draft_rubric_loss(task_desc, samples_, llm(RubricDrafter), judge=llm(RubricJudge))
    return loss.rubric


def _cap(body: RepairBody | FitBody) -> int:
    return body.max_cost_microusd or DEFAULT_CAP


@asynccontextmanager
async def _job(wf: Module, body: RepairBody | FitBody, emit: Emit) -> AsyncIterator[tuple[Blamer, Any, Any]]:
    """Unfreeze `body.trainable`, open a spend-capped, event-streaming run; yields (blamer, rewriter, run ctx)."""
    if body.trainable:
        wf.mark_trainable(*body.trainable)
    async with run_context(max_cost_microusd=_cap(body), observers=[_observe(emit)]) as ctx:
        yield Blamer(llm=llm(BlamerAgent)), llm(RewriteAgent), ctx


def _repair_reuse(s: Sample, body: RepairBody, before_output: WorkflowOutput | None) -> dict[str, Any]:
    """Forward stored output & Step-1 blame verdict to `operad.train.repair` when supported by its signature."""
    sig = inspect.signature(repair).parameters
    extra: dict[str, Any] = {}
    if before_output is not None:
        if "before_output" in sig:
            extra["before_output"] = before_output
        elif "before_out" in sig:
            extra["before_out"] = context(s, before_output)
    if body.blame is not None:
        verdict = BlameVerdict.model_validate(body.blame)
        if "blame" in sig:
            extra["blame"] = verdict
        elif "verdict" in sig:
            extra["verdict"] = verdict
    return extra


async def repair_job(
    wf: Module, s: Sample, canary: list[Sample], body: RepairBody, emit: Emit, publish: Publish,
    *, before_output: WorkflowOutput | None = None,
) -> Any:
    pins, crit = _pins(wf), StudioCriterion(body.critique)
    async with _job(wf, body, emit) as (blamer, rewriter, ctx):
        r = await repair(wf, s, criterion=crit, blamer=blamer, rewriter=rewriter, guard=LeakageGuard.from_samples([s, *canary]),
                         canary=canary, critique=body.critique, **_hooks(repair, emit), **_repair_reuse(s, body, before_output))  # fmt: skip
    first = [crit.seen[c.id][0] for c in canary if crit.seen.get(c.id)]  # the pre-patch canary pass scores first
    return jsonable({
        "blame": r.blame, "abstained": r.abstained, "diff": _diff(r.diff), "digest": publish(r.patched_workflow) if r.diff else None,
        "before": _ctx(r.before_out), "after": _ctx(r.after_out), "canary": _card(r.canary_scorecard),
        **_verify(pins, r.patched_workflow, "canary", statistics.fmean(first) if first else None, r.canary_scorecard, ctx, body),
    })  # fmt: skip


async def fit_job(wf: Module, train: list[Sample], val: list[Sample], body: FitBody, emit: Emit, publish: Publish) -> Any:
    pins, base = _pins(wf), snapshot(wf)
    critique = body.critique
    async with _job(wf, body, emit) as (blamer, rewriter, ctx):
        if body.draft_rubric and not critique:
            critique = await draft_rubric(wf, train)
            emit({"event": "optim", "type": "rubric_drafted", "rubric": critique})
        r = await fit(wf, train, val, StudioCriterion(critique), mode=body.mode, steps=body.steps,
                      blamer=blamer, rewriter=rewriter, max_cost_microusd=_cap(body), **_hooks(fit, emit))  # fmt: skip
    best = {d.path: d.new for d in r.diffs}
    best_snap = {**base, **best}
    cand_digests: list[str] = []
    try:
        for c in r.pareto_front:
            if c.assignment == best:
                cand_digests.append("")  # filled after publishing best last so `@fit` points to best
            else:
                restore(wf, {**base, **c.assignment})
                cand_digests.append(publish(wf))
    finally:
        restore(wf, best_snap)
    digest = publish(r.best_workflow)
    best_sc = next((c.scorecard for c in r.pareto_front if c.assignment == best), None)
    candidates = [{
        "digest": digest if c.assignment == best else c_digest,
        "is_best": c.assignment == best,
        "quality": c.scorecard.mean,
        "cost_microusd": c.scorecard.cost_microusd_mean,
        "p95_ms": c.scorecard.latency_p95_ms,
        "ci": [c.scorecard.vs_baseline.ci_low, c.scorecard.vs_baseline.ci_high] if c.scorecard.vs_baseline else None,
        "diffs": [{"path": p, "old": base.get(p), "new": v} for p, v in c.assignment.items()],
    } for c, c_digest in zip(r.pareto_front, cand_digests)]  # fmt: skip
    return jsonable({
        "digest": digest, "candidates": candidates, "val_history": r.val_history, "diffs": _diff(r.diffs),
        "rubric": critique,
        "bootstrapped_examples_count": r.bootstrapped_examples_count, "data_gaps": r.data_gaps, "spent_microusd": r.spent_microusd,
        **_verify(pins, r.best_workflow, "val", r.val_history[0] if r.val_history else None, best_sc, ctx, body),
    })  # fmt: skip
