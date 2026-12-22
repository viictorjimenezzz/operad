"""Patterns (offline, sub-second): declarative structure, fast-finalize, no clones, spec round trips."""

from __future__ import annotations

import time
from typing import Any, Literal

import pytest
from pydantic import BaseModel

from operad.agents.patterns import BestOfN, Debate, ReAct, SelfRefine, Step, Verifier
from operad.core import Fn, Workflow
from operad.tools import tool
from tests.engine.conftest import FakeLeaf


class Q(BaseModel):
    text: str
    feedback: str = ""


class A(BaseModel):
    text: str


class Review(BaseModel):
    question: Q
    candidate: A


class Fix(Review):
    critique: str


class Crit(BaseModel):
    critique: str
    score: float


class Verdict(BaseModel):
    ok: bool
    feedback: str


class Gen(FakeLeaf):
    input, output = Q, A
    fn = staticmethod(lambda x: {"text": f"{x.text}{'+' + x.feedback if x.feedback else ''}"})


class Critic(FakeLeaf):  # passes once the candidate carries a "!"
    input, output = Review, Crit
    fn = staticmethod(lambda x: {"critique": "add !", "score": 1.0 if "!" in x.candidate.text else 0.2})


class Refiner(FakeLeaf):
    input, output = Fix, A
    fn = staticmethod(lambda x: {"text": x.candidate.text + "!"})


class Judge(FakeLeaf):
    input, output = Review, Crit
    fn = staticmethod(lambda x: {"critique": "", "score": float(len(x.candidate.text))})


class Grow(FakeLeaf):  # each call yields a longer candidate
    input, output = Q, A

    def __init__(self, **kw: Any) -> None:
        super().__init__(fn=lambda x: {"text": x.text * self._calls}, **kw)


def audit(x: Review) -> Verdict:  # $0 deterministic auditor
    return Verdict(ok="fixed" in x.candidate.text, feedback="fixed")


class Panel(BaseModel):
    question: Q
    proposals: dict[str, A]
    critique: str = ""


class DCritic(FakeLeaf):
    input, output = Panel, Crit
    fn = staticmethod(lambda x: {"critique": ",".join(sorted(x.proposals)), "score": 0.0})


class Synth(FakeLeaf):
    input, output = Panel, A
    fn = staticmethod(lambda x: {"text": "|".join(p.text for p in x.proposals.values()) + "#" + x.critique})


@tool
def add(a: int, b: int) -> int:
    """Add two integers."""
    return a + b


@tool
def mul(a: int, b: int) -> int:
    """Multiply two integers."""
    return a * b


class Decision(BaseModel):
    thought: str
    label: Literal["add", "mul", "finish"]
    args_json: str = ""
    answer: str = ""


class Think(BaseModel):
    question: Q
    steps: list[Step[Decision]]


def _plan(x: Think) -> dict[str, Any]:
    if not x.steps:
        return {"thought": "sum", "label": "add", "args_json": '{"a": 2, "b": 3}'}
    if len(x.steps) == 1:
        return {"thought": "scale", "label": "mul", "args_json": f'{{"a": {x.steps[0].observation.result}, "b": 4}}'}
    return {"thought": "done", "label": "finish", "answer": str(x.steps[-1].observation.result)}


class Planner(FakeLeaf):
    input, output = Think, Decision
    fn = staticmethod(_plan)


async def _roundtrip(m: Workflow, x: BaseModel) -> Any:
    out = await m(x)
    spec = m.to_spec()
    m2 = Workflow.from_spec(spec.model_dump_json())
    assert type(m2) is type(m) and m2.to_spec().spec_digest == spec.spec_digest
    assert next(n for n in spec.nodes if n.path == "").composite_kind == "pattern"
    out2 = await m2(x)
    assert out2.response == out.response and out2.spec_digest == out.spec_digest
    return out


@pytest.mark.parametrize(("stop", "calls", "text"), [(0.1, 0, "hi"), (0.85, 1, "hi!"), (1.1, 3, "hi!!!")])
async def test_self_refine_fast_finalize_or_max_iter(stop, calls, text):
    sr = SelfRefine(Gen(), Critic(), Refiner(), stop_score=stop, max_iter=3)
    out = await _roundtrip(sr, Q(text="hi"))
    assert out.response.text == text and sr.refine.body.gate.otherwise.refiner._calls == calls
    gates = [f.fired_branches for f in out.trace.by_path("refine.body.gate")]
    assert gates == [["otherwise"]] * calls + [["then"]] * (calls < 3)


async def test_stop_score_knob_rewires_predicates():
    sr = SelfRefine(Gen(), Critic(), Refiner(), stop_score=0.1)
    sr.stop_score = 0.9
    assert (await sr(Q(text="hi"))).response.text == "hi!"
    assert Workflow.from_spec(sr.to_spec()).refine.body.gate._predicate.args[1].value == 0.9


async def test_best_of_n_same_generator_concurrent_argmax(monkeypatch):
    monkeypatch.setenv("OPERAD_PRIMER_MS", "0")
    gen = Grow(delay=0.2)
    best = BestOfN(gen, Judge(), n=4)
    params = best.parameters()
    t0 = time.perf_counter()
    out = await best(Q(text="ab"))
    assert time.perf_counter() - t0 < 0.6 and gen._calls == 4 and out.response.text == "ab" * 4
    assert best.samples.body.generator is gen and all(p is q for p, q in zip(params, best.parameters()))
    assert sorted(f.iteration_or_item_index for f in out.trace.by_path("samples.body")) == [0, 1, 2, 3]
    best.n, gen._calls = 2, 0  # knob write mirrors into the fan-out node
    assert (await _roundtrip(best, Q(text="ab"))).response.text == "abab" and best.fanout.n == 2


async def test_verifier_fn_auditor_terminates_on_ok():
    gen = Gen()
    v = Verifier(gen, Fn(audit, input=Review, output=Verdict))
    out = await _roundtrip(v, Q(text="d"))
    assert out.response.text == "d+fixed" and gen._calls == 2  # draft + 1 surgical patch
    gen._calls = 0
    assert (await v(Q(text="fixed"))).response.text == "fixed" and gen._calls == 1  # clean audit: 0 extra calls
    assert {n.path: n for n in v.to_spec().nodes}["loop.body.verifier"].node_kind == "transform"


async def test_debate_rounds_feed_critique_back():
    d = Debate({"a": Gen(), "b": Gen()}, DCritic(), Synth(), rounds=2)
    out = await _roundtrip(d, Q(text="x"))
    assert out.response.text == "x+a,b|x+a,b#a,b" and len(out.trace.by_path("debate.body.panel.a")) == 2
    assert Debate([Gen(), Gen()], DCritic(), Synth()).debate.body.panel._branches == ("p0", "p1")


async def test_react_two_tool_steps_then_finish():
    r = ReAct(Planner(), [add, mul], max_steps=4)
    out = await _roundtrip(r, Q(text="(2+3)*4"))
    assert out.response.label == "finish" and out.response.answer == "20"
    frames = out.trace.by_path("loop.body.act")
    assert [f.fired_branches for f in frames] == [["add"], ["mul"], ["finish"]]
    assert frames[0].unfired_branches == ["mul", "finish"]
    assert [f.node_kind for f in out.trace.by_path("loop.body.act.add.tool")] == ["platform"]
    capped = await ReAct(Planner(), [add, mul], max_steps=1)(Q(text="x"))
    assert capped.response.label == "add"
