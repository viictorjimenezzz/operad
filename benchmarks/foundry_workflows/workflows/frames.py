"""`FramesWorkflow` seed (Baseline B, `frames`): stock multi-hop retrieval -> audited synthesis.

    question -> IterativeRetrieve(fallback)   <= 3 hops: search -> s1-decision screen -> KnowledgeExpand -> HopAuditor;
                                              SQLPlanner rows [T#] only when hop 1 has no confident hit
             -> Fn(render_evidence)           $0: titled [C#] windows + [T#] rows
             -> VerifiedSynthesizer(writer)   luna (effort low) + $0 DraftAuditor, <= 1 patch

    uv run --no-sync python -m benchmarks.foundry_workflows.workflows.frames --split train --limit 2

Every prompt is a generic goal charter; nothing in it is specific to any split's questions.
"""

from __future__ import annotations

import argparse
import asyncio
import re
from typing import Any, Literal

from pydantic import BaseModel

from benchmarks.foundry_workflows import datasets
from operad import Agent, Configuration, Fn, Workflow
from operad.agents import VerifiedSynthesizer
from operad.agents.patterns import PATCH_RULE, HybridEvidence, IterativeRetrieve, PatchIn
from operad.agents.retrieval import ParallelMultiHopRetrieve
from operad.eval.seam import EvalContext
from operad.runtime.context import current_context

DB = SUITE = "frames"
Variant = Literal["stock", "v2"]
MAX_TABLE_ROWS = 40
# `catalog_digest(["frames"])` at revision 79d85774, frozen: the live digest orders tied enum values ('days' / 'hours')
# nondeterministically, which changes the SQLPlanner prompt and so its cassette key.
CATALOG = (
    "- frames (revision 79d85774)\n"
    "  table frames_multihop_entities (5400 rows): entity_row_id, doc_id, id_datasource, wiki_page_id:int, "
    "revision_id:int, published_at:ts, published_date:date, article_title, ko_family, entity_kind, subject_name, "
    "predicate, object_name, date_or_period, event_year:int, numeric_value:num, numeric_unit, location_or_nationality, "
    "article_char_count:int, infobox_field_count:int, wikitable_count:int, has_numeric_fact:bool, fact_text -- "
    "Benchmark panel dataset for frames (PK: entity_row_id)\n"
    "    ko_family values: 'relational_fact' | 'entity_profile' | 'list_or_record'\n"
    "    entity_kind values: 'person' | 'work' | 'catalog' | 'org' | 'place' | 'chronology' | 'taxon_or_concept' | "
    "'roster' | 'event' | 'ranking' (+2 more)\n"
    "    numeric_unit values: 'count' | 'USD' | 'm' | 'million' | 'years' | '£' | 'kg' | 'km' | 'days' | 'hours' "
    "(+9 more)"
)
_MARK = re.compile(r"\[([CT]\d+(?:\s*,\s*[CT]\d+)*)\]")


class Question(BaseModel):
    question: str


class Answer(BaseModel):
    answer: str


class WriteIn(PatchIn[Answer]):
    question: str
    evidence: str


class EvidenceText(BaseModel):
    text: str


class FramesWriter(Agent):
    input, output = WriteIn, Answer
    role = "You answer multi-hop factual questions from retrieved encyclopedia evidence."
    task = ("Answer `question` from `evidence` (article passages [C#] headed by their title; SQL rows [T#] when "
            "present): chain the facts each passage gives to reach one direct answer.")  # fmt: skip
    rules = (
        "Resolve each intermediate entity from the evidence before the final fact; do date and number arithmetic "
        "step by step.",
        "Give the answer in the form the question asks for (rounding, unit, wording) and end with "
        "'Final answer: <answer>'.",
        "Commit to one answer: when the evidence is incomplete, give the best-supported answer, never a refusal.",
    )
    pinned_rules = ("Cite each fact with the [C#]/[T#] aliases of its evidence only; never use quotation marks.",
                    PATCH_RULE)  # fmt: skip
    config = Configuration(model="gpt-6-luna", reasoning_effort="low", max_output_tokens=3072)


def render_evidence(x: HybridEvidence) -> EvidenceText:
    sc = current_context().sidecar  # type: ignore[union-attr]
    blocks = [f"[{w.alias}] {sc.get(w.alias).title}\n{w.text}" for w in x.evidence.windows]
    t = x.table
    if t.alias and t.rows:
        rows = "\n".join(" | ".join("" if v is None else str(v) for v in r) for r in t.rows[:MAX_TABLE_ROWS])
        blocks.append(f"[{t.alias}] SQL rows ({' | '.join(t.columns)})\n{rows}")
    return EvidenceText(text="\n\n".join(blocks) or "(no evidence found)")


class FramesWorkflow(Workflow[Question, Answer]):
    def __init__(self, catalog: str = CATALOG, *, straggler_grace_s: float | None = None, variant: Variant = "stock") -> None:
        super().__init__()  # straggler_grace_s: the per-hop deep reads' grace (None: spec digest unchanged)
        if variant == "v2":
            self.retrieve = ParallelMultiHopRetrieve(
                DB, tabular=catalog, tabular_mode="fallback", straggler_grace_s=straggler_grace_s, digest_chars=1200,
            )
        else:
            self.retrieve = IterativeRetrieve(DB, tabular=catalog, tabular_mode="fallback", straggler_grace_s=straggler_grace_s)
        self.evidence = Fn(render_evidence, input=HybridEvidence, output=EvidenceText)
        self.answer = VerifiedSynthesizer(FramesWriter())

    def forward(self, x):
        ev = self.evidence(self.retrieve(query=x.question))
        return self.answer(question=x.question, evidence=ev.text)


def to_record(ctx: EvalContext) -> dict[str, Any]:
    """Scorer record: cited / retrieved `id_datasource`s mapped to scorer doc ids (06 §3; ledger order)."""
    ids = datasets.source_doc_ids(SUITE)
    doc = {c.alias: ids.get(c.reference["identity"].get("id_datasource", ""), "") for c in ctx.citations}
    answer = ctx.predicted.answer if ctx.predicted is not None else ""
    cited = [m.strip() for g in _MARK.findall(answer) for m in g.split(",")]
    return {
        "answer": answer,
        "cited_doc_ids": [d for d in dict.fromkeys(doc.get(m, "") for m in cited) if d],
        "retrieved_doc_ids": [d for d in dict.fromkeys(doc.values()) if d],
    }


async def main(split: str, limit: int | None, concurrency: int, name: str, variant: Variant = "stock") -> None:
    from benchmarks.foundry_workflows.harness import run

    sc = await run(FramesWorkflow(variant=variant), SUITE, split, to_record=to_record, name=name, concurrency=concurrency, limit=limit)
    print(f"{name} {split} n={sc.n} judge_correct={sc.mean:.4f} grounding={sc.citation_grounding_rate:.2f} "
          f"p50={sc.latency_p50_ms / 1000:.1f}s p95={sc.latency_p95_ms / 1000:.1f}s cost_mean={sc.cost_microusd_mean:.0f}")  # fmt: skip


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="train", choices=("train", "val"))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--name", default="b_seed")
    ap.add_argument("--variant", default="stock", choices=("stock", "v2"))
    a = ap.parse_args()
    # run the importable module, not `__main__`: tool cassette keys and spec import paths use `__module__`
    from benchmarks.foundry_workflows.workflows import frames

    asyncio.run(frames.main(a.split, a.limit, a.concurrency, a.name, a.variant))
