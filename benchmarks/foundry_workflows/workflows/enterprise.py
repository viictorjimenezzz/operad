"""`EnterprisePolicyWorkflow` v2 (Baseline B, `enterpriserag`): declarative `Module[Question, Answer]`.

    plan      Planner(luna low; one call, cached >= 1024-token prefix with the enum catalog):
              1 lexical + 1 conceptual/operational query, and a schema-aware SQL locator
              (item_kind / tool / status for enumerations, else distinctive title terms)
    search    Fn(question + 2 queries, <= 3) -> Map(KnowledgeSearch, fail_soft)     | concurrently:
    locate    Fn(LIMIT SQL_LIMIT in code) -> KnowledgeTabular(operations panel, fail_soft) |
    collect   Fn: hits round-robin across queries by rank, deduped, <= MAX_SCREEN
    screen    DecisionBatchScorer(s1-decision; 1 axis: relevance) -> one call
    read      DocumentRead: documents ranked by screened relevance merged with the SQL-located ids; adaptive count
              (2 for a single-document question, up to MAX_DOCS for a multi-document cluster, MAX_ENUM for a
              kind-filtered enumeration); one in-document search per document, windows <= WINDOW chars, under its panel header
    answer    VerifiedSynthesizer(luna low writer with a >= 1024-token static prefix, $0 DraftAuditor, fast-finalize)

    uv run --no-sync python -m benchmarks.foundry_workflows.workflows.enterprise --split train --limit 10 [--variant minimal|generic]

Every prompt is a generic goal charter; the illustrations in the planner's and writer's `style` (static, not
trainable: they keep each prefix >= 1024 tokens across task/rule rewrites) are invented and name nothing in the
corpus. `variant="minimal"` is the same graph with 1-line tasks, <= 1 generic rule per leaf, no style, no examples
(the Gate 4 starting point; never tune it by hand). `variant="generic"` keeps the `minimal` planner (so its retrieval
is the same) and gives the writer only a bare 1-line task, no rules, no style, no examples (the Vision section 1 start).
"""

from __future__ import annotations

import argparse
import asyncio
import re
from collections import defaultdict
from typing import Any, Literal

from pydantic import BaseModel

from operad.agents import ConfidenceCascade, DecisionBatchScorer, VerifiedSynthesizer
from operad.agents.leaves import ScoredBatchOut
from operad.agents.patterns import PATCH_RULE, PatchIn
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
from operad.runtime.fanout import grace
from operad.utils.errors import KnowledgeError

DATABASE = "enterpriserag"
TABLE = "enterpriserag_operations"
LUNA_LOW = Configuration(model="gpt-6-luna", reasoning_effort="low")
LUNA_NONE = Configuration(model="gpt-6-luna", reasoning_effort="none")
SQL_LIMIT = 25  # the locator's row cap, set here rather than in a prompt
PINPOINT = 8  # located rows at most this many pinpoint the question's record
TOP_K = 16  # per query; the round-robin cap keeps ~the top 10 of each
MAX_SCREEN = 20  # <= 32 receipts x 1 axis: always one /v1/decisions call
MIN_DOCS, MAX_DOCS, MAX_ENUM = 2, 5, 8
WIDE_MAX_DOCS, WIDE_MAX_ENUM = 8, 16
WIDE_DOC_CHARS, WIDE_TOTAL_CHARS = 6000, 48_000
MAPREDUCE_GRACE_S = 15.0
PER_DOC = 12  # elements per in-document search
WINDOW = 2400
LEAD_CHARS, DOC_CHARS, TOTAL_CHARS = 6000, 6000, 13_000
HEADER_COLS = ("id_datasource", "title", "tool", "item_kind", "status", "updated_at", "policy_authority_status",
               "decision_status", "is_retracted_or_superseded")  # fmt: skip
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_KIND_FILTER = re.compile(r"\b(item_kind|tool|status)\s*(=|in\s*\()", re.I)  # the locator enumerates a kind of record
_ENUM_QUESTION = re.compile(
    r"\b(how many|count|list|all|every|total|complete|across|compare|most|least|summarize|overview|which\s+\w+s)\b", re.I
)
_TAIL_LIMIT = re.compile(r"\s+limit\s+\d+(\s+offset\s+\d+)?\s*$", re.I)
_C_TAG = re.compile(r"\[([^\[\]]+)\]")
_C_ALIAS = re.compile(r"\bC\d+\b")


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


class DocExtractIn(BaseModel):
    question: str
    document: Document


class DocExtractOut(BaseModel):
    relevant: bool
    facts: list[str]


class ExtractPrepIn(BaseModel):
    question: str
    dossier: Dossier


class ExtractedDocument(BaseModel):
    source: str
    facts: list[str]


class ExtractedDossier(BaseModel):
    documents: list[ExtractedDocument]


class ReduceIn(BaseModel):
    dossier: Dossier
    extracted: MapOut[DocExtractOut]


class MapReduceSynthIn(PatchIn[Answer]):
    question: str
    documents: list[ExtractedDocument]


# -- $0 transforms ----------------------------------------------------------------------------
def fan_out(p: FanIn) -> MapIn[KnowledgeQuery]:
    """The question itself (dense semantics) plus the planner's lexical and conceptual queries, deduped (<= 3)."""
    qs: dict[str, str] = {}
    for q in (p.question, p.lexical, p.conceptual):
        if q.strip():
            qs.setdefault(" ".join(q.lower().split()), q.strip())
    return MapIn[KnowledgeQuery](items=[KnowledgeQuery(query=q) for q in qs.values()])


def limit_sql(p: RetrievalPlan) -> TabularQuery:
    """The planner's SQL with its trailing `LIMIT` (if any) replaced by `LIMIT SQL_LIMIT`."""
    return TabularQuery(sql=f"{_TAIL_LIMIT.sub('', p.sql.strip().rstrip(';').rstrip())} LIMIT {SQL_LIMIT}")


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


def select_wide(x: SelectIn) -> Selection:
    """`select` for `variant="mapreduce"`: also triggers enumeration on count/all/list/complete/across questions."""
    sel = select(x)
    enum = sel.enumerate or _ENUM_QUESTION.search(x.question) is not None
    return sel.model_copy(update={"enumerate": enum})


def to_extract_items(x: ExtractPrepIn) -> MapIn[DocExtractIn]:
    return MapIn[DocExtractIn](items=[DocExtractIn(question=x.question, document=d) for d in x.dossier.documents])


def _sanitize_fact(fact: str, valid: set[str], default_alias: str | None) -> str:
    """Keep only valid `[C#]` aliases belonging to this document; expand compound tags like `[C1, C2]`."""
    def repl(m: re.Match[str]) -> str:
        found = [a for a in _C_ALIAS.findall(m.group(1)) if a in valid]
        return " ".join(f"[{a}]" for a in dict.fromkeys(found)) if found else (m.group(0) if not _C_ALIAS.search(m.group(1)) else "")

    cleaned = " ".join(_C_TAG.sub(repl, fact).split())
    if cleaned and default_alias and not any(f"[{a}]" in cleaned for a in valid):
        cleaned = f"{cleaned} [{default_alias}]"
    return cleaned


def assemble_extracted(x: ReduceIn) -> ExtractedDossier:
    """$0 reduce prep: drop irrelevant docs and keep only verified per-document `[C#]` tags."""
    kept: list[ExtractedDocument] = []
    for doc, ext in zip(x.dossier.documents, x.extracted.items):
        if not ext.relevant or not ext.facts:
            continue
        valid = {p.alias for p in doc.passages}
        default = doc.passages[0].alias if len(doc.passages) == 1 else None
        facts = [f for raw in ext.facts if (f := _sanitize_fact(raw, valid, default))]
        if facts:
            kept.append(ExtractedDocument(source=doc.source, facts=facts))
    return ExtractedDossier(documents=kept)


def _header(row: dict[str, Any]) -> str:
    parts = [str(row.get("title") or "untitled"), f"{row.get('tool')} {row.get('item_kind')}", f"status: {row.get('status')}"]
    parts += [f"{k}: {row[c]}" for k, c in (("updated", "updated_at"), ("authority", "policy_authority_status"),
                                             ("decision", "decision_status")) if row.get(c)]  # fmt: skip
    if row.get("is_retracted_or_superseded"):
        parts.append("RETRACTED OR SUPERSEDED")
    return " | ".join(parts)


def _outage(e: Exception) -> None:
    """A swallowed upstream failure, stamped on the frame as `fail_soft` Knowledge nodes do (Blamer: external_service)."""
    if (f := current_frame()) is not None:
        f.status, f.error = "error", f"external_service: {type(e).__name__}: {e}"


# -- platform nodes ---------------------------------------------------------------------------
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


class DocumentReadMapReduce(DocumentRead):
    """Cached-target reader with 48K local char budget (`WIDE_TOTAL_CHARS`) so every already-fetched passage flows into
    `Map(DocFactExtractor)` while keeping the exact same Knowledge queries as `DocumentRead`."""

    async def _answer(self, sc: ArtifactSidecar, ticket: BindTicket, x: Selection) -> Dossier:
        doc_of = {a: _ident(sc.get(a)).get("id_datasource") for a in x.aliases}
        total: dict[str, float] = defaultdict(float)
        best: dict[str, float] = defaultdict(float)
        for a, p in zip(x.aliases, x.relevance):
            if d := doc_of[a]:
                total[d] += p
                best[d] = max(best[d], p)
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
        default_db = next((v for v in db_of.values() if v), None)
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
        for objs in reads:
            extra += await self._bind(ticket, sc, pin, objs)
        mine = [a for a, p in sorted(zip(x.aliases, x.relevance), key=lambda ap: -ap[1]) if p >= 0.5]
        by_doc: dict[str, list[Passage]] = {d: [] for d in targets}
        share = min(WIDE_DOC_CHARS, (WIDE_TOTAL_CHARS - LEAD_CHARS) // max(1, len(targets) - 1))
        caps = {d: LEAD_CHARS if i == 0 else share for i, d in enumerate(targets)}
        spent: dict[str, int] = defaultdict(int)
        seen: set[str] = set()
        left = WIDE_TOTAL_CHARS
        for cap in (caps, dict.fromkeys(targets, WIDE_DOC_CHARS)):
            for b in [*(sc.get(a) for a in mine), *extra]:
                ds = _ident(b).get("id_datasource") or ""
                room = min(cap.get(ds, 0) - spent[ds], left)
                if b.alias in seen or room < 200:
                    continue
                w = sc.window(b.alias, x.question, max_chars=min(WINDOW, room))
                seen.add(b.alias)
                if any(w.text in q.text for q in by_doc[ds]):
                    continue
                spent[ds] += len(w.text)
                left -= len(w.text)
                by_doc[ds].append(Passage(alias=b.alias, text=w.text))
        return Dossier(documents=[Document(source=head.get(d, "(document metadata unavailable)"), passages=ps)
                                  for d, ps in by_doc.items() if ps])  # fmt: skip


class DocumentReadWide(DocumentRead):
    """Wide reader for `variant="mapreduce"`: MAX_DOCS=8, MAX_ENUM=16, TOTAL_CHARS=48_000, DOC_CHARS=6_000."""

    async def _answer(self, sc: ArtifactSidecar, ticket: BindTicket, x: Selection) -> Dossier:
        doc_of = {a: _ident(sc.get(a)).get("id_datasource") for a in x.aliases}
        total: dict[str, float] = defaultdict(float)
        best: dict[str, float] = defaultdict(float)
        for a, p in zip(x.aliases, x.relevance):
            if d := doc_of[a]:
                total[d] += p
                best[d] = max(best[d], p)
        lead = [d for a in x.top if (d := doc_of.get(a))]
        if len(x.located) <= PINPOINT:
            lead += [d for d in x.located if d in total]
        lead = list(dict.fromkeys(lead))
        ranked = [*lead, *sorted(set(total) - set(lead), key=lambda d: (-best[d], -total[d]))]
        relevant = [d for d in ranked if best[d] >= 0.5 or d in lead]
        if x.enumerate:
            pool = [*relevant, *x.located, *ranked]
            n = WIDE_MAX_ENUM if x.located else min(WIDE_MAX_ENUM, max(WIDE_MAX_DOCS, len(relevant)))
        else:
            pool = [*relevant, *(x.located[:2] if len(x.located) <= PINPOINT else []), *ranked]
            n = min(WIDE_MAX_DOCS, max(MIN_DOCS, len(relevant)))
        targets = list(dict.fromkeys(pool))[:n]
        db_of = {_ident(b).get("id_datasource"): _ident(b).get("id_database") for b in sc.citations()}
        default_db = next((v for v in db_of.values() if v), None)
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
        for objs in reads:
            extra += await self._bind(ticket, sc, pin, objs)
        mine = [a for a, p in sorted(zip(x.aliases, x.relevance), key=lambda ap: -ap[1]) if p >= 0.5]
        by_doc: dict[str, list[Passage]] = {d: [] for d in targets}
        share = min(WIDE_DOC_CHARS, (WIDE_TOTAL_CHARS - LEAD_CHARS) // max(1, len(targets) - 1))
        caps = {d: LEAD_CHARS if i == 0 else share for i, d in enumerate(targets)}
        spent: dict[str, int] = defaultdict(int)
        seen: set[str] = set()
        left = WIDE_TOTAL_CHARS
        for cap in (caps, dict.fromkeys(targets, WIDE_DOC_CHARS)):
            for b in [*(sc.get(a) for a in mine), *extra]:
                ds = _ident(b).get("id_datasource") or ""
                room = min(cap.get(ds, 0) - spent[ds], left)
                if b.alias in seen or room < 200:
                    continue
                w = sc.window(b.alias, x.question, max_chars=min(WINDOW, room))
                seen.add(b.alias)
                if any(w.text in q.text for q in by_doc[ds]):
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

_COLS = ", ".join(HEADER_COLS)

# Invented, corpus-neutral illustrations (static `style`: never trained, never a demo; see the module docstring).
_SYNTH_STYLE = """Illustration (an invented company's records, not from these documents):
Question: What retention period applies to build logs under the current logging policy, who can approve an \
exception, and what happened to the earlier 45-day rule?
documents:
1. source: Logging and Retention Policy v3 | confluence page | status: published | updated: 2023-09-07 | authority: active
   [C1] ## Retention / Build and CI logs are retained for 120 days in the `ci-logs` bucket and then deleted \
automatically. Security audit logs are retained for 365 days. ## Exceptions / A longer retention for a specific project \
requires approval by the Data Governance lead, recorded in a GOV ticket before the change.
   [C2] ## Change history / v3 (2023-09-07): build-log retention raised from 45 to 120 days after the release-forensics \
review; v2 rules on audit logs unchanged.
2. source: #infra-ops: anyone know how long CI logs stick around? | slack thread | status: open | updated: 2023-03-08
   [C3] I think build logs get wiped after 45 days, that is what bit us on the March incident. Maybe ask governance \
if we can keep ours longer?
3. source: Logging and Retention Policy v4 (proposal) | google_drive file | status: draft | updated: 2023-11-06 | authority: draft
   [C4] Proposal: cut build-log retention to 75 days to reduce storage cost; open for comments until December.
A complete answer: Under the active Logging and Retention Policy v3 (published 2023-09-07), build and CI logs are kept \
for 120 days in the `ci-logs` bucket and then deleted automatically [C1]. An exception for a longer retention on a \
specific project must be approved by the Data Governance lead and recorded in a GOV ticket before the change [C1]. The \
earlier 45-day rule is outdated: v3 raised build-log retention from 45 to 120 days after the release-forensics review \
[C2], which is why a March 2023 thread still describes logs being wiped after 45 days [C3]. A later v4 draft proposes \
cutting retention to 75 days, but it is only a proposal open for comments, not the current rule [C4].
Why it is complete: it answers all three parts, cites every claim right after it, keeps each qualifier (build and CI \
logs, not audit logs; a specific project; before the change), names the replaced 45-day value as outdated and why the \
chat still repeats it, and reports the draft without treating it as in force.
A second illustration, a question across many records: How many open pull requests on the billing service still wait \
on a security review? Given four pull_request documents [C1], [C2], [C3], [C4] whose passages each state the review state, \
a complete answer counts them explicitly and names the items behind the count: Three of the four open billing pull \
requests still wait on a security review: the invoice-rounding fix [C1], the tax-region refactor [C2] and the refund \
webhook retry [C3]. The fourth, the currency-format cleanup, already has security approval and waits only on QA [C4]."""

_PLAN_STYLE = f"""Illustrations (invented questions, not from these records):
1. Question: Which vendor contracts that legal reviewed last quarter still lack a signed data processing addendum?
   lexical: vendor contract data processing addendum signed legal review
   conceptual: DPA execution status supplier agreement privacy terms outstanding signature
   sql: SELECT {_COLS} FROM {TABLE} WHERE title ILIKE '%DPA%' OR title ILIKE '%data processing addendum%' \
ORDER BY updated_at DESC
   (one specific kind of document named by distinctive terms: match its title words, with the abbreviation too)
2. Question: Across all open Jira issues, which component has the most unresolved bugs?
   lexical: open Jira issues component unresolved bugs
   conceptual: bug backlog by component defect triage open tickets
   sql: SELECT {_COLS} FROM {TABLE} WHERE tool = 'jira' AND item_kind = 'issue' AND status = 'open' \
ORDER BY updated_at DESC
   (a question across a kind of record: filter on the enum values, never on title words)
A good lexical query keeps exact identifiers (ticket keys, version numbers, service and product names) as written; a \
good conceptual query says the same need the way an author of the answering record would, for example runbook, \
escalation path, root cause or renewal terms instead of the asker's informal words."""


class Synthesizer(Agent):
    input, output = SynthIn, Answer
    role = "You answer questions about a company's internal records (policies, runbooks, tickets, chats, emails, meetings, code reviews)."
    style = _SYNTH_STYLE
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
        "Answer directly from the records: a suspected cause, proposal or plan they give is the answer, stated as such (the suspected cause is X); never soften it with may or possibly, never open with what the records do not confirm, and add no certainty disclaimers.",
        "Do not mention what the documents leave out when they answer the question's main ask; only when no passage at all addresses the specific thing asked, answer that the available documents do not contain this information.",
        "Never use quotation marks; put code, JSON, commands and literal values in backticks.",
    )
    config = LUNA_LOW


class Planner(Agent):
    input, output = Question, RetrievalPlan
    role = "You plan retrieval over a company's internal records: a search index of their text plus an operations panel table."
    style = _PLAN_STYLE
    task = (
        "Write the two search queries and the one SQL locator for the question. `lexical`: the question's most "
        "distinctive names, identifiers and key terms. `conceptual`: the same need in the vocabulary the records "
        "themselves likely use (synonyms; formal policy, procedure, incident, sales or engineering terms; the kind of "
        f"record that would hold the answer), so a paraphrased question still finds them. `sql`: one DuckDB SELECT "
        f"over {TABLE} (catalog in <context>) returning {_COLS} that locates the documents the question refers to."
    )
    rules = (
        "Never answer the question; each query is a short, keyword-rich phrase, and the two queries differ in wording.",
        "When the question spans a kind of record (all postmortems, a customer's tickets, which pull requests, a "
        "period's meetings), the SQL filters on the matching item_kind / tool / status enum values copied exactly from "
        "<context>, plus a title ILIKE on the kind word if no enum fits.",
        "Otherwise the SQL matches title ILIKE '%...%' on the 2-4 most distinctive names or identifiers of the question "
        "(OR), never on generic words or on the company's own name, which every record shares.",
        "Use only columns listed in <context>; never SELECT *; ORDER BY updated_at DESC (the row limit is set for you).",
    )
    config = LUNA_LOW


# `variant="minimal"`: (planner, writer) overrides; generic 1-line tasks, <= 1 rule, no style/examples. Never tune.
MINIMAL: tuple[dict[str, Any], dict[str, Any]] = (
    {"style": "", "task": f"Write a lexical search query, a conceptual search query and one DuckDB SELECT over {TABLE} "
                          "(catalog in <context>) returning id_datasource and title that locates the records the question needs.",
     "rules": ("Use only tables and columns listed in <context>.",)},
    {"style": "", "task": "Answer the question using only the passages in `documents`, citing each claim's [C#] right after it.",
     "rules": ("Never use quotation marks.",)},
)  # fmt: skip


# `variant="generic"`: the `minimal` planner (same retrieval) and a bare writer: 1-line task, no rules. Never tune.
GENERIC: tuple[dict[str, Any], dict[str, Any]] = (
    MINIMAL[0], {"style": "", "task": "Answer the question using the retrieved evidence and cite sources.", "rules": ()},
)


class DocFactExtractor(Agent):
    input, output = DocExtractIn, DocExtractOut
    role = "You extract concise, lossless, grounded atomic facts from a single internal company record."
    task = (
        "Given `question` and one `document` (`source` header + `passages` with [C#] aliases), decide if this "
        "document helps answer any part of `question`. If not, return `relevant=false` and `facts=[]`. If yes, "
        "extract every relevant fact as concise, self-contained atomic statements preserving all concrete specifics "
        "and ending each fact with its individual `[C#]` alias(es) from `document.passages`."
    )
    rules = (
        "Err on the side of completeness over brevity: when a document is relevant, extract EVERY relevant detail, "
        "fact, step, workaround, root cause, exception, condition, qualifier, owner, date/timestamp, number, threshold, "
        "version, region, ticket/PR/doc ID, config key/flag, and status/authority (`active`, `draft`, `retracted`, "
        "`superseded`, `open`, `closed`) so zero required facts are dropped.",
        "Return `relevant=false, facts=[]` ONLY when the document is clearly about a different entity, customer, "
        "project, incident, system, version, or unrelated topic.",
        "For cross-record or enumeration questions (counts, lists, projects, comparisons), keep every matching item's "
        "identity, status, owner, dates, and relevant metrics so the synthesizer can count and enumerate completely.",
        "Never paraphrase away exact identifiers, commands, or literals; put code/config/literals in backticks.",
    )
    pinned_rules = (
        "Cite only `[C#]` aliases present in `document.passages`, each in its own brackets (e.g. [C1] [C2], never "
        "ranges or comma lists); never use quotation marks.",
    )
    config = LUNA_NONE


class MapReduceSynthesizer(Agent):
    input, output = MapReduceSynthIn, Answer
    role = Synthesizer.role
    style = _SYNTH_STYLE
    task = (
        "Answer every part of `question` completely and specifically using only the grounded atomic `facts` in "
        "`documents` (each headed by its `source`: title, kind, status, updated date, authority). Preserve every "
        "relevant detail (names, numbers, dates, identifiers, config keys, regions, versions, conditions, steps, "
        "owners, causes, effects, and qualifiers) and cite its `[C#]` right after the claim. Prefer exact terms and "
        "identifiers over paraphrase; no preamble, no restating the question."
    )
    rules = Synthesizer.rules
    pinned_rules = (
        "Cite each factual claim with individual [C#] aliases from `documents` only (e.g. [C1] [C2], never ranges or "
        "comma lists); if `documents` is empty or none of the facts address what is asked, state that the available "
        "documents do not contain this information without citing any marker; never use quotation marks.",
        PATCH_RULE,
    )
    config = LUNA_LOW


CASCADE_VERIFY_CRITERIA = (
    "The answer directly addresses every part of the question without unnecessarily abstaining when the retrieved passages contain relevant facts.",
    "Every specific detail, qualifier, exception, number, date, identifier, and cross-record reconciliation supported by the passages is included completely.",
)


Variant = Literal["v2", "minimal", "generic", "v3", "cascade", "mapreduce", "mapreduce_wide"]


class EnterprisePolicyWorkflow(Workflow[Question, Answer]):
    def __init__(self, database: str = DATABASE, *, catalog: str = "", variant: Variant = "v2",
                 straggler_grace_s: float | None = None) -> None:
        super().__init__()
        self._variant = variant
        if variant == "cascade":
            self.straggler_grace_s = 5.0 if straggler_grace_s is None else straggler_grace_s
            self.plan = Planner(context=catalog)
            self.fanout = Fn(fan_out, input=FanIn, output=MapIn[KnowledgeQuery])
            self.search = Map(KnowledgeSearch(database, top_k=TOP_K, fail_soft=True))
            self.limit = Fn(limit_sql, input=RetrievalPlan, output=TabularQuery)
            self.locate = KnowledgeTabular(database, fail_soft=True)
            self.collect = Fn(collect, input=CollectIn, output=Candidates)
            self.screen = DecisionBatchScorer(axes=AXES)
            self.select = Fn(select, input=SelectIn, output=Selection)
            self.read = DocumentRead(database)
            fast_synth = VerifiedSynthesizer(
                Synthesizer(
                    config=Configuration(model="gpt-6-luna", reasoning_effort="medium"),
                    pinned_rules=(PATCH_RULE,),
                ),
                max_iter=2,
            )
            frontier_synth = VerifiedSynthesizer(
                Synthesizer(
                    config=Configuration(model="gpt-6.1-terra", reasoning_effort="low"),
                    pinned_rules=(PATCH_RULE,),
                ),
                max_iter=2,
            )
            self.answer = ConfidenceCascade(
                fast=fast_synth,
                frontier=frontier_synth,
                verify_criteria=CASCADE_VERIFY_CRITERIA,
                confidence_threshold=0.72,
            )
        elif variant == "v3":
            self.straggler_grace_s = 5.0 if straggler_grace_s is None else straggler_grace_s
            self.plan = Planner(context=catalog)
            self.fanout = Fn(fan_out, input=FanIn, output=MapIn[KnowledgeQuery])
            self.search = Map(KnowledgeSearch(database, top_k=TOP_K, fail_soft=True))
            self.limit = Fn(limit_sql, input=RetrievalPlan, output=TabularQuery)
            self.locate = KnowledgeTabular(database, fail_soft=True)
            self.collect = Fn(collect, input=CollectIn, output=Candidates)
            self.screen = DecisionBatchScorer(axes=AXES)
            self.select = Fn(select, input=SelectIn, output=Selection)
            self.read = DocumentRead(database)
            self.answer = VerifiedSynthesizer(
                Synthesizer(
                    config=Configuration(model="gpt-6-luna", reasoning_effort="high"),
                    pinned_rules=(PATCH_RULE,),
                ),
                max_iter=2,
            )
        elif variant in ("mapreduce", "mapreduce_wide"):
            wide = variant == "mapreduce_wide"
            self.straggler_grace_s = (MAPREDUCE_GRACE_S if wide else 5.0) if straggler_grace_s is None else straggler_grace_s
            self.plan = Planner(context=catalog)
            self.fanout = Fn(fan_out, input=FanIn, output=MapIn[KnowledgeQuery])
            self.search = Map(KnowledgeSearch(database, top_k=TOP_K, fail_soft=True))
            self.limit = Fn(limit_sql, input=RetrievalPlan, output=TabularQuery)
            self.locate = KnowledgeTabular(database, fail_soft=True)
            self.collect = Fn(collect, input=CollectIn, output=Candidates)
            self.screen = DecisionBatchScorer(axes=AXES)
            self.select = Fn(select_wide if wide else select, input=SelectIn, output=Selection)
            self.read = DocumentReadWide(database) if wide else DocumentReadMapReduce(database)
            self.prep_extract = Fn(to_extract_items, input=ExtractPrepIn, output=MapIn[DocExtractIn])
            self.extract = Map(DocFactExtractor())
            self.reduce_docs = Fn(assemble_extracted, input=ReduceIn, output=ExtractedDossier)
            self.answer = VerifiedSynthesizer(MapReduceSynthesizer(), max_iter=2)
        else:
            self.straggler_grace_s = straggler_grace_s
            plan_kw, answer_kw = {"minimal": MINIMAL, "generic": GENERIC}.get(variant, ({}, {}))
            self.plan = Planner(context=catalog, **plan_kw)
            self.fanout = Fn(fan_out, input=FanIn, output=MapIn[KnowledgeQuery])
            self.search = Map(KnowledgeSearch(database, top_k=TOP_K, fail_soft=True))
            self.limit = Fn(limit_sql, input=RetrievalPlan, output=TabularQuery)
            self.locate = KnowledgeTabular(database, fail_soft=True)
            self.collect = Fn(collect, input=CollectIn, output=Candidates)
            self.screen = DecisionBatchScorer(axes=AXES)
            self.select = Fn(select, input=SelectIn, output=Selection)
            self.read = DocumentRead(database)
            self.answer = VerifiedSynthesizer(Synthesizer(**answer_kw), max_iter=2)

    def _spec_attrs(self) -> dict[str, Any]:
        g = self.straggler_grace_s  # None: spec digest unchanged
        return {"database": self.read.database, **({} if g is None else {"straggler_grace_s": g})}

    async def _forward(self, x: Any, path: str) -> Any:
        with grace(self.straggler_grace_s):  # the <= 3 searches are one fan-out (`operad/README.md` "Straggler grace")
            return await super()._forward(x, path)

    def forward(self, x):
        plan = self.plan(x)
        hits = self.search(self.fanout(question=x.question, lexical=plan.lexical, conceptual=plan.conceptual))
        table = self.locate(self.limit(plan))
        cands = self.collect(search=hits)
        scores = self.screen(items=cands.receipts, context=x.question)
        sel = self.select(question=x.question, candidates=cands, scores=scores, located=table, sql=plan.sql)
        dossier = self.read(sel)
        if self._variant in ("mapreduce", "mapreduce_wide"):
            extracted = self.extract(self.prep_extract(question=x.question, dossier=dossier))
            reduced = self.reduce_docs(dossier=dossier, extracted=extracted)
            return self.answer(question=x.question, documents=reduced.documents)
        return self.answer(question=x.question, documents=dossier.documents)


async def make(database: str = DATABASE, *, variant: Variant = "v2", straggler_grace_s: float | None = None) -> EnterprisePolicyWorkflow:
    """Workflow with the live enum-grounded catalog (the constructor itself stays offline)."""
    return EnterprisePolicyWorkflow(database, catalog=await catalog_digest([database]), variant=variant,
                                    straggler_grace_s=straggler_grace_s)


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


async def main(split: str, limit: int | None, name: str, concurrency: int, variant: Variant = "v2") -> None:
    from benchmarks.foundry_workflows import harness

    await load_doc_ids()
    wf = await make(variant=variant)
    sc = await harness.run(wf, DATABASE, split, to_record=to_record, name=name, concurrency=concurrency, limit=limit)
    print(f"{name} {split} n={sc.n} fact_score={sc.mean:.4f} p50={sc.latency_p50_ms / 1000:.1f}s "
          f"p95={sc.latency_p95_ms / 1000:.1f}s cost_mean={sc.cost_microusd_mean:.0f}")  # fmt: skip


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="train", choices=("train", "val"))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--name", default="b2_seed")
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--variant", default="v2", choices=("v2", "minimal", "generic", "v3", "cascade", "mapreduce", "mapreduce_wide"))
    a = ap.parse_args()
    asyncio.run(main(a.split, a.limit, a.name, a.concurrency, a.variant))
