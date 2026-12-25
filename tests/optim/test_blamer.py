"""Blamer screens, LLM validation/re-crediting, and sparse pullback."""

from __future__ import annotations

import math

import pytest

from operad.core.parameters import ChoiceConstraint, NumericConstraint
from operad.eval.evaluate import run_samples
from operad.eval.seam import PAUSED, EvalContext, EvalOutcome, Sample
from operad.optim import Blamer, BlameVerdict, pullback
from operad.optim.blamer import _external, gold_answer_text
from operad.optim.gradient import TextualGradient
from operad.runtime.context import current_context
from operad.runtime.trace import TraceFrame
from operad.utils.errors import WorkflowPaused
from tests.optim.fakes import FakeWorkflow, Frame, Param, ScriptedLeaf, Trace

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
    err = "GatewayError: gateways_ai 503: Service Unavailable"  # parents-first: the root composite re-raised the leaf's error
    root = Frame("", node_kind="composite", composite_kind="sequential", error=err)
    trace = Trace(frames=[root, Frame("planner", error=err), Frame("answer")])
    v = await Blamer(llm(node_path="answer")).blame(ctx(trace), FAIL)
    assert (v.kind, v.target_paths) == ("external_service", ["planner"])


async def test_control_flow_screen() -> None:
    loop = Frame("refine", node_kind="composite", composite_kind="loop", output_dump={"converged": False})
    assert (await Blamer().blame(ctx(Trace(frames=[Frame("draft"), loop])), FAIL)).kind == "control_flow"


async def test_capped_retrieval_loop_feeding_a_writer_is_blamed_not_control_flow() -> None:
    loop = Frame("hop", node_kind="composite", composite_kind="loop", output_dump={"converged": False})
    trace = Trace(frames=[loop, Frame("hop.body.search", node_kind="platform", output_dump={"hits": ["notice period is 30 days"]}),
                          Frame("hop.body.auditor"), Frame("answer", output_dump={"text": "45 days"})],
                  edges=[("hop.body.search", "hop.body.auditor"), ("hop.body.auditor", "answer")])  # fmt: skip
    leaf = llm(node_path="answer")
    v = await Blamer(leaf).blame(ctx(trace), FAIL)
    assert (v.kind, v.target_paths) == ("node", ["answer"]) and "loop `hop` hit its iteration cap" in leaf.seen[0].critique


async def test_terminal_capped_loop_is_control_flow() -> None:
    loop = Frame("answer", node_kind="composite", composite_kind="loop", output_dump={"converged": False})
    trace = Trace(frames=[Frame("search", node_kind="platform"), loop, Frame("answer.body.writer"), Frame("answer.body.check", node_kind="transform")],
                  edges=[("search", "answer.body.writer"), ("answer.body.writer", "answer.body.check")])  # fmt: skip
    v = await Blamer(llm(node_path="answer.body.writer")).blame(ctx(trace), FAIL)
    assert (v.kind, v.target_paths) == ("control_flow", ["answer"])


async def test_data_gap_abstains_and_pullback_empty() -> None:
    trace = rag_trace(evidence="the contract renews annually")
    v = await Blamer().blame(ctx(trace), FAIL)
    assert (v.kind, v.target_paths) == ("data_gap", ["search"])
    assert pullback(v, trace, {"planner.task": Param("planner.task", "task", "t")}) == {}
    # gold content = answer-bearing fields only: record ids/metadata numbers never count as key content
    row = {"id": "q_0042", "gold_answer": "30 days", "gold_doc_ids": "['d17', 'd18']", "page": "120", "year": "2015"}
    assert gold_answer_text(row) == "30 days" and gold_answer_text({"doc_id": "d1", "note": "x"}) == "x"
    assert (await Blamer().blame(ctx(rag_trace(), expected=row), FAIL)).kind != "data_gap"
    assert (await Blamer().blame(ctx(trace, expected=row), FAIL)).kind == "data_gap"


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


async def test_platform_blame_pulled_back_to_planner_unless_retrieval_miss() -> None:
    v = await Blamer(llm(node_path="search")).blame(ctx(rag_trace()), FAIL)
    assert v.target_paths == ["planner"]
    v = await Blamer(llm(node_path="search", failure_tag="retrieval_miss")).blame(ctx(rag_trace()), FAIL)
    assert v.target_paths == ["search"] and v.failure_tag == "retrieval_miss"


async def test_invalid_llm_path_falls_back_to_heuristic() -> None:
    v = await Blamer(llm(node_path="ghost")).blame(ctx(rag_trace()), FAIL, critique="answer misread evidence")
    assert v.kind == "node" and v.target_paths == ["answer"]
    v = await Blamer().blame(ctx(rag_trace()), FAIL, critique="bad final text")
    assert v.target_paths == ["answer"]  # last cognitive frame


def test_pullback_is_sparse_and_dispatches_by_tag() -> None:
    params = {
        p: Param(p, k, v)
        for p, k, v in [
            ("planner.task", "text", "t"),
            ("planner.config", "config", None),
            ("answer.rules", "rules", []),
            ("answer.criteria", "criteria", {}),
            ("answer.confidence_threshold", "float", 0.7),
            ("search.top_k", "hyper", 8),
        ]
    }
    params["planner.rules"] = Param("planner.rules", "rules", [], requires_grad=False)
    params["answer.confidence_threshold"].constraint = NumericConstraint(min=0.0, max=1.0)
    params["search.top_k"].constraint = ChoiceConstraint(choices=(4, 8, 16))

    def grads(node: str, tag: str = "no_fault") -> set[str]:
        v = BlameVerdict(kind="node", target_paths=[node], targeted_critiques={node: "c"}, failure_tag=tag, severity=0.8)
        return set(pullback(v, rag_trace(), params))

    assert grads("planner") == {"planner.task"} and grads("planner", "capacity") == {"planner.config"}
    params["planner.config"].requires_grad = False  # frozen config falls back to prompt params
    assert grads("planner", "capacity") == {"planner.task"}
    assert grads("answer", "decision_boundary") == {"answer.criteria", "answer.confidence_threshold"}
    assert grads("pick", "retrieval_miss") == {"search.top_k"}  # transform -> upstream producer's knobs
    params["search.top_k"].requires_grad = False  # frozen knobs: the query writer gets the prompt edit
    assert grads("search", "retrieval_miss") == {"planner.task"} and grads("answer", "capacity") == {"answer.rules"}
    params["search.top_k"].requires_grad, params["search.top_k"].constraint = True, None  # unconstrained: not proposable
    assert grads("search", "retrieval_miss") == {"planner.task"}


def test_pullback_merges_map_items_into_one_gradient() -> None:
    trace = Trace(frames=[Frame("extract", iteration_or_item_index=i) for i in range(3)])
    crits = {f"extract[{i}]": f"item {i} wrong" for i in range(3)}
    v = BlameVerdict(kind="node", target_paths=["extract"], targeted_critiques=crits, severity=0.9)
    grads = pullback(v, trace, {"extract.task": Param("extract.task", "text", "t")})
    assert list(grads) == ["extract.task"]
    assert grads["extract.task"].message.count("wrong") == 3 and grads["extract.task"].severity == 0.9


async def test_summaries_use_full_prompt_and_head_tail_clip() -> None:
    class Registry(Trace):
        def full_prompt(self, f: Frame) -> str:
            return f"PREFIX {f.rendered_prompt}"

    long = "x" * 600 + " [EXCEPTION] unless terminated"
    trace = Registry(frames=[Frame("answer", rendered_prompt="suffix", output_dump={"text": long})])
    leaf = llm(node_path="answer", failure_tag="precision_spill")
    v = await Blamer(leaf).blame(ctx(trace), FAIL)
    (node,) = leaf.seen[0].nodes
    assert node.prompt == "PREFIX suffix" and "[EXCEPTION] unless terminated" in node.output and len(node.output) == 445
    assert v.failure_tag == "precision_spill"
    assert (await Blamer(pass_threshold=0.5).blame(ctx(trace), EvalOutcome(score=0.6))).kind == "no_fault"
    assert (await Blamer().blame(ctx(trace), EvalOutcome(score=0.6))).kind == "node"


async def test_wave3_external_first_novel_gap_screen_guardrail_and_screen_summary() -> None:
    loop = Frame("refine", node_kind="composite", composite_kind="loop", output_dump={"converged": False})
    down = Frame("search", node_kind="platform", output_dump={"items": []}, error="KnowledgeError: knowledge 503: unavailable")
    for trace, err in ((Trace(frames=[loop]), "GatewayError: gateways_ai 503: down"), (Trace(frames=[down, loop]), None)):  # outage beats the stop
        run = EvalContext(sample_id="s", input="q", predicted="", expected="x", trace=trace, error=err)
        assert (await Blamer().blame(run, FAIL)).kind == "external_service"

    def rag(q: str, evidence: str, gold: str, out: dict, hits: int = 3) -> EvalContext:
        frames = [Frame("search", node_kind="platform", input_dump={"query": q}, output_dump={"hits": [evidence]},
                        minted_citations=[f"c{i}" for i in range(hits)]), Frame("answer", output_dump=out)]  # fmt: skip
        return EvalContext(sample_id="s", input={"question": q}, predicted="", expected=gold, trace=Trace(frames=frames))

    lacks = [
        ("Who must approve termination requests?", "termination requests must be filed",
         "Termination requests must be approved by the board"),
        ("When is the claim due?", "see section 5 on travel", "Submit within 5 business days via the approvals portal"),
        ("What was the revenue change from 2018 to 2019?", "revenue 2019: 410; 2018: 395", "20"),
    ]  # question words never count; a stray `5` no longer hides absent words; a figure no operands derive
    for q, ev, gold in lacks:
        assert (await Blamer().blame(rag(q, ev, gold, {"answer": "not found"}), FAIL)).kind == "data_gap"
    derivable = ("What was the revenue change from 2018 to 2019?", "revenue 2019: 120; 2018: 100", "20")
    assert (await Blamer().blame(rag(*derivable, {"answer": "not found"}), FAIL)).kind == "node"  # 120 - 100
    for hits, kind in ((8, "data_gap"), (3, "node")):  # LLM blames a search that already cast a wide, on-topic net
        v = await Blamer(llm(node_path="search", failure_tag="retrieval_miss")).blame(rag(*lacks[0], {}, hits=hits), FAIL)
        assert v.kind == kind

    scores = [{"index": i, "scores": {"relevance": {"choice": c}}} for i, c in enumerate(("relevant", "irrelevant", "relevant"))]
    trace = Trace(frames=[Frame("screen", rendered_prompt="relevance: " + "c" * 700, output_dump={"items": scores})])
    leaf = llm(node_path="screen", failure_tag="decision_boundary")
    await Blamer(leaf).blame(ctx(trace), FAIL)
    (node,) = leaf.seen[0].nodes
    assert node.output == "relevance: relevant=[0, 2], irrelevant=[1]" and node.prompt == "relevance: " + "c" * 700
    axes = {"relevance": {"instructions": "?", "criteria": {"relevant": "on topic", "irrelevant": "off"}}}
    trace.frames[0].input_dump = {"axes": axes}
    fail = EvalOutcome(score=0.0, gradient=TextualGradient(message="missed facts", by_field={"fact_2": "absent"}))
    await Blamer(leaf).blame(ctx(trace), fail)
    (node,) = leaf.seen[1].nodes
    assert node.output == "relevance: relevant=[0, 2], irrelevant=[1] [criteria relevant: on topic | irrelevant: off]"
    assert leaf.seen[1].critique == "missed facts\nPer field: fact_2: absent"  # per-fact verdicts reach the blamer
    stamped = Frame("search", node_kind="platform", error="external_service: KnowledgeError: index warming")
    v = await Blamer(leaf).blame(ctx(Trace(frames=[stamped, Frame("answer")])), FAIL)  # engine E6 fail-soft stamp
    assert (v.kind, v.target_paths) == ("external_service", ["search"])


def test_numeric_gap_needs_gold_derivable_from_evidence() -> None:
    from operad.optim.blamer import _evidence_lacks
    from operad.runtime.trace import TraceFrame

    def lacks(gold: str, evidence: str) -> bool:
        ev = TraceFrame(node_path="search", node_kind="platform", node_class="K", output_dump={"hits": [evidence]})
        q = {"question": "What were the segment's net sales in 2010?"}
        return _evidence_lacks({"gold_answer": gold}, [ev], question=q)

    assert lacks("13235.0", "Segment net sales 2010: 8,246")  # a present operand alone is no derivation
    assert not lacks("3315.0", "net sales: 1,570 (Q1) and 1,745 (Q2)")  # 1,570 + 1,745
    assert not lacks("-25", "pension cost ratio -0.25 [C4]")  # -25% vs -0.25: scale-insensitive
    assert not lacks("100100000", "net sales were $100.1 million [C2]")  # base units vs millions: unit-insensitive
    assert lacks("100900000", "net sales were $100.1 million [C2]")  # a unit rescale is a direct match only (0.1%)


@pytest.mark.parametrize(("verify", "owner"), [(True, "verify"), (False, "fast")])
async def test_guard_branch_blame_credits_the_deciding_producer(verify: bool, owner: str) -> None:
    gate = ["verify"] if verify else []  # `ConfidenceCascade`: fast -> [verify] -> $0 check -> Guard `escalate`
    frames = [Frame("fast"), *map(Frame, gate), Frame("check", node_kind="transform"),
              Frame("escalate", node_kind="composite", composite_kind="router"), Frame("escalate.otherwise", node_kind="transform"),
              Frame("format")]  # fmt: skip  # `format`: the heuristic fallback (last cognitive frame) would pick it
    edges = [(u, d) for u in ("fast", "check", *gate) for d in ("escalate.then.frontier", "escalate.otherwise")]
    edges += [("fast", "check"), ("escalate.otherwise", "format"), ("escalate.then.frontier", "format")]
    trace = Trace(frames=frames, edges=edges, unfired={"escalate": ["escalate.then"]})
    v = await Blamer(llm(node_path="escalate.then", failure_tag="decision_boundary")).blame(ctx(trace), FAIL)
    assert (v.kind, v.target_paths) == ("node", [owner])


async def test_readerror_is_external_and_service_outputs_are_no_evidence() -> None:
    trace = Trace(frames=[Frame("planner", error="ReadError: peer closed"), Frame("answer")])
    assert (await Blamer().blame(ctx(trace), FAIL)).kind == "external_service"
    solve = Frame("solve", node_kind="platform", node_class="SolveNode", output_dump={"objective": 1.0})
    trace = Trace(frames=[Frame("planner"), solve, Frame("answer")], edges=[("planner", "solve"), ("solve", "answer")])
    assert (await Blamer().blame(ctx(trace), FAIL)).kind == "node"  # no retrieval ran: no data gap


async def test_paused_run_abstains_as_control_flow() -> None:
    def fn(x, _):  # the run reached `answer`, then paused at the `review` ApprovalGate
        current_context().trace.frames.append(TraceFrame(node_path="answer", node_kind="cognitive", node_class="Writer"))
        raise WorkflowPaused("cid", "review", {}, "Approve?")

    [(c, o)] = await run_samples(FakeWorkflow({}, fn), [Sample(id="s", input={"q": "notice?"}, expected="30 days")], None)
    v = await Blamer(llm(node_path="answer")).blame(c, o)
    assert c.error.startswith(PAUSED) and (v.kind, v.target_paths) == ("control_flow", [])


async def test_trimmed_stragglers_are_no_outage() -> None:
    trimmed = Frame("search", node_kind="platform", error="degraded: trimmed stragglers: 503")
    leaf = llm(node_path="answer", failure_tag="precision_spill")
    v = await Blamer(leaf).blame(ctx(Trace(frames=[trimmed, Frame("answer")])), FAIL)
    assert (v.kind, v.target_paths) == ("node", ["answer"])  # straggler grace kept the other searches
    assert not _external("degraded: trimmed stragglers: 503")  # fit's outage pairing reads the same rule
    outage = Frame("search", node_kind="platform", error="external_service: 503 database_unavailable")
    assert (await Blamer(leaf).blame(ctx(Trace(frames=[outage, Frame("answer")])), FAIL)).kind == "external_service"


async def test_multihop_early_stop_blames_auditor_or_planner_instead_of_data_gap() -> None:
    # HopAuditor returned sufficient=True inside a Loop while evidence lacks gold -> blame auditor, not data_gap
    loop = Frame("hop", node_kind="composite", composite_kind="loop", output_dump={"converged": True})
    search = Frame("hop.body.search", node_kind="platform", input_dump={"query": "notice"}, output_dump={"hits": ["unrelated text"]})
    auditor = Frame("hop.body.auditor", node_class="HopAuditor", output_dump={"sufficient": True, "next_query": ""})
    trace = Trace(frames=[loop, search, auditor, Frame("answer", output_dump={"text": "45 days"})])
    v = await Blamer().blame(ctx(trace, expected="30 days"), FAIL)
    assert (v.kind, v.target_paths, v.failure_tag) == ("node", ["hop.body.auditor"], "decision_boundary")
    # Even when LLM returns data_gap on an early-stopped loop, override to blame the auditor
    v2 = await Blamer(llm(kind="data_gap")).blame(ctx(trace, expected="30 days"), FAIL)
    assert (v2.kind, v2.target_paths) == ("node", ["hop.body.auditor"])
    # QueryPlanner inside an early-stopped loop (no sufficient=True field) -> blame planner
    planner = Frame("hop.body.planner", node_class="QueryPlanner", output_dump={"lexical": "notice"})
    v3 = await Blamer().blame(ctx(Trace(frames=[loop, planner, search, Frame("answer")]), expected="30 days"), FAIL)
    assert (v3.kind, v3.target_paths, v3.failure_tag) == ("node", ["hop.body.planner"], "retrieval_miss")
    # Capped loop feeding a writer (exhausted max_iter, never sufficient=True) with missing evidence -> still data_gap
    capped = Frame("hop", node_kind="composite", composite_kind="loop", output_dump={"converged": False})
    aud_no = Frame("hop.body.auditor", node_class="HopAuditor", output_dump={"sufficient": False, "next_query": "q2"})
    capped_trace = Trace(
        frames=[capped, search, aud_no, Frame("answer")],
        edges=[("hop.body.search", "hop.body.auditor"), ("hop.body.auditor", "answer")],
    )
    v4 = await Blamer().blame(ctx(capped_trace, expected="30 days"), FAIL)
    assert v4.kind == "data_gap"


def test_pullback_multi_node_credit_and_step_up_config() -> None:
    from operad.core.config import Configuration
    from operad.optim.backward import step_up_config

    params = {"planner.task": Param("planner.task", "text", "t"), "answer.rules": Param("answer.rules", "rules", [])}
    # Distinct nodes + two targets ("search" pulls back to "planner") merge without overwriting
    v = BlameVerdict(
        kind="node",
        target_paths=["planner", "search", "answer"],
        targeted_critiques={"planner": "broaden query", "search": "missing entity", "answer": "cite source"},
        severity=0.8,
    )
    grads = pullback(v, rag_trace(), params)
    assert set(grads) == {"planner.task", "answer.rules"}
    assert "broaden query" in grads["planner.task"].message and "missing entity" in grads["planner.task"].message
    assert grads["answer.rules"].message == "cite source"
    assert step_up_config(Configuration(model="gpt-6-luna", reasoning_effort="none")).reasoning_effort == "low"
    assert step_up_config(Configuration(model="gpt-6-luna", reasoning_effort="high")).model == "gpt-6.1-terra"
    assert step_up_config(Configuration(model="gpt-6.1-terra", reasoning_effort="high")).model == "gpt-6.1-sol"
    assert step_up_config(Configuration(model="gpt-6.1-sol", reasoning_effort="high")) is None
