"""Gate 2 Baseline C: a blind post-hoc LLM rewriter in place of the seed's `VerifiedSynthesizer` (enterpriserag).

    uv run --no-sync python -m benchmarks.foundry_workflows.gates baseline-c

Arm V = the Gate 1 enterprise seed arm: its writer runs inside `VerifiedSynthesizer` ($0 `DraftAuditor`, a patch
turn only when the draft fails it: fast-finalize). Arm C = `blind(seed)`: the same writer drafts once, then
`BlindRewriter` always rewrites it from question + draft, NOT the evidence, with no audit. `gates.baseline_c` runs C
in V's cassette (identical retrieval) and writes the paired comparison.
"""

from __future__ import annotations

from pydantic import BaseModel

from benchmarks.foundry_workflows.workflows import enterprise as ent
from operad.core import Agent, Configuration, Workflow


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


class BlindRevise(Workflow[ent.SynthIn, ent.Answer]):
    def __init__(self, writer: Agent) -> None:
        super().__init__()
        self.draft, self.rewrite = writer, BlindRewriter()

    def forward(self, x):
        return self.rewrite(question=x.question, draft=self.draft(x).answer)


def blind(seed: ent.EnterprisePolicyWorkflow) -> ent.EnterprisePolicyWorkflow:
    """Arm C: `seed` with its `VerifiedSynthesizer` replaced by `BlindRevise` over the same writer."""
    seed.answer = BlindRevise(seed.answer.loop.body.writer)
    return seed
