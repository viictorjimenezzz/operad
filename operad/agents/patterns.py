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

from operad.core.build import PortProxy, Workflow, _strip_optional, field_type
from operad.core.module import Module
from operad.core.operators import Fn, Guard, Loop, Map, MapIn, MapOut, Parallel, Router, Select, _same_port, dynamic_model
from operad.core.parameters import HyperParameter, NumericConstraint, ParamField, hyper
from operad.ir.expr import Const, PredicateExpr, RefExpr
from operad.ir.spec import NodeSpec, import_path
from operad.platform.sidecar import ArtifactSidecar, matches_quote
from operad.runtime.context import current_context
from operad.tools import Tool, ToolNode
from operad.utils.errors import BuildError
from operad.utils.text import extract_strings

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


class Turn(BaseModel, Generic[I, D]):
    question: I
    steps: list[Step[D]] = []
    decision: D
    observation: Any = None


# -- internal nodes -------------------------------------------------------------------------
class _Graph(Workflow):
    """A pattern's internal traced step: explicit port types plus named children."""

    _spec_paths = ("input", "output")

    def __init__(self, input: type[BaseModel], output: type[BaseModel], **children: Module) -> None:
        super().__init__()
        self.input, self.output = input, output
        for k, c in children.items():
            setattr(self, k, c)

    def _spec_attrs(self) -> dict[str, Any]:
        return {"input": import_path(self.input), "output": import_path(self.output)}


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

    _spec_paths = ("item",)

    def __init__(self, item: type[BaseModel], n: int) -> None:
        super().__init__()
        self.input, self.output, self.n = item, MapIn[item], n  # type: ignore[valid-type]

    async def forward(self, x: BaseModel) -> BaseModel:
        return self.output(items=[x] * self.n)

    def _spec_attrs(self) -> dict[str, Any]:
        return {"item": import_path(self.input), "n": self.n}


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

    _spec_paths = ("proposal",)

    def __init__(self, names: Sequence[str], proposal: type[BaseModel]) -> None:
        super().__init__()
        self.names, self.proposal = tuple(names), proposal
        self.input = dynamic_model("ParallelOut", tuple((n, proposal) for n in self.names))
        self.output = Proposals[proposal]  # type: ignore[valid-type]

    async def forward(self, x: BaseModel) -> BaseModel:
        return self.output(proposals=dict(x))

    def _spec_attrs(self) -> dict[str, Any]:
        return {"names": list(self.names), "proposal": import_path(self.proposal)}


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

    _spec_paths = ("turn", "tool")

    def __init__(self, turn: type[BaseModel], tool: Tool) -> None:
        super().__init__()
        self.tool, self.input, self.output = tool, turn, tool.args

    async def forward(self, t: BaseModel) -> BaseModel:
        return self.output.model_validate_json(t.decision.args_json or "{}")  # type: ignore[attr-defined]

    def _spec_attrs(self) -> dict[str, Any]:
        return {"turn": import_path(self.input), "tool": import_path(self.tool)}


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
    """Writer-input base for `VerifiedSynthesizer`: `draft` + `audit`, set on a patch turn, render last (cache reuse)."""

    render_last: ClassVar[tuple[str, ...]] = ("draft", "audit")
    draft: O | None = None
    audit: Audit | None = None


PATCH_RULE = "When `audit` is set, return `draft` with exactly its `errors` fixed; keep everything else verbatim."
_QUOTE = re.compile(r'["“]([^"“”]{20,})["”]')
_ELLIPSIS = re.compile(r"\s*(?:\.\.\.|…)\s*")
_MARKER = re.compile(r"\s*\[[CT]\d+(?:\s*,\s*[CT]\d+)*\]")


def _grounding(draft: Any) -> tuple[ArtifactSidecar, list[str], list[str], list[str], list[Any]]:
    """$0 check of every string in `draft` against `ctx.sidecar`: (sidecar, unknown markers, valid markers, quotes
    (>= 20 chars, `...` splits) verbatim in no cited source, bound citations)."""
    sc: ArtifactSidecar = current_context().sidecar  # type: ignore[union-attr]  # always inside invoke()
    text = "\n".join(extract_strings(draft))
    unknown, bound = sc.unknown_markers(text), sc.resolve_markers(text)
    tables = [t for t in sc.tables() if f"[{t.alias}]" in text] or sc.tables()
    sources = [b.text for b in bound or sc.citations()] + [" | ".join(map(str, r)) for t in tables for r in t.rows]
    misquoted = [
        q for q in _QUOTE.findall(text)
        if sources and not all(any(matches_quote(f, s) for s in sources) for f in _ELLIPSIS.split(_MARKER.sub("", q)) if len(f) >= 12)
    ]  # fmt: skip
    return sc, unknown, [m for m in sc.markers(text) if m not in unknown], misquoted, bound


class DraftAuditor(Module):
    """$0 grounding audit of a draft against `ctx.sidecar`: errors for fabricated markers, no citation while evidence
    exists, or quotes (>= 20 chars, `...` splits) verbatim in no cited source; warnings for typed conflicts."""

    input, output = DraftIn, Audit

    async def forward(self, x: DraftIn) -> Audit:
        sc, unknown, cited, misquoted, bound = _grounding(x.draft)
        errors = [f"unknown citation {m}: cite only aliases present in the evidence" for m in unknown]
        if not cited and (sc.citations() or sc.tables()):
            errors.append("no [C#]/[T#] citation: cite the evidence behind every claim")
        errors += [f'quote not verbatim in the cited evidence: "{q[:120]}"' for q in misquoted]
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
    """Loop[max_iter](write -> $0 DraftAuditor) until clean: 1 LLM call on a clean first draft. On errors the same
    `draft_agent` (or `patch_agent`) re-runs on its input + `draft` + `audit` (`PatchIn`): a targeted patch."""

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


# -- ConfidenceCascade ($0 escalation gate) ----------------------------------------------------
class Grounding(BaseModel):
    """`$0` check of the fast answer: fabricated markers, non-verbatim quotes, number of valid markers, and its
    `confidence` (-1.0 when absent, None or not finite: below every threshold)."""

    unknown: list[str] = []
    misquoted: list[str] = []
    cited: int = 0
    confidence: float = -1.0


class _Ground(Module):
    input, output = DraftIn, Grounding

    async def forward(self, x: DraftIn) -> Grounding:
        _, unknown, cited, misquoted, _ = _grounding(x.draft)
        c = getattr(x.draft, "confidence", None)
        c = float(c) if isinstance(c, int | float) and math.isfinite(c) else -1.0
        return Grounding(unknown=unknown, misquoted=misquoted, cited=len(cited), confidence=c)


class Cascade(BaseModel, Generic[I, O]):
    question: I
    answer: O
    grounding: Grounding


class _Escalate(_Graph):
    def forward(self, s):
        return self.frontier(s.question)  # the ORIGINAL input model, not a re-rendering


class ConfidenceCascade(_Pattern):
    """fast -> $0 `check` -> Guard `escalate` (then: frontier on the original input | otherwise: fast's answer).

    `escalate`'s traced predicate (spec / Studio DAG) is an OR of: `audit_grounding` and `check` found an unknown
    [C#]/[T#] marker or a non-verbatim quote; `check.confidence < threshold` (only when `Out` has a `float` or
    `float | None` `confidence`: None/NaN escalate; an `int` one is a BuildError); `check.cited < min_citations`
    (only when > 0). The fast path costs 1 call: `frontier` sits under the unfired branch (`trace.unfired == {"escalate": ["escalate.then"]}`). Paths: `fast`, `check`, `escalate`,
    `escalate.then.frontier`. Trainable: `threshold` (hyper in [0, 1], `mark_trainable("threshold")`; writes rewire
    the predicate), plus each side's own params (e.g. `fast.config`, `escalate.then.frontier.config`).
    """

    threshold = ParamField(HyperParameter, 0.8, NumericConstraint(min=0.0, max=1.0))

    def __init__(
        self, fast: Module, frontier: Module, *, threshold: float = 0.8, audit_grounding: bool = True, min_citations: int = 0
    ) -> None:
        super().__init__(threshold=threshold)
        self.audit_grounding, self.min_citations = audit_grounding, min_citations
        self.input, self.output = fast.input, fast.output
        S = Cascade[fast.input, fast.output]  # type: ignore[name-defined]
        self.fast, self.check = fast, _Ground()
        answer = Select(S, fast.output, **{f: f"answer.{f}" for f in fast.output.model_fields})
        self.escalate = Guard(self._rule(), then=_Escalate(S, fast.output, frontier=frontier), otherwise=answer)

    def _rule(self) -> PredicateExpr:
        def at(*path: str) -> RefExpr:
            return RefExpr(source="input", path=path)

        conf = self.output.model_fields.get("confidence")
        conf = conf and _strip_optional(conf.annotation)
        if conf is int:
            raise BuildError("invalid_spec", "ConfidenceCascade: `confidence` must be a float in [0, 1], not int")
        rules = [PredicateExpr(op="truthy", args=[at("grounding", k)]) for k in ("unknown", "misquoted") if self.audit_grounding]
        if conf is float:
            rules.append(PredicateExpr(op="lt", args=[at("grounding", "confidence"), Const(value=self.threshold)]))
        if self.min_citations > 0:
            rules.append(PredicateExpr(op="lt", args=[at("grounding", "cited"), Const(value=self.min_citations)]))
        return PredicateExpr(op="or", args=rules) if rules else _NEVER  # type: ignore[arg-type]

    def _on_param_write(self, name: str) -> None:
        self.escalate._predicate = self._rule()

    def _build(self) -> None:
        _same_port(self.fast, self.escalate.then.frontier, "escalate.then.frontier")
        super()._build()

    def forward(self, x):
        a = self.fast(x)
        return self.escalate(question=x, answer=a, grounding=self.check(draft=a))

    def _spec_attrs(self) -> dict[str, Any]:
        return {"audit_grounding": self.audit_grounding, "min_citations": self.min_citations}

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        return cls(children["fast"], children["escalate"].then.frontier, **node.attrs)


def __getattr__(name: str) -> Any:
    """Names moved to `operad.agents.retrieval` still resolve here (saved `operad.agents.patterns:X` spec paths)."""
    from operad.agents import retrieval

    try:
        return getattr(retrieval, name)
    except AttributeError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
