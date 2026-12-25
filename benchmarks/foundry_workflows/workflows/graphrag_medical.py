"""`GraphRAGMedicalWorkflow` seed (Baseline B, `graphrag-medical`): planned search -> screened document reads -> audited synthesis.

    question -> SearchScreenRead(expand, deep)   question + QueryPlanner (luna) lexical/conceptual queries, RRF-fused ->
                                                 s1-decision relevance screen -> KnowledgeExpand reads around the approved
                                                 hits (<= 6 guideline sections)
             -> Fn(render_evidence)              $0: titled [C#] windows
             -> VerifiedSynthesizer(writer)      luna (effort low) + $0 DraftAuditor, <= 1 patch

    uv run --no-sync python -m benchmarks.foundry_workflows.workflows.graphrag_medical --split val --limit 2

Every Knowledge node is `fail_soft` (`SearchScreenRead`'s default); every prompt is a generic goal charter, nothing in it is specific to any split's
questions. The `graphrag_medical_regimens` table is not used: the official question types are prose reasoning,
summaries and generation over the guideline text, not regimen lookups.
"""

from __future__ import annotations

import argparse
import asyncio
import re
from typing import Any, Literal

from pydantic import BaseModel

from operad import Agent, Configuration, Fn, Router, Select, Workflow
from operad.agents import DecisionAgent, SearchScreenRead, VerifiedSynthesizer
from operad.agents.leaves import DecisionOut
from operad.agents.patterns import PATCH_RULE, PatchIn, _Graph
from operad.eval.seam import EvalContext
from operad.platform.knowledge import VerbatimSet
from operad.runtime.context import current_context

DB = SUITE = "graphrag-medical"
CASSETTE = "w5.graphrag-medical.jsonl"
LUNA_LOW = Configuration(model="gpt-6-luna", reasoning_effort="low")
LUNA_HIGH = Configuration(model="gpt-6-luna", reasoning_effort="high")
_MARK = re.compile(r"\[(C\d+(?:\s*,\s*C\d+)*)\]")
Variant = Literal["stock", "v2"]


class Question(BaseModel):
    question: str


class Answer(BaseModel):
    answer: str


class WriteIn(PatchIn[Answer]):
    question: str
    evidence: str


class EvidenceText(BaseModel):
    text: str


class ScopeRoute(BaseModel):
    label: Literal["direct_qa", "requested_artifact"]


SCOPE_CRITERIA = {
    "direct_qa": (
        "Asks a factual, explanatory, reasoning, comparison, or summary question (e.g. what, why, how, which, when, "
        "explain, summarize, compare) without requesting a drafted named clinical document."
    ),
    "requested_artifact": (
        "Explicitly asks to write, draft, compose, transform, rewrite, generate, or create a clinical document or "
        "artifact such as a discharge summary, pathology report, clinical note, referral letter, care plan, patient "
        "handout, dialogue, or structured checklist."
    ),
}


def scope_label(d: DecisionOut) -> ScopeRoute:
    return ScopeRoute(label="requested_artifact" if d.choice == "requested_artifact" else "direct_qa")


class _ScopeDecide(_Graph):
    def forward(self, x):
        return self.label(self.decide(self.q(x)))


class MedicalWriter(Agent):
    input, output = WriteIn, Answer
    role = "You answer questions about cancer care from clinical guidelines written for patients."
    task = ("Answer `question` from `evidence` (guideline passages [C#] headed by their guideline title): give the "
            "points it asks for, each as the guideline states it, in the form it asks for.")  # fmt: skip
    rules = (
        "Cover every part of the question: each test, treatment, risk, step or reason the passages give for it.",
        "Keep to what the question asks: no background, side notes or advice it did not request.",
        "Write plain prose, short and direct; for a requested piece of writing (a note, plan, letter or explanation) "
        "produce that piece, grounded in the passages.",
        "When the passages cover the topic only in part, answer from what they state; never refuse.",
    )
    pinned_rules = ("Cite each fact with the [C#] aliases of its evidence only; never use quotation marks.", PATCH_RULE)
    config = LUNA_LOW


class DirectMedicalWriter(Agent):
    input, output = WriteIn, Answer
    role = "You answer clinical questions concisely and accurately from patient care guidelines."
    task = ("Answer `question` directly from `evidence` (guideline passages [C#] headed by their guideline title): "
            "state ONLY the exact core answer asked in 1 to 2 dense, direct sentences.")  # fmt: skip
    rules = (
        "State every specific item, mechanism, test, therapy, risk factor, or clinical rationale the question asks for, "
        "using the exact clinical terms from `evidence`.",
        "Match length tightly to the question: 1 crisp sentence (about 10 to 22 words) for a direct factual or focused "
        "reasoning question, or 2 dense sentences (about 22 to 48 words) for a multi-part summary question; never add "
        "preamble, restating of the question, background context, caveats, disclaimers, or side-notes.",
        "Every single clause must directly answer what was asked; omit tangential details not requested by the question.",
        "When the passages cover the topic only in part, state what they support directly; never refuse.",
    )
    pinned_rules = (
        "Cite each fact with individual [C#] aliases from `evidence` only (e.g. [C1] [C2], never ranges or comma lists); "
        "never use quotation marks.",
        PATCH_RULE,
    )
    config = LUNA_HIGH


class ArtifactMedicalWriter(Agent):
    input, output = WriteIn, Answer
    role = "You draft high-density, guideline-grounded clinical documents."
    task = ("Produce the exact clinical document or artifact `question` requests (such as a discharge summary, "
            "pathology report, clinical note, referral letter, care plan, or checklist) packed with concrete clinical "
            "facts from `evidence` (guideline passages [C#] headed by their guideline title).")  # fmt: skip
    rules = (
        "Maximize concrete guideline-grounded clinical facts: include every relevant specific test, biomarker, staging "
        "or grading criterion, drug/regimen, procedure, monitoring/follow-up schedule, side effect, and red-flag warning "
        "present in `evidence` that belongs in the requested artifact.",
        "Eliminate ALL boilerplate filler: no generic greetings, sign-offs, placeholder brackets (like [Name]/[Date]), "
        "meta-commentary, or vague generic advice not grounded in `evidence`; every sentence must carry specific clinical content.",
        "Keep the artifact tight and well-structured (about 100 to 145 words) using brief labeled sections or compact prose.",
        "When the passages cover a section only in part, include what they state directly; never refuse.",
    )
    pinned_rules = (
        "Cite each fact with individual [C#] aliases from `evidence` only (e.g. [C1] [C2], never ranges or comma lists); "
        "never use quotation marks.",
        PATCH_RULE,
    )
    config = LUNA_HIGH


def render_evidence(x: VerbatimSet) -> EvidenceText:
    sc = current_context().sidecar  # type: ignore[union-attr]
    blocks = [f"[{w.alias}] {sc.get(w.alias).title}\n{w.text}" for w in x.windows]
    return EvidenceText(text="\n\n".join(blocks) or "(no evidence found)")


class GraphRAGMedicalWorkflow(Workflow[Question, Answer]):
    def __init__(self, *, variant: Variant = "stock") -> None:
        super().__init__()
        self.retrieve = SearchScreenRead(DB, expand=True, deep=True)
        self.retrieve.planner.config = LUNA_LOW
        self.evidence = Fn(render_evidence, input=VerbatimSet, output=EvidenceText)
        if variant == "v2":
            selector = _ScopeDecide(
                WriteIn, ScopeRoute,
                q=Select(WriteIn, Question, question="question"),
                decide=DecisionAgent(
                    input=Question,
                    task="Classify whether `question` asks a direct question or explicitly requests drafting a clinical document/artifact.",
                    criteria=SCOPE_CRITERIA,
                ),
                label=Fn(scope_label, input=DecisionOut, output=ScopeRoute),
            )
            self.answer = Router(selector, {
                "direct_qa": VerifiedSynthesizer(DirectMedicalWriter()),
                "requested_artifact": VerifiedSynthesizer(ArtifactMedicalWriter()),
            })
        else:
            self.answer = VerifiedSynthesizer(MedicalWriter())

    def forward(self, x):
        ev = self.evidence(self.retrieve(query=x.question))
        return self.answer(question=x.question, evidence=ev.text)


def to_record(ctx: EvalContext) -> dict[str, Any]:
    """Scorer record: the answer + cited / retrieved `id_datasource`s (diagnostic only: the scorer is answer-based)."""
    doc = {c.alias: c.reference["identity"].get("id_datasource", "") for c in ctx.citations}
    answer = ctx.predicted.answer if ctx.predicted is not None else ""
    cited = [m.strip() for g in _MARK.findall(answer) for m in g.split(",")]
    return {
        "answer": answer,
        "cited_doc_ids": [d for d in dict.fromkeys(doc.get(m, "") for m in cited) if d],
        "retrieved_doc_ids": [d for d in dict.fromkeys(doc.values()) if d],
    }


async def main(split: str, limit: int | None, concurrency: int, name: str, judge_votes: int = 1, variant: Variant = "stock") -> None:
    """`harness.run` in this suite's W5 cassette."""
    from benchmarks.foundry_workflows import harness

    sc = await harness.run(GraphRAGMedicalWorkflow(variant=variant), SUITE, split, to_record=to_record, name=name, limit=limit,
                           concurrency=concurrency, cassette=CASSETTE, judge_votes=judge_votes)
    print(f"{name} {split} n={sc.n} answer_correctness={sc.mean:.4f} p50={sc.latency_p50_ms / 1000:.1f}s "
          f"p95={sc.latency_p95_ms / 1000:.1f}s cost_mean={sc.cost_microusd_mean:.0f}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="val", choices=("train", "val"))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--name", default="w5_b_seed")
    ap.add_argument("--judge-votes", type=int, default=1)
    ap.add_argument("--variant", default="stock", choices=("stock", "v2"))
    a = ap.parse_args()
    # run the importable module, not `__main__`: tool cassette keys and spec import paths use `__module__`
    from benchmarks.foundry_workflows.workflows import graphrag_medical

    asyncio.run(graphrag_medical.main(a.split, a.limit, a.concurrency, a.name, a.judge_votes, a.variant))
