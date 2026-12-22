"""Gate 2 Baseline C: blind post-hoc LLM rewriter appended after the seed workflow (enterpriserag val).

    uv run --no-sync python -m benchmarks.foundry_workflows.baseline_c

Arm B = `EnterprisePolicyWorkflow` replayed; arm C = seed -> `BlindRewriter` (sees question + draft, NOT the evidence).
Runs under private copies of the suite and judge cassettes (`cassettes/baseline_c.*.jsonl`).
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx
from pydantic import BaseModel

from benchmarks.foundry_workflows import datasets, harness
from benchmarks.foundry_workflows.bridge import Bridge
from benchmarks.foundry_workflows.workflows import enterprise as ent
from operad.core import Agent, Configuration, Workflow
from operad.eval.evaluate import evaluate
from operad.eval.stats import paired_bootstrap
from operad.optim.losses import CitationGroundingLoss, CompositeCriterion
from operad.utils.cassette import CassetteSession, cassette_context

SUITE, SPLIT = "enterpriserag", "val"
CASSETTE = harness.CASSETTES / "baseline_c.enterpriserag.jsonl"
JUDGE = harness.CASSETTES / "baseline_c.judge.jsonl"


class RewriteIn(BaseModel):
    question: str
    draft: str


class BlindRewriter(Agent):
    input, output = RewriteIn, ent.Answer
    role = "You are an expert editor who improves answers to questions."
    task = "Rewrite `draft` into a better final answer to `question`: clearer, more complete and more precise."
    rules = (
        "Keep every factual claim and every [C#] citation marker that the draft already makes.",
        "Reply with the final answer text only.",
    )
    config = Configuration(model="gpt-6-luna")


class RewrittenWorkflow(Workflow[ent.Question, ent.Answer]):
    def __init__(self, seed: ent.EnterprisePolicyWorkflow) -> None:
        super().__init__()
        self.seed = seed
        self.rewrite = BlindRewriter()

    def forward(self, x):
        draft = self.seed(x)
        return self.rewrite(question=x.question, draft=draft.answer)


async def arm(wf: Any, name: str, samples) -> dict[str, Any]:
    await wf.abuild()
    judge_cache = CassetteSession(JUDGE)
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(150.0)) as http:
            with cassette_context(CASSETTE, "record_missing"):
                crit = harness.SuiteCriterion(SUITE, ent.to_record, Bridge(http), judge_cache)
                t0 = time.monotonic()
                sc = await evaluate(wf, samples, CompositeCriterion([crit, CitationGroundingLoss()]), concurrency=2)
    finally:
        judge_cache.close()
    out = harness.summary(sc, crit, suite=SUITE, split=SPLIT, name=name, wall_s=time.monotonic() - t0)
    (harness.RESULTS / f"{name}.{SUITE}.{SPLIT}.json").write_text(json.dumps(out, indent=1))
    print(name, out["primary_mean"], out["citation_grounding_rate"], out["cost_microusd_mean"], out["latency_p50_ms"], out["latency_p95_ms"])
    return out


async def main() -> None:
    await ent.load_doc_ids()
    samples = datasets.load(SUITE, SPLIT)
    b = await arm(await ent.make(), "baseline_c_breplay", samples)
    c = await arm(RewrittenWorkflow(await ent.make()), "baseline_c", samples)
    bs = paired_bootstrap(c["scores"], b["scores"])
    print("C vs B", bs)
    (harness.RESULTS / "baseline_c.enterpriserag.val.json").write_text(
        json.dumps({**c, "vs_b_replay": bs.model_dump()}, indent=1))


if __name__ == "__main__":
    asyncio.run(main())
