"""`EnterprisePolicyWorkflow` (Baseline B seed, `enterpriserag`): declarative `Module[Question, Answer]`.

    retrieve  Parallel(search: EvidencePlanner(luna) -> Fn(question + queries) -> Map(KnowledgeSearch),
                       locate: SQLPlanner(luna, enum-grounded catalog) -> KnowledgeTabular(operations panel))
    screen    DecisionBatchScorer(s1-decision; axes relevance / authority_active / has_policy_gate) -> Fn(approve)
    read      DocumentRead: approved [C#] + one focused in-document search per top approved / located
              document, grouped per document under its panel header (status, updated, authority)
    answer    VerifiedSynthesizer(luna writer, $0 DraftAuditor, fast-finalize)

    uv run --no-sync python -m benchmarks.foundry_workflows.workflows.enterprise --split train --limit 10

Every prompt is a generic goal charter; nothing in it is specific to any split's questions.
"""

from __future__ import annotations

import argparse
import asyncio
import re
from typing import Any

from pydantic import BaseModel

from operad.agents import DecisionBatchScorer, EvidencePlanner, SQLPlanner, VerifiedSynthesizer
from operad.agents.leaves import ScoredBatchOut, ScoredItem
from operad.agents.patterns import PatchIn
from operad.core import Agent, Configuration, Fn, Map, Parallel, Workflow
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
from operad.utils.errors import KnowledgeError

DATABASE = "enterpriserag"
TABLE = "enterpriserag_operations"
LUNA = Configuration(model="gpt-6-luna")
LUNA_LOW = Configuration(model="gpt-6-luna", reasoning_effort="low")
MAX_QUERIES = 3
MAX_APPROVED = 16
PER_QUERY = 2  # top hits of every query are always kept: each part of the question keeps evidence
READ_DOCS = 3  # documents expanded by an in-document search (top approved, SQL-located third)
READ_LIMIT = 8
EVIDENCE_CHARS = 18_000
HEADER_COLS = ("id_datasource", "title", "tool", "item_kind", "status", "updated_at", "policy_authority_status",
               "decision_status", "is_retracted_or_superseded")  # fmt: skip
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


# -- ports ------------------------------------------------------------------------------------
class Question(BaseModel):
    question: str


class Answer(BaseModel):
    answer: str


class Plan(BaseModel):
    question: str
    queries: list[str]


class CollectIn(BaseModel):
    question: str
    search: MapOut[EvidenceSet]


class Candidates(BaseModel):
    aliases: list[str]  # first-retrieved order
    receipts: list[str]
    groups: list[list[int]]  # per query: indices into `aliases`, search rank order


class ApproveIn(BaseModel):
    question: str
    candidates: Candidates
    scores: ScoredBatchOut
    located: TableOut


class Selection(BaseModel):
    question: str
    aliases: list[str]
    flags: dict[str, str]  # alias -> screen note ("possibly outdated or draft")
    located: list[str]  # id_datasource of documents the SQL locator pinpointed


class Passage(BaseModel):
    alias: str
    note: str = ""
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
def fan_out(p: Plan) -> MapIn[KnowledgeQuery]:
    """The question itself plus up to MAX_QUERIES distinct planner queries."""
    qs = dict.fromkeys(q.strip() for q in [p.question, *p.queries[:MAX_QUERIES]] if q.strip())
    return MapIn[KnowledgeQuery](items=[KnowledgeQuery(query=q) for q in qs])


def collect(x: CollectIn) -> Candidates:
    """Dedupe hits across queries (the sidecar gives one alias per object)."""
    seen: dict[str, str] = {}
    for es in x.search.items:
        for e in es.items:
            seen.setdefault(e.alias, e.receipt)
    pos = {a: i for i, a in enumerate(seen)}
    return Candidates(aliases=list(seen), receipts=list(seen.values()),
                      groups=[[pos[e.alias] for e in es.items] for es in x.search.items])


def _p(s: ScoredItem, axis: str, label: str) -> float:
    return s.scores[axis].probabilities.get(label, 0.0)


def approve(x: ApproveIn) -> Selection:
    """The top PER_QUERY hits of every query plus the items screened relevant, by probability (policy gates break
    ties), <= MAX_APPROVED. The SQL locator counts only when it pinpoints <= 3 documents."""
    ranked = sorted(x.scores.items, key=lambda s: -(_p(s, "relevance", "relevant") + 0.05 * _p(s, "has_policy_gate", "gate")))
    chosen = {i for g in x.candidates.groups for i in g[:PER_QUERY]}
    for i, s in enumerate(ranked):
        if len(chosen) < MAX_APPROVED and s.scores["relevance"].choice == "relevant":
            chosen.add(s.index)
    keep = [s for s in ranked if s.index in chosen]
    aliases = [x.candidates.aliases[s.index] for s in keep]
    flags = {a: "possibly outdated or draft" for a, s in zip(aliases, keep) if _p(s, "authority_active", "not_active") >= 0.8}
    t, located = x.located, []
    if "id_datasource" in t.columns and 0 < len(t.rows) <= 3:
        i = t.columns.index("id_datasource")
        located = [str(r[i]) for r in t.rows if r[i]]
    return Selection(question=x.question, aliases=aliases, flags=flags, located=located)


def _header(row: dict[str, Any]) -> str:
    parts = [str(row.get("title") or "untitled"), f"{row.get('tool')} {row.get('item_kind')}", f"status: {row.get('status')}"]
    parts += [f"{k}: {row[c]}" for k, c in (("updated", "updated_at"), ("authority", "policy_authority_status"),
                                             ("decision", "decision_status")) if row.get(c)]  # fmt: skip
    if row.get("is_retracted_or_superseded"):
        parts.append("RETRACTED OR SUPERSEDED")
    return " | ".join(parts)


# -- platform nodes ---------------------------------------------------------------------------
class SafeSearch(KnowledgeSearch):
    """KnowledgeSearch that degrades to no hits when the upstream search stays unavailable (503 after retries)."""

    async def _answer(self, sc: ArtifactSidecar, ticket: BindTicket, x: KnowledgeQuery) -> EvidenceSet:
        try:
            return await super()._answer(sc, ticket, x)
        except KnowledgeError:
            return EvidenceSet(items=[])


class SafeTabular(KnowledgeTabular):
    """KnowledgeTabular whose rejected SQL yields an empty table instead of failing the run."""

    async def _answer(self, sc: ArtifactSidecar, ticket: BindTicket, x: TabularQuery) -> TableOut:
        try:
            return await super()._answer(sc, ticket, x)
        except KnowledgeError:
            return TableOut(alias="", columns=[], rows=[], truncated=False)


def _ident(b: VerifiedCitationBinding) -> dict[str, Any]:
    return b.reference.get("identity") or {}


class DocumentRead(_KnowledgeNode):
    """Selection -> per-document dossier: approved passages plus a focused in-document search (query = the
    question) of the top approved and the SQL-located documents, each under its operations-panel header."""

    input, output = Selection, Dossier

    async def _answer(self, sc: ArtifactSidecar, ticket: BindTicket, x: Selection) -> Dossier:
        approved = [sc.get(a) for a in x.aliases]
        docs = [d for d in dict.fromkeys(_ident(b).get("id_datasource") for b in approved) if d]
        targets = list(dict.fromkeys([*docs[:2], *x.located[:1], *docs[2:]]))[:READ_DOCS]
        db_of = {_ident(b).get("id_datasource"): _ident(b).get("id_database") for b in sc.citations()}
        pin, client = await self._pin(sc), knowledge_client()

        async def read(ds: str) -> list[Any]:
            if not db_of.get(ds):  # SQL-located doc with no known database: the read always fails, skip it
                return []
            src = {"id_database": db_of[ds], "id_datasource": ds}
            try:
                hits = await client.search(self.database, x.question, limit=READ_LIMIT, source=src, publication_id=pin.publication_id)
            except KnowledgeError:
                return []
            return hits.objects

        async def headers() -> dict[str, str]:
            ids = ", ".join(f"'{d}'" for d in dict.fromkeys([*docs, *x.located]) if _UUID.fullmatch(d))
            if not ids:
                return {}
            sql = f"SELECT {', '.join(HEADER_COLS)} FROM {TABLE} WHERE id_datasource IN ({ids})"
            try:
                res = await client.tabular_query(self.database, sql, max_rows=50, publication_id=pin.publication_id)
            except KnowledgeError:
                return {}
            return {str(r[0]): _header(dict(zip(res.columns, r))) for r in res.rows}

        reads, head = await asyncio.gather(asyncio.gather(*(read(d) for d in targets)), headers())
        extra: list[VerifiedCitationBinding] = []
        for objs in reads:  # bind in target order: deterministic aliases on replay
            extra += await self._bind(ticket, sc, pin, objs)
        order = list(dict.fromkeys([*docs, *targets]))
        by_doc: dict[str, list[Passage]] = {d: [] for d in order}
        seen: set[str] = set()
        budget = EVIDENCE_CHARS
        for b in [*approved, *extra]:
            ds = _ident(b).get("id_datasource") or ""
            if b.alias in seen or ds not in by_doc:
                continue
            w = sc.window(b.alias, x.question)
            if len(w.text) > budget:
                break
            budget -= len(w.text)
            seen.add(b.alias)
            by_doc[ds].append(Passage(alias=b.alias, note=x.flags.get(b.alias, ""), text=w.text))
        return Dossier(documents=[Document(source=head.get(d, "(document metadata unavailable)"), passages=ps)
                                  for d, ps in by_doc.items() if ps])  # fmt: skip


# -- cognitive leaves -------------------------------------------------------------------------
AXES = {
    "relevance": {
        "instructions": "Does the item state information that helps answer some part of the question in `context`?",
        "criteria": {"relevant": "States facts needed for at least one part of the question.",
                     "irrelevant": "About something else, or only loosely related."},
    },
    "authority_active": {
        "instructions": "Is the item current guidance rather than a draft, proposal, outdated, superseded or retracted statement?",
        "criteria": {"active": "Current, in force or final.", "not_active": "Draft, proposed, outdated, superseded or retracted."},
    },
    "has_policy_gate": {
        "instructions": "Does the item state a requirement, approval, threshold, limit or other policy gate?",
        "criteria": {"gate": "States a rule, requirement, approval, threshold or limit.", "no_gate": "Does not."},
    },
}  # fmt: skip


class Synthesizer(Agent):
    input, output = SynthIn, Answer
    role = "You answer questions about a company's internal records (policies, runbooks, tickets, chats, emails, meetings)."
    task = (
        "Answer every part of the question completely and specifically, using only the passages in `documents`: "
        "give each relevant detail (names, numbers, dates, identifiers, conditions, steps, owners) and cite its [C#] "
        "right after the claim."
    )
    rules = (
        "Use only passages about the specific document, event, system or entity the question names; ignore passages about similar but different ones.",
        "When passages differ, reconcile them: a narrower exception, later revision or later decision refines the general rule, so state both and how they fit; name any value a newer source replaced as outdated (each document's `source` header gives its status and last update).",
        "Answer directly from what the records say: a suspected cause, proposal or plan they give is the answer, stated as such; never open with what the records do not confirm and add no disclaimers about certainty or completeness.",
        "Only when no passage at all addresses some part, say the documents do not state that part.",
        "If no passage addresses the question at all, answer that the available documents do not contain this information.",
        "Never use quotation marks; put code, JSON, commands and literal values in backticks.",
    )
    config = LUNA


class EnterprisePolicyWorkflow(Workflow[Question, Answer]):
    def __init__(self, database: str = DATABASE, *, catalog: str = "") -> None:
        super().__init__()
        planner = EvidencePlanner(
            config=LUNA_LOW,
            task="Write one short search query per distinct part of the question (1-3 in total) so that together they "
            "retrieve the evidence for every part. Each query names the specific document, event, system or entity that "
            "part is about plus the thing asked; reuse the question's own distinctive terms.",
        )
        locator = SQLPlanner(
            context=catalog,
            config=LUNA_LOW,
            task=f"Locate the documents the question refers to: one SELECT over {TABLE} returning {', '.join(HEADER_COLS)} "
            "for rows whose title matches the question's most distinctive names or terms (ILIKE, OR across 2-4 keywords), LIMIT 6.",
        )
        self.retrieve = Parallel(search=_Search(planner, database), locate=_Locate(locator, database))
        self.collect = Fn(collect, input=CollectIn, output=Candidates)
        self.screen = DecisionBatchScorer(axes=AXES)
        self.approve = Fn(approve, input=ApproveIn, output=Selection)
        self.read = DocumentRead(database)
        self.answer = VerifiedSynthesizer(Synthesizer(), max_iter=2)

    def _spec_attrs(self) -> dict[str, Any]:
        return {"database": self.read.database}

    def forward(self, x):
        r = self.retrieve(x)
        cands = self.collect(question=x.question, search=r.search)
        scores = self.screen(items=cands.receipts, context=x.question)
        sel = self.approve(question=x.question, candidates=cands, scores=scores, located=r.locate)
        dossier = self.read(sel)
        return self.answer(question=x.question, documents=dossier.documents)


class _Search(Workflow):
    input, output = Question, MapOut[EvidenceSet]

    def __init__(self, planner: EvidencePlanner | None = None, database: str = DATABASE) -> None:
        super().__init__()
        self.planner = planner or EvidencePlanner()
        self.fanout = Fn(fan_out, input=Plan, output=MapIn[KnowledgeQuery])
        self.search = Map(SafeSearch(database, top_k=8))

    def _spec_attrs(self) -> dict[str, Any]:
        return {"database": self.search.body.database}

    def forward(self, x):
        plan = self.planner(question=x.question)
        return self.search(self.fanout(question=x.question, queries=plan.queries))


class _Locate(Workflow):
    input, output = Question, TableOut

    def __init__(self, planner: SQLPlanner | None = None, database: str = DATABASE) -> None:
        super().__init__()
        self.planner = planner or SQLPlanner()
        self.tabular = SafeTabular(database)

    def _spec_attrs(self) -> dict[str, Any]:
        return {"database": self.tabular.database}

    def forward(self, x):
        return self.tabular(sql=self.planner(query=x.question).sql)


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
    ap.add_argument("--name", default="b_seed")
    ap.add_argument("--concurrency", type=int, default=2)
    a = ap.parse_args()
    asyncio.run(main(a.split, a.limit, a.name, a.concurrency))
