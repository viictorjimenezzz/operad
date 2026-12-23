"""Retrieval macro-archetypes: `SearchScreenRead`, `HybridTabularRetrieve`, `IterativeRetrieve` and their $0 helpers.

Each is a traced `_Pattern` graph over Knowledge nodes, s1-decision screens and $0 `Fn` transforms
(`approve`, `rrf_fuse`, `merge_read`, ...), so it appears 1:1 in `to_spec()` and traces.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Hashable, Mapping, Sequence
from contextvars import ContextVar
from itertools import zip_longest
from operator import attrgetter
from typing import Any, Literal, Self, TypeVar, get_args

from pydantic import BaseModel, Field

from operad.agents.leaves import BatchIn, DecisionAgent, DecisionBatchScorer, DecisionOut, HopAudit, HopAuditor, ScoredItem
from operad.agents.patterns import _Graph, _Pattern
from operad.core.agent import Agent
from operad.core.config import Configuration
from operad.core.module import Module
from operad.core.operators import Fn, Guard, Loop, Map, MapIn, MapOut, Router, Select
from operad.core.parameters import hyper
from operad.ir.spec import NodeSpec
from operad.platform.knowledge import (
    Evidence,
    EvidenceSet,
    KnowledgeExpand,
    KnowledgeQuery,
    KnowledgeRead,
    KnowledgeRetrieve,
    KnowledgeSearch,
    KnowledgeTabular,
    ReadRequest,
    TOTAL_CHARS,
    TableOut,
    VerbatimSet,
    empty_table,
    source_of,
)
from operad.platform.sidecar import ArtifactSidecar, FocusedVerbatimWindow
from operad.runtime.context import current_context
from operad.utils.errors import BuildError

__all__ = [
    "HopState", "HybridTabularRetrieve", "IterativeRetrieve", "MechanismQueries", "QueryPlanner", "SQLPlanner",
    "SCREEN_AXES", "SearchScreenRead", "rrf_fuse",
]  # fmt: skip

T = TypeVar("T")


class Screened(BaseModel):
    query: str
    evidence: list[Evidence]
    scores: list[ScoredItem]


MECHANISM_KINDS = "theorem, algorithm, data structure, scientific law, API concept or solution technique"
SCREEN_AXES: dict[str, dict[str, Any]] = {
    "relevance": DecisionBatchScorer.axes["relevance"],
    "authority_or_exception": {
        "instructions": "Does the item state the governing rule, or an exception that changes it?",
        "criteria": {"exception": "States an exception, proviso, amendment, override, supersession, retraction or conflict.",
                     "governing": "States the governing rule, policy, clause or obligation itself.",
                     "neither": "Background or unrelated."},
    },
    "transferable_mechanism": {  # reasoning goals: ranks in place of `relevance` (same labels)
        "instructions": f"Does the item explain the underlying mechanism ({MECHANISM_KINDS}) needed to solve the "
                        "problem in the context?",
        "criteria": {"relevant": "Explains or applies the mechanism that solves the problem, even in another setting.",
                     "irrelevant": "Restates the surface question or shares only its topic or keywords (a lure), "
                                   "or is unrelated."},
    },
}  # fmt: skip


DOC_EVIDENCE = 1.0  # summed hit score at which a document's hits are approved together (`approve(docs=...)`)
PAD_P = 0.3  # min relevance of a document's best hit for it to pad up to `min_docs` (noise never pads)


def approve(
    x: Screened,
    keep_k: int = 8,
    docs: Mapping[str, Any] | None = None,
    min_docs: int = 1,
    fallback: bool = True,
    axis: str | None = None,
) -> ReadRequest:
    """$0: relevant aliases, most probable first (<= keep_k; the top 2 when none passes, unless not `fallback`).

    Hits rank on the `axis` verdict's `relevant` label (default: `transferable_mechanism` when screened, else
    `relevance`; never the dict order, which a spec round trip sorts).

    With an `authority_or_exception` axis, exceptions rank ahead and a borderline one (p >= 0.3) is kept:
    a proviso or supersession changes the answer even when it reads as tangential.
    With `docs` (alias -> source document), documents rank by their hits' summed score: a document reaching
    `DOC_EVIDENCE` has its hits kept even when none passes alone (receipts are fragments of it); when fewer
    than `min_docs` documents pass, the best hit of each next-ranked document is added if its p >= `PAD_P`. The kept aliases
    interleave documents best-first, so a reader of the first documents gets the best-supported ones.
    """

    def verdict(s: ScoredItem) -> DecisionOut:
        return s.scores[axis or ("transferable_mechanism" if "transferable_mechanism" in s.scores else "relevance")]

    def p(s: ScoredItem) -> float:
        return verdict(s).probabilities.get("relevant", 0.0)

    def exception(s: ScoredItem) -> bool:
        a = s.scores.get("authority_or_exception")
        return a is not None and a.choice == "exception"

    def score(s: ScoredItem) -> float:
        return p(s) + 0.5 * exception(s)

    def doc(s: ScoredItem) -> Any:
        alias = x.evidence[s.index].alias
        return alias if docs is None else docs.get(alias) or alias

    total: Counter[Any] = Counter()  # stays empty without `docs`: plain per-hit ranking
    for s in x.scores if docs is not None else ():
        total[doc(s)] += score(s)

    def passes(s: ScoredItem) -> bool:
        relevant = verdict(s).choice == "relevant"
        return relevant or (exception(s) and p(s) >= 0.3) or total[doc(s)] >= DOC_EVIDENCE

    ranked = sorted(x.scores, key=lambda s: (-total[doc(s)], -score(s)))
    pad, have = set(), {doc(s) for s in ranked if passes(s)}
    for s in ranked if docs is not None else ():  # pad to `min_docs` documents with their best hit
        if len(have) >= min_docs:
            break
        if doc(s) not in have and p(s) >= PAD_P:
            have.add(doc(s))
            pad.add(s.index)
    keep = [s for s in ranked if passes(s) or s.index in pad] or (ranked[:2] if fallback else [])
    if docs is not None:  # round-robin over documents: stable sort on each hit's rank within its document
        seen: Counter[Any] = Counter()
        within = {}
        for s in keep:
            within[s.index], seen[doc(s)] = seen[doc(s)], seen[doc(s)] + 1
        keep.sort(key=lambda s: within[s.index])
    return ReadRequest(aliases=[x.evidence[s.index].alias for s in keep[:keep_k]], focus=x.query)


class _Approve(Module):
    """$0 transform `Screened -> ReadRequest` (`approve`) with a trainable `keep_k`, ranking on `primary_axis`."""

    input, output = Screened, ReadRequest
    keep_k = hyper(8, (4, 8, 12, 16))
    fallback = True

    def __init__(self, *, primary_axis: str | None = None, **hypers: Any) -> None:
        super().__init__(**hypers)
        self.primary_axis = primary_axis

    async def forward(self, x: Screened) -> ReadRequest:
        return approve(x, self.keep_k, fallback=self.fallback, axis=self.primary_axis)

    def _spec_attrs(self) -> dict[str, Any]:
        return {"primary_axis": self.primary_axis} if self.primary_axis else {}


class _ApproveRelevant(_Approve):
    """`_Approve` without the top-2 fallback: when nothing passes the screen, nothing is read."""

    fallback = False


class _ApproveDocuments(_Approve):
    """`_Approve` ranking hits by their source document's summed score (documents from the run's sidecar
    bindings), padded to >= `min_docs` documents; the reader's `max_docs` caps how many are read."""

    min_docs = hyper(1, (1, 2, 3))

    async def forward(self, x: Screened) -> ReadRequest:
        sc = current_context().sidecar
        docs = None if sc is None else {e.alias: source_of(sc.get(e.alias)) for e in x.evidence}
        return approve(x, self.keep_k, docs, self.min_docs, axis=self.primary_axis)


LEXICAL = "The question's key terms (names, identifiers, distinctive words) as one query."


class Queries(BaseModel):
    lexical: str = Field(description=LEXICAL)
    conceptual: str = Field(description="One query for the same need in the documents' likely conceptual or "
                                        "operational vocabulary (synonyms, formal or procedural terms).")


class MechanismQueries(BaseModel):
    mechanisms: list[str] = Field(description=f"2-3 queries, each naming one underlying {MECHANISM_KINDS} that "
                                              "solves the problem, in the words of a document explaining it.")
    lexical: str = Field(description=LEXICAL)


MECHANISM_TASK = (f"Abstract the problem into the mechanism that solves it: write 2-3 queries for the underlying "
                  f"{MECHANISM_KINDS} (as a document explaining it would be worded, even in another setting), then one "
                  "lexical query of the question's key terms.")  # fmt: skip


MECHANISM_CONFIG = Configuration(model="luna", reasoning_effort="low")  # the reasoning planner's (trainable) default


class QueryPlanner(Agent):
    """Question -> 1 lexical key-terms query + 1 conceptual/operational synonym query (searched beside the question).

    `reasoning=True` (reasoning-intensive goals): 2-3 mechanism-abstracted queries + 1 lexical one (`MechanismQueries`),
    on `MECHANISM_CONFIG` unless `config` is given.
    """

    input, output = KnowledgeQuery, Queries
    role = "You write search queries for a private document collection."
    task = ("Write one lexical query of the question's key terms, then one query that finds the same evidence in "
            "the documents' likely wording: synonym, formal, policy or procedural terms.")
    pinned_rules = ("Never answer the question; each query is a short, keyword-rich phrase.",)
    config = Configuration(model="fast")

    def __init__(self, *, reasoning: bool = False, **kw: Any) -> None:
        self.reasoning = reasoning
        if reasoning:
            kw.setdefault("output", MechanismQueries)
            kw.setdefault("task", MECHANISM_TASK)
            kw.setdefault("config", MECHANISM_CONFIG)
        super().__init__(**kw)

    def _spec_attrs(self) -> dict[str, Any]:
        return {**super()._spec_attrs(), "reasoning": self.reasoning}


class Expansion(BaseModel):
    query: str
    lexical: str
    conceptual: str = ""
    mechanisms: list[str] = []


MECHANISMS = 3  # mechanism queries searched per question (reasoning goals)


def _norm(q: str) -> str:
    return " ".join(q.lower().split())


def fan_out(x: Expansion) -> dict[str, Any]:
    """$0: the question (it carries the dense-retrieval semantics), then the planner's lexical and conceptual
    queries; with `mechanisms` (reasoning goals), <= MECHANISMS of them + the lexical query instead (a problem's surface
    wording pulls restatements of it). Deduped case/whitespace-insensitively."""
    qs: dict[str, str] = {}
    for q in (*x.mechanisms[:MECHANISMS], x.lexical) if x.mechanisms else (x.query, x.lexical, x.conceptual):
        if q.strip():
            qs.setdefault(_norm(q), q.strip())
    return {"items": [{"query": q} for q in qs.values()]}


def rrf_fuse(ranked_lists: Sequence[Sequence[T]], *, k: int = 60, key: Callable[[T], Hashable] = lambda x: x) -> list[T]:
    """$0 Reciprocal Rank Fusion: unique items (by `key`, first occurrence kept) by descending sum of 1/(k + rank)
    over the lists ranking them (rank 1-based; a repeat within one list counts once). Ties keep first-appearance
    order, read rank by rank across the lists (best rank first, then list order)."""
    score: dict[Hashable, float] = {}
    first: dict[Hashable, T] = {}
    seen: list[set[Hashable]] = [set() for _ in ranked_lists]
    for rank, row in enumerate(zip_longest(*ranked_lists, fillvalue=_GAP), 1):  # rank-major: tied sums add alike
        for s, x in zip(seen, row, strict=True):
            if x is not _GAP and (kx := key(x)) not in s:
                s.add(kx)
                first.setdefault(kx, x)
                score[kx] = score.get(kx, 0.0) + 1 / (k + rank)
    return [first[kx] for kx in sorted(first, key=score.__getitem__, reverse=True)]


_GAP = object()  # `rrf_fuse` padding past a list's end


class _Fuse(Module):
    """$0 transform `MapOut[EvidenceSet] -> EvidenceSet`: the per-query hit lists RRF-fused (`rrf_fuse`, deduped by
    handle), capped to the top `screen_k` candidates (the screen's input size)."""

    input, output = MapOut[EvidenceSet], EvidenceSet
    screen_k = hyper(16, (8, 12, 16, 24, 32))

    async def forward(self, m: MapOut) -> EvidenceSet:
        items = rrf_fuse([s.items for s in m.items], key=attrgetter("handle"))[: self.screen_k]
        return EvidenceSet(items=items, receipts=[e.receipt for e in items])


class SearchScreenRead(_Pattern):
    """top_k Tier-1 receipts -> one s1-decision screen (relevance [+ authority_or_exception]) -> keep_k focused windows.

    `exceptions=True` adds the authority axis (policy/legal/conflict goals). `expand=True` (multi-part/policy goals)
    searches the question plus 2 `QueryPlanner` queries (lexical + conceptual) concurrently and screens the top
    `merge.screen_k` of their RRF-fused hits (`rrf_fuse`).
    `reasoning=True` (reasoning-intensive goals; implies `expand`) searches 2-3 mechanism-abstracted queries + 1 lexical
    one and screens on `transferable_mechanism` (explains the solving mechanism vs restates the surface question) in place
    of `relevance`. `deep=True` (document/policy/procedure goals) reads around the approved hits (`KnowledgeExpand`: one
    source-scoped search per document, bounded windows in reading order) instead of windowing the hits alone
    (`KnowledgeRead`); it reads as many documents as pass the screen, clamped to [`approve.min_docs`, `read.max_docs`].
    Search keeps `KnowledgeSearch`'s mode (`hybrid`, lexical fallback on timeout/503); windows are token-density
    focused on the query. The knobs live once, on the children: `search.top_k` (`search.body.top_k` when
    expanded) and `approve.keep_k` (the constructor args set them), and `merge.screen_k` when expanded. `source` /
    `kinds` restrict the search to one source document / object kinds (`KnowledgeSearch` filters); `primary_axis` is the screen axis `approve` ranks on
    (default: `transferable_mechanism` when screened, else `relevance`; checked against `screen.axes` at build).
    """

    input, output = KnowledgeQuery, VerbatimSet

    def __init__(
        self,
        database: str,
        *,
        top_k: int = 16,
        keep_k: int = 8,
        exceptions: bool = False,
        expand: bool = False,
        deep: bool = False,
        reasoning: bool = False,
        source: tuple[str, str] | None = None,
        kinds: tuple[str, ...] | None = None,
        primary_axis: str | None = None,
    ) -> None:
        super().__init__()
        expand = expand or reasoning
        self.database, self.exceptions, self.expand, self.deep = database, exceptions, expand, deep
        self.reasoning = reasoning
        search = KnowledgeSearch(database, top_k=top_k, source=source, kinds=kinds)
        if expand:
            self.planner = QueryPlanner(reasoning=reasoning)
            self.fanout = Fn(fan_out, input=Expansion, output=MapIn[KnowledgeQuery])
            self.merge = _Fuse()
        self.search = Map(search) if expand else search
        axes = ("transferable_mechanism" if reasoning else "relevance", *("authority_or_exception",) * exceptions)
        self.screen = DecisionBatchScorer(axes={a: SCREEN_AXES[a] for a in axes})
        self.approve = (_ApproveDocuments if deep else _Approve)(keep_k=keep_k, primary_axis=primary_axis)
        self.read = KnowledgeExpand(database) if deep else KnowledgeRead(database)

    def build(self) -> Self:  # every build (a loaded spec skips `_build`): a trained-away axis fails before any call
        axis = self.approve.primary_axis
        if axis is not None and axis not in self.screen.axes:
            msg = f"primary_axis {axis!r} is not a screened axis {sorted(self.screen.axes)}"
            raise BuildError("invalid_spec", msg, path="approve")
        if self.expand and self.merge.screen_k < self.approve.keep_k:
            msg = f"merge.screen_k {self.merge.screen_k} < approve.keep_k {self.approve.keep_k}: approve keeps <= screen_k"
            raise BuildError("invalid_spec", msg, path="merge")
        return super().build()

    def forward(self, x):
        if self.expand:  # static (constructor) choice: the traced graph has one shape
            q = self.planner(x)
            plan = {"mechanisms": q.mechanisms} if self.reasoning else {"conceptual": q.conceptual}
            hits = self.merge(self.search(self.fanout(query=x.query, lexical=q.lexical, **plan)))
        else:
            hits = self.search(x)
        scores = self.screen(items=hits.receipts, context=x.query)
        return self.read(self.approve(query=x.query, evidence=hits.items, scores=scores.items))

    def _spec_attrs(self) -> dict[str, Any]:
        return {"database": self.database, "exceptions": self.exceptions, "expand": self.expand, "deep": self.deep,
                "reasoning": self.reasoning}


class SQLPlan(BaseModel):
    rationale: str
    sql: str


class SQLPlanner(Agent):
    """Query -> one DuckDB SELECT over the catalog in `context` (tables, columns, enum values)."""

    input, output = KnowledgeQuery, SQLPlan
    role = "You write one DuckDB SQL query over a known catalog."
    task = "Write the single SELECT that returns the rows needed to answer the query."
    pinned_rules = (
        "Use only tables and columns listed in <context>; copy filter literals exactly from its enum values.",
        "Filter broadly: by entity name (ILIKE '%...%') and period columns, or by listed enum values; never filter "
        "free-text label or description columns by a phrase (an exact wording that misses returns no rows).",
        "Select identifying columns plus every value you filter or compute on; never SELECT *; ORDER BY the "
        "identifying columns; end with LIMIT 25 to 40 (up to LIMIT 200 when filtering only by entity and period).",
    )


class HybridEvidence(BaseModel):
    evidence: VerbatimSet
    table: TableOut


TabularMode = Literal["always", "routed", "fallback"]
TABLE_ROUTES = {  # keys are the fixed `TableRoute` labels (checked at build); only the descriptions train
    "tabular": "Compares, ranks, counts, filters or aggregates many entities at once (across companies, people or "
               "items), or asks what the tables contain.",
    "text": "About one entity (a single company, person or item): a lookup or calculation from its own document, "
            "even when it needs several figures or years.",
}  # fmt: skip


class TableRoute(BaseModel):
    label: Literal["tabular", "text"]


class _Gate(BaseModel):
    query: str
    relevant: bool  # some text window passed the relevance screen confidently


class _Screen(BaseModel):
    query: str
    evidence: VerbatimSet


class _Verdicts(BaseModel):
    query: str
    scores: list[ScoredItem]


def no_table(x: BaseModel) -> TableOut:
    """$0: the empty table of a text-only route (registered nowhere, so never citable)."""
    return empty_table()


def route_label(d: DecisionOut) -> TableRoute:
    """$0: the decided route; an uncertain decision (`needs_escalation`) routes `tabular`, so both run."""
    return TableRoute(label="tabular" if d.needs_escalation else d.choice)  # type: ignore[arg-type]


def screen_windows(x: _Screen) -> BatchIn:
    return BatchIn(items=[w.text for w in x.evidence.windows], context=x.query)


def confident(scores: Sequence[ScoredItem]) -> bool:
    """$0: some item is confidently `relevant` (an uncertain `relevant` still runs the SQL fallback)."""
    return any((d := s.scores["relevance"]).choice == "relevant" and not d.needs_escalation for s in scores)


def any_relevant(x: _Verdicts) -> _Gate:
    """$0: some window is confidently relevant (`confident`)."""
    return _Gate(query=x.query, relevant=confident(x.scores))


def schema_summary(catalog: str) -> str:
    """The catalog's table lines (name, rows, columns, description) without enum values."""
    return "\n".join(line.strip() for line in catalog.splitlines() if line.strip().startswith("table ")) or "(unknown)"


class _SQL(_Graph):
    def forward(self, x):
        return self.tabular(sql=self.planner(query=x.query).sql)


class _Decide(_Graph):
    def build(self) -> Self:  # every build (a loaded spec skips `_build`): a renamed key fails before any call
        keys, labels = set(self.decide.criteria), set(get_args(TableRoute.model_fields["label"].annotation))
        if keys != labels:
            msg = f"routing criteria keys {sorted(keys)} != route labels {sorted(labels)}; train only the descriptions"
            raise BuildError("port_mismatch", msg, path="decide")
        return super().build()

    def forward(self, x):
        return self.label(self.decide(x))


def table_gate(database: str, catalog: str | None, mode: TabularMode) -> Module:
    """`{query}` -> TableOut: SQLPlanner -> KnowledgeTabular always, behind an s1-decision Router (`routed`), or
    behind a Guard on the text screen (`fallback`); the skipped route (and a None `catalog`) returns `no_table` ($0)."""
    In = _Gate if mode == "fallback" else KnowledgeQuery
    skip = Fn(no_table, input=In, output=TableOut)
    if catalog is None:
        return skip
    sql = _SQL(In, TableOut, planner=SQLPlanner(context=catalog), tabular=KnowledgeTabular(database))
    if mode == "always":
        return sql
    if mode == "fallback":
        return Guard(lambda g: g.relevant, then=skip, otherwise=sql)
    decide = DecisionAgent(
        input=KnowledgeQuery, task="Choose how the query must be answered: from table rows, or from text passages.",
        criteria=TABLE_ROUTES, pinned_rules=(f"The database's tables: {schema_summary(catalog)}",),
    )  # fmt: skip
    label = Fn(route_label, input=DecisionOut, output=TableRoute)
    selector = _Decide(KnowledgeQuery, TableRoute, decide=decide, label=label)
    return Router(selector, {"tabular": sql, "text": skip})


class HybridTabularRetrieve(_Pattern):
    """Query-focused verbatim windows of the top hits [C#] beside SQLPlanner -> KnowledgeTabular rows [T#].

    `tabular_mode` gates the SQL branch (`table`), never the text one (the output type is identical):
    `always` runs it concurrently with the search; `routed` runs it only when an s1-decision router labels the
    query `tabular` (cross-entity aggregation / filtering / ranking / schema lookup) or is uncertain (`text` = 0
    SQLPlanner calls); `fallback` screens the text windows (1 s1-decision call) and runs it only when none is
    confidently relevant.
    """

    input, output = KnowledgeQuery, HybridEvidence

    def __init__(self, database: str, *, catalog: str = "", tabular_mode: TabularMode = "always") -> None:
        super().__init__()
        self.database, self.tabular_mode = database, tabular_mode
        self.search = KnowledgeRetrieve(database, top_k=8)
        if tabular_mode == "fallback":
            self.texts = Fn(screen_windows, input=_Screen, output=BatchIn)
            self.screen = DecisionBatchScorer()
            self.verdict = Fn(any_relevant, input=_Verdicts, output=_Gate)
        self.table = table_gate(database, catalog, tabular_mode)

    def forward(self, x):
        evidence = self.search(x)
        if self.tabular_mode == "fallback":  # static (constructor) choice: the traced graph has one shape
            scores = self.screen(self.texts(query=x.query, evidence=evidence))
            return {"evidence": evidence, "table": self.table(self.verdict(query=x.query, scores=scores.items))}
        return {"evidence": evidence, "table": self.table(x)}

    def _spec_attrs(self) -> dict[str, Any]:
        return {"database": self.database, "tabular_mode": self.tabular_mode}


# -- IterativeRetrieve: bounded multi-hop ------------------------------------------------------
class HopState(BaseModel):
    """`IterativeRetrieve` loop state: verbatim windows accumulate across hops, one per citation handle."""

    question: str
    next_query: str
    windows: list[FocusedVerbatimWindow] = []
    hops: list[str] = []  # the query searched on each hop
    screened: list[str] = []  # handles screened so far (all but those cut by the budget): never screened again
    sufficient: bool = False  # also set when the auditor re-proposes a searched query (nothing new to find)
    relevant: bool = False  # hop 1's screen had a `confident` hit: the SQL fallback gate (`tabular_mode="fallback"`)


class _Found(BaseModel):
    state: HopState
    hits: EvidenceSet


class _Read(BaseModel):
    state: HopState
    new: EvidenceSet  # this hop's screened hits
    read: VerbatimSet
    scores: list[ScoredItem]  # their screen verdicts


class _Merged(BaseModel):
    windows: list[FocusedVerbatimWindow]
    hops: list[str]
    screened: list[str]
    evidence: str  # the HopAuditor's compact view of `windows`
    spare: list[FocusedVerbatimWindow] = []  # read but over the hop's share: kept only if the loop stops here
    relevant: bool = False  # `HopState.relevant`


class _Audited(BaseModel):
    question: str
    merged: _Merged
    audit: HopAudit


_MAX_HOPS: ContextVar[int] = ContextVar("max_hops", default=1)  # the running `_HopLoop`'s max_iter
DIGEST_CHARS = 300  # excerpt per source document in the HopAuditor's evidence (the synthesizer gets the full windows)
_SENTENCE, _WORD = re.compile(r"(?<=[.!?])\s+"), re.compile(r"\w{4,}")
FACTS_MAX = 8  # extracted bridge facts per source document in that digest
_MONTH = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|"
          r"Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)")
_UPPER = "[" + "".join(c for c in map(chr, range(0x530)) if c.isupper()) + "]"  # Latin, Greek, Cyrillic capitals
_NAME = (rf"(?!(?:{_MONTH}|The|An?|In|On|At|By|Of|For|From|To|With|Born|After|Before|During|Since|Until|And|But)\b)"
         rf"{_UPPER}[\w'’-]{{1,40}}")  # one capitalized name word, never a month or a stopword
_FACT = re.compile(  # bounded quantifiers only: linear on long digit/hyphen runs
    rf"\b(?:\d{{1,2}} )?{_MONTH}\.?(?: \d{{1,2}},?)? \d{{4}}\b"  # dates
    r"|\b(?<![\d,.])\d[\d,.]{0,20}\s?(?:%|(?:percent|years?|months?|days?|km|miles?|m|ft|feet|kg|tons?|people|million|"
    r"billion)\b)"
    r"|\b(?:1\d|20)\d{2}\b"  # years
    rf"|(?<![\w'’-]){_NAME}(?: (?:(?:of|the|de|la|von|van|del|da) )?{_NAME}){{1,5}}"  # multi-word names
)


def bridge_facts(text: str, known: str = "") -> list[str]:
    """$0: distinct dates, numbers with units, years and multi-word names in `text` (first seen first) that `known`
    does not already contain; <= FACTS_MAX."""
    return [f for f in dict.fromkeys(m.group() for m in _FACT.finditer(text)) if f not in known][:FACTS_MAX]


def fresh_hits(x: _Found) -> EvidenceSet:
    """$0: this hop's hits minus handles screened on an earlier hop, so no hit is re-screened or re-read."""
    seen = set(x.state.screened)
    items = [e for e in x.hits.items if e.handle not in seen]
    return EvidenceSet(items=items, receipts=[e.receipt for e in items])


def _by_source(sc: ArtifactSidecar, windows: Sequence[FocusedVerbatimWindow]) -> dict[Any, list[FocusedVerbatimWindow]]:
    groups: dict[Any, list[FocusedVerbatimWindow]] = {}
    for w in windows:
        groups.setdefault(source_of(sc.get(w.alias)) or w.alias, []).append(w)
    return groups


def excerpt(text: str, focus: str) -> str:
    """$0: <= DIGEST_CHARS of `text`: its sentences sharing the most words with `focus` (kept in reading order, gaps
    marked "…"), else its head."""
    words, sents = set(_WORD.findall(focus.lower())), _SENTENCE.split(text)
    hits = {i: len(words & set(_WORD.findall(t.lower()))) for i, t in enumerate(sents)}
    keep, left = [], DIGEST_CHARS
    for i in sorted((i for i in hits if hits[i]), key=lambda i: -hits[i]):
        if len(sents[i]) + 3 <= left:
            keep.append(i)
            left -= len(sents[i]) + 3
    keep.sort()
    out = "".join(("" if j == 0 else " " if i == keep[j - 1] + 1 else " … ") + sents[i] for j, i in enumerate(keep))
    return out or (text if len(text) <= DIGEST_CHARS else text[: DIGEST_CHARS - 1] + "…")


def hop_digest(sc: ArtifactSidecar, windows: Sequence[FocusedVerbatimWindow], focus: str) -> str:
    """$0: one line per source document: its title + an `excerpt` of its windows on `focus` (the question and the
    searched queries) + the bridge facts of its windows the excerpt lacks."""
    lines = []
    for ws in _by_source(sc, windows).values():
        text = " ".join(w.text for w in ws)
        head = excerpt(text, focus)
        facts = bridge_facts(text, head)
        tail = f" | facts: {'; '.join(facts)}" if facts else ""
        lines.append(f"[{ws[0].alias}] {sc.get(ws[0].alias).title}: {head}{tail}")
    return "\n".join(lines)


def _fill(held: list[FocusedVerbatimWindow], new: list[FocusedVerbatimWindow], budget: int) -> list[FocusedVerbatimWindow]:
    """`held` + the `new` windows that fit `budget` chars in all (round-robin over source documents, read order)."""
    left, kept = budget - sum(len(w.text) for w in held), set()
    for turn in zip_longest(*_by_source(current_context().sidecar, new).values()):  # type: ignore[union-attr]
        for w in turn:
            if w is not None and len(w.text) <= left:
                kept.add(w.handle)
                left -= len(w.text)
    return [*held, *(w for w in new if w.handle in kept)]


def merge_read(x: _Read) -> _Merged:
    """$0: append the hop's windows not already held (by handle) while they fit hop i's cumulative share
    (i + 1) / max_hops of `TOTAL_CHARS` (unused share carries over). Rejected hits and kept windows count as screened;
    windows over the share do not (a later hop may re-read them) and wait in `spare` in case the loop stops here.
    Hop 1 sets `relevant` from its screen (`confident`); later hops keep it."""
    held = {w.handle for w in x.state.windows}
    new = [w for w in x.read.windows if w.handle not in held]
    windows = _fill(x.state.windows, new, (len(x.state.hops) + 1) * TOTAL_CHARS // _MAX_HOPS.get())
    kept = {w.handle for w in windows}
    spare = [w for w in new if w.handle not in kept]
    cut = {w.handle for w in spare}
    screened = list(dict.fromkeys([*x.state.screened, *(e.handle for e in x.new.items if e.handle not in cut),
                                   *(w.handle for w in new if w.handle in kept)]))  # fmt: skip
    hops = [*x.state.hops, x.state.next_query]
    digest = hop_digest(current_context().sidecar, windows, " ".join([x.state.question, *hops]))  # type: ignore[arg-type]
    relevant = x.state.relevant if x.state.hops else confident(x.scores)
    return _Merged(windows=windows, hops=hops, screened=screened, evidence=digest, spare=spare, relevant=relevant)


def next_hop(x: _Audited) -> HopState:
    """$0: the next loop state; a `next_query` already searched (case/whitespace-insensitive) stops the loop. A
    stopping hop keeps its `spare` windows within the whole `TOTAL_CHARS`."""
    m, a = x.merged, x.audit
    stop = a.sufficient or _norm(a.next_query) in {_norm(q) for q in m.hops}
    windows = _fill(m.windows, m.spare, TOTAL_CHARS) if stop else m.windows
    return HopState(question=x.question, next_query=a.next_query, windows=windows, hops=m.hops,
                    screened=m.screened, sufficient=stop, relevant=m.relevant)  # fmt: skip


class _Hop(_Graph):
    def forward(self, s):
        new = self.fresh(state=s, hits=self.search(query=s.next_query))
        scores = self.screen(items=new.receipts, context=s.next_query)
        read = self.read(self.approve(query=s.next_query, evidence=new.items, scores=scores.items))
        m = self.merge(state=s, new=new, read=read, scores=scores.items)
        audit = self.auditor(question=s.question, evidence=m.evidence, searched=m.hops)
        return self.advance(question=s.question, merged=m, audit=audit)


class _HopLoop(Loop):
    """`IterativeRetrieve.loop`: `max_iter` reads and writes the owner's `max_hops` (one source of truth)."""

    @property
    def max_iter(self) -> int:  # type: ignore[override]
        return next((o.max_hops for o in self._parents), self.__dict__.get("_max_iter", 1))

    @max_iter.setter
    def max_iter(self, v: int) -> None:
        self.__dict__["_max_iter"] = v
        for o in self._parents:
            o.max_hops = v

    async def _forward(self, x: Any, path: str) -> Any:
        token = _MAX_HOPS.set(self.max_iter)  # `merge_read` splits the budget over the hops that may run
        try:
            return await super()._forward(x, path)
        finally:
            _MAX_HOPS.reset(token)


class IterativeRetrieve(_Pattern):
    """Multi-hop Loop(search -> screen -> read new [C#] -> gap audit) + gated SQL rows [T#] (tabular databases).

    Loop[max_hops] until `HopAuditor` finds the evidence sufficient or re-proposes a searched query. Each hop searches
    `next_query` (hop 0: the question), drops hits an earlier hop rejected or kept, screens the rest for relevance to
    the hop's query and reads around the approved ones (<= `per_hop_keep`; none when none passes) with
    `KnowledgeExpand` (<= 3 source documents, bounded windows: bridge facts beyond the hit survive); new windows merge
    within the hop's budget share (`merge_read`). `HopAuditor` then judges the question against `hop_digest` and
    writes the next bridge-entity query (no reasoning effort). A loop exhausted before `sufficient` marks
    its frame `converged=False`. `evidence`: every window, in hop order. `table`: with `tabular` (the database's
    catalog), the question's rows gated by `tabular_mode` (`table_gate`): `fallback` (default) runs SQLPlanner only
    when hop 1's screen has no `confident` hit (`HopState.relevant`, $0); it reads the final loop state (a Loop body
    cannot emit mid-loop), so that SQL starts after the hops (latency traded for the gate), while `routed` / `always`
    run concurrently with them. A spec without `tabular_mode` (pre-Wave 7) infers it from `table`. Without
    `tabular`, the empty table ($0), so the port is the same on every database. Knobs: `max_hops` (here;
    `loop.max_iter` reads and writes it), `loop.body.search.top_k`, `loop.body.approve.keep_k`,
    `loop.body.read.{per_doc,max_docs,window_chars}`, `loop.body.auditor` task/rules.
    """

    input, output = KnowledgeQuery, HybridEvidence
    max_hops = hyper(3, (1, 2, 3, 4))

    def __init__(
        self,
        database: str,
        *,
        max_hops: int = 3,
        top_k: int = 8,
        per_hop_keep: int = 4,
        tabular: str | None = None,
        tabular_mode: TabularMode = "fallback",
    ) -> None:
        super().__init__(max_hops=max_hops)
        self.database, self.tabular_mode = database, tabular_mode
        hop = _Hop(
            HopState, HopState,
            search=KnowledgeSearch(database, top_k=top_k),
            fresh=Fn(fresh_hits, input=_Found, output=EvidenceSet),
            screen=DecisionBatchScorer(),
            approve=_ApproveRelevant(keep_k=per_hop_keep),
            read=KnowledgeExpand(database, per_doc=6, max_docs=3, window_chars=2400),
            merge=Fn(merge_read, input=_Read, output=_Merged),
            auditor=HopAuditor(),
            advance=Fn(next_hop, input=_Audited, output=HopState),
        )  # fmt: skip
        self.loop = _HopLoop(hop, until=lambda s: s.sufficient, max_iter=max_hops)
        self.evidence = Select(HopState, VerbatimSet, windows="windows")
        self.table = table_gate(database, tabular, tabular_mode)

    def forward(self, x):
        s = self.loop(question=x.query, next_query=x.query)
        if self.tabular_mode == "fallback":  # static (constructor) choice: the traced graph has one shape
            return {"evidence": self.evidence(s), "table": self.table(query=x.query, relevant=s.relevant)}
        return {"evidence": self.evidence(s), "table": self.table(x)}

    def _spec_attrs(self) -> dict[str, Any]:
        return {"database": self.database, "tabular_mode": self.tabular_mode}

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        # pre-Wave 7 specs have no `tabular_mode`: a Router table was `routed`, the text-only empty table `always`
        mode = node.attrs.get("tabular_mode") or ("routed" if isinstance(children["table"], Router) else "always")
        m = cls(**{**node.attrs, "tabular_mode": mode})
        for n, c in children.items():
            setattr(m, n, c)
        return m
