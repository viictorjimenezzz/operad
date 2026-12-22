"""Higher-order patterns: nestable `Module[In, Out]` composites wired from the closed operators.

Every pattern is a traced graph (`composite_kind="pattern"`) whose structure is plain
Loop/Guard/Router/Map/Parallel/Select/Fn nodes, so it appears 1:1 in `to_spec()` and traces.
Leaves are never cloned; every decision is a leaf output or a predicate.

Leaf contracts (FieldMaps, so any input model with exactly these fields fits):
- critic / judge / verifier input: `{question: In, candidate: Out}`.
- critic output: `{score: float, critique: str}` (e.g. `Critique`); judge output: `{score: float}`;
  verifier output: `{ok: bool, feedback: str}` (a `$0` `Fn` auditor or a cognitive leaf).
- refiner input: `{question: In, candidate: Out, critique: str}` -> `Out`.
- a leaf re-run with feedback (Verifier generator, Debate proposers) declares `feedback: str` on its input.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from operator import attrgetter
from typing import Any, Generic, Self, TypeVar

from pydantic import BaseModel

from operad.core.build import PortProxy, Workflow, field_type
from operad.core.module import Module
from operad.core.operators import Fn, Guard, Loop, Map, MapIn, MapOut, Parallel, Router, Select, dynamic_model
from operad.core.parameters import hyper
from operad.ir.expr import Const, PredicateExpr, RefExpr
from operad.ir.spec import NodeSpec, import_path, load
from operad.tools import Tool, ToolNode

__all__ = ["BestOfN", "Debate", "ReAct", "SelfRefine", "Step", "Verifier"]

I = TypeVar("I")  # noqa: E741
O = TypeVar("O")  # noqa: E741
D = TypeVar("D")


# -- state / IO models ----------------------------------------------------------------------
class Refinement(BaseModel, Generic[I, O]):
    question: I
    candidate: O
    score: float = 0.0
    critique: str = ""


class Verification(BaseModel, Generic[I, O]):
    question: I
    candidate: O | None = None
    ok: bool = False
    feedback: str = ""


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


def _with_feedback(target: type[BaseModel], question: PortProxy, feedback: PortProxy) -> dict[str, Any]:
    """FieldMap re-running a leaf on its original input with `feedback` replaced."""
    return {**{k: question[k] for k in target.model_fields if k != "feedback"}, "feedback": feedback}


def _score_at_least(source: str, t: float) -> PredicateExpr:
    return PredicateExpr(op="ge", args=[RefExpr(source=source, path=("score",)), Const(value=t)])  # type: ignore[arg-type]


def _candidate(s: Verification) -> Any:
    return s.candidate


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


# -- Verifier (VerifiedDraftLoop) -----------------------------------------------------------
class _Attempt(_Graph):
    def forward(self, s):
        d = self.generator(**_with_feedback(self.generator.input, s.question, s.feedback))
        v = self.verifier(question=s.question, candidate=d)
        return {"question": s.question, "candidate": d, "ok": v.ok, "feedback": v.feedback}


class Verifier(_Pattern):
    """Loop(generate -> verify) until ok; a failed audit re-runs the SAME generator with the feedback."""

    def __init__(self, generator: Module, verifier: Module, *, max_iter: int = 2) -> None:
        super().__init__()
        S = Verification[generator.input, generator.output]  # type: ignore[name-defined]
        self.loop = Loop(
            _Attempt(S, S, generator=generator, verifier=verifier), until=lambda s: s.ok, max_iter=max_iter,
            finalize=Fn(_candidate, input=S, output=generator.output),
        )  # fmt: skip
        self.input, self.output = generator.input, generator.output

    def forward(self, x):
        return self.loop(question=x)

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        loop = children["loop"]
        return cls(loop.body.generator, loop.body.verifier, max_iter=loop.max_iter)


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
        p = self.panel(**_with_feedback(self.panel.input, s.question, s.critique))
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
