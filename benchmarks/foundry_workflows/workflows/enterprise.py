"""`EnterprisePolicyWorkflow` v2 (Baseline B, `enterpriserag`): declarative `Module[Question, Answer]`.

    plan      Planner(luna low; one call, cached >= 1024-token prefix with the enum catalog):
              1 lexical + 1 conceptual/operational query, and a schema-aware SQL locator
              (item_kind / tool / status for enumerations, else distinctive title terms; LIMIT 25)
    search    Fn(question + 2 queries, <= 3) -> Map(SafeSearch)     | concurrently:
    locate    SafeTabular(operations panel)                        |
    collect   Fn: hits round-robin across queries by rank, deduped, <= MAX_SCREEN
    screen    DecisionBatchScorer(s1-decision; 1 axis: relevance) -> one call
    read      DocumentRead: documents ranked by screened relevance merged with the SQL-located ids; adaptive count
              (2 for a single-document question, up to MAX_DOCS for a multi-document cluster, MAX_ENUM for a
              kind-filtered enumeration); one in-document search per document, windows <= WINDOW chars, under its panel header
    answer    VerifiedSynthesizer(luna low writer with a >= 1024-token static prefix, $0 DraftAuditor, fast-finalize)

    uv run --no-sync python -m benchmarks.foundry_workflows.workflows.enterprise --split train --limit 10

Every prompt is a generic goal charter; the writer's worked example is invented and names nothing in the corpus.
"""

from __future__ import annotations

import argparse
import asyncio
import re
from collections import defaultdict
from typing import Any

from pydantic import BaseModel

from operad.agents import DecisionBatchScorer, VerifiedSynthesizer
from operad.agents.leaves import ScoredBatchOut
from operad.agents.patterns import PatchIn
from operad.core import Agent, Configuration, Fn, Map, Workflow
from operad.core.operators import MapIn, MapOut
from operad.eval.seam import EvalContext
from operad.ir.intent import catalog_digest
from operad.platform.knowledge import (
    EvidenceSet,
    KnowledgeQuery,
    KnowledgeSearch,
    KnowledgeTabular,
    TableOut,
    TabularQuery,
    _KnowledgeNode,
    knowledge_client,
)
from operad.platform.sidecar import ArtifactSidecar, BindTicket, VerifiedCitationBinding
from operad.runtime.context import current_frame
from operad.utils.errors import KnowledgeError

DATABASE = "enterpriserag"
TABLE = "enterpriserag_operations"
LUNA_LOW = Configuration(model="gpt-6-luna", reasoning_effort="low")
PINPOINT = 8  # located rows at most this many pinpoint the question's record
TOP_K = 16  # per query; the round-robin cap keeps ~the top 10 of each
MAX_SCREEN = 20  # <= 32 receipts x 1 axis: always one /v1/decisions call
MIN_DOCS, MAX_DOCS, MAX_ENUM = 2, 5, 8
PER_DOC = 12  # elements per in-document search
WINDOW = 2400
LEAD_CHARS, DOC_CHARS, TOTAL_CHARS = 6000, 6000, 13_000
HEADER_COLS = ("id_datasource", "title", "tool", "item_kind", "status", "updated_at", "policy_authority_status",
               "decision_status", "is_retracted_or_superseded")  # fmt: skip
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_KIND_FILTER = re.compile(r"\b(item_kind|tool|status)\s*(=|in\s*\()", re.I)  # the locator enumerates a kind of record


# -- ports ------------------------------------------------------------------------------------
class Question(BaseModel):
    question: str


class Answer(BaseModel):
    answer: str


class RetrievalPlan(BaseModel):
    lexical: str
    conceptual: str
    sql: str


class FanIn(BaseModel):
    question: str
    lexical: str
    conceptual: str


class CollectIn(BaseModel):
    search: MapOut[EvidenceSet]


class Candidates(BaseModel):
    aliases: list[str]
    receipts: list[str]
    top: list[str]  # every query's first hit, in query order (the question first)


class Selection(BaseModel):
    question: str
    aliases: list[str]  # screened candidates (search order)
    relevance: list[float]  # p(relevant) per alias
    top: list[str]
    located: list[str]  # id_datasource rows of the SQL locator, in row order
    enumerate: bool  # the locator filtered by a record kind: read every located document (<= MAX_DOCS)


class SelectIn(BaseModel):
    question: str
    candidates: Candidates
    scores: ScoredBatchOut
    located: TableOut
    sql: str


class Passage(BaseModel):
    alias: str
    text: str


class Document(BaseModel):
    source: str  # panel header: title | tool kind | status | updated | authority
    passages: list[Passage]


class Dossier(BaseModel):
    documents: list[Document]


class SynthIn(PatchIn[Answer]):
    question: str
    documents: list[Document]


# -- $0 transforms ----------------------------------------------------------------------------
def fan_out(p: FanIn) -> MapIn[KnowledgeQuery]:
    """The question itself (dense semantics) plus the planner's lexical and conceptual queries, deduped (<= 3)."""
    qs: dict[str, str] = {}
    for q in (p.question, p.lexical, p.conceptual):
        if q.strip():
            qs.setdefault(" ".join(q.lower().split()), q.strip())
    return MapIn[KnowledgeQuery](items=[KnowledgeQuery(query=q) for q in qs.values()])


def collect(x: CollectIn) -> Candidates:
    """Hits round-robin across queries by rank (every query keeps its top hits under the cap), deduped."""
    seen: dict[str, str] = {}
    for rank in range(TOP_K):
        for es in x.search.items:
            if rank < len(es.items) and len(seen) < MAX_SCREEN:
                seen.setdefault(es.items[rank].alias, es.items[rank].receipt)
    top = [es.items[0].alias for es in x.search.items if es.items]
    return Candidates(aliases=list(seen), receipts=list(seen.values()), top=list(dict.fromkeys(top)))


def select(x: SelectIn) -> Selection:
    t = x.located
    i = t.columns.index("id_datasource") if "id_datasource" in t.columns else None
    located = [] if i is None else [str(r[i]) for r in t.rows if r[i]]
    return Selection(
        question=x.question, aliases=x.candidates.aliases,
        relevance=[s.scores["relevance"].probabilities.get("relevant", 0.0) for s in x.scores.items], top=x.candidates.top,
        located=list(dict.fromkeys(located)), enumerate=bool(located) and _KIND_FILTER.search(x.sql) is not None,
    )  # fmt: skip


def _header(row: dict[str, Any]) -> str:
    parts = [str(row.get("title") or "untitled"), f"{row.get('tool')} {row.get('item_kind')}", f"status: {row.get('status')}"]
    parts += [f"{k}: {row[c]}" for k, c in (("updated", "updated_at"), ("authority", "policy_authority_status"),
                                             ("decision", "decision_status")) if row.get(c)]  # fmt: skip
    if row.get("is_retracted_or_superseded"):
        parts.append("RETRACTED OR SUPERSEDED")
    return " | ".join(parts)


def _outage(e: Exception) -> None:
    """Fail-soft nodes record the swallowed upstream failure on their frame (the Blamer reads `frame.error`)."""
    if (f := current_frame()) is not None:
        f.error = f"{type(e).__name__}: {e}"


# -- platform nodes ---------------------------------------------------------------------------
class SafeSearch(KnowledgeSearch):
    """KnowledgeSearch that degrades to no hits when the upstream search stays unavailable (503 after retries)."""

    async def _answer(self, sc: ArtifactSidecar, ticket: BindTicket, x: KnowledgeQuery) -> EvidenceSet:
        try:
            return await super()._answer(sc, ticket, x)
        except KnowledgeError as e:
            _outage(e)
            return EvidenceSet(items=[])


class SafeTabular(KnowledgeTabular):
    """KnowledgeTabular that degrades to an empty table on an upstream failure (rejected SQL already does)."""

    async def _answer(self, sc: ArtifactSidecar, ticket: BindTicket, x: TabularQuery) -> TableOut:
        try:
            return await super()._answer(sc, ticket, x)
        except KnowledgeError as e:
            _outage(e)
            return TableOut(alias="", columns=[], rows=[], truncated=False, error=str(e)[:300])


def _ident(b: VerifiedCitationBinding) -> dict[str, Any]:
    return b.reference.get("identity") or {}


class DocumentRead(_KnowledgeNode):
    """Selection -> per-document dossier.

    Lead documents rank first: each query's first hit (the question's first) and, when the SQL locator pinpoints
    (<= PINPOINT rows), its documents that search also hit; then by best, then summed hit relevance.
    Read: the lead plus every document with a relevant hit (p >= 0.5), clamped to [MIN_DOCS, MAX_DOCS]; a
    kind-filtered enumeration reads the relevant then the located documents up to MAX_ENUM. Each gets one focused
    in-document search (query = the question); relevant hits come first, then in-document hits by rank, in windows
    <= WINDOW chars: the first document gets LEAD_CHARS, the others share the rest of TOTAL_CHARS, and budget a
    document leaves unspent goes to the others (<= DOC_CHARS each), under each document's operations-panel header.
    """

    input, output = Selection, Dossier

    async def _answer(self, sc: ArtifactSidecar, ticket: BindTicket, x: Selection) -> Dossier:
        doc_of = {a: _ident(sc.get(a)).get("id_datasource") for a in x.aliases}
        total: dict[str, float] = defaultdict(float)
        best: dict[str, float] = defaultdict(float)
        for a, p in zip(x.aliases, x.relevance):
            if d := doc_of[a]:
                total[d] += p
                best[d] = max(best[d], p)
        # lead: each query's first hit (search rank beats a screen of short receipts), then a narrow SQL title
        # match (<= PINPOINT rows) that search also hit; then documents by best, then summed hit relevance
        lead = [d for a in x.top if (d := doc_of.get(a))]
        if len(x.located) <= PINPOINT:
            lead += [d for d in x.located if d in total]
        lead = list(dict.fromkeys(lead))
        ranked = [*lead, *sorted(set(total) - set(lead), key=lambda d: (-best[d], -total[d]))]
        relevant = [d for d in ranked if best[d] >= 0.5 or d in lead]
        if x.enumerate:
            pool, n = [*relevant, *x.located], MAX_ENUM
        else:
            pool = [*relevant, *(x.located[:1] if len(x.located) <= PINPOINT else []), *ranked]
            n = min(MAX_DOCS, max(MIN_DOCS, len(relevant)))
        targets = list(dict.fromkeys(pool))[:n]
        db_of = {_ident(b).get("id_datasource"): _ident(b).get("id_database") for b in sc.citations()}
        default_db = next((v for v in db_of.values() if v), None)  # SQL-located documents search did not hit
        pin, client = await self._pin(sc), knowledge_client()

        async def read(ds: str) -> list[Any]:
            src = {"id_database": db_of.get(ds) or default_db, "id_datasource": ds}
            try:
                hits = await client.search(self.database, x.question, limit=PER_DOC, source=src, publication_id=pin.publication_id)
            except KnowledgeError as e:
                _outage(e)
                return []
            return hits.objects

        async def headers() -> dict[str, str]:
            ids = ", ".join(f"'{d}'" for d in targets if _UUID.fullmatch(d))
            if not ids:
                return {}
            sql = f"SELECT {', '.join(HEADER_COLS)} FROM {TABLE} WHERE id_datasource IN ({ids})"
            try:
                res = await client.tabular_query(self.database, sql, max_rows=50, publication_id=pin.publication_id)
            except KnowledgeError as e:
                _outage(e)
                return {}
            return {str(r[0]): _header(dict(zip(res.columns, r))) for r in res.rows}

        reads, head = await asyncio.gather(asyncio.gather(*(read(d) for d in targets)), headers())
        extra: list[VerifiedCitationBinding] = []
        for objs in reads:  # bind in target order: deterministic aliases on replay
            extra += await self._bind(ticket, sc, pin, objs)
        mine = [a for a, p in sorted(zip(x.aliases, x.relevance), key=lambda ap: -ap[1]) if p >= 0.5]
        by_doc: dict[str, list[Passage]] = {d: [] for d in targets}
        share = (TOTAL_CHARS - LEAD_CHARS) // max(1, len(targets) - 1)
        caps = {d: LEAD_CHARS if i == 0 else share for i, d in enumerate(targets)}
        spent: dict[str, int] = defaultdict(int)
        seen: set[str] = set()
        left = TOTAL_CHARS
        for cap in (caps, dict.fromkeys(targets, DOC_CHARS)):  # then leftover budget, by the same priority
            for b in [*(sc.get(a) for a in mine), *extra]:
                ds = _ident(b).get("id_datasource") or ""
                room = min(cap.get(ds, 0) - spent[ds], left)
                if b.alias in seen or room < 200:
                    continue
                w = sc.window(b.alias, x.question, max_chars=min(WINDOW, room))
                seen.add(b.alias)
                if any(w.text in q.text for q in by_doc[ds]):  # a record's summary repeated as an element
                    continue
                spent[ds] += len(w.text)
                left -= len(w.text)
                by_doc[ds].append(Passage(alias=b.alias, text=w.text))
        return Dossier(documents=[Document(source=head.get(d, "(document metadata unavailable)"), passages=ps)
                                  for d, ps in by_doc.items() if ps])  # fmt: skip


# -- cognitive leaves -------------------------------------------------------------------------
AXES = {
    "relevance": {
        "instructions": "Does the item state information that helps answer some part of the question in `context`?",
        "criteria": {"relevant": "States facts needed for at least one part of the question, about the entity it names.",
                     "irrelevant": "About something else, or only loosely related."},
    },
}  # fmt: skip

_EXAMPLE = {
    "question": "What retention period applies to build logs under the current logging policy, who can approve an "
    "exception, and what happened to the earlier 30-day rule?",
    "documents": [
        {"source": "Logging and Retention Policy v3 | confluence page | status: published | updated: 2025-09-02 | authority: active",
         "passages": [
             {"alias": "C1", "text": "## Retention\nBuild and CI logs are retained for 90 days in the `ci-logs` bucket and then "
              "deleted automatically. Security audit logs are retained for 400 days.\n## Exceptions\nA longer retention for "
              "a specific project requires approval by the Data Governance lead, recorded in a GOV ticket before the change."},
             {"alias": "C2", "text": "## Change history\nv3 (2025-09-02): build-log retention raised from 30 to 90 days after the "
              "release-forensics review; v2 rules on audit logs unchanged."},
         ]},
        {"source": "#infra-ops: anyone know how long CI logs stick around? | slack thread | status: open | updated: 2025-03-14",
         "passages": [{"alias": "C3", "text": "I think build logs get wiped after 30 days, that's what bit us on the March "
                                              "incident. Maybe ask governance if we can keep ours longer?"}]},
        {"source": "Logging and Retention Policy v4 (proposal) | google_drive file | status: draft | updated: 2025-11-20 | authority: draft",
         "passages": [{"alias": "C4", "text": "Proposal: cut build-log retention to 60 days to reduce storage cost; open for "
                                              "comments until December."}]},
    ],
}
_EXAMPLE_ANSWER = (
    "Under the active Logging and Retention Policy v3 (published 2025-09-02), build and CI logs are kept for 90 days in "
    "the `ci-logs` bucket and then deleted automatically [C1]. An exception for a longer retention on a specific project "
    "must be approved by the Data Governance lead and recorded in a GOV ticket before the change [C1]. The earlier "
    "30-day rule is outdated: v3 raised build-log retention from 30 to 90 days after the release-forensics review [C2], "
    "which is why a March 2025 thread still describes logs being wiped after 30 days [C3]. A later v4 draft proposes "
    "cutting retention to 60 days, but it is only a proposal open for comments, not the current rule [C4]."
)


class Synthesizer(Agent):
    input, output = SynthIn, Answer
    role = "You answer questions about a company's internal records (policies, runbooks, tickets, chats, emails, meetings, code reviews)."
    task = (
        "Answer every part of the question completely and specifically, using only the passages in `documents`. Each "
        "document's `source` header names it and gives its kind, status, last update and authority. Give each relevant "
        "detail the passages state (names, numbers, dates, identifiers, regions, versions, conditions, steps, owners, "
        "causes and effects) together with the qualifiers the passages attach to it (scope, version, tier, opt-in, "
        "default versus maximum, who acknowledged or decided it), and cite its [C#] right after the claim. Prefer the "
        "exact terms and identifiers the passages use over paraphrase; no preamble, no restating the question."
    )
    rules = (
        "Use only passages about the specific document, event, system, customer or entity the question names or describes; ignore passages about similar but different ones (a different incident, customer, version, region or date).",
        "A question may describe its subject indirectly (symptoms, a period, a region, a customer type) instead of naming it: identify the record that matches all of those details and answer from it.",
        "When passages differ, reconcile them: a narrower exception, later revision or later decision refines the general rule, so state both and how they fit; name any value a newer source replaced as outdated, and treat drafts and proposals as not yet in force.",
        "For a question across many records (which team, how many, all of a kind), go through every document provided, count or compare them explicitly, and give the totals and the items behind them.",
        "Answer directly from what the records say: a suspected cause, proposal or plan they give is the answer, stated as such (the suspected cause is X; the vendor acknowledged Y); do not soften it further with may, possibly or hypothesis wording, never open with what the records do not confirm, and add no disclaimers about certainty or completeness.",
        "Do not mention what the documents leave out when they answer the question's main ask; only when no passage at all addresses the specific thing asked, answer that the available documents do not contain this information.",
        "Never use quotation marks; put code, JSON, commands and literal values in backticks.",
    )
    examples = ({"input": _EXAMPLE, "output": {"answer": _EXAMPLE_ANSWER}},)
    config = LUNA_LOW


class Planner(Agent):
    input, output = Question, RetrievalPlan
    role = "You plan retrieval over a company's internal records: a search index of their text plus an operations panel table."
    task = (
        "Write the two search queries and the one SQL locator for the question. `lexical`: the question's most "
        "distinctive names, identifiers and key terms. `conceptual`: the same need in the vocabulary the records "
        "themselves likely use (synonyms; formal policy, procedure, incident, sales or engineering terms; the kind of "
        f"record that would hold the answer), so a paraphrased question still finds them. `sql`: one DuckDB SELECT "
        f"over {TABLE} (catalog in <context>) returning {', '.join(HEADER_COLS)} that locates the documents the "
        "question refers to."
    )
    rules = (
        "Never answer the question; each query is a short, keyword-rich phrase, and the two queries differ in wording.",
        "When the question asks across a kind of record (all postmortems, every ticket of a customer, which pull "
        "requests, the meetings of a period), the SQL filters by the matching item_kind / tool / status enum values, "
        "copied exactly from <context>, plus a title ILIKE on the kind word when no enum value names it.",
        "Otherwise the SQL matches title ILIKE '%...%' on the 2-4 most distinctive names or identifiers of the question "
        "(OR), never on generic words or on the company's own name, which every record shares.",
        "Use only columns listed in <context>; never SELECT *; ORDER BY updated_at DESC; end with LIMIT 25.",
    )
    examples = (
        {"input": {"question": "Which vendor contracts that legal reviewed last quarter still lack a signed data "
                               "processing addendum?"},
         "output": {"lexical": "vendor contract data processing addendum signed legal review",
                    "conceptual": "DPA execution status supplier agreement privacy terms outstanding signature",
                    "sql": f"SELECT {', '.join(HEADER_COLS)} FROM {TABLE} WHERE title ILIKE '%DPA%' "
                           "OR title ILIKE '%data processing addendum%' "
                           "ORDER BY updated_at DESC LIMIT 25"}},
        {"input": {"question": "Across all open Jira issues, which component has the most unresolved bugs?"},
         "output": {"lexical": "open Jira issues component unresolved bugs",
                    "conceptual": "bug backlog by component defect triage open tickets",
                    "sql": f"SELECT {', '.join(HEADER_COLS)} FROM {TABLE} WHERE tool = 'jira' AND item_kind = 'issue' "
                           "AND status = 'open' ORDER BY updated_at DESC LIMIT 25"}},
    )  # fmt: skip
    config = LUNA_LOW


class EnterprisePolicyWorkflow(Workflow[Question, Answer]):
    def __init__(self, database: str = DATABASE, *, catalog: str = "") -> None:
        super().__init__()
        self.plan = Planner(context=catalog)
        self.fanout = Fn(fan_out, input=FanIn, output=MapIn[KnowledgeQuery])
        self.search = Map(SafeSearch(database, top_k=TOP_K))
        self.locate = SafeTabular(database)
        self.collect = Fn(collect, input=CollectIn, output=Candidates)
        self.screen = DecisionBatchScorer(axes=AXES)
        self.select = Fn(select, input=SelectIn, output=Selection)
        self.read = DocumentRead(database)
        self.answer = VerifiedSynthesizer(Synthesizer(), max_iter=2)

    def _spec_attrs(self) -> dict[str, Any]:
        return {"database": self.read.database}

    def forward(self, x):
        plan = self.plan(x)
        hits = self.search(self.fanout(question=x.question, lexical=plan.lexical, conceptual=plan.conceptual))
        table = self.locate(sql=plan.sql)
        cands = self.collect(search=hits)
        scores = self.screen(items=cands.receipts, context=x.question)
        sel = self.select(question=x.question, candidates=cands, scores=scores, located=table, sql=plan.sql)
        dossier = self.read(sel)
        return self.answer(question=x.question, documents=dossier.documents)


async def make(database: str = DATABASE) -> EnterprisePolicyWorkflow:
    """Workflow with the live enum-grounded catalog (the constructor itself stays offline)."""
    return EnterprisePolicyWorkflow(database, catalog=await catalog_digest([database]))


# -- scorer record ----------------------------------------------------------------------------
_DOC_IDS: dict[str, str] = {}
_MARK = re.compile(r"\[([CT]\d+(?:\s*,\s*[CT]\d+)*)\]")


async def load_doc_ids(database: str = DATABASE) -> dict[str, str]:
    """`id_datasource -> scorer doc id (record_id)` from the operations panel (all 2,254 documents)."""
    if not _DOC_IDS:
        client = knowledge_client()
        while True:
            sql = f"SELECT id_datasource, record_id FROM {TABLE} ORDER BY item_id LIMIT 1000 OFFSET {len(_DOC_IDS)}"
            rows = (await client.tabular_query(database, sql, max_rows=1000)).rows
            _DOC_IDS.update({str(a): str(b) for a, b in rows})
            if len(rows) < 1000:
                break
    return _DOC_IDS


def to_record(ctx: EvalContext) -> dict[str, Any]:
    """Answer text + cited / retrieved scorer doc ids (call `await load_doc_ids()` first)."""
    answer = ctx.predicted.answer if ctx.predicted is not None else ""
    by_alias = {c.alias: c for c in ctx.citations}
    doc = lambda b: _DOC_IDS.get(_ident(b).get("id_datasource") or "", "")  # noqa: E731
    cited = [m.strip() for g in _MARK.findall(answer) for m in g.split(",")]
    return {
        "answer": answer,
        "cited_doc_ids": [d for d in dict.fromkeys(doc(by_alias[m]) for m in cited if m in by_alias) if d],
        "retrieved_doc_ids": [d for d in dict.fromkeys(doc(c) for c in ctx.citations) if d],
    }


async def main(split: str, limit: int | None, name: str, concurrency: int) -> None:
    from benchmarks.foundry_workflows import harness

    await load_doc_ids()
    wf = await make()
    sc = await harness.run(wf, DATABASE, split, to_record=to_record, name=name, concurrency=concurrency, limit=limit)
    print(f"{name} {split} n={sc.n} fact_score={sc.mean:.4f} p50={sc.latency_p50_ms / 1000:.1f}s "
          f"p95={sc.latency_p95_ms / 1000:.1f}s cost_mean={sc.cost_microusd_mean:.0f}")  # fmt: skip


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="train", choices=("train", "val"))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--name", default="b2_seed")
    ap.add_argument("--concurrency", type=int, default=2)
    a = ap.parse_args()
    asyncio.run(main(a.split, a.limit, a.name, a.concurrency))
