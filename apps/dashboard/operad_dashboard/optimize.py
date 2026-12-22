"""Studio records -> `operad.train` / `operad.optim`: stored runs become `Sample`s and `EvalContext`s.

A run's input is its root frame's `input_dump`; its `EvalContext` is rebuilt from the stored `WorkflowOutput`
(response, trace, citations, cost, latency). The criterion is built per sample (`StudioCriterion`). Every job
runs under a hard spend cap (`max_cost_microusd`, else `DEFAULT_CAP`).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field

from operad import WorkflowOutput
from operad.core.module import Module
from operad.eval import EvalContext, EvalOutcome, Sample, Scorecard
from operad.optim.blamer import Blamer, BlamerAgent
from operad.optim.losses import CitationGroundingLoss, CompositeCriterion, RubricJudge, RubricJudgeLoss
from operad.optim.rewrite import LeakageGuard, RewriteAgent
from operad.platform.sidecar import VerifiedCitationBinding
from operad.runtime.context import run_context
from operad.train import fit, repair
from operad_dashboard.store import jsonable

EXPECTED_RUBRIC = "Score 1.0 only when the answer agrees with the expected answer; penalize unsupported claims."
DEFAULT_CAP = 2_000_000  # micro-USD ($2): hard spend cap of one repair/fit job whose body sets none
TRAINABLE = ("task", "rules", "*.task", "*.rules")  # root + nested; pinned_rules are not Parameters, stay locked
Emit = Callable[[dict[str, Any]], None]
Publish = Callable[[Module], str]


class RepairBody(BaseModel):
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
    mode: Literal["quality", "pareto"] = "quality"
    steps: int = Field(1, ge=1, le=20)
    max_cost_microusd: int | None = None
    trainable: list[str] = Field(default_factory=lambda: list(TRAINABLE))


def llm(cls: type[Module]) -> Any:
    """Helper LLM leaf (blamer, rewriter, judge) on its default configuration; tests swap in fakes."""
    return cls().build()


class StudioCriterion:
    """`CitationGroundingLoss` (veto) + a per-sample rubric: the critique for every sample, the expected-answer
    rubric only for samples that carry an expected answer (an unlabeled canary/val run is never judged against
    an answer it does not have); an unlabeled sample with no critique is scored on grounding alone."""

    name, veto = "studio", True

    def __init__(self, critique: str | None) -> None:
        grounding, judge = CitationGroundingLoss(), llm(RubricJudge)
        judged = lambda rubric: CompositeCriterion([grounding, RubricJudgeLoss(judge, rubric)])  # noqa: E731
        self.labeled = judged(" ".join(filter(None, (critique, EXPECTED_RUBRIC))))
        self.unlabeled = judged(critique) if critique else grounding

    async def __call__(self, ctx: EvalContext) -> EvalOutcome:
        return await (self.unlabeled if ctx.expected is None else self.labeled)(ctx)


def sample(run_id: str, out: WorkflowOutput, expected: Any = None) -> Sample:
    root = next((f for f in out.trace.frames if f.node_path == ""), None)
    if root is None or root.input_dump is None:
        raise HTTPException(400, f"run {run_id} has no recorded input (root frame input_dump)")
    return Sample(id=run_id, input=root.input_dump, expected=expected)


def samples(run_ids: Iterable[str], load: Callable[[str], WorkflowOutput], expected: Mapping[str, Any]) -> list[Sample]:
    return [sample(r, load(r), expected.get(r)) for r in run_ids]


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


async def blame(s: Sample, out: WorkflowOutput, body: RepairBody) -> dict[str, Any]:
    ctx = context(s, out)
    outcome = await StudioCriterion(body.critique)(ctx)
    return (await Blamer(llm=llm(BlamerAgent)).blame(ctx, outcome, critique=body.critique)).model_dump(mode="json")


def _cap(body: RepairBody | FitBody) -> int:
    return body.max_cost_microusd or DEFAULT_CAP


@asynccontextmanager
async def _job(wf: Module, body: RepairBody | FitBody, emit: Emit) -> AsyncIterator[tuple[Blamer, Any]]:
    """Unfreeze `body.trainable`, open a spend-capped, event-streaming run; yields (blamer, rewriter)."""
    if body.trainable:
        wf.mark_trainable(*body.trainable)
    async with run_context(max_cost_microusd=_cap(body), observers=[_observe(emit)]):
        yield Blamer(llm=llm(BlamerAgent)), llm(RewriteAgent)


async def repair_job(wf: Module, s: Sample, canary: list[Sample], body: RepairBody, emit: Emit, publish: Publish) -> Any:
    async with _job(wf, body, emit) as (blamer, rewriter):
        r = await repair(wf, s, criterion=StudioCriterion(body.critique), blamer=blamer, rewriter=rewriter,
                         guard=LeakageGuard.from_samples([s, *canary]), canary=canary, critique=body.critique)  # fmt: skip
    return jsonable({
        "blame": r.blame, "abstained": r.abstained, "diff": _diff(r.diff), "digest": publish(r.patched_workflow) if r.diff else None,
        "before": _ctx(r.before_out), "after": _ctx(r.after_out), "canary": _card(r.canary_scorecard),
    })  # fmt: skip


async def fit_job(wf: Module, train: list[Sample], val: list[Sample], body: FitBody, emit: Emit, publish: Publish) -> Any:
    async with _job(wf, body, emit) as (blamer, rewriter):
        r = await fit(wf, train, val, StudioCriterion(body.critique), mode=body.mode, steps=body.steps,
                      blamer=blamer, rewriter=rewriter, max_cost_microusd=_cap(body))  # fmt: skip
    best, digest = {d.path: d.new for d in r.diffs}, publish(r.best_workflow)
    candidates = [{
        "digest": digest if c.assignment == best else None, "quality": c.scorecard.mean,
        "cost_microusd": c.scorecard.cost_microusd_mean, "p95_ms": c.scorecard.latency_p95_ms,
        "ci": [c.scorecard.vs_baseline.ci_low, c.scorecard.vs_baseline.ci_high] if c.scorecard.vs_baseline else None,
    } for c in r.pareto_front]  # fmt: skip
    return jsonable({
        "digest": digest, "candidates": candidates, "val_history": r.val_history, "diffs": _diff(r.diffs),
        "bootstrapped_examples_count": r.bootstrapped_examples_count, "data_gaps": r.data_gaps, "spent_microusd": r.spent_microusd,
    })  # fmt: skip
