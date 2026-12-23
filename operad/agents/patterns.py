"""Higher-order patterns: traced graphs (`composite_kind="pattern"`) of plain operators, 1:1 in `to_spec()`/traces.

Leaf contracts (FieldMaps): critic/judge in `{question, candidate}`, out `{score, critique}` / `{score}`; refiner in
`{question, candidate, critique}` -> `Out`; Debate proposers take `feedback: str`; a `VerifiedSynthesizer` writer's
input subclasses `PatchIn[Out]`.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from operator import attrgetter
from typing import Any, ClassVar, Generic, Self, TypeVar

from pydantic import BaseModel

from operad.agents.leaves import DecisionOut, _decision, _DecisionLeaf
from operad.core.build import PortProxy, Workflow, _strip_optional, field_type
from operad.core.module import Module
from operad.core.operators import Fn, Guard, Loop, Map, MapIn, MapOut, Parallel, Router, Select, _same_port, dynamic_model
from operad.core.parameters import floating, hyper, rules
from operad.ir.expr import Const, PredicateExpr, RefExpr, as_predicate
from operad.ir.spec import NodeSpec, load, type_key
from operad.platform.gateways import MAX_QUESTIONS
from operad.platform.sidecar import ArtifactSidecar, matches_quote
from operad.runtime.context import current_context, current_frame
from operad.tools import Tool, ToolNode
from operad.utils.errors import BuildError
from operad.utils.text import dump_json, extract_strings

__all__ = [
    "Audit", "BestOfN", "ConfidenceCascade", "Debate", "DraftAuditor", "PatchIn", "ReAct", "SelfRefine", "Step", "VerifiedSynthesizer",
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


class Turn(Scratchpad[I, D], Generic[I, D]):
    decision: D
    observation: Any = None


# -- internal nodes -------------------------------------------------------------------------
class _Graph(Workflow):
    """A pattern's internal traced step: explicit port types plus named children."""

    _spec_fields = _spec_paths = ("input", "output")

    def __init__(self, input: type[BaseModel], output: type[BaseModel], **children: Module) -> None:
        super().__init__()
        self.input, self.output = input, output
        for k, c in children.items():
            setattr(self, k, c)


class _Pattern(Workflow):
    composite_kind = "pattern"

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        """Restored, not re-constructed: a pattern is its loaded `attrs`, children, params and edges; its ports are
        types of its descendants (else imported)."""
        m = cls.__new__(cls)
        Module.__init__(m)
        known = {type_key(t): t for c in children.values() for _, d in c.named_modules() for t in (d.input, d.output)}
        m.input, m.output = (known.get(k) or load(k) for k in (node.input_type, node.output_type))
        for k, v in {**node.attrs, **children}.items():
            setattr(m, k, v)
        return m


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


# -- BestOfN --------------------------------------------------------------------------------
class _Repeat(Module):
    """Transform `x -> MapIn(items=[x] * n)`: the BestOfN fan-out."""

    _spec_fields, _spec_paths = ("input", "n"), ("input",)

    def __init__(self, input: type[BaseModel], n: int) -> None:
        super().__init__()
        self.input, self.output, self.n = input, MapIn[input], n  # type: ignore[valid-type]

    async def forward(self, x: BaseModel) -> BaseModel:
        return self.output(items=[x] * self.n)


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


# -- Debate ---------------------------------------------------------------------------------
class _Collect(Module):
    """Transform Parallel's `{name: proposal}` into `Proposals{proposals: dict[str, O]}`."""

    _spec_fields, _spec_paths = ("names", "proposal"), ("proposal",)

    def __init__(self, names: Sequence[str], proposal: type[BaseModel]) -> None:
        super().__init__()
        self.names, self.proposal = tuple(names), proposal
        self.input = dynamic_model("ParallelOut", tuple((n, proposal) for n in self.names))
        self.output = Proposals[proposal]  # type: ignore[valid-type]

    async def forward(self, x: BaseModel) -> BaseModel:
        return self.output(proposals=dict(x))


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


# -- ReAct ----------------------------------------------------------------------------------
class _ToolArgs(Module):
    """Transform `Turn -> <tool>.args`: parses the decision's `args_json` (strict structured output has no `Any`)."""

    _spec_fields = _spec_paths = ("input", "tool")

    def __init__(self, input: type[BaseModel], tool: Tool) -> None:
        super().__init__()
        self.tool, self.input, self.output = tool, input, tool.args

    async def forward(self, t: BaseModel) -> BaseModel:
        return self.output.model_validate_json(t.decision.args_json or "{}")  # type: ignore[attr-defined]


class _Call(_Graph):
    def forward(self, t):
        return {"question": t.question, "steps": t.steps, "decision": t.decision, "observation": self.tool(self.args(t))}


class _Think(_Graph):
    def forward(self, s):
        d = self.reasoner(question=s.question, steps=s.steps)
        return self.record(self.act(question=s.question, steps=s.steps, decision=d))


class ReAct(_Pattern):
    """Loop[max_steps](reasoner -> Router{tool..., finish} -> record) until label == "finish"; returns the last decision.

    The reasoner maps `{question, steps: list[Step[D]]}` to `D` with `label: Literal[<tools>, "finish"]` and
    `args_json: str` (the chosen tool's args as JSON: strict structured outputs have no free-form `args`).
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
    """Writer-input base for `VerifiedSynthesizer`: `draft` + `audit`, set on a patch turn, render last (cache reuse)."""

    render_last: ClassVar[tuple[str, ...]] = ("draft", "audit")
    draft: O | None = None
    audit: Audit | None = None


PATCH_RULE = "When `audit` is set, return `draft` with exactly its `errors` fixed; keep everything else verbatim."
_QUOTE = re.compile(r'["“]([^"“”]{20,})["”]')
_ELLIPSIS = re.compile(r"\s*(?:\.\.\.|…)\s*")
_MARKER = re.compile(r"\s*\[[CT]\d+(?:\s*,\s*[CT]\d+)*\]")
_CODE = re.compile(r"`[^`]*`")  # inline code spans: their `"` are literals, never quote marks


def _grounding(draft: Any) -> tuple[bool, list[str], list[str], list[str], list[Any]]:
    """$0 check of every string in `draft` against `ctx.sidecar`: (uncited: evidence exists but no valid marker,
    unknown markers, valid markers, quotes (>= 20 chars, `...` splits) verbatim in no cited source, bound citations)."""
    sc: ArtifactSidecar = current_context().sidecar  # type: ignore[union-attr]  # always inside invoke()
    text = "\n".join(extract_strings(draft))
    unknown, bound = sc.unknown_markers(text), sc.resolve_markers(text)
    tables = [t for t in sc.tables() if f"[{t.alias}]" in text] or sc.tables()
    sources = [b.text for b in bound or sc.citations()] + [" | ".join(map(str, r)) for t in tables for r in t.rows]
    misquoted = [
        q for q in _QUOTE.findall(_CODE.sub(" ", text))
        if sources and not all(any(matches_quote(f, s) for s in sources) for f in _ELLIPSIS.split(_MARKER.sub("", q)) if len(f) >= 12)
    ]  # fmt: skip
    valid = [m for m in sc.markers(text) if m not in unknown]
    return not valid and bool(sc.citations() or sc.tables()), unknown, valid, misquoted, bound


class DraftAuditor(Module):
    """$0 grounding audit of a draft against `ctx.sidecar`: errors for fabricated markers, no citation while evidence
    exists, or quotes (>= 20 chars, `...` splits) verbatim in no cited source; warnings for typed conflicts."""

    input, output = DraftIn, Audit

    async def forward(self, x: DraftIn) -> Audit:
        uncited, unknown, cited, misquoted, bound = _grounding(x.draft)
        errors = [f"unknown citation {m}: cite only aliases present in the evidence" for m in unknown]
        if uncited:
            errors.append("no [C#]/[T#] citation: cite the evidence behind every claim")
        errors += [f'quote not verbatim in the cited evidence: "{q[:120]}"' for q in misquoted]
        warnings = [f"[{b.alias}] {b.conflict}" for b in bound if b.conflict]
        return Audit(ok=not errors, errors=errors, warnings=warnings, cited=cited)


class Drafting(BaseModel, Generic[I, O]):
    question: I
    draft: O | None = None
    audit: Audit | None = None


class _Attempt(Workflow):
    """Loop body: write (a patch when `audit` is set) -> $0 audit [-> completeness]; port types follow the writer."""

    def __init__(self, writer: Module, auditor: Module) -> None:
        super().__init__()
        self.writer, self.auditor = writer, auditor
        self.input = self.output = Drafting[writer.input, writer.output]  # type: ignore[name-defined]

    def forward(self, s):
        d = self.writer(**_rerun(self.writer.input, s.question, draft=s.draft, audit=s.audit))
        a = self.auditor(draft=d)
        if "completeness" in self._children:
            a = self.completeness(question=s.question, answer=d, audit=a).audit
        return {"question": s.question, "draft": d, "audit": a}


DEFAULT_COMPLETENESS = (
    "The answer addresses every sub-question, entity and constraint the question asks about.",
    "The answer includes every relevant exception, condition, date and numeric threshold the evidence states.",
    "The answer does not abstain or call the information unavailable when the evidence contains it.",
)


class VerifiedSynthesizer(_Pattern):
    """Loop[max_iter](write -> $0 DraftAuditor [-> completeness]) until clean: 1 LLM call on a clean first draft. On
    errors the same `draft_agent` (or `patch_agent`) re-runs on its input + `draft` + `audit` (`PatchIn`): a targeted
    patch. `check_completeness`: each audit but the last round's also runs `loop.body.completeness` (one s1-decision
    call, see `_Coverage`) whose criteria below `completeness_threshold` (its `confidence_threshold`) become audit
    errors to patch; pass `max_iter >= 3` to also repair the grounding of a coverage patch."""

    def __init__(
        self, draft_agent: Module, patch_agent: Module | None = None, *, max_iter: int = 2, check_completeness: bool = False,
        completeness_criteria: Sequence[str] = DEFAULT_COMPLETENESS, completeness_threshold: float = 0.75,
    ) -> None:  # fmt: skip
        super().__init__()
        writer = draft_agent if patch_agent is None else Guard(lambda w: w.audit, then=patch_agent, otherwise=draft_agent)
        body = _Attempt(writer, DraftAuditor())
        if check_completeness:
            body.completeness = _Coverage(input=Covering[writer.input, writer.output], criteria=completeness_criteria,  # type: ignore[name-defined]
                                          confidence_threshold=completeness_threshold)  # fmt: skip
        self.loop = Loop(body, until=lambda s: s.audit.ok, max_iter=max_iter)
        self.input, self.output = draft_agent.input, draft_agent.output

    def build(self) -> Self:  # every build (a loaded spec skips `_build`): `completeness` skips the last round
        if "completeness" in self.loop.body._children:
            self.loop.body.completeness.__dict__["_last"] = self.loop.max_iter - 1
        return super().build()

    def forward(self, x):
        s = self.loop(question=x)
        return {f: s.draft[f] for f in self.output.model_fields}


# -- ConfidenceCascade (escalation gate: $0 grounding + self-confidence or a 1-call s1-decision verifier) ---------
class Grounding(BaseModel):
    """`$0` check of the fast answer (`uncited`: evidence exists, none cited); `_SelfConfidence` also sets `confidence`
    (-1.0 when absent, None or not finite) and `needs_escalation = confidence < confidence_threshold`."""

    unknown: list[str] = []
    misquoted: list[str] = []
    cited: int = 0
    uncited: bool = False
    confidence: float = -1.0
    needs_escalation: bool = False


class _Ground(Module):
    input, output = DraftIn, Grounding

    async def forward(self, x: DraftIn) -> Grounding:
        uncited, unknown, cited, misquoted, _ = _grounding(x.draft)
        return Grounding(unknown=unknown, misquoted=misquoted, cited=len(cited), uncited=uncited)


class _SelfConfidence(_Ground):
    """`_Ground` + the draft's self-reported `confidence` gate (uncalibrated; its frames are not decision-shaped, so
    `fit(mode="pareto")` cannot sweep it: use `verify_criteria`)."""

    confidence_threshold = floating(0.8, min=0.0, max=1.0)

    async def forward(self, x: DraftIn) -> Grounding:
        c = getattr(x.draft, "confidence", None)
        c = float(c) if isinstance(c, int | float) and math.isfinite(c) else -1.0
        g = await super().forward(x)
        return g.model_copy(update={"confidence": c, "needs_escalation": c < self.confidence_threshold})


class Answered(BaseModel, Generic[I, O]):
    question: I
    answer: O


class VerifyOut(DecisionOut):
    criteria: dict[str, float]  # P(pass) per criterion, keyed `c0..cN` in `criteria` order (stable under trained text)


class Cascade(Answered[I, O], Generic[I, O]):
    grounding: Grounding
    verify: VerifyOut | None = None


VERIFY_SOURCES, VERIFY_CHARS, QUESTION_CHARS = 8, 1200, 2000  # evidence: <= 8 cited aliases, <= 1200 chars each
COVERAGE_SOURCES = 12  # `_Coverage`: cited aliases, then the shown ones: <= 12 windows of `KnowledgeRead`'s 1200 chars
_SHOWN = re.compile(r'"alias":"([CT][1-9]\d*)"|\[([CT][1-9]\d*(?:\s*,\s*[CT][1-9]\d*)*)\]')  # in `dump_json`


def _ask(x: BaseModel) -> str | None:
    """The string leaves of `x`'s `question` field, when it has one."""
    return "\n".join(extract_strings(x.question)) if "question" in type(x).model_fields else None  # type: ignore[attr-defined]


class _Verify(_DecisionLeaf[Answered, VerifyOut]):
    """One `/v1/decisions` call, a pass/fail choice per `criteria` item (1..64), over `{question, answer, evidence}`
    (`question`: its `question` field, else its string leaves <= QUESTION_CHARS; `answer` without its self-reported
    `confidence`; `evidence`: `{alias: verbatim window | table rows}` of the answer's valid cited markers). `confidence`
    = min over criteria of P(pass), so `confidence_threshold` gates on the weakest criterion."""

    output = VerifyOut
    criteria = rules(())
    _judge: ClassVar[tuple[str, str]] = ("the sources it cites", ", or `evidence` cannot confirm it.")

    def build(self) -> Self:  # every build (a loaded spec skips `_build`): a trained-away criterion list fails here
        if not 0 < len(self.criteria) <= MAX_QUESTIONS:
            raise BuildError("invalid_spec", f"verify criteria: {len(self.criteria)}, expected 1..{MAX_QUESTIONS}")
        return super().build()

    def _sources(self, x: BaseModel) -> tuple[list[str], str]:  # (aliases, window focus)
        return _grounding(x.answer)[2][:VERIFY_SOURCES], "\n".join(extract_strings(x.answer))

    async def forward(self, x: BaseModel) -> VerifyOut:
        sc, (aliases, focus), evidence = current_context().sidecar, self._sources(x), {}  # type: ignore[union-attr]
        for a in aliases:
            if a[0] == "T":
                t = sc.table(a)
                evidence[a] = "\n".join(" | ".join(map(str, r)) for r in [t.columns, *t.rows])[:VERIFY_CHARS]
            else:
                evidence[a] = sc.window(a, focus, VERIFY_CHARS).text
        cites, fail = (f" against `evidence` ({self._judge[0]})", self._judge[1]) if evidence else ("", ".")
        qs = {f"c{i}": {"type": "choice", "instructions": f"Judge `answer` to `question`{cites}. Criterion: {c}",
                        "criteria": {"pass": "The answer meets the criterion.", "fail": f"It violates the criterion{fail}"}}
              for i, c in enumerate(self.criteria)}  # fmt: skip
        self._show("\n".join(q["instructions"] for q in qs.values()), "evidence", evidence)
        q = _ask(x.question)
        state = {"question": "\n".join(extract_strings(x.question))[:QUESTION_CHARS] if q is None else q,
                 "answer": x.answer.model_dump(mode="json", exclude={"confidence"}), "evidence": evidence}  # fmt: skip
        answers = (await self._decide(state, qs)).answers  # labels any case; no P(pass) / P(fail) (or no answer): 0.0
        probs = {q: {k.lower(): float(v) for k, v in (answers.get(q, {}).get("probabilities") or {}).items()} for q in qs}
        ps = {q: pr["pass"] if "pass" in pr else 1 - pr["fail"] if "fail" in pr else 0.0 for q, pr in probs.items()}
        p = min(ps.values())
        d = _decision({"choice": "pass" if p >= 0.5 else "fail", "confidence": p, "probabilities": {"pass": p, "fail": 1 - p}},
                      self.confidence_threshold)  # fmt: skip
        return VerifyOut(**d.model_dump(), criteria=ps)


class Covering(Answered[I, O], Generic[I, O]):
    audit: Audit


class CoverageOut(VerifyOut):
    audit: Audit  # the input audit + one error per criterion below `confidence_threshold`


class _Coverage(_Verify):
    """`_Verify` over the answer's cited markers then the bound aliases the writer was shown (its input's `[C#]`/`[T#]`
    markers and `alias` fields, in order), <= COVERAGE_SOURCES windows focused on the input's `question` field (else
    its first string): did the answer cover it? Each criterion with P(pass) < `confidence_threshold` appends an error
    naming it and the shown-but-uncited aliases to `audit` (so the writer patches it). No evidence, or the enclosing
    loop's last round (`_last`, set by `VerifiedSynthesizer`): no call, the audit passes through."""

    output = CoverageOut
    _judge = ("the sources it was given, cited or not", ".")
    _last: ClassVar[int | None] = None

    def _sources(self, x: BaseModel) -> tuple[list[str], str]:
        sc, q = current_context().sidecar, _ask(x.question)  # type: ignore[union-attr]
        known = {b.alias for b in sc.citations()} | {t.alias for t in sc.tables()}
        shown = (a.strip() for m in _SHOWN.finditer(dump_json(x.question)) for a in (m[1] or m[2]).split(","))
        aliases = list(dict.fromkeys([*_grounding(x.answer)[2], *(a for a in shown if a in known)]))
        return aliases[:COVERAGE_SOURCES], next(extract_strings(x.question), "") if q is None else q

    async def forward(self, x: BaseModel) -> CoverageOut:
        a, (aliases, _) = x.audit, self._sources(x)  # type: ignore[attr-defined]
        if not aliases or self._last is not None and getattr(current_frame(), "iteration_or_item_index", None) == self._last:
            return CoverageOut(**_decision({"choice": "pass", "confidence": 1.0}, 0.0).model_dump(), criteria={}, audit=a)
        v, cited = await super().forward(x), _grounding(x.answer)[2]
        look = ", ".join(f"[{s}]" for s in aliases if s not in cited)
        hint = f"check {look} for the missing conditions or values" if look else "add what the cited evidence states"
        issues = [f"incomplete ({c}): {hint}" for i, c in enumerate(self.criteria) if v.criteria[f"c{i}"] < self.confidence_threshold]
        return CoverageOut(**v.model_dump(), audit=a.model_copy(update={"ok": a.ok and not issues, "errors": [*a.errors, *issues]}))


class _Escalate(_Graph):
    def forward(self, s):
        return self.frontier(s.question)  # the ORIGINAL input model, not a re-rendering


class ConfidenceCascade(_Pattern):
    """fast -> [`verify`] -> $0 `check` -> Guard `escalate` (then: frontier on the original input | otherwise: fast's answer).

    `escalate`'s traced predicate (spec / Studio DAG) ORs: an unknown marker or non-verbatim quote (`audit_grounding`);
    `check.uncited` (`require_citation_when_evidence`); `check.cited < min_citations` (> 0); the confidence gate, whose
    node owns `confidence_threshold`: `verify.needs_escalation` with `verify_criteria` (confidence = min P(pass), a
    decision frame `fit(mode="pareto")` calibrates), else `check.needs_escalation` when `Out.confidence` is `float` /
    `float | None` (None/NaN escalate; `int` is a BuildError; not calibratable). The fast path runs no frontier
    (`trace.unfired == {"escalate": ["escalate.then"]}`).
    """

    _spec_fields = ("audit_grounding", "require_citation_when_evidence", "min_citations")

    def __init__(
        self, fast: Module, frontier: Module, *, confidence_threshold: float = 0.8, verify_criteria: Sequence[str] = (),
        audit_grounding: bool = True, require_citation_when_evidence: bool = False, min_citations: int = 0,
    ) -> None:  # fmt: skip
        super().__init__()
        self.audit_grounding, self.min_citations = audit_grounding, min_citations
        self.require_citation_when_evidence = require_citation_when_evidence
        self.input, self.output = fast.input, fast.output
        conf = fast.output.model_fields.get("confidence")
        conf = conf and _strip_optional(conf.annotation)
        if conf is int and not verify_criteria:
            raise BuildError("invalid_spec", "ConfidenceCascade: `confidence` must be a float in [0, 1], not int")
        self.fast, t, gate = fast, confidence_threshold, "verify" if verify_criteria else "grounding" if conf is float else None
        if verify_criteria:
            self.verify = _Verify(input=Answered[fast.input, fast.output], criteria=verify_criteria, confidence_threshold=t)  # type: ignore[name-defined]
        self.check = _SelfConfidence(confidence_threshold=t) if gate == "grounding" else _Ground()
        S = Cascade[fast.input, fast.output]  # type: ignore[name-defined]
        s = PortProxy(RefExpr(source="input"), S)  # `escalate`'s input
        ors = [s.grounding.unknown, s.grounding.misquoted] if audit_grounding else []
        ors += [s.grounding.uncited] if require_citation_when_evidence else []
        ors += [s.grounding.cited < min_citations] if min_citations > 0 else []
        ors += [s[gate].needs_escalation] if gate else []
        answer = Select(S, fast.output, **{f: f"answer.{f}" for f in fast.output.model_fields})
        rule = PredicateExpr(op="or", args=[as_predicate(o) for o in ors]) if ors else _NEVER
        self.escalate = Guard(rule, then=_Escalate(S, fast.output, frontier=frontier), otherwise=answer)

    def _build(self) -> None:
        _same_port(self.fast, self.escalate.then.frontier, "escalate.then.frontier")
        super()._build()

    def forward(self, x):
        a = self.fast(x)
        v = {"verify": self.verify(question=x, answer=a)} if "verify" in self._children else {}
        return self.escalate(question=x, answer=a, grounding=self.check(draft=a), **v)


def __getattr__(name: str) -> Any:
    """Names moved to `operad.agents.retrieval` still resolve here (saved `operad.agents.patterns:X` spec paths)."""
    from operad.agents import retrieval

    try:
        return getattr(retrieval, name)
    except AttributeError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
