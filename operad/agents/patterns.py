"""Higher-order patterns: nestable `Module[In, Out]` composites wired from the closed operators.

Every pattern is a traced graph (`composite_kind="pattern"`) whose structure is plain
Loop/Guard/Router/Map/Parallel/Select/Fn nodes, so it appears 1:1 in `to_spec()` and traces.
Leaves are never cloned; every decision is a leaf output or a predicate.

Leaf contracts (FieldMaps, so any input model with exactly these fields fits):
- critic / judge input: `{question: In, candidate: Out}`.
- critic output: `{score: float, critique: str}` (e.g. `Critique`); judge output: `{score: float}`.
- refiner input: `{question: In, candidate: Out, critique: str}` -> `Out`.
- Debate proposers declare `feedback: str` on their input (the last critique).
- a `VerifiedSynthesizer` writer's input subclasses `PatchIn[Out]` (`draft` + `audit`, set on a patch turn).
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from operator import attrgetter
from typing import Any, ClassVar, Generic, Self, TypeVar

from pydantic import BaseModel, Field

from operad.agents.leaves import DecisionBatchScorer, ScoredItem
from operad.core.agent import Agent
from operad.core.build import PortProxy, Workflow, field_type
from operad.core.config import Configuration
from operad.core.module import Module
from operad.core.operators import Fn, Guard, Loop, Map, MapIn, MapOut, Parallel, Router, Select, dynamic_model
from operad.core.parameters import hyper
from operad.ir.expr import Const, PredicateExpr, RefExpr
from operad.ir.spec import NodeSpec, import_path, load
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
    TableOut,
    VerbatimSet,
    source_of,
)
from operad.platform.sidecar import ArtifactSidecar, matches_quote
from operad.runtime.context import current_context
from operad.tools import Tool, ToolNode

__all__ = [
    "Audit", "BestOfN", "Debate", "DraftAuditor", "HybridTabularRetrieve", "PatchIn", "QueryPlanner", "ReAct",
    "SQLPlanner", "SCREEN_AXES", "SearchScreenRead", "SelfRefine", "Step", "VerifiedSynthesizer",
]  # fmt: skip

I = TypeVar("I")  # noqa: E741
O = TypeVar("O")  # noqa: E741
D = TypeVar("D")


# -- state / IO models ----------------------------------------------------------------------
class Refinement(BaseModel, Generic[I, O]):
    question: I
    candidate: O
    score: float = 0.0
    critique: str = ""


class Scored(BaseModel, Generic[O]):
    candidate: O
    score: float


class Proposals(BaseModel, Generic[O]):
    proposals: dict[str, O]


class Deliberation(BaseModel, Generic[I, O]):
    question: I
    proposals: dict[str, O] = {}
    critique: str = ""


class Step(BaseModel, Generic[D]):
    """One ReAct step: the reasoner's decision and the chosen tool's output (None on finish)."""

    decision: D
    observation: Any = None


class Scratchpad(BaseModel, Generic[I, D]):
    question: I
    steps: list[Step[D]] = []


class Turn(BaseModel, Generic[I, D]):
    question: I
    steps: list[Step[D]] = []
    decision: D
    observation: Any = None


# -- internal nodes -------------------------------------------------------------------------
class _Graph(Workflow):
    """A pattern's internal traced step: explicit port types plus named children."""

    def __init__(self, input: type[BaseModel], output: type[BaseModel], **children: Module) -> None:
        super().__init__()
        self.input, self.output = input, output
        for k, c in children.items():
            setattr(self, k, c)

    def _spec_attrs(self) -> dict[str, Any]:
        return {"input": import_path(self.input), "output": import_path(self.output)}

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        return cls(load(node.attrs["input"]), load(node.attrs["output"]), **children)


class _Pattern(Workflow):
    composite_kind = "pattern"


def _identity(tp: type[BaseModel]) -> Select:
    return Select(tp, tp, **{f: f for f in tp.model_fields})


def _rerun(target: type[BaseModel], question: PortProxy, **over: PortProxy) -> dict[str, Any]:
    """FieldMap re-running a leaf on its original input with the `over` fields replaced."""
    return {**{k: question[k] for k in target.model_fields if k not in over}, **over}


def _score_at_least(source: str, t: float) -> PredicateExpr:
    return PredicateExpr(op="ge", args=[RefExpr(source=source, path=("score",)), Const(value=t)])  # type: ignore[arg-type]


def _best(m: MapOut) -> Any:
    return max(m.items, key=attrgetter("score")).candidate  # first max wins: deterministic


def _record(t: Turn) -> dict[str, Any]:
    return {"question": t.question, "steps": [*t.steps, {"decision": t.decision, "observation": t.observation}]}


_NEVER = PredicateExpr(op="truthy", args=[Const(value=False)])


# -- SelfRefine -----------------------------------------------------------------------------
class _Critique(_Graph):
    def forward(self, s):
        c = self.critic(question=s.question, candidate=s.candidate)
        return self.gate(question=s.question, candidate=s.candidate, score=c.score, critique=c.critique)


class _Patch(_Graph):
    def forward(self, s):
        return {"question": s.question, "candidate": self.refiner(question=s.question, candidate=s.candidate, critique=s.critique)}


class SelfRefine(_Pattern):
    """generate -> Loop(critique -> Guard(score >= stop_score: keep | refine)); 0 refiner calls on a passing first draft."""

    stop_score = hyper(0.85)

    def __init__(self, generator: Module, critic: Module, refiner: Module, *, stop_score: float = 0.85, max_iter: int = 3) -> None:
        super().__init__(stop_score=stop_score)
        S = Refinement[generator.input, generator.output]  # type: ignore[name-defined]
        gate = Guard(_score_at_least("input", stop_score), then=_identity(S), otherwise=_Patch(S, S, refiner=refiner))
        self.generator = generator
        self.refine = Loop(_Critique(S, S, critic=critic, gate=gate), until=_score_at_least("state", stop_score), max_iter=max_iter)
        self.input, self.output = generator.input, generator.output

    def _on_param_write(self, name: str) -> None:  # the knob is read by exactly these two predicates
        self.refine._predicate = _score_at_least("state", self.stop_score)
        self.refine.body.gate._predicate = _score_at_least("input", self.stop_score)

    def forward(self, x):
        return self.refine(question=x, candidate=self.generator(x)).candidate

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        loop = children["refine"]
        return cls(children["generator"], loop.body.critic, loop.body.gate.otherwise.refiner, max_iter=loop.max_iter)


# -- BestOfN --------------------------------------------------------------------------------
class _Repeat(Module):
    """Transform `x -> MapIn(items=[x] * n)`: the BestOfN fan-out."""

    def __init__(self, item: type[BaseModel], n: int) -> None:
        super().__init__()
        self.input, self.output, self.n = item, MapIn[item], n  # type: ignore[valid-type]

    async def forward(self, x: BaseModel) -> BaseModel:
        return self.output(items=[x] * self.n)

    def _spec_attrs(self) -> dict[str, Any]:
        return {"item": import_path(self.input), "n": self.n}

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        return cls(load(node.attrs["item"]), node.attrs["n"])


class _Sample(_Graph):
    def forward(self, x):
        c = self.generator(x)
        return {"candidate": c, "score": self.judge(question=x, candidate=c).score}


class BestOfN(_Pattern):
    """Repeat x n -> Map(generate -> judge) over the SAME generator -> argmax transform."""

    n = hyper(3)

    def __init__(self, generator: Module, judge: Module, *, n: int = 3) -> None:
        super().__init__(n=n)
        Out = Scored[generator.output]  # type: ignore[name-defined]
        self.fanout = _Repeat(generator.input, n)
        self.samples = Map(_Sample(generator.input, Out, generator=generator, judge=judge))
        self.pick = Fn(_best, input=MapOut[Out], output=generator.output)  # type: ignore[valid-type]
        self.input, self.output = generator.input, generator.output

    def _on_param_write(self, name: str) -> None:
        self.fanout.n = self.n

    def forward(self, x):
        return self.pick(self.samples(self.fanout(x)))

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        body = children["samples"].body
        return cls(body.generator, body.judge)


# -- Debate ---------------------------------------------------------------------------------
class _Collect(Module):
    """Transform Parallel's `{name: proposal}` into `Proposals{proposals: dict[str, O]}`."""

    def __init__(self, names: Sequence[str], proposal: type[BaseModel]) -> None:
        super().__init__()
        self.names, self.proposal = tuple(names), proposal
        self.input = dynamic_model("ParallelOut", tuple((n, proposal) for n in self.names))
        self.output = Proposals[proposal]  # type: ignore[valid-type]

    async def forward(self, x: BaseModel) -> BaseModel:
        return self.output(proposals=dict(x))

    def _spec_attrs(self) -> dict[str, Any]:
        return {"names": list(self.names), "proposal": import_path(self.proposal)}

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        return cls(node.attrs["names"], load(node.attrs["proposal"]))


class _Round(_Graph):
    def forward(self, s):
        p = self.panel(**_rerun(self.panel.input, s.question, feedback=s.critique))
        c = self.critic(question=s.question, proposals=p.proposals)
        return {"question": s.question, "proposals": p.proposals, "critique": c.critique}


class Debate(_Pattern):
    """Loop[rounds](Parallel proposers -> critic) -> synthesizer; proposers see the last critique as `feedback`."""

    def __init__(self, proposers: Mapping[str, Module] | Sequence[Module], critic: Module, synthesizer: Module, *, rounds: int = 1) -> None:
        super().__init__()
        props = dict(proposers) if isinstance(proposers, Mapping) else {f"p{i}": p for i, p in enumerate(proposers)}
        first = next(iter(props.values()))
        S = Deliberation[first.input, first.output]  # type: ignore[name-defined]
        panel = Parallel(merge=_Collect(tuple(props), first.output), **props)
        self.debate = Loop(_Round(S, S, panel=panel, critic=critic), until=_NEVER, max_iter=rounds)
        self.synthesizer = synthesizer
        self.input, self.output = first.input, synthesizer.output

    def forward(self, x):
        s = self.debate(question=x)
        return self.synthesizer(question=x, proposals=s.proposals, critique=s.critique)

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        loop = children["debate"]
        props = {k: m for k, m in loop.body.panel.named_children() if k != "merge"}
        return cls(props, loop.body.critic, children["synthesizer"], rounds=loop.max_iter)


# -- ReAct ----------------------------------------------------------------------------------
class _ToolArgs(Module):
    """Transform `Turn -> <tool>.args`: parses the decision's `args_json` (strict structured output has no `Any`)."""

    def __init__(self, turn: type[BaseModel], tool: Tool) -> None:
        super().__init__()
        self.tool, self.input, self.output = tool, turn, tool.args

    async def forward(self, t: BaseModel) -> BaseModel:
        return self.output.model_validate_json(t.decision.args_json or "{}")  # type: ignore[attr-defined]

    def _spec_attrs(self) -> dict[str, Any]:
        return {"turn": import_path(self.input), "tool": import_path(self.tool)}

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        return cls(load(node.attrs["turn"]), load(node.attrs["tool"]))


class _Call(_Graph):
    def forward(self, t):
        return {"question": t.question, "steps": t.steps, "decision": t.decision, "observation": self.tool(self.args(t))}


class _Think(_Graph):
    def forward(self, s):
        d = self.reasoner(question=s.question, steps=s.steps)
        return self.record(self.act(question=s.question, steps=s.steps, decision=d))


class ReAct(_Pattern):
    """Loop[max_steps](reasoner -> Router{tool..., finish} -> record) until label == "finish".

    The reasoner maps `{question: In, steps: list[Step[D]]}` to a decision `D` with
    `label: Literal[<tool names>, "finish"]` and `args_json: str` (a JSON object parsed into the chosen
    tool's args; strict structured outputs cannot express a free-form `args`); the pattern returns the
    last decision (the answer when `label == "finish"`).
    """

    def __init__(self, reasoner: Module, tools: Sequence[Tool], *, max_steps: int = 4) -> None:
        super().__init__()
        In, Dec = field_type(reasoner.input, "question"), reasoner.output
        S, T = Scratchpad[In, Dec], Turn[In, Dec]  # type: ignore[valid-type]
        routes: dict[str, Module] = {t.name: _Call(T, T, args=_ToolArgs(T, t), tool=ToolNode(t)) for t in tools}
        act = Router(Select(T, Dec, **{f: f"decision.{f}" for f in Dec.model_fields}), {**routes, "finish": _identity(T)})
        self.loop = Loop(
            _Think(S, S, reasoner=reasoner, act=act, record=Fn(_record, input=T, output=S)),
            until=lambda s: s.steps[-1].decision.label == "finish", max_iter=max_steps,
        )  # fmt: skip
        self.input, self.output = In, Dec

    def forward(self, x):
        return self.loop(question=x).steps[-1].decision

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        loop = children["loop"]
        act = loop.body.act
        return cls(loop.body.reasoner, [act._children[k].tool.tool for k in act._routes if k != "finish"], max_steps=loop.max_iter)


# -- VerifiedSynthesizer ($0 DraftAuditor + fast-finalize) -----------------------------------
class Audit(BaseModel):
    """`errors` block (the draft gets patched); `warnings` are informational; `cited` = resolved aliases."""

    ok: bool
    errors: list[str] = []
    warnings: list[str] = []
    cited: list[str] = []


class DraftIn(BaseModel):
    draft: Any  # any draft model: the audit reads every string inside it


class PatchIn(BaseModel, Generic[O]):
    """Writer-input base for `VerifiedSynthesizer`: `draft` + `audit` are set only on a patch turn.

    They render last (`render_last`), so a patch turn reuses the draft turn's cached prompt prefix.
    """

    render_last: ClassVar[tuple[str, ...]] = ("draft", "audit")
    draft: O | None = None
    audit: Audit | None = None


PATCH_RULE = "When `audit` is set, return `draft` with exactly its `errors` fixed; keep everything else verbatim."
_QUOTE = re.compile(r'["“]([^"“”]{20,})["”]')
_ELLIPSIS = re.compile(r"\s*(?:\.\.\.|…)\s*")
_MARKER = re.compile(r"\s*\[[CT]\d+(?:\s*,\s*[CT]\d+)*\]")


def _strings(v: Any) -> Iterator[str]:
    if isinstance(v, str):
        yield v
    elif isinstance(v, dict | list):
        for x in v.values() if isinstance(v, dict) else v:
            yield from _strings(x)


class DraftAuditor(Module):
    """$0 grounding audit of a draft against the run's evidence ledger (`ctx.sidecar`).

    Errors: fabricated `[C#]`/`[T#]` markers, no citation while evidence exists, quoted spans
    (>= 20 chars, `...` splits fragments) found verbatim in no cited source (passages or table rows). Warnings: typed
    conflicts (retracted / superseded / amended) on cited bindings.
    """

    input, output = DraftIn, Audit

    async def forward(self, x: DraftIn) -> Audit:
        sc: ArtifactSidecar = current_context().sidecar  # type: ignore[union-attr]  # always inside invoke()
        draft = x.draft.model_dump(mode="json") if isinstance(x.draft, BaseModel) else x.draft
        text = "\n".join(_strings(draft))
        unknown, bound = sc.unknown_markers(text), sc.resolve_markers(text)
        cited = [m for m in sc.markers(text) if m not in unknown]
        errors = [f"unknown citation {m}: cite only aliases present in the evidence" for m in unknown]
        if not cited and (sc.citations() or sc.tables()):
            errors.append("no [C#]/[T#] citation: cite the evidence behind every claim")
        tables = [t for t in sc.tables() if f"[{t.alias}]" in text] or sc.tables()
        sources = [b.text for b in bound or sc.citations()] + [" | ".join(map(str, r)) for t in tables for r in t.rows]
        for q in _QUOTE.findall(text):
            frags = [f for f in _ELLIPSIS.split(_MARKER.sub("", q)) if len(f) >= 12]
            if sources and not all(any(matches_quote(f, s) for s in sources) for f in frags):
                errors.append(f'quote not verbatim in the cited evidence: "{q[:120]}"')
        warnings = [f"[{b.alias}] {b.conflict}" for b in bound if b.conflict]
        return Audit(ok=not errors, errors=errors, warnings=warnings, cited=cited)


class Drafting(BaseModel, Generic[I, O]):
    question: I
    draft: O | None = None
    audit: Audit | None = None


class _Attempt(Workflow):
    """Loop body: write (a patch when `audit` is set) -> $0 audit; port types follow the writer."""

    def __init__(self, writer: Module, auditor: Module) -> None:
        super().__init__()
        self.writer, self.auditor = writer, auditor
        self.input = self.output = Drafting[writer.input, writer.output]  # type: ignore[name-defined]

    def forward(self, s):
        d = self.writer(**_rerun(self.writer.input, s.question, draft=s.draft, audit=s.audit))
        return {"question": s.question, "draft": d, "audit": self.auditor(draft=d)}

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        return cls(children["writer"], children["auditor"])


class VerifiedSynthesizer(_Pattern):
    """Loop[max_iter](write -> $0 DraftAuditor) until clean: 1 LLM call on a clean first draft.

    On blocking errors the SAME evidence-holding `draft_agent` (or `patch_agent`, same input) re-runs on its
    original input plus `draft` + `audit` (`PatchIn`): a targeted patch, never a fresh-context rewrite.
    An exhausted loop marks its frame `converged=False` and returns the last draft.
    """

    def __init__(self, draft_agent: Module, patch_agent: Module | None = None, *, max_iter: int = 2) -> None:
        super().__init__()
        writer = draft_agent if patch_agent is None else Guard(lambda w: w.audit, then=patch_agent, otherwise=draft_agent)
        self.loop = Loop(_Attempt(writer, DraftAuditor()), until=lambda s: s.audit.ok, max_iter=max_iter)
        self.input, self.output = draft_agent.input, draft_agent.output

    def forward(self, x):
        s = self.loop(question=x)
        return {f: s.draft[f] for f in self.output.model_fields}

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        loop = children["loop"]
        w = loop.body.writer
        return cls(*((w.otherwise, w.then) if isinstance(w, Guard) else (w,)), max_iter=loop.max_iter)


# -- retrieval macro-archetypes ---------------------------------------------------------------
class Screened(BaseModel):
    query: str
    evidence: list[Evidence]
    scores: list[ScoredItem]


SCREEN_AXES: dict[str, dict[str, Any]] = {
    "relevance": DecisionBatchScorer.axes["relevance"],
    "authority_or_exception": {
        "instructions": "Does the item state the governing rule, or an exception that changes it?",
        "criteria": {"exception": "States an exception, proviso, amendment, override, supersession, retraction or conflict.",
                     "governing": "States the governing rule, policy, clause or obligation itself.",
                     "neither": "Background or unrelated."},
    },
}  # fmt: skip


DOC_EVIDENCE = 1.0  # summed hit score at which a document's hits are approved together (`approve(docs=...)`)
PAD_P = 0.3  # min relevance of a document's best hit for it to pad up to `min_docs` (noise never pads)


def approve(x: Screened, keep_k: int = 8, docs: Mapping[str, Any] | None = None, min_docs: int = 1) -> ReadRequest:
    """$0: relevant aliases, most probable first (<= keep_k; the top 2 when none passes).

    With an `authority_or_exception` axis, exceptions rank ahead and a borderline one (p >= 0.3) is kept:
    a proviso or supersession changes the answer even when it reads as tangential.
    With `docs` (alias -> source document), documents rank by their hits' summed score: a document reaching
    `DOC_EVIDENCE` has its hits kept even when none passes alone (receipts are fragments of it); when fewer
    than `min_docs` documents pass, the best hit of each next-ranked document is added if its p >= `PAD_P`. The kept aliases
    interleave documents best-first, so a reader of the first documents gets the best-supported ones.
    """

    def p(s: ScoredItem) -> float:
        return s.scores["relevance"].probabilities.get("relevant", 0.0)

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
        relevant = s.scores["relevance"].choice == "relevant"
        return relevant or (exception(s) and p(s) >= 0.3) or total[doc(s)] >= DOC_EVIDENCE

    ranked = sorted(x.scores, key=lambda s: (-total[doc(s)], -score(s)))
    pad, have = set(), {doc(s) for s in ranked if passes(s)}
    for s in ranked if docs is not None else ():  # pad to `min_docs` documents with their best hit
        if len(have) >= min_docs:
            break
        if doc(s) not in have and p(s) >= PAD_P:
            have.add(doc(s))
            pad.add(s.index)
    keep = [s for s in ranked if passes(s) or s.index in pad] or ranked[:2]
    if docs is not None:  # round-robin over documents: stable sort on each hit's rank within its document
        seen: Counter[Any] = Counter()
        within = {}
        for s in keep:
            within[s.index], seen[doc(s)] = seen[doc(s)], seen[doc(s)] + 1
        keep.sort(key=lambda s: within[s.index])
    return ReadRequest(aliases=[x.evidence[s.index].alias for s in keep[:keep_k]], focus=x.query)


class _Approve(Module):
    """$0 transform `Screened -> ReadRequest` (`approve`) with a trainable `keep_k`."""

    input, output = Screened, ReadRequest
    keep_k = hyper(8, (4, 8, 12, 16))

    async def forward(self, x: Screened) -> ReadRequest:
        return approve(x, self.keep_k)


class _ApproveDocuments(_Approve):
    """`_Approve` ranking hits by their source document's summed score (documents from the run's sidecar
    bindings), padded to >= `min_docs` documents; the reader's `max_docs` caps how many are read."""

    min_docs = hyper(1, (1, 2, 3))

    async def forward(self, x: Screened) -> ReadRequest:
        sc = current_context().sidecar
        docs = None if sc is None else {e.alias: source_of(sc.get(e.alias)) for e in x.evidence}
        return approve(x, self.keep_k, docs, self.min_docs)


class Queries(BaseModel):
    lexical: str = Field(description="The question's key terms (names, identifiers, distinctive words) as one query.")
    conceptual: str = Field(description="One query for the same need in the documents' likely conceptual or "
                                        "operational vocabulary (synonyms, formal or procedural terms).")


class QueryPlanner(Agent):
    """Question -> 1 lexical key-terms query + 1 conceptual/operational synonym query (searched beside the question)."""

    input, output = KnowledgeQuery, Queries
    role = "You write search queries for a private document collection."
    task = ("Write one lexical query of the question's key terms, then one query that finds the same evidence in "
            "the documents' likely wording: synonym, formal, policy or procedural terms.")
    pinned_rules = ("Never answer the question; each query is a short, keyword-rich phrase.",)
    config = Configuration(model="fast")


class Expansion(Queries):
    query: str


MAX_QUERIES = 3


def fan_out(x: Expansion) -> dict[str, Any]:
    """$0: the question (it carries the dense-retrieval semantics), then the planner's lexical and conceptual
    queries; deduped case/whitespace-insensitively, <= MAX_QUERIES."""
    qs: dict[str, str] = {}
    for q in (x.query, x.lexical, x.conceptual):
        if q.strip():
            qs.setdefault(" ".join(q.lower().split()), q.strip())
    return {"items": [{"query": q} for q in list(qs.values())[:MAX_QUERIES]]}


def merge_hits(m: MapOut) -> EvidenceSet:
    """$0: union of the hit lists, first occurrence wins (bindings already dedupe by handle -> alias)."""
    items = list({e.alias: e for s in m.items for e in s.items}.values())
    return EvidenceSet(items=items, receipts=[e.receipt for e in items])


class SearchScreenRead(_Pattern):
    """top_k Tier-1 receipts -> one s1-decision screen (relevance [+ authority_or_exception]) -> keep_k focused windows.

    `exceptions=True` adds the authority axis (policy/legal/conflict goals). `expand=True` (multi-part/policy goals)
    searches the question plus 2 `QueryPlanner` queries (lexical + conceptual) concurrently and screens the merged hits.
    `deep=True` (document/policy/procedure goals) reads around the approved hits (`KnowledgeExpand`: one
    source-scoped search per document, bounded windows in reading order) instead of windowing the hits alone
    (`KnowledgeRead`); it reads as many documents as pass the screen, clamped to [`approve.min_docs`, `read.max_docs`].
    Search keeps `KnowledgeSearch`'s mode (`hybrid`, lexical fallback on timeout/503); windows are token-density
    focused on the query. The knobs live once, on the children: `search.top_k` (`search.body.top_k` when
    expanded) and `approve.keep_k` (the constructor args set them).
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
    ) -> None:
        super().__init__()
        self.database, self.exceptions, self.expand, self.deep = database, exceptions, expand, deep
        search = KnowledgeSearch(database, top_k=top_k)
        if expand:
            self.planner = QueryPlanner()
            self.fanout = Fn(fan_out, input=Expansion, output=MapIn[KnowledgeQuery])
            self.merge = Fn(merge_hits, input=MapOut[EvidenceSet], output=EvidenceSet)
        self.search = Map(search) if expand else search
        self.screen = DecisionBatchScorer(axes=SCREEN_AXES if exceptions else {"relevance": SCREEN_AXES["relevance"]})
        self.approve = (_ApproveDocuments if deep else _Approve)(keep_k=keep_k)
        self.read = KnowledgeExpand(database) if deep else KnowledgeRead(database)

    def forward(self, x):
        if self.expand:  # static (constructor) choice: the traced graph has one shape
            q = self.planner(x)
            hits = self.merge(self.search(self.fanout(query=x.query, lexical=q.lexical, conceptual=q.conceptual)))
        else:
            hits = self.search(x)
        scores = self.screen(items=hits.receipts, context=x.query)
        return self.read(self.approve(query=x.query, evidence=hits.items, scores=scores.items))

    def _spec_attrs(self) -> dict[str, Any]:
        return {"database": self.database, "exceptions": self.exceptions, "expand": self.expand, "deep": self.deep}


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


class HybridTabularRetrieve(_Pattern):
    """Concurrently: query-focused verbatim windows of the top_k hits [C#] and SQLPlanner -> KnowledgeTabular rows [T#]."""

    input, output = KnowledgeQuery, HybridEvidence

    def __init__(self, database: str, *, catalog: str = "") -> None:
        super().__init__()
        self.database = database
        self.search = KnowledgeRetrieve(database, top_k=8)
        self.planner = SQLPlanner(context=catalog)
        self.tabular = KnowledgeTabular(database)

    def forward(self, x):
        plan = self.planner(x)
        return {"evidence": self.search(x), "table": self.tabular(sql=plan.sql)}

    def _spec_attrs(self) -> dict[str, Any]:
        return {"database": self.database}
