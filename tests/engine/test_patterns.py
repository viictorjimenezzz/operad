"""Patterns (offline, sub-second): declarative structure, fast-finalize, no clones, spec round trips."""

from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any, Literal

import httpx
import pytest
import respx
from pydantic import BaseModel

from operad.agents import retrieval
from operad.agents.leaves import (
    DecisionAgent, DecisionBatchScorer, DecisionOut, HopAudit, HopAuditor, ScoredBatchOut, ScoredItem,
)  # fmt: skip
from operad.agents.patterns import (
    DEFAULT_COMPLETENESS, Audit, BestOfN, ConfidenceCascade, Debate, DraftAuditor, DraftIn, PatchIn, ReAct, SelfRefine, Step, VerifiedSynthesizer,
)  # fmt: skip
from operad.agents.retrieval import (
    HybridTabularRetrieve, IterativeRetrieve, MechanismQueries, Screened, SearchScreenRead, approve, rrf_fuse,
)  # fmt: skip
from operad.core import Configuration, Guard, Router, Workflow
from operad.core.agent import Agent
from operad.core.llm import LLMResponse
from operad.core.render import user_parts
from operad.optim.bootstrap import decisions
from operad.platform import knowledge
from operad.platform.gateways import GatewaysAI
from operad.platform.knowledge import Evidence, KnowledgeExpand, KnowledgeQuery, KnowledgeRead, KnowledgeRetrieve
from operad.platform.sidecar import Pin
from operad.runtime.context import run_context
from operad.tools import tool
from operad.utils.cassette import cassette_context
from operad.utils.errors import BuildError
from tests.engine.conftest import FakeLeaf
from tests.engine.test_gateways import URL as GW, message, responses_payload
from tests.engine.test_knowledge_modules import DB, HEAD, RELEASE, URL, element, hits, ref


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


# -- grounding: DraftAuditor + VerifiedSynthesizer ----------------------------------------------
PIN = Pin(database_id="db", publication_id="p", revision="r", source_snapshot_sha256="s")
SOURCE = "Either party may terminate this Agreement for convenience upon thirty days written notice."


def _bind(ctx: Any) -> None:
    ctx.sidecar.bind(PIN, {"id": 1}, text=SOURCE)
    ctx.sidecar.bind(PIN, {"id": 2}, text="Old policy.", metadata={"is_retracted": True})
    ctx.sidecar.add_table(PIN, "SELECT *", [["Preferred regimen for stage II disease", 2021]], ["text", "year"])


@pytest.mark.parametrize(("text", "ok", "error", "warning"), [
    ('Terminable "upon thirty days written notice" [C1].', True, None, None),
    ("Terminable on notice [C9].", False, "unknown citation C9", None),
    ("Terminable on notice.", False, "no [C#]/[T#] citation", None),
    ("Old guidance [C2].", True, None, "[C2] retracted"),
    ('It says "upon ninety days written notice" [C1].', False, "quote not verbatim", None),
    ('Listed as "Preferred regimen for stage II disease" [T1].', True, None, None),
    ('Query `a_total{code=~"5.."}`, then `b_total{instance=~"<host>"}` per notice [C1].', True, None, None),  # code: no quote
])  # fmt: skip
async def test_draft_auditor(text, ok, error, warning):
    async with run_context() as ctx:
        _bind(ctx)
        audit = (await DraftAuditor().invoke(DraftIn(draft=A(text=text)))).response
    assert audit.ok is ok and DraftAuditor.node_kind == "transform"
    assert any(error in e for e in audit.errors) if error else not audit.errors
    assert audit.warnings == ([warning] if warning else [])


class Draft(PatchIn[A]):
    text: str


def _write(x: Draft) -> dict[str, Any]:  # patch turn: append the citation the audit asked for
    return {"text": x.text if x.audit is None else f"{x.draft.text} [C1]"}


@pytest.mark.parametrize(("text", "calls", "converged"), [("ok [C1]", 1, None), ("no cite", 2, None), ("[C9]", 2, False)])
async def test_verified_synthesizer_fast_finalize_patch_exhaustion(text, calls, converged):
    writer = FakeLeaf(_write, input=Draft, output=A)
    vs = VerifiedSynthesizer(writer)
    async with run_context() as ctx:
        _bind(ctx)
        out = await vs(Draft(text=text))
    assert writer._calls == calls and out.trace.by_path("loop")[0].converged is converged
    assert out.response.text == {1: text, 2: f"{text} [C1]"}[calls]


async def test_verified_synthesizer_patch_agent_round_trip():
    draft, patch = FakeLeaf(_write, input=Draft, output=A), FakeLeaf(_write, input=Draft, output=A)
    vs = VerifiedSynthesizer(draft, patch)
    spec = vs.to_spec()
    back = Workflow.from_spec(spec.model_dump_json())
    assert back.spec_digest == spec.spec_digest and back.loop.max_iter == 2
    async with run_context() as ctx:
        _bind(ctx)
        out = await vs(Draft(text="no cite"))
    assert (draft._calls, patch._calls) == (1, 1) and out.response.text == "no cite [C1]"
    msg, _ = user_parts(draft, Draft(text="t", draft=A(text="d"), audit=Audit(ok=False)))
    assert msg.index('"text"') < msg.index('"draft"') < msg.index('"audit"')  # patch turn keeps the draft turn's prefix
    assert {n.path: n for n in spec.nodes}["loop.body.auditor"].node_kind == "transform"



@pytest.mark.respx(base_url=GW)
@pytest.mark.parametrize(("first", "calls"), [("Terminable [C1]. Not in year one [C3].", 1), ("Terminable [C1].", 2)])
async def test_verified_synthesizer_completeness_check_patches_missing_coverage_once(respx_mock, first, calls):  # max_iter=2
    def reply(request):  # passes once the draft covers the uncited exception in C3
        seen.append(body := json.loads(request.content))
        p = 0.9 if "[C3]" in body["state"]["answer"]["text"] else 0.3
        answers = {q: {"type": "choice", "choice": "pass" if p >= 0.5 else "fail", "probabilities": {"pass": p, "fail": 1 - p}}
                   for q in body["questions"]}  # fmt: skip
        return httpx.Response(200, json={"model": "s1-decision", "answers": answers})

    seen: list[Any] = []
    inputs: list[Draft] = []
    route = respx_mock.post("/v1/decisions").mock(side_effect=reply)
    fn = lambda x: inputs.append(x) or {"text": first if x.audit is None else f"{x.draft.text} Not in year one [C3]."}  # noqa: E731
    vs = VerifiedSynthesizer(write := FakeLeaf(fn, input=Draft, output=A), check_completeness=True)
    vs.loop.body.completeness.__dict__["_client"] = GatewaysAI(GW)
    async with run_context() as ctx:
        _bind(ctx)
        ctx.sidecar.bind(PIN, {"id": 3}, text="No party may terminate for convenience during the first year.")
        out = await vs(Draft(text="When may a party terminate? Evidence: [C1], [C3]. Tier C2 is not shown."))
    assert write._calls == calls and route.call_count == 1 and out.response.text.endswith("[C3].")  # last round: no call
    assert list(seen[0]["state"]["evidence"]) == ["C1", "C3"]  # shown evidence incl. uncited C3; bare C2 is not shown
    frames = out.trace.by_path("loop.body.completeness")
    assert [d["confidence"] for f in frames for d in decisions(f.output_dump)] == [[0.9], [0.3, 1.0]][calls - 1]
    assert out.trace.by_path("loop")[0].converged is None and frames[-1].output_dump["audit"]["ok"]
    if calls == 2:  # 3 coverage errors -> one patch turn that keeps the draft turn's cached prefix
        issues = inputs[1].audit.errors
        assert issues == [f"incomplete ({c}): check [C3] for the missing conditions or values" for c in DEFAULT_COMPLETENESS]
        a, b = (user_parts(write, x)[0] for x in inputs)
        assert a[: a.index('"draft"')] == b[: b.index('"draft"')]
    off = VerifiedSynthesizer(FakeLeaf(input=Draft, output=A))
    assert "loop.body.completeness" not in {n.path for n in off.to_spec().nodes}  # default: no decision node, $0
    vs = VerifiedSynthesizer(FakeLeaf(input=Draft, output=A), check_completeness=True, completeness_criteria=("Covers all dates.",),
                             completeness_threshold=0.6).mark_trainable("*confidence_threshold")  # fmt: skip
    back = Workflow.from_spec(vs.to_spec().model_dump_json())
    p = dict(back.named_parameters())["loop.body.completeness.confidence_threshold"]
    assert (back.spec_digest, back.loop.body.completeness.criteria, p.value, p.requires_grad) == (vs.spec_digest, ("Covers all dates.",), 0.6, True)

class Shown(BaseModel):
    alias: str
    text: str


class Brief(PatchIn[A]):
    context: str
    windows: list[Shown]
    question: str


@pytest.mark.respx(base_url=GW)
async def test_completeness_evidence_cites_first_then_shown_aliases_and_focuses_the_question(respx_mock):
    seen: list[Any] = []
    no = {"type": "choice", "choice": "fail", "probabilities": {"pass": 0.1, "fail": 0.9}}
    respx_mock.post("/v1/decisions").mock(side_effect=lambda r: seen.append(b := json.loads(r.content)) or httpx.Response(
        200, json={"model": "s1-decision", "answers": {q: no for q in b["questions"]}}))  # fmt: skip
    question = "Which notice period applies? " + "q" * 2500
    vs = VerifiedSynthesizer(FakeLeaf(lambda x: {"text": "Thirty days [C11]."}, input=Brief, output=A), max_iter=3,
                             check_completeness=True, completeness_criteria=("Covers it.",))  # fmt: skip
    vs.loop.body.completeness.__dict__["_client"] = GatewaysAI(GW)
    async with run_context() as ctx:
        for i in range(1, 13):
            ctx.sidecar.bind(PIN, {"id": i}, text=f"Source {i}." + " filler" * 400 + " Which notice period applies? ninety")
        ctx.sidecar.add_table(PIN, "SELECT *", [["gold", 1]], ["tier", "n"])
        windows = [Shown(alias=f"C{i}", text=f"excerpt {i}") for i in range(1, 13)]
        out = await vs(Brief(context="Pricing tier T1 and plan C99 apply.", windows=windows, question=question))
    state = seen[0]["state"]
    assert list(state["evidence"]) == ["C11", *(f"C{i}" for i in range(1, 13) if i != 11)]  # bare T1 / unbound C99: no
    assert state["question"] == question and state["evidence"]["C3"].endswith("Which notice period applies? ninety")
    assert len(seen) == 2 and out.trace.by_path("loop")[0].converged is None  # rounds 0, 1 judged; the last is not
    (issue,) = out.trace.by_path("loop.body.completeness")[0].output_dump["audit"]["errors"]
    assert issue.startswith("incomplete (Covers it.): check [C1], [C2]") and "[C11]" not in issue


@pytest.mark.respx(base_url=GW, assert_all_called=False)
async def test_completeness_without_evidence_makes_no_decision_call(respx_mock):
    route = respx_mock.post("/v1/decisions")
    vs = VerifiedSynthesizer(FakeLeaf(lambda x: {"text": "Anytime."}, input=Draft, output=A), check_completeness=True)
    async with run_context():
        out = await vs(Draft(text="When may a party terminate?"))
    assert route.call_count == 0 and out.trace.by_path("loop.body.completeness")[0].output_dump["audit"]["ok"]


# -- ConfidenceCascade ------------------------------------------------------------------------
class Conf(BaseModel):
    text: str
    confidence: float


class Fast(FakeLeaf):  # answers its input text; `feedback` carries the confidence
    input, output = Q, Conf
    fn = staticmethod(lambda x: {"text": x.text, "confidence": float(x.feedback or 0.9)})


class Frontier(FakeLeaf):
    input, output = Q, Conf
    fn = staticmethod(lambda x: {"text": f"frontier:{x.text}", "confidence": 1.0})


@pytest.mark.parametrize(("text", "conf", "kw", "escalated"), [
    ('Terminable "upon thirty days written notice" [C1].', "", {}, False),
    ("Terminable [C1].", "0.5", {}, True),
    ("Terminable on notice [C9].", "", {}, True),
    ("Terminable on notice [C9].", "", {"audit_grounding": False}, False),
    ('It says "upon ninety days written notice" [C1].', "", {}, True),
    ("Terminable [C1].", "", {"min_citations": 2}, True),
    ("Terminable [C1] [T1].", "", {"min_citations": 2}, False),
    ("Terminable on notice.", "", {}, False),
    ("Terminable on notice.", "", {"require_citation_when_evidence": True}, True),
])  # fmt: skip
async def test_confidence_cascade_escalates_only_when_needed(text, conf, kw, escalated):
    cc = ConfidenceCascade(fast := Fast(), frontier := Frontier(), **kw)
    async with run_context() as ctx:
        _bind(ctx)
        out = await cc(Q(text=text, feedback=conf))
    assert (fast._calls, frontier._calls) == (1, int(escalated))
    assert out.response.text == (f"frontier:{text}" if escalated else text)  # frontier re-runs on the ORIGINAL input
    assert out.trace.unfired == {"escalate": [f"escalate.{'otherwise' if escalated else 'then'}"]}
    assert len(out.trace.by_path("escalate.then.frontier")) == escalated  # fast path: no frontier frame, $0


class MaybeConf(BaseModel):
    text: str
    confidence: float | None


class IntConf(BaseModel):
    confidence: int  # 0-100 would never escalate against a [0, 1] threshold


@pytest.mark.parametrize("conf", [None, float("nan")])
async def test_confidence_cascade_escalates_on_missing_or_nan_confidence(conf):
    cc = ConfidenceCascade(FakeLeaf(lambda x: {"text": x.text, "confidence": conf}, input=Q, output=MaybeConf),
                           FakeLeaf(lambda x: {"text": "frontier", "confidence": 1.0}, input=Q, output=MaybeConf))  # fmt: skip
    async with run_context() as ctx:
        _bind(ctx)
        assert (await cc(Q(text='Terminable "upon thirty days written notice" [C1].'))).response.text == "frontier"
    with pytest.raises(BuildError, match="not int"):
        ConfidenceCascade(FakeLeaf(input=Q, output=IntConf), FakeLeaf(input=Q, output=IntConf))


@pytest.mark.parametrize("gate", ["check", "verify"])
async def test_confidence_threshold_lives_on_the_gate_node_and_round_trips(gate, tmp_path):
    kw = {"verify_criteria": ("Correct.",)} if gate == "verify" else {}
    cc = ConfidenceCascade(Fast(), Frontier(), confidence_threshold=0.6, **kw).mark_trainable("*confidence_threshold")
    path = f"{gate}.confidence_threshold"  # pareto calibrates `confidence_threshold` from frames at its owner node
    assert [n for n, p in cc.named_parameters() if p.requires_grad] == [path]
    getattr(cc, gate).confidence_threshold = 0.95  # `check`: 0.9 self-confidence now escalates
    for back in (Workflow.load(cc.save(tmp_path / "cc.json")), Workflow.from_spec(cc.to_spec().model_dump_json())):
        p = dict(back.named_parameters())[path]
        assert (p.value, p.requires_grad, back.spec_digest) == (0.95, True, cc.spec_digest)
        assert gate == "verify" or (await back(Q(text="t"))).response.text == "frontier:t"
    assert gate == "check" or back.verify.criteria == ("Correct.",)
    with pytest.raises(ValueError, match="outside"):
        getattr(cc, gate).confidence_threshold = 1.5
    with pytest.raises(BuildError):
        ConfidenceCascade(Fast(), FakeLeaf(input=Q, output=A), **kw).build()


@respx.mock(base_url=GW)
async def test_confidence_cascade_verifier_gates_on_min_p_pass_calibrates_and_replays(respx_mock, tmp_path):
    p_pass = {"ok": (0.95, 0.84), "bad": (0.9, 0.3)}  # per criterion; "bad"'s fail label is 0.7 confident

    def reply(request):
        body = json.loads(request.content)
        assert list(body["state"]["evidence"]) == ["C1"] and list(body["questions"]) == ["c0", "c1"]
        ps = p_pass[body["state"]["question"].split(":")[0]]
        answers = {q: {"type": "choice", "choice": "pass" if p >= 0.5 else "fail", "confidence": max(p, 1 - p),
                       "probabilities": {"pass": p, "fail": 1 - p}} for q, p in zip(body["questions"], ps)}  # fmt: skip
        return httpx.Response(200, json={"model": "s1-decision", "answers": answers})

    route = respx_mock.post("/v1/decisions").mock(side_effect=reply)
    cc = ConfidenceCascade(Fast(), Frontier(), verify_criteria=("Correct.", "Supported."), confidence_threshold=0.75)
    cc.verify.__dict__["_client"] = GatewaysAI(GW)
    runs: dict[str, list[Any]] = {}
    for mode in ("record", "replay"):
        for k in p_pass:
            with cassette_context(tmp_path / f"{k}.jsonl", mode):
                async with run_context() as ctx:
                    _bind(ctx)
                    runs.setdefault(k, []).append(await cc(Q(text=f"{k}: terminable [C1].")))
    assert route.call_count == 2  # replay: $0, no network
    for k, (rec, rep) in runs.items():
        dump = [(o.response.model_dump_json(), [(f.node_path, f.output_dump) for f in o.trace.frames]) for o in (rec, rep)]
        assert dump[0] == dump[1]
        (v,) = rec.trace.by_path("verify")
        assert v.model == "s1-decision" and [d["confidence"] for d in decisions(v.output_dump)] == [min(p_pass[k])]
        assert v.output_dump["criteria"] == dict(zip(("c0", "c1"), p_pass[k]))  # per-criterion P(pass), not nested decisions
        escalated = k == "bad"
        assert v.output_dump["needs_escalation"] is escalated and len(rec.trace.by_path("escalate.then.frontier")) == escalated
        assert rec.response.text == ("frontier:" if escalated else "") + f"{k}: terminable [C1]."


@respx.mock(base_url=GW)
async def test_verifier_labels_any_case_missing_answers_escalate_bounded_state(respx_mock, tmp_path):
    def reply(request):
        seen.append(body := json.loads(request.content))  # c0: capitalized labels; c1: only P(fail); c2: no answer
        answers = {"c0": {"type": "choice", "choice": "Pass", "probabilities": {"Pass": 0.95}},
                   "c1": {"type": "choice", "choice": "pass", "confidence": 0.8, "probabilities": {"FAIL": 0.25}}}  # fmt: skip
        return httpx.Response(200, json={"model": "s1-decision", "answers": {q: answers[q] for q in body["questions"] if q in answers}})

    seen: list[dict[str, Any]] = []
    respx_mock.post("/v1/decisions").mock(side_effect=reply)
    cc = ConfidenceCascade(Fast(), Frontier(), verify_criteria=("Correct.",), confidence_threshold=0.75)
    cc.verify.__dict__["_client"] = GatewaysAI(GW)
    for crit, p in ((("Correct.", "Clear."), 0.75), (("Correct.", "Clear.", "Short."), 0.0)):
        cc.verify.criteria = crit
        async with run_context():
            out = await cc(Q(text="x" * 5000, feedback="0.99"))  # no citations: no evidence
        (v,) = out.trace.by_path("verify")
        assert v.output_dump["criteria"] == dict(zip(("c0", "c1", "c2"), (0.95, 0.75, 0.0)[: len(crit)]))
        assert v.output_dump["confidence"] == p and len(out.trace.by_path("escalate.then.frontier")) == (p < 0.75)
    state, questions = seen[-1]["state"], seen[-1]["questions"].values()
    assert state["evidence"] == {} and len(state["question"]) == 2000 and state["answer"] == {"text": "x" * 5000}  # no anchor
    assert all("evidence" not in q["instructions"] + json.dumps(q["criteria"]) for q in questions)  # nothing to confirm
    with pytest.raises(BuildError, match="1..64"):
        ConfidenceCascade(Fast(), Frontier(), verify_criteria=[f"r{i}" for i in range(65)]).build()
    cc.verify.criteria = ()
    with pytest.raises(BuildError, match="verify criteria: 0"):
        Workflow.load(cc.save(tmp_path / "cc.json")).build()


@respx.mock(base_url=GW)
async def test_confidence_cascade_cassette_replay_is_byte_identical(respx_mock, tmp_path):
    def reply(request):
        conf = 0.4 if json.loads(request.content)["model"] == "gpt-5.4-nano" else 0.99
        return httpx.Response(200, json=responses_payload([message(json.dumps({"text": "a", "confidence": conf}))]))

    route = respx_mock.post("/v1/responses").mock(side_effect=reply)
    fast = Agent(input=Q, output=Conf, config=Configuration(model="gpt-5.4-nano", reasoning_effort="none"))
    frontier = Agent(input=Q, output=Conf, config=Configuration(model="gpt-6-terra"))
    for a in (fast, frontier):
        a.__dict__["_client"] = GatewaysAI(GW)
    cc, path = ConfidenceCascade(fast, frontier), tmp_path / "c.jsonl"
    runs = []
    for mode in ("record", "replay"):
        with cassette_context(path, mode):
            out = await cc(Q(text="q"))
        runs.append((out.response.model_dump_json(), [(f.node_path, f.output_dump) for f in out.trace.frames]))
    assert runs[0] == runs[1] and route.call_count == 2 and json.loads(runs[0][0])["confidence"] == 0.99


def test_macro_archetypes_build_round_trip_and_approve():
    for m in (SearchScreenRead("db"), HybridTabularRetrieve("db", catalog="table t: a, b")):
        back = Workflow.from_spec(m.to_spec())
        assert type(back) is type(m) and back.spec_digest == m.spec_digest and back.database == "db"
    assert back.table.planner.context == "table t: a, b" and SearchScreenRead("db").search.top_k == 16
    assert isinstance(back.search, KnowledgeRetrieve) and back.search.top_k == 8  # focused windows, not receipts

    def scored(i: int, choice: str, p: float, authority: str | None = None) -> ScoredItem:
        def d(c: str, probs: dict[str, float]) -> DecisionOut:
            return DecisionOut(choice=c, confidence=p, probabilities=probs, entropy=0.0, needs_escalation=False)

        axes = {"relevance": d(choice, {"relevant": p})}
        return ScoredItem(index=i, scores=axes if authority is None else {**axes, "authority_or_exception": d(authority, {})})

    ev = [Evidence(alias=f"C{i + 1}", handle="h", title="", receipt="") for i in range(4)]
    picks = approve(Screened(query="q", evidence=ev, scores=[scored(0, "irrelevant", 0.1), scored(1, "relevant", 0.6),
                                                             scored(2, "relevant", 0.9)]))  # fmt: skip
    assert picks.aliases == ["C3", "C2"] and picks.focus == "q"
    none = approve(Screened(query="q", evidence=ev, scores=[scored(i, "irrelevant", i / 10) for i in range(3)]))
    assert none.aliases == ["C3", "C2"]
    # authority axis: exceptions get a +0.5 rank boost, a borderline one is rescued, `neither` is not; keep_k caps
    two = [scored(0, "relevant", 0.9, "governing"), scored(1, "relevant", 0.7, "exception"),
           scored(2, "irrelevant", 0.35, "exception"), scored(3, "irrelevant", 0.35, "neither")]  # fmt: skip
    assert approve(Screened(query="q", evidence=ev, scores=two)).aliases == ["C2", "C1", "C3"]
    assert approve(Screened(query="q", evidence=ev, scores=two), keep_k=1).aliases == ["C2"]
    # by document: fragments of one document add up (0.45 + 0.6 >= DOC_EVIDENCE); kept hits interleave documents
    frags = Screened(query="q", evidence=ev, scores=[scored(0, "irrelevant", 0.45), scored(1, "irrelevant", 0.6),
                                                     scored(2, "relevant", 0.9), scored(3, "irrelevant", 0.3)])  # fmt: skip
    assert approve(frags).aliases == ["C3"] and approve(frags, docs={"C1": "a", "C2": "a", "C3": "b"}).aliases == ["C2", "C3", "C1"]
    # one passing document: min_docs=2 pads with the next document's best hit (C4, p >= PAD_P); default reads it alone
    one = {"C1": "a", "C2": "a", "C3": "a", "C4": "b"}
    assert approve(frags, docs=one, min_docs=2).aliases == ["C3", "C4", "C2", "C1"]
    assert approve(frags, docs=one).aliases == ["C3", "C2", "C1"]
    frags.scores[3] = scored(3, "irrelevant", 0.02)  # a noise document never pads
    assert approve(frags, docs=one, min_docs=3).aliases == ["C3", "C2", "C1"]


def test_min_keep_backfills_by_score_dual_search_per_source_round_trip():
    ev = [Evidence(alias=f"C{i + 1}", handle="h", title="", receipt="") for i in range(4)]
    scores = [ScoredItem(index=i, scores={"relevance": DecisionOut(choice=c, confidence=p, probabilities={"relevant": p},
                                                                     entropy=0.0, needs_escalation=False)})
              for i, (c, p) in enumerate([("irrelevant", 0.2), ("relevant", 0.9), ("irrelevant", 0.4), ("irrelevant", 0.1)])]  # fmt: skip
    x = Screened(query="q", evidence=ev, scores=scores)
    assert approve(x).aliases == ["C2"] and approve(x, min_keep=3).aliases == ["C2", "C3", "C1"]  # score order
    assert approve(x, keep_k=2, min_keep=3).aliases == ["C2", "C3"]  # never over keep_k
    assert approve(Screened(query="q", evidence=ev, scores=[]), min_keep=3).aliases == []
    assert approve(x, docs={}, min_keep=2).aliases == ["C2", "C3"]  # by document (`_ApproveDocuments`) likewise
    with pytest.raises(BuildError, match=r"invalid_spec.*approve.min_keep 9 > approve.keep_k 8"):
        SearchScreenRead("db", min_keep=9).build()
    ssr, it = SearchScreenRead("db", deep=True, min_keep=3, per_source=2), IterativeRetrieve("db", dual_search=True, per_source=2)
    b1, b2 = Workflow.from_spec(ssr.to_spec()), Workflow.from_spec(it.to_spec())
    assert (b1.spec_digest, b2.spec_digest) == (ssr.spec_digest, it.spec_digest)
    hop = b2.loop.body.search
    assert (b1.approve.min_keep, b1.search.per_source, hop.dual_search, hop.per_source) == (3, 2, True, 2)
    for m in (SearchScreenRead("db", expand=True, deep=True), IterativeRetrieve("db")):  # defaults: spec (digest) unchanged
        assert not any({"dual_search", "per_source"} & n.attrs.keys() for n in m.to_spec().nodes)


def test_search_screen_read_axes_hypers_round_trip():
    plain, legal = SearchScreenRead("db"), SearchScreenRead("db", exceptions=True)
    assert list(plain.screen.axes) == ["relevance"] and list(legal.screen.axes) == ["relevance", "authority_or_exception"]
    assert plain.search.mode == "hybrid"  # never hard-locked lexical (the client falls back on timeout/503)
    assert {p for p, _ in legal.named_parameters()} >= {"search.top_k", "approve.keep_k"}  # one home per knob
    assert not any(p in ("top_k", "keep_k") for p, _ in legal.named_parameters())
    legal.search.top_k, legal.approve.keep_k = 32, 4
    back = Workflow.from_spec(legal.to_spec())
    assert back.spec_digest == legal.spec_digest and back.exceptions and list(back.screen.axes) == list(legal.screen.axes)
    assert (back.search.top_k, back.approve.keep_k) == (32, 4)
    assert SearchScreenRead("db", top_k=32, keep_k=4, exceptions=True).spec_digest == legal.spec_digest  # ctor args set the same knobs


async def test_search_screen_read_expand_searches_planned_queries_concurrently(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_QUERY_URL", URL)
    monkeypatch.setattr(knowledge, "_CLIENTS", {})

    searched, base = [], asyncio.Event()

    async def plan(self, req):  # the question is searched beside the planner, once; case/whitespace duplicates drop
        await asyncio.wait_for(base.wait(), 1)  # a sequential baseline would time out here
        queries = {"lexical": " Q ", "conceptual": "Notice  period"}
        return LLMResponse(text=json.dumps(queries), model="f")

    async def screen(self, x):
        ok = DecisionOut(choice="relevant", confidence=0.9, probabilities={"relevant": 0.9}, entropy=0.0, needs_escalation=False)
        return ScoredBatchOut(items=[ScoredItem(index=i, scores={"relevance": ok}) for i in range(len(x.items))])

    monkeypatch.setattr(Agent, "_generate", plan)
    monkeypatch.setattr(DecisionBatchScorer, "forward", screen)
    by_query = {"q": hits(0, 1), "Notice  period": hits(1, 2, 3)}
    m = SearchScreenRead(DB, expand=True)
    with respx.mock(base_url=URL) as kn:
        kn.get(f"/knowledge/databases/{DB}/head").respond(200, json=HEAD)

        def search(r):
            searched.append(q := json.loads(r.content)["query"])
            base.set()
            return respx.MockResponse(200, json=by_query[q])

        kn.post("/knowledge/search").mock(side_effect=search)
        out = await m.invoke(KnowledgeQuery(query="q"))
    assert searched == ["q", "Notice  period"] and [w.alias for w in out.response.windows] == ["C2", "C1", "C3", "C4"]  # RRF-fused, deduped
    back = Workflow.from_spec(m.to_spec())
    assert back.expand and back.spec_digest == m.spec_digest and back.search.body.top_k == 16
    assert not SearchScreenRead(DB).expand
    deep = Workflow.from_spec(SearchScreenRead(DB, deep=True).to_spec())
    assert deep.deep and isinstance(deep.read, KnowledgeExpand) and isinstance(SearchScreenRead(DB).read, KnowledgeRead)
    assert (deep.approve.min_docs, deep.read.max_docs, deep.read.window_chars) == (1, 6, 2400)
    assert not any(p.endswith("min_docs") for p, _ in SearchScreenRead(DB).named_parameters())  # deep-only knob
    bare = await retrieval._ApproveDocuments().forward(Screened(query="q", evidence=[], scores=[]))  # no run context
    assert bare.aliases == []



def test_rrf_fuse_sums_reciprocal_ranks_ties_by_first_appearance():
    assert rrf_fuse([["a", "b", "c"], ["c", "b", "d"]], k=1) == ["c", "b", "a", "d"]  # 3/4, 2/3, 1/2, 1/4
    assert rrf_fuse([["a", "b"], ["c", "d"]]) == ["a", "c", "b", "d"]  # ties: rank by rank, then list order
    assert rrf_fuse([[1, 2], [2, 1]]) == [1, 2] and rrf_fuse([[2, 1], [1, 2]]) == [2, 1]  # exact float ties
    assert rrf_fuse([["A", "a", "b"], ["b"]], key=str.lower) == ["b", "A"]  # a repeat counts once; first kept


def test_expand_baseline_query_is_stripped_and_blank_skipped():
    assert retrieval.as_items(KnowledgeQuery(query=" q ")) == {"items": [{"query": "q"}]}  # same key as fan_out's
    assert retrieval.as_items(KnowledgeQuery(query="  ")) == {"items": []}


async def test_search_screen_read_expand_screens_top_screen_k_fused(kn, monkeypatch, tmp_path):
    screened: list[list[int]] = []

    async def plan(self, req):
        return LLMResponse(text=json.dumps({"lexical": "L", "conceptual": ""}), model="f")

    async def screen(self, x):
        screened.append([int(re.search(r"Clause (\d+)", r)[1]) for r in x.items])
        return ScoredBatchOut(items=[ScoredItem(index=i, scores={"relevance": _decision("relevant")})
                                     for i in range(len(x.items))])  # fmt: skip

    monkeypatch.setattr(Agent, "_generate", plan)
    monkeypatch.setattr(DecisionBatchScorer, "forward", screen)
    by_query = {"q": hits(*range(6)), "L": hits(5, 4, 3, *range(6, 12))}
    kn.post("/knowledge/search").mock(side_effect=lambda r: respx.MockResponse(200, json=by_query[json.loads(r.content)["query"]]))
    m = SearchScreenRead(DB, expand=True)
    m.merge.screen_k = 8
    out = await m.invoke(KnowledgeQuery(query="q"))
    assert screened == [[5, 4, 3, 0, 1, 2, 6, 7]] and len(out.response.windows) == 8  # 12 unique -> top 8 fused
    back = Workflow.load(m.save(tmp_path / "ssr.json"))
    assert back.spec_digest == m.spec_digest and back.merge.screen_k == 8
    assert SearchScreenRead(DB, expand=True).merge.screen_k == 16 and not hasattr(SearchScreenRead(DB), "merge")


async def test_screen_decision_key_is_alias_free(kn):
    def reply(request):
        answers = {q: {"type": "choice", "choice": "relevant", "confidence": 0.9} for q in json.loads(request.content)["questions"]}
        return httpx.Response(200, json={"model": "s1-decision", "answers": answers})

    kn.post(f"{GW}/v1/decisions").mock(side_effect=reply)
    kn.post("/knowledge/search").mock(side_effect=lambda r: respx.MockResponse(200, json=hits(9) if json.loads(r.content)["query"] == "x" else hits(0, 1)))
    m = SearchScreenRead(DB)
    m.screen.__dict__["_client"] = GatewaysAI(GW)
    keys = []
    for earlier in ((), ("x",)):  # alone, then after an earlier bind took `C1`
        async with run_context():
            for q in earlier:
                await m.search.invoke(KnowledgeQuery(query=q))
            out = await m.invoke(KnowledgeQuery(query="q"))
        keys.append(out.trace.by_path("screen")[0].effect_keys)
    assert [w.alias for w in out.response.windows] == ["C2", "C3"] and keys[0] == keys[1]


async def test_straggler_grace_trims_slow_searches_and_reads(kn, monkeypatch, tmp_path):
    async def plan(self, req):
        return LLMResponse(text=json.dumps({"lexical": "L", "conceptual": "C"}), model="f")

    def mock(answer):  # `answer(body) -> objects`; the "slow" question and d2 reads straggle
        async def search(r):
            body = json.loads(r.content)
            if body["query"] == "slow" or (body.get("source") or {}).get("id_datasource") == "d2":
                await asyncio.sleep(0.3)
            return respx.MockResponse(200, json={**RELEASE, "objects": answer(body)})

        kn.post("/knowledge/search").mock(side_effect=search)

    _screen(monkeypatch)
    monkeypatch.setattr(Agent, "_generate", plan)
    mock(lambda b: {"slow": hits(0, 1), "L": hits(2), "C": hits(3)}[b["query"]]["objects"])
    ssr = SearchScreenRead(DB, expand=True, straggler_grace_s=0.05)
    seed = [element("d1", 0, 5), element("d2", 0, 1)]
    it = IterativeRetrieve(DB, max_hops=1, straggler_grace_s=0.05)
    # the question's own search (first in bind order) straggles; a straggler document read gets plain windows
    for m, q, want in ((ssr, "slow", ["C1", "C2"]), (it, "q", ["C1", "C3", "C2"])):
        runs = []
        for mode in ("record", "replay"):  # the trimmed call's tombstone: replay trims exactly it
            start = time.perf_counter()
            with cassette_context(tmp_path / f"{q}.jsonl", mode):
                out = await m.invoke(KnowledgeQuery(query=q))
            assert time.perf_counter() - start < 0.25
            runs.append((out.response.model_dump_json(), [f.node_path for f in out.trace.frames if f.error == "external_service: trimmed stragglers: 1"]))
        assert runs[0] == runs[1] and runs[0][1] == (["search.body"] if m is ssr else ["loop.body.read"])
        windows = out.response.windows if m is ssr else out.response.evidence.windows
        assert [w.alias for w in windows] == want
        back = Workflow.from_spec(m.to_spec())
        assert back.spec_digest == m.spec_digest and (back.straggler_grace_s if m is ssr else back.loop.body.read.grace_s) == 0.05
        mock(lambda b: seed if "source" not in b else [element("d1", 1, 9)] if b.get("model") else [])
    assert asyncio.all_tasks() == {asyncio.current_task()}  # a trimmed sole waiter cancels its shared wire call
    plain = SearchScreenRead(DB, expand=True, deep=True).to_spec().nodes
    assert all(n.attrs.get("straggler_grace_s") is None and "grace_s" not in n.attrs for n in plain)

# -- IterativeRetrieve + gated HybridTabularRetrieve (respx knowledge, patched decisions) ----------
def _decision(choice: str) -> DecisionOut:  # "label?" = an uncertain (needs_escalation) decision
    c = choice.rstrip("?")
    return DecisionOut(choice=c, confidence=0.9, probabilities={c: 0.9}, entropy=0.0, needs_escalation=c != choice)


def _screen(monkeypatch, choice: str = "relevant") -> list[int]:
    sizes: list[int] = []

    async def screen(self, x):
        sizes.append(len(x.items))
        items = [ScoredItem(index=i, scores={"relevance": _decision(choice)}) for i in range(len(x.items))]
        return ScoredBatchOut(items=items)

    monkeypatch.setattr(DecisionBatchScorer, "forward", screen)
    return sizes


@pytest.fixture
def kn(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_QUERY_URL", URL)
    monkeypatch.setattr(knowledge, "_CLIENTS", {})
    with respx.mock(base_url=URL, assert_all_called=False) as mock:
        mock.get(f"/knowledge/databases/{DB}/head").respond(200, json=HEAD)
        yield mock


@pytest.mark.parametrize(("enough", "hops"), [(1, 1), (9, 3)])
async def test_iterative_retrieve_stops_when_sufficient_dedups_round_trips(kn, monkeypatch, tmp_path, enough, hops):
    sizes, audits = _screen(monkeypatch), []

    async def audit(self, x):
        audits.append(x)
        done = len(x.searched) >= enough
        return HopAudit(missing_bridge="" if done else "bridge", sufficient=done, next_query=f"q{len(x.searched)}")

    monkeypatch.setattr(HopAuditor, "forward", audit)
    by_query = {"q": hits(0, 1), "q1": hits(1, 2), "q2": hits(2, 3)}  # each hop re-finds the last hop's handle
    search = lambda r: respx.MockResponse(200, json=by_query[json.loads(r.content)["query"]])  # noqa: E731
    kn.post("/knowledge/search").mock(side_effect=search)
    monkeypatch.setattr(retrieval, "TOTAL_CHARS", 1800)  # each hop's 600-char share fits one ~560-char window
    m = IterativeRetrieve(DB)
    out = await m.invoke(KnowledgeQuery(query="q"))
    # hop 0 cuts C2 (over its share): a stopping hop keeps it, else hop 1 re-screens and re-reads it (C3 likewise)
    assert [w.alias for w in out.response.evidence.windows] == ["C1", "C2", "C3"][: hops + 1 if hops == 1 else hops]
    assert out.response.table.rows == []  # text-only database: the $0 empty table
    assert sizes == [2, 2, 2][:hops]  # kept handles never re-screened
    assert [a.searched for a in audits] == [["q"], ["q", "q1"]][: min(hops, 2)]  # the final hop is never audited
    assert audits[0].evidence.startswith(": Clause 0: notice")  # alias-free (untitled); unfocused: head digest
    assert len(out.trace.by_path("loop.body")) == hops
    assert out.trace.by_path("loop")[0].converged is (None if hops == 1 else False)  # exhausted: converged=False
    knobs = {"max_hops", "loop.body.search.top_k", "loop.body.approve.keep_k", "loop.body.read.max_docs",
             "loop.body.audit.otherwise.auditor.rules"}  # fmt: skip
    assert knobs <= dict(m.named_parameters()).keys()
    m.max_hops, m.loop.body.approve.keep_k = 2, 8
    back = Workflow.load(m.save(tmp_path / "it.json"))
    assert back.spec_digest == Workflow.from_spec(m.to_spec()).spec_digest == m.spec_digest
    assert (back.loop.max_iter, back.loop.body.approve.keep_k) == (2, 8)
    read = back.loop.body.read  # deep hop reading around approved hits
    assert isinstance(read, KnowledgeExpand) and (read.per_doc, read.max_docs, read.window_chars) == (6, 3, 2400)
    m.loop.max_iter = 4  # writes through to the one source of truth
    assert m.max_hops == 4 and Workflow.from_spec(m.to_spec()).loop.max_iter == 4
    one = await IterativeRetrieve(DB, max_hops=1).invoke(KnowledgeQuery(query="q"))  # one hop: the whole budget,
    assert [w.alias for w in one.response.evidence.windows] == ["C1", "C2"]  # even when exhausted (hops == 3)
    assert len(audits) == min(hops, 2) and one.trace.by_path("loop.body.audit")[0].fired_branches == ["then"]


async def test_iterative_retrieve_reads_no_rejected_hit_screens_once_stops_on_repeat(kn, monkeypatch):
    sizes, queries = _screen(monkeypatch, "irrelevant"), iter(["b", " B "])

    async def audit(self, x):
        return HopAudit(missing_bridge="bridge", sufficient=False, next_query=next(queries))

    monkeypatch.setattr(HopAuditor, "forward", audit)
    kn.post("/knowledge/search").respond(200, json=hits(0, 1))  # every hop re-finds the same rejected hits
    out = await IterativeRetrieve(DB, max_hops=4).invoke(KnowledgeQuery(query="q"))
    assert out.response.evidence.windows == [] and sizes == [2, 0]  # no fallback read; rejected never re-screened
    assert len(out.trace.by_path("loop.body")) == 2  # " B " repeats the searched "b": the loop stops


async def test_hop_digest_is_a_short_excerpt_plus_bridge_facts(kn, monkeypatch):
    _screen(monkeypatch)
    audits = []

    async def audit(self, x):
        audits.append(x)
        return HopAudit(missing_bridge="", sufficient=True, next_query="")

    monkeypatch.setattr(HopAuditor, "forward", audit)
    text = "Mara Volden founded the guild. " + "Filler text. " * 40 + "She joined Tessaly Group in March 1907, 12 km away."
    text += " Done by 1911."
    kn.post("/knowledge/search").respond(200, json={**RELEASE, "objects": [{"reference": ref(0), "content": text}]})
    out = await IterativeRetrieve(DB).invoke(KnowledgeQuery(query="guild founder"))
    excerpt, facts = audits[0].evidence.split(": ", 1)[1].split(" | facts: ")
    assert len(out.trace.by_path("loop.body")) == 1 and out.response.evidence.windows[0].text == text  # full window kept
    assert excerpt == "Mara Volden founded the guild."  # the question-bearing sentence, <= DIGEST_CHARS
    head = retrieval.excerpt("x " * 400, "q")  # no focus word: the clipped head
    assert head.endswith("…") and len(head) == retrieval.DIGEST_CHARS
    assert facts.split("; ") == ["Tessaly Group", "March 1907", "12 km", "1911"]  # only what the excerpt lacks
    text = "In March 3, 1950 Émile Zola met Victor Hugo and Anna Karenina."  # no stopword/month name, no `and` merge
    assert retrieval.bridge_facts(text) == ["March 3, 1950", "Émile Zola", "Victor Hugo", "Anna Karenina"]
    for run in ("1," * 50_000, "A-" * 50_000, "Ab-" * 33_000):  # bounded quantifiers: linear, never quadratic
        start = time.perf_counter()
        retrieval.bridge_facts(run)
        assert time.perf_counter() - start < 0.5  # the quadratic version took > 120 s on 100k chars


async def test_search_screen_read_reasoning_searches_mechanisms_screens_transferable(kn, monkeypatch):
    queries: list[str] = []

    async def plan(self, req):
        assert req.schema_name == "MechanismQueries"
        planned = {"mechanisms": ["dynamic programming", "Bellman equation"], "lexical": "Q"}
        return LLMResponse(text=json.dumps(planned), model="f")

    async def screen(self, x):  # no `relevance` axis: approve ranks on `transferable_mechanism`
        return ScoredBatchOut(items=[ScoredItem(index=i, scores={"transferable_mechanism": _decision("relevant")})
                                     for i in range(len(x.items))])  # fmt: skip

    def search(r):
        queries.append(json.loads(r.content)["query"])
        return respx.MockResponse(200, json=hits(len(queries)))

    monkeypatch.setattr(Agent, "_generate", plan)
    monkeypatch.setattr(DecisionBatchScorer, "forward", screen)
    kn.post("/knowledge/search").mock(side_effect=search)
    m = SearchScreenRead(DB, reasoning=True)
    out = await m.invoke(KnowledgeQuery(query="q"))
    assert sorted(queries) == ["Bellman equation", "Q", "dynamic programming"] and len(out.response.windows) == 3  # no "q"
    assert m.expand and list(m.screen.axes) == ["transferable_mechanism"]
    back = Workflow.from_spec(m.to_spec())
    assert back.spec_digest == m.spec_digest and back.reasoning and back.planner.output is MechanismQueries
    legal = SearchScreenRead(DB, reasoning=True, exceptions=True)
    assert list(legal.screen.axes) == ["transferable_mechanism", "authority_or_exception"]
    assert not SearchScreenRead(DB, expand=True).planner.reasoning


@pytest.mark.parametrize(("mode", "label", "relevant", "fired", "sql"), [
    ("routed", "text", "relevant", "text", 0), ("routed", "tabular", "relevant", "tabular", 1),
    ("routed", "text?", "relevant", "tabular", 1),  # uncertain route: run both
    ("fallback", None, "relevant", "then", 0), ("fallback", None, "irrelevant", "otherwise", 1),
    ("fallback", None, "relevant?", "otherwise", 1),  # an uncertain relevant window does not skip the SQL
    ("always", None, "", None, 1),
])  # fmt: skip
async def test_hybrid_tabular_modes_gate_the_sql_branch(kn, monkeypatch, mode, label, relevant, fired, sql):
    _screen(monkeypatch, relevant)
    plans = []

    async def plan(self, req):
        plans.append(req)
        return LLMResponse(text=json.dumps({"rationale": "", "sql": "SELECT a FROM t"}), model="f")

    async def decide(self, x):
        return _decision(label)

    monkeypatch.setattr(Agent, "_generate", plan)
    monkeypatch.setattr(DecisionAgent, "forward", decide)
    kn.post("/knowledge/search").respond(200, json=hits(0))
    rows = {"sql": "SELECT a FROM t", "columns": [{"name": "a"}], "rows": [[1]]}
    kn.post("/knowledge/tabular/query").respond(200, json=rows)
    m = HybridTabularRetrieve(DB, catalog="  table t (1 rows): a\n    a values: 'x'", tabular_mode=mode)
    out = await m.invoke(KnowledgeQuery(query="q"))
    assert len(plans) == sql and out.response.table.rows == [[1]] * sql and len(out.response.evidence.windows) == 1
    if fired is not None:
        assert out.trace.by_path("table")[0].fired_branches == [fired]
    back = Workflow.from_spec(m.to_spec())
    assert back.spec_digest == m.spec_digest and back.tabular_mode == mode and back.output is m.output
    assert type(back.table) is {"routed": Router, "fallback": Guard}.get(mode, type(m.table))
    if mode == "routed":  # the router decides over the compact schema (table lines, no enum values)
        assert back.table.selector.decide.pinned_rules == ("The database's tables: table t (1 rows): a",)
        back.table.selector.decide.criteria = {"table": "Rows.", "text": "Passages."}  # a trained-in key rename
        with pytest.raises(BuildError, match="port_mismatch.*route labels"):
            Workflow.from_spec(back.to_spec())


def test_search_screen_read_primary_axis_filters_and_planner_config_round_trip(monkeypatch, tmp_path):
    def d(choice: str, p: float) -> DecisionOut:
        return DecisionOut(choice=choice, confidence=p, probabilities={"relevant": p}, entropy=0.0, needs_escalation=False)

    ev = [Evidence(alias=f"C{i + 1}", handle="h", title="", receipt="") for i in range(2)]
    scores = [ScoredItem(index=0, scores={"transferable_mechanism": d("irrelevant", 0.2), "relevance": d("relevant", 0.9)}),
              ScoredItem(index=1, scores={"transferable_mechanism": d("relevant", 0.8), "relevance": d("irrelevant", 0.1)})]
    x = Screened(query="q", evidence=ev, scores=scores)
    assert approve(x).aliases == ["C2"] and approve(x, axis="relevance").aliases == ["C1"]  # default: the mechanism axis
    resorted = [ScoredItem(index=s.index, scores=dict(sorted(s.scores.items()))) for s in scores]  # canonical_json order
    assert approve(Screened(query="q", evidence=ev, scores=resorted)).aliases == ["C2"]  # never the dict order
    with pytest.raises(BuildError, match=r"invalid_spec.*primary_axis 'relevance' is not a screened axis"):
        SearchScreenRead("db", reasoning=True, primary_axis="relevance").build()
    narrow = SearchScreenRead("db", expand=True, keep_k=12)
    narrow.merge.screen_k = 8
    with pytest.raises(BuildError, match=r"invalid_spec.*merge.screen_k 8 < approve.keep_k 12"):
        narrow.build()
    m = SearchScreenRead("db", reasoning=True, primary_axis="transferable_mechanism")
    back = Workflow.load(m.save(tmp_path / "ssr.json"))
    assert back.spec_digest == m.spec_digest and back.approve.primary_axis == "transferable_mechanism"
    cfg = back.planner.config  # the reasoning planner: luna/low by default, still a trainable config
    assert (cfg.model, cfg.reasoning_effort) == ("luna", "low") and "planner.config" in dict(m.named_parameters())
    assert SearchScreenRead("db", expand=True).planner.config.model == "fast"
    seen: dict[str, Any] = {}

    def search(db: str, **kw: Any) -> knowledge.KnowledgeSearch:  # pass-through to the KnowledgeSearch filters
        seen.update(kw)
        return knowledge.KnowledgeSearch(db, top_k=kw["top_k"])

    monkeypatch.setattr(retrieval, "KnowledgeSearch", search)
    SearchScreenRead("db", source="src", kinds=("Element",), per_source=2)
    assert seen == {"top_k": 16, "source": "src", "kinds": ("Element",), "per_source": 2}


@pytest.mark.parametrize(("per_hop", "sql"), [
    (("relevant",), 0), (("irrelevant",), 1),
    (("relevant?",), 1),  # an uncertain hop-1 hit still runs the SQL
    (("irrelevant", "relevant"), 1),  # the gate is hop 1's screen: a later relevant hop does not skip the SQL
])  # fmt: skip
async def test_iterative_retrieve_runs_sql_only_when_hop_1_finds_no_relevant_text(kn, monkeypatch, tmp_path, per_hop, sql):
    plans, choices = [], iter(per_hop)

    async def screen(self, x):
        c = next(choices)
        return ScoredBatchOut(items=[ScoredItem(index=i, scores={"relevance": _decision(c)}) for i in range(len(x.items))])

    async def plan(self, req):
        plans.append(req)
        return LLMResponse(text=json.dumps({"rationale": "", "sql": "SELECT a FROM t"}), model="f")

    async def audit(self, x):
        done = len(x.searched) >= len(per_hop)
        return HopAudit(missing_bridge="", sufficient=done, next_query=f"q{len(x.searched)}")

    monkeypatch.setattr(DecisionBatchScorer, "forward", screen)
    monkeypatch.setattr(Agent, "_generate", plan)
    monkeypatch.setattr(HopAuditor, "forward", audit)
    by_query = {"q": hits(0), "q1": hits(1)}
    kn.post("/knowledge/search").mock(side_effect=lambda r: respx.MockResponse(200, json=by_query[json.loads(r.content)["query"]]))
    kn.post("/knowledge/tabular/query").respond(200, json={"sql": "", "columns": [{"name": "a"}], "rows": [[1]]})
    m = IterativeRetrieve(DB, tabular="  table t (1 rows): a")
    out = await m.invoke(KnowledgeQuery(query="q"))
    read = sum(c.startswith("relevant") for c in per_hop)
    assert len(plans) == sql and out.response.table.rows == [[1]] * sql and len(out.response.evidence.windows) == read
    assert out.trace.by_path("table")[0].fired_branches == [["then", "otherwise"][sql]]
    back = Workflow.load(m.save(tmp_path / "it.json"))
    assert back.spec_digest == m.spec_digest and back.tabular_mode == "fallback" and isinstance(back.table, Guard)
    assert back.loop.body.audit.otherwise.auditor.config.reasoning_effort == "none"
    routed = IterativeRetrieve(DB, tabular="  table t (1 rows): a", tabular_mode="routed")
    assert isinstance(Workflow.from_spec(routed.to_spec()).table, Router)
    assert IterativeRetrieve(DB).table.input.__name__ == "_Gate"  # text-only: the $0 empty table behind the gate
