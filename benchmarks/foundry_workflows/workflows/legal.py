"""`LegalSpanWorkflow` (Baseline B seed, `legalbench-rag`): scoped search-screen-read -> verbatim spans -> $0 alignment.

    KnowledgeSearch(top_k=16, global) -> pick_document ($0 rank-weighted vote: the named contract)
    -> ScopedSearch(top_k=16, DocumentElement only, inside that document)
    -> DecisionBatchScorer(s1-decision: clause_relevance x exact_answer_span x exception_carveout) -> approve ($0)
    -> read ($0, full verbatim elements) -> SpanExtractor (gpt-6-luna)
    -> SpanAligner ($0: `matches_quote()` gate, exact source boundaries, drop the rest)

`SearchScreenRead` is this archetype, but it cannot scope a search to one document or kind, and its `approve`
reads only a `relevance` axis, so the steps are wired here explicitly.

    uv run --no-sync python -m benchmarks.foundry_workflows.workflows.legal --split train --limit 8 --name b_iter1

Only generic span-boundary rules; nothing here is tuned to a val/holdout question.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import unicodedata
from functools import cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from benchmarks.foundry_workflows import harness
from benchmarks.foundry_workflows.datasets import SOURCE_DESCRIPTIONS, source_doc_ids
from operad import Agent, Configuration, DecisionBatchScorer, Fn, KnowledgeSearch, Workflow, matches_quote
from operad.agents import BatchIn, ScoredItem
from operad.eval.seam import EvalContext
from operad.platform.knowledge import Evidence, EvidenceSet, ReadRequest, _SearchNode, knowledge_client
from operad.platform.sidecar import ArtifactSidecar, BindTicket
from operad.runtime.context import current_context

SUITE = "legalbench-rag"
ELEMENT = "uth.src.dbelement.document.element.DocumentElement"  # verbatim source text (claims are paraphrases)
MAX_READ = 6  # approved passages handed to the extractor
FALLBACK_READ = 3  # top passages by relevance when the screen approves none
CARD_CHARS = 600  # passage text shown to the s1 screen
MIN_SPAN_CHARS = 20


@cache
def _titles() -> dict[str, str]:
    """`id_datasource -> document title` from the publication's source descriptions (search hits carry none)."""
    docs = json.loads(Path(str(SOURCE_DESCRIPTIONS).format(suite=SUITE)).read_text())["documents"]
    return {d["root_source"]["id_datasource"]: d.get("title") or d["filename"] for d in docs}


AXES = {
    "clause_relevance": {
        "instructions": "Does this passage come from the document the context names, and does it concern the provision "
        "or topic the context asks about?",
        "criteria": {"relevant": "Same named document and on the asked topic.",
                     "irrelevant": "Another document, or an unrelated part of it."},
    },
    "exact_answer_span": {
        "instructions": "Does the passage text itself contain the operative wording that answers the context's question "
        "(the clause, definition, condition or statement that settles it)?",
        "criteria": {"answers": "Contains the answering wording.", "lacks": "Only mentions the topic or points elsewhere."},
    },
    "exception_carveout": {
        "instructions": "Does the passage state an exception, limitation, condition or carve-out to the provision the "
        "context asks about?",
        "criteria": {"carveout": "States such a qualification.", "none": "No qualification of that provision."},
    },
}  # fmt: skip


# -- I/O models ---------------------------------------------------------------------------------
class Question(BaseModel):
    question: str


class Passage(BaseModel):
    alias: str
    section: str
    text: str


class ExtractIn(BaseModel):
    question: str
    document: str
    passages: list[Passage]


class Span(BaseModel):
    alias: str
    quote: str


class SpanDraft(BaseModel):
    rationale: str
    answer: str
    spans: list[Span]


class Answer(BaseModel):
    answer: str
    spans: list[Span]


class Located(BaseModel):
    question: str
    evidence: list[Evidence]


class ScopedQuery(BaseModel):
    query: str
    document: str
    id_database: str
    id_datasource: str


class CardIn(BaseModel):
    question: str
    document: str
    evidence: list[Evidence]


class Screened(BaseModel):
    query: str
    evidence: list[Evidence]
    scores: list[ScoredItem]


class ReadIn(BaseModel):
    question: str
    document: str
    request: ReadRequest


# -- platform node ------------------------------------------------------------------------------
class ScopedSearch(_SearchNode):
    """Search restricted to one source document and to verbatim `DocumentElement`s (same binding as KnowledgeSearch)."""

    input, output = ScopedQuery, EvidenceSet

    async def _answer(self, sc: ArtifactSidecar, ticket: BindTicket, x: ScopedQuery) -> EvidenceSet:
        pin = await self._pin(sc)
        hits = await knowledge_client().search(
            self.database, x.query, mode=self.mode, limit=self.top_k, publication_id=pin.publication_id,
            model=ELEMENT, source={"id_database": x.id_database, "id_datasource": x.id_datasource},
        )  # fmt: skip
        bound = await self._bind(ticket, sc, pin, hits.objects)
        items = [Evidence(alias=b.alias, handle=b.handle, title=b.title, receipt=sc.receipt(b.alias)) for b in bound]
        return EvidenceSet(items=items, receipts=[e.receipt for e in items])


# -- $0 transforms ------------------------------------------------------------------------------
def topic(question: str) -> str:
    """The asked part of a `Consider <document>; <question>` query (the whole query otherwise)."""
    head, sep, tail = question.partition(";")
    return tail.strip() if sep and tail.strip() else question


def pick_document(x: Located) -> ScopedQuery:
    """$0 reciprocal-rank vote over the global hits' source documents: the document the question names."""
    sc = current_context().sidecar
    votes: dict[tuple[str, str], float] = {}
    for rank, e in enumerate(x.evidence):
        ident = sc.get(e.alias).reference["identity"]
        key = (ident["id_database"], ident["id_datasource"])
        votes[key] = votes.get(key, 0.0) + 1.0 / (rank + 2)
    db, ds = max(votes, key=votes.__getitem__)
    return ScopedQuery(query=topic(x.question), document=_titles().get(ds, ""), id_database=db, id_datasource=ds)


def cards(x: CardIn) -> BatchIn:
    """Screen items: alias, section and the head of each scoped passage; context names question and document."""
    sc = current_context().sidecar
    items = []
    for e in x.evidence:
        b = sc.get(e.alias)
        text = " ".join(b.text.split())
        items.append(f"[{b.alias}] section: {b.section_path or '-'} | {text[:CARD_CHARS]}")
    return BatchIn(items=items, context=f"Document: {x.document}\nQuestion: {x.question}")


def _p(s: ScoredItem, axis: str, label: str) -> float:
    return s.scores[axis].probabilities.get(label, 0.0)


def approve(x: Screened) -> ReadRequest:
    """Relevant passages that answer or qualify the provision, most probable first; top relevant when none pass."""
    rank = sorted(x.scores, key=lambda s: -(_p(s, "clause_relevance", "relevant")
                                             * max(_p(s, "exact_answer_span", "answers"), _p(s, "exception_carveout", "carveout"))))  # fmt: skip
    keep = [s for s in rank if s.scores["clause_relevance"].choice == "relevant"
            and (s.scores["exact_answer_span"].choice == "answers" or s.scores["exception_carveout"].choice == "carveout")]  # fmt: skip
    if not keep:
        keep = sorted(x.scores, key=lambda s: -_p(s, "clause_relevance", "relevant"))[:FALLBACK_READ]
    return ReadRequest(aliases=[x.evidence[s.index].alias for s in keep[:MAX_READ]], focus=x.query)


def read_passages(x: ReadIn) -> ExtractIn:
    """Full verbatim text of each approved element, screen rank order (no network: the sidecar holds it)."""
    sc = current_context().sidecar
    bs = [sc.get(a) for a in dict.fromkeys(x.request.aliases)]
    return ExtractIn(question=x.question, document=x.document,
                     passages=[Passage(alias=b.alias, section=b.section_path or "", text=b.text) for b in bs])  # fmt: skip


_ASCII = str.maketrans({**dict.fromkeys("‘’‚‛′", "'"), **dict.fromkeys("“”„‟″", '"'), **dict.fromkeys("‐‑‒–—―−", "-")})
_ELLIPSIS = re.compile(r"\s*(?:\[\s*(?:…|\.\.\.)\s*\]|…|\.\.\.)\s*")
_EDGE = " \t\r\n\"'“”‘’"


def _fold(text: str) -> tuple[str, list[int]]:
    """NFKC + ascii quotes/dashes + casefold + collapsed whitespace, with a map back to raw offsets."""
    chars: list[str] = []
    index: list[int] = []
    space = True
    for i, ch in enumerate(text):
        for c in unicodedata.normalize("NFKC", ch).translate(_ASCII).casefold():
            if c.isspace():
                if space:
                    continue
                c, space = " ", True
            else:
                space = False
            chars.append(c)
            index.append(i)
    return "".join(chars), index


def locate(quote: str, text: str) -> tuple[int, int] | None:
    """Exact `text[start:end]` of `quote` (modulo case/whitespace/quote chars), sentence-final punctuation kept."""
    q = _fold(quote.strip(_EDGE))[0].strip()
    if not q:
        return None
    folded, index = _fold(text)
    at = folded.find(q)
    if at < 0:
        q = q.rstrip(".,;:")
        at = folded.find(q) if q else -1
        if at < 0:
            return None
    start, end = index[at], index[at + len(q) - 1] + 1
    if end < len(text) and text[end] in ".;:" and not q.endswith(text[end]):
        end += 1
    return start, end


def align_spans(x: SpanDraft) -> Answer:
    """$0 SpanAligner: each quote piece must pass `matches_quote()` against a read source; boundaries are re-cut
    from that source so excerpts are byte-exact. Unverifiable pieces are dropped; overlaps merge."""
    sc = current_context().sidecar
    bindings = {b.alias: b for b in sc.citations()}
    found: dict[str, list[tuple[int, int]]] = {}
    for s in x.spans:
        alias = s.alias.strip("[] ")
        order = [bindings[alias]] if alias in bindings else []
        order += [b for a, b in bindings.items() if a != alias]  # a misattributed quote is re-homed, never kept unverified
        for piece in _ELLIPSIS.split(s.quote):
            if len(piece.strip(_EDGE)) < MIN_SPAN_CHARS:
                continue
            for b in order:
                if matches_quote(piece, b.text) and (loc := locate(piece, b.text)) is not None:
                    found.setdefault(b.alias, []).append(loc)
                    break
    spans = []
    for alias, locs in found.items():
        merged: list[list[int]] = []
        for a, e in sorted(locs):
            if merged and a <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], e)
            else:
                merged.append([a, e])
        spans += [Span(alias=alias, quote=bindings[alias].text[a:e]) for a, e in merged]
    marks = "".join(f"[{a}]" for a in found)
    return Answer(answer=f"{x.answer.strip()} {marks}".strip(), spans=spans)


# -- cognitive leaf -----------------------------------------------------------------------------
class SpanExtractor(Agent):
    """Question + verbatim passages -> the minimal exact passages that answer it."""

    input, output = ExtractIn, SpanDraft
    config = Configuration(model="gpt-6-luna", reasoning_effort="low")
    role = "You locate the exact contract or policy text that answers a legal question."
    task = (
        "Find the passage text that answers the question, from the document the question names, and return it as "
        "verbatim spans: the evidence a lawyer would highlight, nothing more."
    )
    pinned_rules = (
        "Each span copies one contiguous run of a passage's `text` character-for-character, with `alias` set to that "
        "passage; never paraphrase, reorder, join or abbreviate.",
        "A span starts at the first word of the answering sentence, clause or list item and ends at its final "
        "punctuation; leave out section numbers, headings and neighbouring provisions that do not answer.",
        "Keep a provision whole when every sentence of it bears on the question (e.g. a definition with its "
        "sub-items); quote only the answering sentences when it covers other matters.",
        "Add a separate span for each further provision that answers part of the question or states an exception or "
        "condition to it; never repeat a span.",
        "When no passage answers, return no spans and say so in `answer`.",
        "`answer` is one short plain sentence (at most 20 words) without quotations.",
    )


# -- workflow -----------------------------------------------------------------------------------
class LegalSpanWorkflow(Workflow[Question, Answer]):
    def __init__(self, *, top_k: int = 16) -> None:
        super().__init__()
        self.search = KnowledgeSearch(SUITE, top_k=top_k)
        self.scope = Fn(pick_document, input=Located, output=ScopedQuery)
        self.clauses = ScopedSearch(SUITE, top_k=top_k)
        self.cards = Fn(cards, input=CardIn, output=BatchIn)
        self.screen = DecisionBatchScorer(axes=AXES)
        self.approve = Fn(approve, input=Screened, output=ReadRequest)
        self.read = Fn(read_passages, input=ReadIn, output=ExtractIn)
        self.extract = SpanExtractor()
        self.align = Fn(align_spans, input=SpanDraft, output=Answer)

    def forward(self, x):
        scoped = self.scope(question=x.question, evidence=self.search(query=x.question).items)
        found = self.clauses(scoped)
        scores = self.screen(self.cards(question=x.question, document=scoped.document, evidence=found.items))
        request = self.approve(query=scoped.query, evidence=found.items, scores=scores.items)
        return self.align(self.extract(self.read(question=x.question, document=scoped.document, request=request)))


# -- scorer record ------------------------------------------------------------------------------
def to_record(ctx: EvalContext) -> dict[str, Any]:
    ids = source_doc_ids(SUITE)
    doc = {c.alias: ids.get(c.reference["identity"]["id_datasource"], "") for c in ctx.citations}
    spans = [s for s in ctx.predicted.spans if doc.get(s.alias)]
    return {
        "answer": ctx.predicted.answer,
        "cited_doc_ids": list(dict.fromkeys(doc[s.alias] for s in spans)),
        "retrieved_doc_ids": list(dict.fromkeys(d for d in doc.values() if d)),
        "cited_excerpts": [{"doc_id": doc[s.alias], "excerpt": s.quote} for s in spans],
    }


def _interleave_strata(load: Any) -> Any:
    """`harness.run` takes `load()[:limit]` and train is stratum-sorted: round-robin the strata so a dev limit
    spreads over all four."""

    def wrapped(suite: str, split: str) -> list[Any]:
        rows = load(suite, split)
        groups = [[r for r in rows if r.stratum == s] for s in dict.fromkeys(r.stratum for r in rows)]
        return [g[i] for i in range(max(map(len, groups))) for g in groups if i < len(g)]

    return wrapped


async def main(split: str, limit: int | None, name: str, concurrency: int) -> None:
    if split == "train":
        harness.datasets.load = _interleave_strata(harness.datasets.load)
    sc = await harness.run(LegalSpanWorkflow(), SUITE, split, to_record=to_record, name=name, concurrency=concurrency, limit=limit)
    print(f"{name} {split} n={sc.n} union_char_f1={sc.mean:.4f} strata={sc.per_stratum} cost_mean={sc.cost_microusd_mean:.0f} "
          f"p50={sc.latency_p50_ms:.0f} p95={sc.latency_p95_ms:.0f} grounding={sc.citation_grounding_rate:.3f}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="train", choices=("train", "val"))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--name", default="b_dev")
    ap.add_argument("--concurrency", type=int, default=2)
    args = ap.parse_args()
    asyncio.run(main(args.split, args.limit, args.name, args.concurrency))
