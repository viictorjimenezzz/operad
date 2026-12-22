"""Canonical `to_io_graph` projection: decision badges, pinned rules, fired router edges, loop back edges."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel

from operad import DecisionAgent, Fn, Loop, Router, Sequential
from operad.ir.views import to_io_graph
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
    assert merged == {"a": True, "b": False}
    single = Router(Pick(), {"a": Echo(), "b": Echo()}, merge=Echo())
    assert not any(e["target"] == "merge" for e in to_io_graph(single.to_spec())["edges"] if e["edge_kind"] == "data")
