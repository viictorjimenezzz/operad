"""Shared live runner: any built `Module` on a `"Benchmark"` split, scored by the official suite scorer.

Every run happens inside `cassette_context(cassettes/<suite>.jsonl, "record_missing", replay_errors=True)`, so
Knowledge and LLM effects recorded once replay at `$0`, recorded errors included (never retried or overwritten);
enterpriserag judge verdicts are memoised in `cassettes/judge.jsonl` by `(sample_id, answer)` digest, so a
replayed run reproduces its `Scorecard` byte-for-byte.

    sc = await run(wf, "t2-ragbench", "val", to_record=my_to_record, name="b_seed")

`to_record(ctx) -> dict` maps a workflow output (`ctx.predicted`, `ctx.trace`, `ctx.citations`) to the scorer
record (`answer`, `cited_doc_ids`, `retrieved_doc_ids`, `cited_excerpts`). Results land in
`results/<name>.<suite>.<split>.json` (summary + per-sample secondary metrics; no gold answers).
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from collections.abc import AsyncIterator, Callable
from itertools import zip_longest
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx

from benchmarks.foundry_workflows import datasets, scorers
from benchmarks.foundry_workflows.bridge import Bridge, Usage
from operad.eval.evaluate import Scorecard, evaluate
from operad.eval.seam import EvalContext, EvalOutcome, Sample, TextualGradient
from operad.optim.losses import CitationGroundingLoss, CompositeCriterion
from operad.utils.cassette import CassetteSession, cassette_context

HERE = Path(__file__).resolve().parent
CASSETTES = HERE / "cassettes"
RESULTS = HERE / "results"

ToRecord = Callable[[EvalContext], dict[str, Any]]


class SuiteCriterion:
    """Official suite scorer as an `operad` criterion; secondary metrics are kept in `self.details`."""

    name = "suite"
    veto = False

    def __init__(self, suite: str, to_record: ToRecord, bridge: Bridge, judge_cache: CassetteSession) -> None:
        self.suite, self.to_record, self.bridge, self.judge_cache = suite, to_record, bridge, judge_cache
        self.details: dict[str, dict[str, Any]] = {}
        self.judge_usage = Usage()

    async def _judge(self, sample: Sample, answer: str) -> dict[str, Any]:
        key = "judge:" + hashlib.sha256(json.dumps([sample.id, answer]).encode()).hexdigest()
        if (hit := self.judge_cache.get(key)) is not None:
            return hit
        verdict = await scorers.JUDGES[self.suite](lambda b, op: self.bridge.respond(b, op, self.judge_usage), sample, answer)
        self.judge_cache.put(key, "judge", verdict)
        return verdict

    async def __call__(self, ctx: EvalContext) -> EvalOutcome:
        sample = Sample(id=ctx.sample_id, input=ctx.input, expected=ctx.expected)
        record = self.to_record(ctx)
        if self.suite in scorers.JUDGES and record.get("answer", "").strip():
            record["judge"] = await self._judge(sample, record["answer"])
        s = scorers.score(self.suite, sample, record)
        self.details[ctx.sample_id] = {"score": s, "cited_doc_ids": record.get("cited_doc_ids", [])}
        if s["primary"] is None:  # scorer excludes the item (e.g. t2 verified manifest "excluded"): unrated, not 0
            return EvalOutcome(score=math.nan, tags=["unrated"])
        primary = float(s["primary"])
        return EvalOutcome(score=primary, gradient=TextualGradient(
            message=f"{scorers.PRIMARY[self.suite]}={primary:.3f}", severity=1.0 - primary))


def _ms(v: float) -> int | None:
    return None if math.isnan(v) else round(v)


def _interleave(samples: list[Sample]) -> list[Sample]:
    """Round-robin across strata so `limit=N` covers every stratum (loaders return stratum-sorted rows)."""
    by: dict[str, list[Sample]] = {}
    for s in samples:
        by.setdefault(s.stratum, []).append(s)
    return [s for row in zip_longest(*by.values()) for s in row if s is not None]


def summary(sc: Scorecard, crit: SuiteCriterion, *, suite: str, split: str, name: str, wall_s: float) -> dict[str, Any]:
    keys = sorted({k for d in crit.details.values() for k, v in d["score"].items() if isinstance(v, (int, float))})
    secondary = {k: round(sum(vs) / len(vs), 4) for k in keys if (vs := [d["score"][k] for d in crit.details.values()
                                                                          if isinstance(d["score"].get(k), (int, float))])}
    return {
        "name": name, "suite": suite, "split": split, "n": sc.n, "primary_metric": scorers.PRIMARY[suite],
        "primary_mean": round(sc.mean, 4), "per_stratum": {k: round(v, 4) for k, v in sorted(sc.per_stratum.items())},
        "secondary": secondary, "citation_grounding_rate": round(sc.citation_grounding_rate, 4), "veto_rate": sc.veto_rate,
        "errors": sum("error" in o.tags for o in sc.outcomes.values()),
        "cost_microusd_mean": round(sc.cost_microusd_mean, 1), "cost_microusd_total": sc.cost_microusd_total,
        "judge_cost_microusd": crit.judge_usage.cost_microusd,
        "latency_p50_ms": _ms(sc.latency_p50_ms), "latency_p95_ms": _ms(sc.latency_p95_ms),
        "vs_baseline": None if sc.vs_baseline is None else sc.vs_baseline.model_dump(), "wall_s": round(wall_s, 1),
        "scores": sc.scores, "tags": {i: o.tags for i, o in sc.outcomes.items() if o.tags},
    }


async def run(
    wf: Any,
    suite: str,
    split: str,
    *,
    to_record: ToRecord,
    name: str,
    concurrency: int = 2,
    limit: int | None = None,
    baseline: Scorecard | None = None,
    mode: str = "record_missing",
    cassette: str | None = None,
) -> Scorecard:
    """Evaluate `wf` on `split` under the suite cassette (or `cassettes/<cassette>`) and write
    `results/<name>.<suite>.<split>.json`."""
    samples = _interleave(datasets.load(suite, split))[:limit]
    await wf.abuild()
    judge_cache = CassetteSession(CASSETTES / "judge.jsonl")  # plain session: must not shadow the suite cassette
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(150.0)) as http:
            with cassette_context(CASSETTES / (cassette or f"{suite}.jsonl"), mode, replay_errors=True):
                crit = SuiteCriterion(suite, to_record, Bridge(http), judge_cache)
                t0 = time.monotonic()
                sc = await evaluate(wf, samples, CompositeCriterion([crit, CitationGroundingLoss()]),
                                    concurrency=concurrency, baseline=baseline)
    finally:
        judge_cache.close()
    RESULTS.mkdir(exist_ok=True)
    out = summary(sc, crit, suite=suite, split=split, name=name, wall_s=time.monotonic() - t0)
    (RESULTS / f"{name}.{suite}.{split}{'' if limit is None else f'.limit{limit}'}.json").write_text(json.dumps(out, indent=1))
    return sc


@asynccontextmanager
async def criterion(suite: str, to_record: ToRecord) -> AsyncIterator[CompositeCriterion]:
    """`run()`'s criterion (suite scorer + `CitationGroundingLoss`) for callers that drive `evaluate`
    themselves, e.g. `operad.train.fit(..., cassette_path=CASSETTES / f"{suite}.jsonl")`."""
    judge_cache = CassetteSession(CASSETTES / "judge.jsonl")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(150.0)) as http:
            yield CompositeCriterion([SuiteCriterion(suite, to_record, Bridge(http), judge_cache), CitationGroundingLoss()])
    finally:
        judge_cache.close()


def baseline_a_scores(suite: str, split: str = "val") -> dict[str, float]:
    """Per-sample scores of the committed Day-0 Baseline A run on the suite's CURRENT primary metric
    (for `paired_bootstrap`); items the scorer leaves unscored (None) are omitted, as in `SuiteCriterion`."""
    path = HERE / f"baselines/day0_monolithic.{suite}.{split}.jsonl"
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    key = scorers.PRIMARY[suite]
    return {r["id"]: float(r["score"][key]) for r in rows if r["score"].get(key) is not None}
