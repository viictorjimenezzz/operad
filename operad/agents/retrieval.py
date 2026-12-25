"""Retrieval macro-archetypes (`SearchScreenRead`, `HybridTabularRetrieve`, `IterativeRetrieve`): traced `_Pattern`
graphs over Knowledge nodes, s1-decision screens and $0 `Fn` transforms, 1:1 in `to_spec()` and traces."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from itertools import zip_longest
from operator import attrgetter
from typing import Any, Literal, Self, get_args

from pydantic import BaseModel, Field

from operad.agents.leaves import (
    BatchIn, DecisionAgent, DecisionBatchScorer, DecisionOut, HopAudit, HopAuditor, MultiHopAudit, MultiHopAuditor,
    ScoredItem,
)  # fmt: skip
from operad.agents.patterns import _Graph, _Pattern
from operad.core.agent import Agent
from operad.core.build import _require
from operad.core.config import Configuration
from operad.core.module import Module
from operad.core.operators import Fn, Guard, Loop, Map, MapIn, MapOut, Router, Select
from operad.core.parameters import hyper
from operad.platform.knowledge import (
    Evidence, EvidenceSet, KnowledgeExpand, KnowledgeQuery, KnowledgeRead, KnowledgeRetrieve, KnowledgeSearch,
    KnowledgeTabular, ReadRequest, TOTAL_CHARS, TableOut, VerbatimSet, empty_table, rrf_fuse, source_of,
)  # fmt: skip
from operad.platform.sidecar import ArtifactSidecar, FocusedVerbatimWindow
from operad.runtime.context import current_context
from operad.runtime.fanout import grace

__all__ = [
    "DecomposedQueries", "HopState", "HybridTabularRetrieve", "IterativeRetrieve", "MechanismQueries",
    "ParallelHopState", "ParallelMultiHopRetrieve", "QueryPlanner", "QuestionDecomposer", "SQLPlanner",
    "SCREEN_AXES", "SearchScreenRead", "rrf_fuse",
]  # fmt: skip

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
    x: Screened, keep_k: int = 8, docs: Mapping[str, Any] | None = None, min_docs: int = 1, fallback: bool = True,
    axis: str | None = None, min_keep: int = 0,
) -> ReadRequest:  # fmt: skip
    """$0: relevant aliases, most probable first (<= keep_k; the top 2 when none passes, if `fallback`; the best rest
    backfill up to `min_keep`).

    Hits rank on the `axis` verdict's `relevant` p (default `transferable_mechanism` when screened, else `relevance`);
    `authority_or_exception` exceptions rank ahead and a borderline one (p >= 0.3) is kept. With `docs` (alias ->
    source document), documents rank by summed hit score: one reaching `DOC_EVIDENCE` keeps all its hits, fewer than
    `min_docs` passing documents pad with next documents' best hit (p >= `PAD_P`), and kept aliases interleave documents.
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
    keep += sorted((s for s in x.scores if s not in keep), key=score, reverse=True)[: max(0, min_keep - len(keep))]
    if docs is not None:  # round-robin over documents: stable sort on each hit's rank within its document
        seen: Counter[Any] = Counter()
        within = {}
        for s in keep:
            within[s.index], seen[doc(s)] = seen[doc(s)], seen[doc(s)] + 1
        keep.sort(key=lambda s: within[s.index])
    return ReadRequest(aliases=[x.evidence[s.index].alias for s in keep[:keep_k]], focus=x.query)


class _Approve(Module):
    """$0 `approve`; without `fallback`, a screen nothing passes reads only the `min_keep` best hits (none at 0)."""

    input, output = Screened, ReadRequest
    keep_k = hyper(8, (4, 8, 12, 16))
    _spec_fields = ("primary_axis", "min_keep", "fallback")

    def __init__(self, *, primary_axis: str | None = None, min_keep: int = 0, fallback: bool = True, **hypers: Any) -> None:
        super().__init__(**hypers)
        self.primary_axis, self.min_keep, self.fallback = primary_axis, min_keep, fallback

    async def forward(self, x: Screened) -> ReadRequest:
        return approve(x, self.keep_k, fallback=self.fallback, axis=self.primary_axis, min_keep=self.min_keep)


class _ApproveDocuments(_Approve):
    """`_Approve` by source document (`approve(docs=...)`, from the run's sidecar), padded to >= `min_docs`."""

    min_docs = hyper(1, (1, 2, 3))

    async def forward(self, x: Screened) -> ReadRequest:
        ctx = current_context()  # no run sidecar: plain per-hit `approve`
        docs = None if ctx is None else {e.alias: source_of(ctx.sidecar.get(e.alias)) for e in x.evidence}
        return approve(x, self.keep_k, docs, self.min_docs, axis=self.primary_axis, min_keep=self.min_keep)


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


class QueryPlanner(Agent):
    """Question -> 1 lexical + 1 conceptual query; `reasoning=True`: 2-3 mechanism queries + 1 lexical one."""

    input, output = KnowledgeQuery, Queries
    role = "You write search queries for a private document collection."
    task = ("Write one lexical query of the question's key terms, then one query that finds the same evidence in "
            "the documents' likely wording: synonym, formal, policy or procedural terms.")
    pinned_rules = ("Never answer the question; each query is a short, keyword-rich phrase.",)
    config = Configuration(model="fast")
    _spec_fields = ("reasoning",)

    def __init__(self, *, reasoning: bool = False, **kw: Any) -> None:
        self.reasoning = reasoning
        if reasoning:  # `config`: the reasoning planner's (trainable) default
            kw = {"output": MechanismQueries, "task": MECHANISM_TASK,
                  "config": Configuration(model="luna", reasoning_effort="low"), **kw}
        super().__init__(**kw)


class Expansion(BaseModel):
    query: str
    lexical: str
    conceptual: str = ""
    mechanisms: list[str] = []
    searched: str = ""  # already searched (beside the planner): never re-issued


MECHANISMS = 3  # mechanism queries searched per question (reasoning goals)


def _norm(q: str) -> str:
    return " ".join(q.lower().split())


def fan_out(x: Expansion) -> dict[str, Any]:
    """$0: the question + the planner's queries (<= MECHANISMS mechanism ones first), deduped, minus `searched`."""
    qs: dict[str, str] = {}
    for q in (*x.mechanisms[:MECHANISMS], x.lexical) if x.mechanisms else (x.query, x.lexical, x.conceptual):
        if q.strip():
            qs.setdefault(_norm(q), q.strip())
    qs.pop(_norm(x.searched), None)
    return {"items": [{"query": q} for q in qs.values()]}


def as_items(x: KnowledgeQuery) -> dict[str, Any]:
    """$0: the stripped question as a one-item `Map` input (searched beside the planner); a blank one: none."""
    return {"items": [{"query": q}] if (q := x.query.strip()) else []}


class _Hits(MapOut[EvidenceSet]):
    base: list[EvidenceSet] = []  # the question's own hits (searched beside the planner): fused first


class _Fuse(Module):
    """$0: the per-query hit lists (`base` first) `rrf_fuse`d by handle, cut to the top `screen_k`."""

    input, output = _Hits, EvidenceSet
    screen_k = hyper(16, (8, 12, 16, 24, 32))

    async def forward(self, m: _Hits) -> EvidenceSet:
        items = rrf_fuse([s.items for s in (*m.base, *m.items)], key=attrgetter("handle"))[: self.screen_k]
        return EvidenceSet(items=items, receipts=[e.receipt for e in items])


class SearchScreenRead(_Pattern):
    """top_k Tier-1 receipts -> one s1-decision screen (relevance [+ authority_or_exception]) -> keep_k focused windows.
    Flags, knob paths and `straggler_grace_s`: `operad/README.md` section 8."""

    input, output = KnowledgeQuery, VerbatimSet
    _spec_fields = ("database", "exceptions", "expand", "deep", "reasoning", "straggler_grace_s")

    def __init__(
        self, database: str, *, top_k: int = 16, keep_k: int = 8, exceptions: bool = False, expand: bool = False,
        deep: bool = False, reasoning: bool = False, source: tuple[str, str] | None = None,
        kinds: tuple[str, ...] | None = None, primary_axis: str | None = None, straggler_grace_s: float | None = None,
        per_source: int | None = None, min_keep: int = 0,
    ) -> None:  # fmt: skip
        super().__init__()
        expand = expand or reasoning
        self.database, self.exceptions, self.expand, self.deep = database, exceptions, expand, deep
        self.reasoning, self.straggler_grace_s = reasoning, straggler_grace_s
        search = KnowledgeSearch(database, top_k=top_k, source=source, kinds=kinds, per_source=per_source,
                                 fail_soft=True)  # a failed search degrades the evidence, never aborts the run
        if expand:
            self.planner = QueryPlanner(reasoning=reasoning)
            if not reasoning:
                self.solo = Fn(as_items, input=KnowledgeQuery, output=MapIn[KnowledgeQuery])
            self.fanout = Fn(fan_out, input=Expansion, output=MapIn[KnowledgeQuery])
            self.merge = _Fuse()
        self.search = Map(search) if expand else search
        axes = ("transferable_mechanism" if reasoning else "relevance", *("authority_or_exception",) * exceptions)
        self.screen = DecisionBatchScorer(axes={a: SCREEN_AXES[a] for a in axes})
        self.approve = (_ApproveDocuments if deep else _Approve)(keep_k=keep_k, primary_axis=primary_axis, min_keep=min_keep)
        self.read = KnowledgeExpand(database, grace_s=straggler_grace_s, fail_soft=True) if deep else KnowledgeRead(database)

    def build(self) -> Self:  # every build (a loaded spec skips `_build`): a trained-away axis fails before any call
        a, axes = self.approve, self.screen.axes
        _require(a.primary_axis is None or a.primary_axis in axes,
                 f"primary_axis {a.primary_axis!r} is not a screened axis {sorted(axes)}", "approve", "invalid_spec")
        if self.expand:  # `merge` exists only when expanding
            _require(self.merge.screen_k >= a.keep_k, f"merge.screen_k {self.merge.screen_k} < approve.keep_k {a.keep_k}: "
                     "approve keeps <= screen_k", "merge", "invalid_spec")
        _require(a.min_keep <= a.keep_k, f"approve.min_keep {a.min_keep} > approve.keep_k {a.keep_k}", "approve",
                 "invalid_spec")
        return super().build()

    async def _forward(self, x: Any, path: str) -> Any:
        with grace(self.straggler_grace_s):  # every search of this run is one fan-out
            return await super()._forward(x, path)

    def forward(self, x):
        if self.expand:  # static (constructor) choice: the traced graph has one shape
            base = {} if self.reasoning else {"base": self.search(self.solo(x)).items}  # concurrent with the planner
            q = self.planner(x)
            plan = {"mechanisms": q.mechanisms} if self.reasoning else {"conceptual": q.conceptual, "searched": x.query}
            hits = self.merge(items=self.search(self.fanout(query=x.query, lexical=q.lexical, **plan)).items, **base)
        else:
            hits = self.search(x)
        scores = self.screen(items=hits.receipts, context=x.query)
        return self.read(self.approve(query=x.query, evidence=hits.items, scores=scores.items))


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
    return _Gate(query=x.query, relevant=confident(x.scores))


class _SQL(_Graph):
    def forward(self, x):
        return self.tabular(sql=self.planner(query=x.query).sql)


class _Decide(_Graph):
    def build(self) -> Self:  # every build (a loaded spec skips `_build`): a renamed key fails before any call
        keys, labels = set(self.decide.criteria), set(get_args(TableRoute.model_fields["label"].annotation))
        _require(keys == labels, f"routing criteria keys {sorted(keys)} != route labels {sorted(labels)}; train only the "
                 "descriptions", "decide")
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
    tables = "\n".join(line.strip() for line in catalog.splitlines() if line.strip().startswith("table ")) or "(unknown)"
    decide = DecisionAgent(
        input=KnowledgeQuery, task="Choose how the query must be answered: from table rows, or from text passages.",
        criteria=TABLE_ROUTES, pinned_rules=(f"The database's tables: {tables}",),
    )  # fmt: skip
    label = Fn(route_label, input=DecisionOut, output=TableRoute)
    selector = _Decide(KnowledgeQuery, TableRoute, decide=decide, label=label)
    return Router(selector, {"tabular": sql, "text": skip})


class HybridTabularRetrieve(_Pattern):
    """Query-focused verbatim windows of the top hits [C#] beside SQLPlanner -> KnowledgeTabular rows [T#].
    `tabular_mode` gates the SQL branch only (`table_gate`; `operad/README.md` section 8)."""

    input, output = KnowledgeQuery, HybridEvidence
    _spec_fields = ("database", "tabular_mode")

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
    evidence: str  # the HopAuditor's compact view of `windows` ("" on the final hop: never audited)
    spare: list[FocusedVerbatimWindow] = []  # read but over the hop's share: kept only if the loop stops here
    relevant: bool = False  # `HopState.relevant`
    final: bool = False  # the loop's last hop (`max_hops`): it exits regardless, so the auditor is skipped


class _Hopped(BaseModel):
    question: str
    merged: _Merged


class _Audited(_Hopped):
    audit: HopAudit


_MAX_HOPS: ContextVar[int] = ContextVar("max_hops", default=1)  # the running `_HopLoop`'s max_iter
DIGEST_CHARS = 300  # excerpt per source document in the HopAuditor's evidence (the synthesizer gets the full windows)
_DIGEST_CHARS: ContextVar[int] = ContextVar("digest_chars", default=DIGEST_CHARS)
_INCLUDE_ALIAS: ContextVar[bool] = ContextVar("include_alias", default=False)
PARALLEL_QUERIES_MAX = 3  # max parallel queries decomposed / issued per hop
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
    """$0: <= FACTS_MAX distinct dates, numbers with units, years and multi-word names of `text` not in `known`."""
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


def excerpt(text: str, focus: str, max_chars: int | None = None) -> str:
    """$0: <= `max_chars` (default `DIGEST_CHARS`) of `text`: its sentences sharing the most words with `focus`
    (kept in reading order, gaps marked "…"), else its head."""
    limit = DIGEST_CHARS if max_chars is None else max_chars
    words, sents = set(_WORD.findall(focus.lower())), _SENTENCE.split(text)
    hits = {i: len(words & set(_WORD.findall(t.lower()))) for i, t in enumerate(sents)}
    keep, left = [], limit
    for i in sorted((i for i in hits if hits[i]), key=lambda i: -hits[i]):
        if len(sents[i]) + 3 <= left:
            keep.append(i)
            left -= len(sents[i]) + 3
    keep.sort()
    out = "".join(("" if j == 0 else " " if i == keep[j - 1] + 1 else " … ") + sents[i] for j, i in enumerate(keep))
    return out or (text if len(text) <= limit else text[: limit - 1] + "…")


def hop_digest(
    sc: ArtifactSidecar, windows: Sequence[FocusedVerbatimWindow], focus: str, *,
    digest_chars: int | None = None, include_alias: bool | None = None,
) -> str:
    """$0: one line per source document: its title (optionally prefixed with `[C#]`), an `excerpt` of its windows,
    and the bridge facts it lacks."""
    limit = _DIGEST_CHARS.get() if digest_chars is None else digest_chars
    with_alias = _INCLUDE_ALIAS.get() if include_alias is None else include_alias
    lines = []
    for ws in _by_source(sc, windows).values():
        text = " ".join(w.text for w in ws)
        head = excerpt(text, focus, limit)
        facts = bridge_facts(text, head)
        tail = f" | facts: {'; '.join(facts)}" if facts else ""
        alias_prefix = f"[{ws[0].alias}] " if with_alias else ""
        lines.append(f"{alias_prefix}{sc.get(ws[0].alias).title}: {head}{tail}")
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
    """$0: append the hop's new windows (by handle) within hop i's cumulative share (i + 1) / max_hops of `TOTAL_CHARS`
    (the rest: unscreened `spare`); hop 1 sets `relevant`, the final hop skips the digest (see the `_Merged` fields)."""
    held = {w.handle for w in x.state.windows}
    new = [w for w in x.read.windows if w.handle not in held]
    windows = _fill(x.state.windows, new, (len(x.state.hops) + 1) * TOTAL_CHARS // _MAX_HOPS.get())
    kept = {w.handle for w in windows}
    spare = [w for w in new if w.handle not in kept]
    cut = {w.handle for w in spare}
    screened = list(dict.fromkeys([*x.state.screened, *(e.handle for e in x.new.items if e.handle not in cut),
                                   *(w.handle for w in new if w.handle in kept)]))  # fmt: skip
    hops = [*x.state.hops, x.state.next_query]
    final = len(hops) >= _MAX_HOPS.get()
    focus = " ".join([x.state.question, *hops])
    digest = "" if final else hop_digest(current_context().sidecar, windows, focus)  # type: ignore[arg-type]
    relevant = x.state.relevant if x.state.hops else confident(x.scores)
    return _Merged(windows=windows, hops=hops, screened=screened, evidence=digest, spare=spare, relevant=relevant,
                   final=final)


def next_hop(x: _Audited) -> HopState:
    """$0: the next loop state; a `next_query` already searched (case/whitespace-insensitive) stops the loop. A
    stopping hop keeps its `spare` windows within the whole `TOTAL_CHARS`."""
    m, a = x.merged, x.audit
    stop = a.sufficient or _norm(a.next_query) in {_norm(q) for q in m.hops}
    windows = _fill(m.windows, m.spare, TOTAL_CHARS) if stop else m.windows
    return HopState(question=x.question, next_query=a.next_query, windows=windows, hops=m.hops,
                    screened=m.screened, sufficient=stop, relevant=m.relevant)  # fmt: skip


def last_hop(x: _Hopped) -> HopState:
    """$0: the final hop's state, unaudited (the loop exits regardless): never `sufficient`, keeps its `spare`."""
    m = x.merged
    return HopState(question=x.question, next_query="", windows=_fill(m.windows, m.spare, TOTAL_CHARS), hops=m.hops,
                    screened=m.screened, relevant=m.relevant)  # fmt: skip


class _Audit(_Graph):
    def forward(self, h):
        audit = self.auditor(question=h.question, evidence=h.merged.evidence, searched=h.merged.hops)
        return self.advance(question=h.question, merged=h.merged, audit=audit)


class _Hop(_Graph):
    def forward(self, s):
        new = self.fresh(state=s, hits=self.search(query=s.next_query))
        scores = self.screen(items=new.receipts, context=s.next_query)
        read = self.read(self.approve(query=s.next_query, evidence=new.items, scores=scores.items))
        return self.audit(question=s.question, merged=self.merge(state=s, new=new, read=read, scores=scores.items))


class DecomposedQueries(BaseModel):
    queries: list[str] = Field(description="1-3 crisp, independent entity/fact search queries for hop 1.")


class QuestionDecomposer(Agent):
    """Hop-1 decomposer: splits a multi-hop question into 1-3 crisp parallel entity/fact queries."""

    input, output = KnowledgeQuery, DecomposedQueries
    role = "You decompose a multi-hop question into parallel search queries for a private document collection."
    task = ("Write 1 to 3 crisp, independent search queries targeting the distinct entities, events, or facts in "
            "the question so they can be retrieved concurrently on hop 1.")
    pinned_rules = ("Never answer the question; emit 1 to 3 short, keyword-rich queries.",)
    config = Configuration(model="fast")


class ParallelHopState(BaseModel):
    """Parallel multi-hop loop state: 1-3 `next_queries` per hop + optional `expand_aliases` for selective expand."""

    question: str
    next_queries: list[str] = []
    focus: str = ""
    windows: list[FocusedVerbatimWindow] = []
    hops: list[str] = []
    hop_index: int = 0
    screened: list[str] = []
    expand_aliases: list[str] = []
    sufficient: bool = False
    relevant: bool = False


class _SeedIn(BaseModel):
    question: str
    queries: list[str] = []


class _ParallelFound(BaseModel):
    state: ParallelHopState
    hits: MapOut[EvidenceSet]


class _ParallelRead(BaseModel):
    state: ParallelHopState
    new: EvidenceSet
    read: VerbatimSet
    scores: list[ScoredItem]


class _ParallelMerged(BaseModel):
    windows: list[FocusedVerbatimWindow]
    hops: list[str]
    hop_index: int
    screened: list[str]
    expand_aliases: list[str] = []
    evidence: str
    spare: list[FocusedVerbatimWindow] = []
    relevant: bool = False
    final: bool = False


class _ParallelHopped(BaseModel):
    question: str
    merged: _ParallelMerged


class _ParallelAudited(_ParallelHopped):
    audit: MultiHopAudit


class _ExpandMergeIn(BaseModel):
    state: ParallelHopState
    expanded: VerbatimSet


def _dedup_queries(queries: Sequence[str], seen: set[str] = frozenset()) -> list[str]:  # type: ignore[assignment]
    out: list[str] = []
    used = set(seen)
    for q in queries:
        stripped = q.strip()
        if stripped and (norm := _norm(stripped)) not in used:
            used.add(norm)
            out.append(stripped)
            if len(out) >= PARALLEL_QUERIES_MAX:
                break
    return out


def seed_parallel_state(x: _SeedIn) -> ParallelHopState:
    """$0: normalize decomposed queries (1-3 distinct, fallback to `[question]`) into initial `ParallelHopState`."""
    qs = _dedup_queries(x.queries) or ([x.question.strip()] if x.question.strip() else [x.question])
    return ParallelHopState(question=x.question, next_queries=qs, focus=" | ".join(qs))


def parallel_hop_queries(s: ParallelHopState) -> dict[str, Any]:
    """$0: `ParallelHopState.next_queries` -> `MapIn[KnowledgeQuery]`."""
    return {"items": [{"query": q} for q in s.next_queries[:PARALLEL_QUERIES_MAX] if q.strip()]}


def fresh_parallel_hits(x: _ParallelFound) -> EvidenceSet:
    """$0: RRF-fuse this hop's parallel query results by handle, minus handles already screened on earlier hops."""
    seen = set(x.state.screened)
    fused = rrf_fuse([s.items for s in x.hits.items], key=attrgetter("handle"))
    items = [e for e in fused if e.handle not in seen]
    return EvidenceSet(items=items, receipts=[e.receipt for e in items])


def merge_parallel_read(x: _ParallelRead) -> _ParallelMerged:
    """$0: merge this hop's windows within its cumulative budget share and render the digest for `MultiHopAuditor`."""
    held = {w.handle for w in x.state.windows}
    new = [w for w in x.read.windows if w.handle not in held]
    hop_num = x.state.hop_index + 1
    windows = _fill(x.state.windows, new, hop_num * TOTAL_CHARS // _MAX_HOPS.get())
    kept = {w.handle for w in windows}
    spare = [w for w in new if w.handle not in kept]
    cut = {w.handle for w in spare}
    screened = list(dict.fromkeys([*x.state.screened, *(e.handle for e in x.new.items if e.handle not in cut),
                                   *(w.handle for w in new if w.handle in kept)]))  # fmt: skip
    hops = list(dict.fromkeys([*x.state.hops, *x.state.next_queries]))
    final = hop_num >= _MAX_HOPS.get()
    focus = " ".join([x.state.question, *hops])
    digest = "" if final else hop_digest(current_context().sidecar, windows, focus)  # type: ignore[arg-type]
    relevant = x.state.relevant if x.state.hop_index else confident(x.scores)
    return _ParallelMerged(windows=windows, hops=hops, hop_index=hop_num, screened=screened,
                           expand_aliases=list(x.state.expand_aliases), evidence=digest, spare=spare,
                           relevant=relevant, final=final)  # fmt: skip


def next_parallel_hop(x: _ParallelAudited) -> ParallelHopState:
    """$0: advance `ParallelHopState`; stops when sufficient or all proposed `next_queries` were already searched."""
    m, a = x.merged, x.audit
    searched = {_norm(q) for q in m.hops}
    fresh_qs = _dedup_queries(a.next_queries, searched)
    stop = a.sufficient or not fresh_qs
    windows = _fill(m.windows, m.spare, TOTAL_CHARS) if stop else m.windows
    ctx = current_context()
    flagged = [al.strip("[]") for al in a.expand_aliases if al.strip("[]")]
    if ctx is not None:
        flagged = [al for al in flagged if ctx.sidecar.is_bound(al)]
    expand_aliases = list(dict.fromkeys([*m.expand_aliases, *flagged]))
    return ParallelHopState(
        question=x.question, next_queries=fresh_qs, focus=" | ".join(fresh_qs), windows=windows,
        hops=m.hops, hop_index=m.hop_index, screened=m.screened, expand_aliases=expand_aliases,
        sufficient=stop, relevant=m.relevant,
    )


def last_parallel_hop(x: _ParallelHopped) -> ParallelHopState:
    """$0: final parallel hop state, unaudited (keeps `spare` within `TOTAL_CHARS`)."""
    m = x.merged
    return ParallelHopState(
        question=x.question, next_queries=[], focus="", windows=_fill(m.windows, m.spare, TOTAL_CHARS),
        hops=m.hops, hop_index=m.hop_index, screened=m.screened, expand_aliases=m.expand_aliases,
        relevant=m.relevant,
    )


def selective_expand_request(s: ParallelHopState) -> ReadRequest:
    """$0: build one `ReadRequest` for the aliases flagged by `MultiHopAuditor`."""
    return ReadRequest(aliases=s.expand_aliases, focus=s.question)


def merge_selective_expanded(x: _ExpandMergeIn) -> VerbatimSet:
    """$0: replace/augment snippets with selectively expanded windows (within `TOTAL_CHARS`)."""
    by_handle = {w.handle: w for w in x.expanded.windows}
    merged = [by_handle.pop(w.handle, w) for w in x.state.windows]
    return VerbatimSet(windows=_fill(merged, list(by_handle.values()), TOTAL_CHARS))


class _ParallelAudit(_Graph):
    def forward(self, h):
        audit = self.auditor(question=h.question, evidence=h.merged.evidence, searched=h.merged.hops)
        return self.advance(question=h.question, merged=h.merged, audit=audit)


class _ParallelHop(_Graph):
    def forward(self, s):
        hits = self.search(self.fanout(s))
        new = self.fresh(state=s, hits=hits)
        scores = self.screen(items=new.receipts, context=s.focus)
        read = self.read(self.approve(query=s.focus, evidence=new.items, scores=scores.items))
        return self.audit(question=s.question, merged=self.merge(state=s, new=new, read=read, scores=scores.items))


class _SelectiveExpand(_Graph):
    def forward(self, s):
        return self.merge(state=s, expanded=self.read(self.req(s)))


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
        owner = next(iter(self._parents), None)
        d_chars = getattr(owner, "digest_chars", DIGEST_CHARS) if owner is not None else DIGEST_CHARS
        inc_alias = bool(getattr(owner, "selective_expand", False)) if owner is not None else False
        tok_h = _MAX_HOPS.set(self.max_iter)  # `merge_read` splits the budget over the hops that may run
        tok_d = _DIGEST_CHARS.set(d_chars)
        tok_a = _INCLUDE_ALIAS.set(inc_alias)
        try:
            return await super()._forward(x, path)
        finally:
            _INCLUDE_ALIAS.reset(tok_a)
            _DIGEST_CHARS.reset(tok_d)
            _MAX_HOPS.reset(tok_h)


class IterativeRetrieve(_Pattern):
    """Multi-hop Loop(search -> screen -> read new [C#] -> gap audit) + gated SQL rows [T#] (tabular databases).
    Opt-in `parallel_queries`, `snippet_first`, `digest_chars` and `selective_expand` upgrade hops to concurrent
    query decomposition, $0 snippet-first reads with richer auditor digests, and one final selective expansion.
    Defaults preserve existing specs & cassette digests."""

    input, output = KnowledgeQuery, HybridEvidence
    max_hops = hyper(3, (1, 2, 3, 4))
    _spec_fields = ("database", "tabular_mode")

    def __init__(
        self, database: str, *, max_hops: int = 3, top_k: int = 8, per_hop_keep: int = 4, tabular: str | None = None,
        tabular_mode: TabularMode = "fallback", straggler_grace_s: float | None = None, dual_search: bool = False,
        per_source: int | None = None, parallel_queries: bool = False, snippet_first: bool = False,
        digest_chars: int | None = None, selective_expand: bool = False,
    ) -> None:  # fmt: skip
        super().__init__(max_hops=max_hops)
        self.database, self.tabular_mode = database, tabular_mode
        self.parallel_queries, self.snippet_first, self.selective_expand = parallel_queries, snippet_first, selective_expand
        self.digest_chars = digest_chars if digest_chars is not None else (1200 if snippet_first else DIGEST_CHARS)
        search_leaf = KnowledgeSearch(database, top_k=top_k, dual_search=dual_search, per_source=per_source, fail_soft=True)
        read_node: Module = (
            KnowledgeRead(database) if snippet_first
            else KnowledgeExpand(database, per_doc=6, max_docs=3, window_chars=2400, grace_s=straggler_grace_s, fail_soft=True)
        )
        if parallel_queries or selective_expand:
            if parallel_queries:
                self.decompose = QuestionDecomposer()
            self.seed = Fn(seed_parallel_state, input=_SeedIn, output=ParallelHopState)
            hop: Module = _ParallelHop(
                ParallelHopState, ParallelHopState,
                fanout=Fn(parallel_hop_queries, input=ParallelHopState, output=MapIn[KnowledgeQuery]),
                search=Map(search_leaf),
                fresh=Fn(fresh_parallel_hits, input=_ParallelFound, output=EvidenceSet),
                screen=DecisionBatchScorer(),
                approve=_Approve(keep_k=per_hop_keep, fallback=False),
                read=read_node,
                merge=Fn(merge_parallel_read, input=_ParallelRead, output=_ParallelMerged),
                audit=Guard(lambda h: h.merged.final, then=Fn(last_parallel_hop, input=_ParallelHopped, output=ParallelHopState),
                            otherwise=_ParallelAudit(_ParallelHopped, ParallelHopState, auditor=MultiHopAuditor(),
                                                     advance=Fn(next_parallel_hop, input=_ParallelAudited, output=ParallelHopState))),
            )  # fmt: skip
            self.loop = _HopLoop(hop, until=lambda s: s.sufficient, max_iter=max_hops)
            if selective_expand:
                deep_read = KnowledgeExpand(database, per_doc=6, max_docs=2, window_chars=2400,
                                            grace_s=straggler_grace_s, fail_soft=True)
                self.evidence: Module = Guard(
                    lambda s: s.expand_aliases,
                    then=_SelectiveExpand(
                        ParallelHopState, VerbatimSet,
                        req=Fn(selective_expand_request, input=ParallelHopState, output=ReadRequest),
                        read=deep_read,
                        merge=Fn(merge_selective_expanded, input=_ExpandMergeIn, output=VerbatimSet),
                    ),
                    otherwise=Select(ParallelHopState, VerbatimSet, windows="windows"),
                )
            else:
                self.evidence = Select(ParallelHopState, VerbatimSet, windows="windows")
        else:
            hop = _Hop(
                HopState, HopState,
                search=search_leaf,
                fresh=Fn(fresh_hits, input=_Found, output=EvidenceSet),
                screen=DecisionBatchScorer(),
                approve=_Approve(keep_k=per_hop_keep, fallback=False),
                read=read_node,  # a failed hop keeps the evidence already read
                merge=Fn(merge_read, input=_Read, output=_Merged),
                audit=Guard(lambda h: h.merged.final, then=Fn(last_hop, input=_Hopped, output=HopState),
                            otherwise=_Audit(_Hopped, HopState, auditor=HopAuditor(),
                                             advance=Fn(next_hop, input=_Audited, output=HopState))),
            )  # fmt: skip
            self.loop = _HopLoop(hop, until=lambda s: s.sufficient, max_iter=max_hops)
            self.evidence = Select(HopState, VerbatimSet, windows="windows")
        self.table = table_gate(database, tabular, tabular_mode)

    def _spec_attrs(self) -> dict[str, Any]:
        attrs = super()._spec_attrs()
        for k in ("parallel_queries", "snippet_first", "selective_expand"):
            if getattr(self, k, False):
                attrs[k] = True
        if getattr(self, "digest_chars", DIGEST_CHARS) != DIGEST_CHARS:
            attrs["digest_chars"] = self.digest_chars
        return attrs

    def forward(self, x):
        if self.parallel_queries:
            s = self.loop(self.seed(question=x.query, queries=self.decompose(x).queries))
        elif self.selective_expand:
            s = self.loop(self.seed(question=x.query))
        else:
            s = self.loop(question=x.query, next_query=x.query)
        if self.tabular_mode == "fallback":  # static (constructor) choice: the traced graph has one shape
            return {"evidence": self.evidence(s), "table": self.table(query=x.query, relevant=s.relevant)}
        return {"evidence": self.evidence(s), "table": self.table(x)}


class ParallelMultiHopRetrieve(IterativeRetrieve):
    """`IterativeRetrieve` preset: parallel Hop-1 query decomposition, $0 snippet-first reads (1200-char digests),
    multi-query `MultiHopAuditor`, and one final selective `KnowledgeExpand(max_docs=2)` only for flagged docs."""

    def __init__(
        self, database: str, *, max_hops: int = 3, top_k: int = 8, per_hop_keep: int = 4, tabular: str | None = None,
        tabular_mode: TabularMode = "fallback", straggler_grace_s: float | None = None, dual_search: bool = False,
        per_source: int | None = None, digest_chars: int = 1200,
    ) -> None:  # fmt: skip
        super().__init__(
            database, max_hops=max_hops, top_k=top_k, per_hop_keep=per_hop_keep, tabular=tabular,
            tabular_mode=tabular_mode, straggler_grace_s=straggler_grace_s, dual_search=dual_search,
            per_source=per_source, parallel_queries=True, snippet_first=True, digest_chars=digest_chars,
            selective_expand=True,
        )
