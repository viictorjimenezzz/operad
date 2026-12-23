"""`evaluate(wf, samples, criterion) -> Scorecard`: concurrent, full-context, failure-tolerant."""

from __future__ import annotations

import asyncio
import contextlib
import math
import os
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterable, Sequence

from pydantic import BaseModel, ConfigDict, computed_field

from operad.core.agent import Agent
from operad.core.config import resolve_model
from operad.core.operators import _WARM
from operad.core.render import static_prefix
from operad.runtime.context import current_context, run_context
from operad.runtime.trace import WorkflowTrace
from operad.utils.cassette import current_cassette
from operad.utils.errors import WorkflowPaused, error_text

from .grounding import GROUNDING_TAGS
from .seam import PAUSED, EvalContext, EvalOutcome, Sample, TextualGradient, Workflow
from .stats import Bootstrap, Verdict, paired_bootstrap, quantile


class Scorecard(BaseModel):
    """Aggregates over one `evaluate` run.

    `scores` holds rated samples only: vetoed samples score 0.0 (lexicographic), errored
    samples score 0.0 (tag `error`), and NaN-scored samples (tag `unrated`) are left out of
    `scores` and every mean but stay in `outcomes`. Cost means/latency cover every run whose workflow
    finished (ctx without `error`); `cost_microusd_total` is the spend of every run, errored included
    (`fit`'s `Budget` charges it minus cassette-replayed cost). `vs_baseline` pairs on the baseline's rated ids: an id the baseline
    rated but this run left unrated scores 0.0 there, so unrating a sample cannot hide a regression.
    """

    model_config = ConfigDict(frozen=True)

    n: int
    mean: float
    scores: dict[str, float]
    outcomes: dict[str, EvalOutcome]
    per_stratum: dict[str, float]
    veto_rate: float
    citation_grounding_rate: float  # non-errored samples without a grounding tag
    cost_microusd_mean: float
    cost_microusd_total: int
    latency_p50_ms: float
    latency_p95_ms: float
    vs_baseline: Bootstrap | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def verdict(self) -> Verdict | None:
        return None if self.vs_baseline is None else self.vs_baseline.verdict


def _mean(xs: Iterable[float]) -> float:
    xs = list(xs)
    return sum(xs) / len(xs) if xs else math.nan


async def evaluate(
    wf: Workflow,
    samples: Iterable[Sample],
    criterion: Callable[[EvalContext], Awaitable[EvalOutcome]],
    *,
    baseline: Scorecard | None = None,
    concurrency: int = 8,
    B: int = 2000,
    seed: int = 0,
) -> Scorecard:
    samples = list(samples)
    results = await run_samples(wf, samples, criterion, concurrency=concurrency)
    return scorecard(samples, results, baseline=baseline, B=B, seed=seed)


async def run_samples(
    wf: Workflow,
    samples: Sequence[Sample],
    criterion: Callable[[EvalContext], Awaitable[EvalOutcome]],
    *,
    concurrency: int = 8,
) -> list[tuple[EvalContext, EvalOutcome]]:
    """Per-sample `(ctx, outcome)` aligned with `samples`; feed them to `scorecard`.

    Each sample runs in its own `run_context` (sharing an enclosing run's budget, observers and
    cassette), so a run that raises still yields a ctx with `error` set and the partial `trace`
    recorded before the exception (score 0, tag `error`). A run that pauses at an `ApprovalGate`
    (`WorkflowPaused`) fails the same way: `workflow paused at <node_path>`.

    1-leader priming, as `Map` (sharing its process-level warm set): when `wf` has agent prompts not
    primed yet in this process and no cassette replays, the other samples wait up to `OPERAD_PRIMER_MS`
    (default 400; 0 disables) for the first one to finish, so it warms the provider prompt cache for them.
    """
    if len({s.id for s in samples}) != len(samples):
        raise ValueError("evaluate: duplicate sample ids")
    gate = asyncio.Semaphore(concurrency)
    parent = current_context()
    kw = {} if parent is None else {"budget": parent.budget, "observers": parent.bus.observers,
                                    "cassette": parent.cassette}  # fmt: skip
    cassette = parent.cassette if parent is not None else current_cassette()
    ms = int(os.environ.get("OPERAD_PRIMER_MS", "400"))
    lead = None
    if len(samples) > 1 and ms > 0 and (cassette is None or cassette.mode != "replay") and (cold := _cold_keys(wf)):
        _WARM.update(cold)
        lead = asyncio.Event()

    def failed(e: BaseException) -> EvalOutcome:
        # severity 0.0: the error text is diagnostic, not a parameter critique.
        msg = f"{PAUSED}{e.node_path or '(root)'}" if isinstance(e, WorkflowPaused) else error_text(e)
        return EvalOutcome(score=0.0, tags=["error"], gradient=TextualGradient(message=msg, severity=0.0))

    async def run(i: int, s: Sample) -> tuple[EvalContext, EvalOutcome]:
        if lead is not None and i:  # followers wait (bounded) for the leader to warm the prompt cache
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(lead.wait(), ms / 1000)
        try:
            return await sample(s)
        finally:
            if lead is not None and not i:
                lead.set()

    async def sample(s: Sample) -> tuple[EvalContext, EvalOutcome]:
        async with gate, run_context(**kw) as rc:
            t0 = time.perf_counter()
            try:
                out = await wf(s.input)
            except (Exception, WorkflowPaused) as e:  # 503, timeout, budget, pause: score 0, never crash the run
                outcome = failed(e)
                graph = getattr(wf, "_trace_graph", None)  # engine `Module`: static dataflow edges
                trace = WorkflowTrace(run_id=rc.run_id, frames=list(rc.trace.frames),
                                      edges=graph("")[2] if graph else [], prompt_registry=rc.trace.prompt_registry)  # fmt: skip
                ctx = EvalContext(sample_id=s.id, input=s.input, predicted=None, expected=s.expected, trace=trace,
                                  cost_microusd=trace.cost_microusd, latency_ms=(time.perf_counter() - t0) * 1000,
                                  error=outcome.gradient.message)  # fmt: skip
                return ctx, outcome
            arts = getattr(out, "artifacts", None)  # no `artifacts`: tables not recorded, `[T#]` unchecked
            tables = None if arts is None else tuple(arts.get("tables", ()))
            ctx = EvalContext(sample_id=s.id, input=s.input, predicted=out.response, expected=s.expected,
                              trace=out.trace, citations=tuple(out.citations), tables=tables,
                              cost_microusd=out.cost_microusd, latency_ms=out.latency_ms)  # fmt: skip
            try:
                return ctx, await criterion(ctx)
            except Exception as e:  # judge crash: ctx survives so the finished run's cost/latency still count
                return ctx, failed(e)

    return list(await asyncio.gather(*(run(i, s) for i, s in enumerate(samples))))


def _cold_keys(wf: Workflow) -> set[tuple[str, str]]:
    """`(model, prompt_cache_key)` of `wf`'s agents that no `Map` / `run_samples` leader has primed yet."""
    modules = getattr(wf, "named_modules", None)  # offline doubles have none: nothing to prime
    agents = [m for _, m in modules()] if modules else []
    return {(resolve_model(m.config.model), static_prefix(m)[1]) for m in agents if isinstance(m, Agent)} - _WARM


def scorecard(
    samples: Sequence[Sample],
    results: Sequence[tuple[EvalContext | None, EvalOutcome]],
    *,
    baseline: Scorecard | None = None,
    B: int = 2000,
    seed: int = 0,
) -> Scorecard:
    """Aggregate per-sample `(ctx, outcome)` results (aligned with `samples`) into a `Scorecard`.

    Lets callers evaluate a split in stages (e.g. `fit`'s canary then the rest) and gate once on the union.
    """
    outcomes = {s.id: o for s, (_, o) in zip(samples, results)}
    scores = {i: 0.0 if o.veto else o.score for i, o in outcomes.items() if o.veto or not math.isnan(o.score)}
    strata: dict[str, list[float]] = defaultdict(list)
    for s in samples:
        if s.id in scores:
            strata[s.stratum].append(scores[s.id])
    ran = [(c, o) for c, o in results if c is not None and c.error is None]
    paired = scores if baseline is None else {**{i: 0.0 for i in baseline.scores if i in outcomes}, **scores}
    costs = [c.cost_microusd for c, _ in ran]
    lat = [c.latency_ms for c, _ in ran]
    return Scorecard(
        n=len(samples),
        mean=_mean(scores.values()),
        scores=scores,
        outcomes=outcomes,
        per_stratum={k: _mean(v) for k, v in strata.items()},
        veto_rate=_mean(o.veto for o in outcomes.values()),
        citation_grounding_rate=_mean(not GROUNDING_TAGS.intersection(o.tags) for _, o in ran),
        cost_microusd_mean=_mean(costs),
        cost_microusd_total=sum(c.cost_microusd for c, _ in results if c is not None),
        latency_p50_ms=quantile(lat, 0.5) if lat else math.nan,
        latency_p95_ms=quantile(lat, 0.95) if lat else math.nan,
        vs_baseline=None if baseline is None else paired_bootstrap(paired, baseline.scores, B=B, seed=seed),
    )


__all__ = ["Scorecard", "evaluate", "run_samples", "scorecard"]
