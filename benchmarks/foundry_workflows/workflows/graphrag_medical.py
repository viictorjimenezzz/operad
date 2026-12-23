"""`GraphRAGMedicalWorkflow` seed (Baseline B, `graphrag-medical`): planned search -> screened document reads -> audited synthesis.

    question -> SearchScreenRead(expand, deep)   question + QueryPlanner (luna) lexical/conceptual queries, RRF-fused ->
                                                 s1-decision relevance screen -> KnowledgeExpand reads around the approved
                                                 hits (<= 6 guideline sections)
             -> Fn(render_evidence)              $0: titled [C#] windows
             -> VerifiedSynthesizer(writer)      luna (effort low) + $0 DraftAuditor, <= 1 patch

    uv run --no-sync python -m benchmarks.foundry_workflows.workflows.graphrag_medical --split val --limit 2

Every Knowledge node is `fail_soft`; every prompt is a generic goal charter, nothing in it is specific to any split's
questions. The `graphrag_medical_regimens` table is not used: the official question types are prose reasoning,
summaries and generation over the guideline text, not regimen lookups.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from typing import Any

from pydantic import BaseModel

from operad import Agent, Configuration, Fn, Workflow
from operad.agents import SearchScreenRead, VerifiedSynthesizer
from operad.agents.patterns import PATCH_RULE, PatchIn
from operad.eval.seam import EvalContext
from operad.platform.knowledge import VerbatimSet
from operad.runtime.context import current_context

DB = SUITE = "graphrag-medical"
CASSETTE = "w5.graphrag-medical.jsonl"
LUNA_LOW = Configuration(model="gpt-6-luna", reasoning_effort="low")
_MARK = re.compile(r"\[(C\d+(?:\s*,\s*C\d+)*)\]")


class Question(BaseModel):
    question: str


class Answer(BaseModel):
    answer: str


class WriteIn(PatchIn[Answer]):
    question: str
    evidence: str


class EvidenceText(BaseModel):
    text: str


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


def render_evidence(x: VerbatimSet) -> EvidenceText:
    sc = current_context().sidecar  # type: ignore[union-attr]
    blocks = [f"[{w.alias}] {sc.get(w.alias).title}\n{w.text}" for w in x.windows]
    return EvidenceText(text="\n\n".join(blocks) or "(no evidence found)")


class GraphRAGMedicalWorkflow(Workflow[Question, Answer]):
    def __init__(self) -> None:
        super().__init__()
        self.retrieve = SearchScreenRead(DB, expand=True, deep=True)
        self.retrieve.planner.config = LUNA_LOW
        self.retrieve.search.body.fail_soft = self.retrieve.read.fail_soft = True
        self.evidence = Fn(render_evidence, input=VerbatimSet, output=EvidenceText)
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


async def main(split: str, limit: int | None, concurrency: int, name: str, judge_votes: int = 1) -> None:
    """`harness.run` in this suite's W5 cassette; the judge's cost comes from its own gateway clients (one per vote)."""
    from benchmarks.foundry_workflows import harness, scorers

    sc = await harness.run(GraphRAGMedicalWorkflow(), SUITE, split, to_record=to_record, name=name, limit=limit,
                           concurrency=concurrency, cassette=CASSETTE, judge_votes=judge_votes)
    path = harness.RESULTS / f"{name}.{SUITE}.{split}{'' if limit is None else f'.limit{limit}'}.json"
    out = json.loads(path.read_text())
    out["judge_cost_microusd"] = sum(scorers._grb_gateway(asyncio.get_running_loop(), i).cost_microusd for i in range(judge_votes))
    path.write_text(json.dumps(out, indent=1))
    print(f"{name} {split} n={sc.n} answer_correctness={sc.mean:.4f} p50={sc.latency_p50_ms / 1000:.1f}s "
          f"p95={sc.latency_p95_ms / 1000:.1f}s cost_mean={sc.cost_microusd_mean:.0f} judge={out['judge_cost_microusd']}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="val", choices=("train", "val"))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--name", default="w5_b_seed")
    ap.add_argument("--judge-votes", type=int, default=1)
    a = ap.parse_args()
    # run the importable module, not `__main__`: tool cassette keys and spec import paths use `__module__`
    from benchmarks.foundry_workflows.workflows import graphrag_medical

    asyncio.run(graphrag_medical.main(a.split, a.limit, a.concurrency, a.name, a.judge_votes))
