"""Blamer screens, LLM validation/re-crediting, and sparse pullback."""

from __future__ import annotations

import math

from operad.eval.seam import EvalContext, EvalOutcome
from operad.optim import Blamer, BlameVerdict, pullback
from tests.optim.fakes import Frame, Param, ScriptedLeaf, Trace

FAIL = EvalOutcome(score=0.0, tags=["wrong_answer"])


def rag_trace(evidence: str = "notice period is 30 days") -> Trace:
    return Trace(
        frames=[
            Frame("planner", input_dump={"q": "notice?"}, output_dump={"query": "notice"}),
            Frame("search", node_kind="platform", input_dump={"query": "notice"}, output_dump={"hits": [evidence]}),
            Frame("pick", node_kind="transform", output_dump={"hits": [evidence]}),
            Frame("answer", output_dump={"text": "45 days"}),
        ],
        edges=[("planner", "search"), ("search", "pick"), ("pick", "answer")],
    )


def ctx(trace: Trace, expected: str = "30 days") -> EvalContext:
    return EvalContext(sample_id="s", input={"q": "notice?"}, predicted="45 days", expected=expected, trace=trace)


def llm(**decision) -> ScriptedLeaf:
    return ScriptedLeaf(lambda _: {"kind": "node", "critique": "fix", **decision})


async def test_external_service_screen() -> None:
    trace = Trace(frames=[Frame("planner", error="HTTP 503 Service Unavailable"), Frame("answer")])
    v = await Blamer(llm(node_path="answer")).blame(ctx(trace), FAIL)
    assert (v.kind, v.target_paths) == ("external_service", ["planner"])


async def test_control_flow_screen() -> None:
    loop = Frame("refine", node_kind="composite", composite_kind="loop", output_dump={"converged": False})
    assert (await Blamer().blame(ctx(Trace(frames=[Frame("draft"), loop])), FAIL)).kind == "control_flow"


async def test_data_gap_abstains_and_pullback_empty() -> None:
    trace = rag_trace(evidence="the contract renews annually")
    v = await Blamer().blame(ctx(trace), FAIL)
    assert (v.kind, v.target_paths) == ("data_gap", ["search"])
    assert pullback(v, trace, {"planner.task": Param("planner.task", "task", "t")}) == {}


async def test_unrated_outcome_is_no_fault_and_numeric_evidence() -> None:
    v = await Blamer(llm(node_path="answer")).blame(ctx(rag_trace()), EvalOutcome(score=math.nan, tags=["unrated"]))
    assert v.kind == "no_fault" and v.severity == 0.0
    trace = rag_trace(evidence="the limit is 1,000.00")
    assert (await Blamer().blame(ctx(trace, expected="$1,000"), FAIL)).kind != "data_gap"


async def test_passing_outcome_is_no_fault() -> None:
    v = await Blamer(llm(node_path="answer")).blame(ctx(rag_trace()), EvalOutcome(score=1.0))
    assert v.kind == "no_fault" and v.severity == 0.0


async def test_llm_router_with_unfired_branch_credits_selector() -> None:
    trace = Trace(
        frames=[
            Frame("route", node_kind="composite", composite_kind="router"),
            Frame("route.selector", output_dump={"label": "chat"}),
            Frame("route.chat"),
        ],
        unfired={"route": ["route.legal"]},
    )
    for blamed in ("route", "route.legal"):
        v = await Blamer(llm(node_path=blamed)).blame(ctx(trace), FAIL)
        assert v.target_paths == ["route.selector"]


async def test_platform_blame_pulled_back_to_planner_unless_hyperparameter() -> None:
    v = await Blamer(llm(node_path="search")).blame(ctx(rag_trace()), FAIL)
    assert v.target_paths == ["planner"]
    v = await Blamer(llm(node_path="search", failure_tag="hyperparameter")).blame(ctx(rag_trace()), FAIL)
    assert v.target_paths == ["search"]


async def test_invalid_llm_path_falls_back_to_heuristic() -> None:
    v = await Blamer(llm(node_path="ghost")).blame(ctx(rag_trace()), FAIL, critique="answer misread evidence")
    assert v.kind == "node" and v.target_paths == ["answer"]
    v = await Blamer().blame(ctx(rag_trace()), FAIL, critique="bad final text")
    assert v.target_paths == ["answer"]  # last cognitive frame


def test_pullback_is_sparse_and_config_needs_capacity_tag() -> None:
    params = {
        p: Param(p, k, v)
        for p, k, v in [
            ("planner.task", "task", "t"),
            ("planner.config", "configuration", None),
            ("answer.rules", "rules", []),
            ("search.top_k", "top_k", 8),
        ]
    }
    params["planner.rules"] = Param("planner.rules", "rules", [], requires_grad=False)
    v = BlameVerdict(kind="node", target_paths=["planner"], targeted_critiques={"planner": "c"}, severity=0.8)
    assert set(pullback(v, rag_trace(), params)) == {"planner.task"}
    v = v.model_copy(update={"failure_tag": "capacity"})
    assert set(pullback(v, rag_trace(), params)) == {"planner.task", "planner.config"}
    v = BlameVerdict(kind="node", target_paths=["pick"], targeted_critiques={"pick": "c"}, failure_tag="hyperparameter")
    assert set(pullback(v, rag_trace(), params)) == {"search.top_k"}  # transform -> upstream producer


def test_pullback_merges_map_items_into_one_gradient() -> None:
    trace = Trace(frames=[Frame("extract", iteration_or_item_index=i) for i in range(3)])
    crits = {f"extract[{i}]": f"item {i} wrong" for i in range(3)}
    v = BlameVerdict(kind="node", target_paths=["extract"], targeted_critiques=crits, severity=0.9)
    grads = pullback(v, trace, {"extract.task": Param("extract.task", "task", "t")})
    assert list(grads) == ["extract.task"]
    assert grads["extract.task"].message.count("wrong") == 3 and grads["extract.task"].severity == 0.9
