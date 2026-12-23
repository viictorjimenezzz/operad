"""Canonical `to_io_graph` projection: decision badges, pinned rules, fired router edges, loop back edges."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from operad import DecisionAgent, DecisionBatchScorer, Fn, Guard, Loop, Map, Router, Sequential, from_spec, tool
from operad.agents.retrieval import IterativeRetrieve, SearchScreenRead
from operad.core import Configuration
from operad.platform.knowledge import KnowledgeRead, KnowledgeSearch
from operad.ir.views import execution_envelope, to_io_graph
from operad.runtime.trace import TraceFrame, WorkflowTrace
from operad.utils.hashing import sha256_hex
from tests.engine.conftest import FakeLeaf


class Q(BaseModel):
    text: str


class N(BaseModel):
    n: int = 0


class Label(BaseModel):
    label: Literal["a", "b"]


class Pick(FakeLeaf):
    input, output = Q, Label
    fn = staticmethod(lambda x: {"label": "a"})


class Echo(FakeLeaf):
    input, output = Q, Q
    fn = staticmethod(lambda x: {"text": x.text})


def inc(s: N) -> N:
    return N(n=s.n + 1)


def by_path(graph: dict) -> dict:
    return {n["path"]: n for n in graph["nodes"]}


def test_decision_leaf_badge_and_pinned_rules():
    rules = ("Never guess.",)
    g = Sequential(Echo(), DecisionAgent(input=Q, pinned_rules=rules)).to_io_graph()
    d = by_path(g)["1"]
    assert d["is_decision_leaf"] and d["model"] == "s1-decision"
    assert d["decision"] == {"confidence_threshold": 0.7, "criteria": ["yes", "no"]}
    assert d["pinned_rules"] == ["Never guess."] and d["pinned_rules_sha256"] == sha256_hex(list(rules))
    assert {"name": "confidence_threshold", "kind": "float", "requires_grad": False} in d["trainable_params"]
    echo = by_path(g)["0"]
    assert not echo["is_decision_leaf"] and echo["pinned_rules_sha256"] is None and echo["model"] == "gpt-6-luna"
    assert any(e["edge_kind"] == "data" and (e["source"], e["target"]) == ("0", "1") for e in g["edges"])
    assert all(e["fired"] is None for e in g["edges"]) and all(n["trace_stats"] is None for n in g["nodes"])


async def test_router_fired_and_unfired_edges_with_trace():
    r = Router(Pick(), {"a": Echo(), "b": Echo()})
    out = await r(Q(text="hi"))
    g = to_io_graph(r.to_spec(), out.trace)
    assert by_path(g)[""]["router_branches"] == ["a", "b"]
    assert by_path(g)[""]["trace_stats"]["fired_branches"] == ["a"]
    branch = {e["target"]: e["fired"] for e in g["edges"] if e["edge_kind"] == "router_branch"}
    assert branch == {"a": True, "b": False}
    assert by_path(g)["a"]["trace_stats"]["executions"] == 1 and by_path(g)["b"]["trace_stats"] is None


async def test_loop_back_edge_and_loop_metadata():
    loop = Loop(Fn(inc, input=N, output=N), until=lambda s: s.n >= 3, max_iter=5)
    g = to_io_graph(loop.to_spec())
    assert by_path(g)[""]["loop"] == {"max_iter": 5, "until": "state.n >= 3"}
    (back,) = [e for e in g["edges"] if e["edge_kind"] == "loop_back"]
    assert (back["source"], back["target"], back["fired"]) == ("body", "", None)
    out = await loop(N())
    (back,) = [e for e in to_io_graph(loop.to_spec(), out.trace)["edges"] if e["edge_kind"] == "loop_back"]
    assert back["fired"] is True


class Labels(BaseModel):
    labels: list[Literal["a", "b"]]


class Joined(BaseModel):
    a: Q | None = None
    b: Q | None = None


class PickA(FakeLeaf):
    input, output = Q, Labels
    fn = staticmethod(lambda x: {"labels": ["a"]})


def first(j: Joined) -> Q:
    return j.a or j.b  # type: ignore[return-value]


async def test_merge_edges_fire_only_from_routes_that_ran():
    r = Router(PickA(), {"a": Echo(), "b": Echo()}, merge=Fn(first, input=Joined, output=Q))
    g = to_io_graph(r.to_spec(), (await r(Q(text="hi"))).trace)
    merged = {e["source"]: e["fired"] for e in g["edges"] if e["target"] == "merge" and e["edge_kind"] == "data"}
    assert merged == {"a": True, "b": False}  # a single-label Router takes no merge (rejected at build)


def _out(choice: str, p: float, entropy: float, escalate: bool = False) -> dict:
    probs = {"yes": p, "no": 1 - p} if choice in ("yes", "no") else {"relevant": p, "irrelevant": 1 - p}
    return {"choice": choice, "confidence": p, "probabilities": probs, "entropy": entropy, "needs_escalation": escalate}


def test_decision_trace_stats_aggregate_decision_out_and_scored_batch_axes():
    wf = Sequential(Echo(), DecisionAgent(input=Q))
    frames = [TraceFrame(node_path="0", node_kind="cognitive", node_class="Echo", output_dump={"text": "x"})]
    frames += [TraceFrame(node_path="1", node_kind="cognitive", node_class="DecisionAgent", output_dump=_out(c, p, e, esc))
               for c, p, e, esc in [("yes", 0.9, 0.2, False), ("no", 0.5, 0.6, True)]]  # fmt: skip
    g = by_path(to_io_graph(wf.to_spec(), WorkflowTrace(run_id="r", frames=frames)))
    assert g["0"]["trace_stats"]["decision"] is None
    d = g["1"]["trace_stats"]["decision"]
    assert d["n"] == 2 and d["escalations"] == 1 and "axes" not in d
    assert round(d["mean_confidence"], 6) == 0.7 and round(d["mean_entropy"], 6) == 0.4
    assert [(x["label"], round(x["mean_p"], 6)) for x in d["labels"]] == [("yes", 0.7), ("no", 0.3)]

    scorer = DecisionBatchScorer()
    items = [{"index": i, "scores": {"relevance": _out("relevant", p, 0.3, p < 0.7), "authority": _out("governing", 1.0, 0.0, True)}}
             for i, p in enumerate((0.8, 0.6))]  # fmt: skip
    frame = TraceFrame(node_path="", node_kind="cognitive", node_class="DecisionBatchScorer", output_dump={"items": items})
    d = by_path(to_io_graph(scorer.to_spec(), WorkflowTrace(run_id="r", frames=[frame])))[""]["trace_stats"]["decision"]
    assert d["n"] == 2 and d["escalations"] == 1  # top level = the first (relevance) axis, never pooled across axes
    axis, other = d["axes"]
    assert d["labels"] == axis["labels"] and (other["axis"], other["escalations"]) == ("authority", 2)
    assert axis["axis"] == "relevance" and axis["escalations"] == 1
    assert [(x["label"], round(x["mean_p"], 6)) for x in axis["labels"]] == [("relevant", 0.7), ("irrelevant", 0.3)]


class Hop(BaseModel):
    n: int = 0
    sufficient: bool = False
    next_query: str = ""


class Ask(BaseModel):
    n: int


class Pass(FakeLeaf):
    input, output = Hop, Hop
    fn = staticmethod(lambda s: s)


class ToAsk(FakeLeaf):
    input, output = Hop, Ask
    fn = staticmethod(lambda s: {"n": s.n})


class Auditor(FakeLeaf):
    input, output = Ask, Hop
    fn = staticmethod(lambda a: {"n": a.n + 1, "sufficient": a.n + 1 >= 2, "next_query": f"bridge {a.n + 1}"})


async def test_loop_iterations_converged_and_body_leaf_verdicts():
    for max_iter, done in ((3, 2), (2, 3)):  # `until` holds on iteration 2 (converged) / never within 2 (max_iter hit)
        loop = Loop(Sequential(Pass(), ToAsk(), Auditor()), until=lambda s, d=done: s.n >= d, max_iter=max_iter)
        g = by_path(to_io_graph(loop.to_spec(), (await loop(Hop())).trace))
        assert (g[""]["trace_stats"]["iterations"], g[""]["trace_stats"]["converged"]) == (2, done == 2)
        assert g["body.2"]["trace_stats"]["verdicts"] == [
            {"iteration": 0, "ok": False, "next_query": "bridge 1"}, {"iteration": 1, "ok": True, "next_query": "bridge 2"}]  # fmt: skip
        assert all(g[p]["trace_stats"]["verdicts"] is None for p in ("body", "body.0", "body.1"))  # pass-through / composite
    assert to_io_graph(loop.to_spec())["nodes"][0]["trace_stats"] is None


async def test_fired_flags_for_composite_decision_selector_and_guard():
    r = Router(Sequential(Echo(), Pick()), {"a": Echo(), "b": Echo()})
    g = to_io_graph(r.to_spec(), (await r(Q(text="hi"))).trace)
    assert {(e["source"], e["target"]): e["fired"] for e in g["edges"] if e["edge_kind"] == "router_branch"} == {("selector", "a"): True, ("selector", "b"): False}
    gd = Guard(lambda x: x.text == "hi", then=Echo(), otherwise=Echo())
    for text, fired in (("hi", "then"), ("no", "otherwise")):
        g = to_io_graph(gd.to_spec(), (await gd(Q(text=text))).trace)
        assert {e["target"]: e["fired"] for e in g["edges"] if e["edge_kind"] == "guard"} == {"then": fired == "then", "otherwise": fired == "otherwise"}
        assert by_path(g)[""]["trace_stats"]["iterations"] is None and by_path(g)[""]["trace_stats"]["converged"] is None


@tool
def double(n: int) -> int:
    """Double `n`."""
    return 2 * n


def test_envelope_bounds_loops_routers_maps_and_tools():
    two = lambda: Sequential(Echo(), Echo())
    body = Sequential(Echo(), Guard(lambda x: x.text == "", then=Echo(), otherwise=two()))
    cases = [(Loop(body, until=lambda s: s.text == "done", max_iter=3), 18, 3),  # 3 x (1 + max(1, 2)) x (draft + repair)
             (Router(Pick(), {"a": Echo(), "b": two()}), 6, 0),  # selector + costliest route
             (Router(PickA(), {"a": Echo(), "b": two()}, merge=Fn(first, input=Joined, output=Q)), 8, 0)]  # multi-label: all
    for wf, llm, hops in cases:
        e = execution_envelope(wf.to_spec())
        assert (e.max_llm_calls, e.max_hops, e.has_loops, e.per_item) == (llm, hops, hops > 0, {})
    e = Map(Echo()).envelope()
    assert (e.max_llm_calls, e.per_item, e.models) == (2, {"llm": [""]}, ["gpt-6-luna"])  # input-dependent item count
    e = execution_envelope(Echo(tools=[double], max_tool_rounds=2).to_spec())
    assert (e.max_llm_calls, e.has_tools, e.has_images, e.max_knowledge_calls) == (6, True, False, 0)  # 2 tool loops
    capped = Echo(config=Configuration(model="gpt-6-luna", max_output_tokens=64))  # one truncation retry per invocation
    assert execution_envelope(capped.to_spec()).max_llm_calls == 3


def test_envelope_platform_nodes_cascades_and_pinned_rules_digest():
    spec = IterativeRetrieve("kb", max_hops=3).to_spec()
    e = execution_envelope(spec)
    # 3 hops x (1 search + 2 x 3 document reads) + 1 head pin; a scorer's requests grow with its items; 3 x (2 + 1) LLM
    assert (e.max_llm_calls, e.max_knowledge_calls, e.max_service_calls, e.max_hops) == (9, 22, 0, 3)
    assert e.per_item == {"llm": ["loop.body.screen"]}  # knowledge calls stay hard bounds
    assert execution_envelope(SearchScreenRead("kb", expand=True).to_spec()).per_item == {"knowledge": ["search"], "llm": ["screen"]}
    dual = KnowledgeSearch("kb", kinds=["a", "b"], dual_search=True)  # a search per kind x mode
    for node, n in ((KnowledgeSearch("kb", kinds=["a", "b"]), 3), (dual, 5), (KnowledgeRead("kb"), 0)):  # + head pin; sidecar only
        assert execution_envelope(node.to_spec()).max_knowledge_calls == n
    assert (e.bound_databases, e.models, e.has_cascades, e.node_count) == (["kb"], ["gpt-6-luna", "s1-decision"], False, len(spec.nodes))
    data = spec.model_dump()  # class paths are matched as strings: nothing is imported
    for n in data["nodes"]:
        n["class_path"] = {"loop.body.read": "operad.platform.foundry:SolveNode",
                           "": "operad.agents.patterns:ConfidenceCascade"}.get(n["path"], n["class_path"])  # fmt: skip
    e = execution_envelope(type(spec).model_validate(data))
    assert (e.max_knowledge_calls, e.max_service_calls, e.has_cascades) == (4, 3, True)
    wf = Sequential(Echo(), DecisionAgent(input=Q, pinned_rules=("Never guess.",)))
    digest = execution_envelope(wf.to_spec()).pinned_rules_digest
    assert digest == wf.pinned_rules_digest() == from_spec(wf.to_spec()).pinned_rules_digest() != Echo().pinned_rules_digest()
