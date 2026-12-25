"""Kernel invariants (offline, sub-second): parameters, tracing, operators, zero-pickle spec IR."""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import re
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

import pytest
import respx
from pydantic import BaseModel, ValidationError

import operad
from operad.core import Configuration, Fn, Guard, Loop, Map, Parallel, Router, Select, Sequential, Workflow
from operad.core.agent import Agent
from operad.core.build import compatible, field_type
from operad.core.llm import LLMResponse
from operad.core.module import Module
from operad.core.operators import MapIn
from operad.core.render import static_prefix
from operad.ir.spec import WorkflowBundle, from_spec, load, type_spec
from operad.runtime import WorkflowTrace, run_context
from operad.runtime.context import current_context
from operad.runtime.effects import effect
from operad.runtime.fanout import Trimmed, bounded, gather, grace
from operad.utils.cassette import CassetteSession
from operad.utils.errors import BuildError, CassetteMiss
from operad.utils.hashing import canonical_json, sha256_hex
from tests.engine.conftest import FakeLeaf


class Q(BaseModel):
    text: str


class A(BaseModel):
    text: str
    score: float = 0.0


class Pair(BaseModel):
    left: str
    right: str


class Both(BaseModel):
    up: A
    low: A


class Label(BaseModel):
    label: Literal["a", "b"]


class Upper(FakeLeaf):
    input, output = Q, A
    task = "Upper-case the text."
    fn = staticmethod(lambda x: {"text": x.text.upper()})


class Lower(FakeLeaf):
    input, output = Q, A
    fn = staticmethod(lambda x: {"text": x.text.lower()})


class Joiner(FakeLeaf):
    input, output = Pair, A
    fn = staticmethod(lambda x: {"text": f"{x.left}|{x.right}"})


class Boom(FakeLeaf):
    input, output = Q, A
    fn = staticmethod(lambda x: 1 / 0)


class Pick(FakeLeaf):
    input, output = Q, Label
    fn = staticmethod(lambda x: {"label": "a" if x.text.startswith("a") else "b"})


def inc(a: A) -> A:
    return A(text=a.text, score=a.score + 1)


def ident(a: A) -> A:
    return a


def pick_up(b: Both) -> A:
    return b.up


class Diamond(Workflow[Q, A]):
    def __init__(self) -> None:
        super().__init__()
        self.up, self.low, self.join = Upper(), Lower(), Joiner()

    def forward(self, x):
        u, lo = self.up(x), self.low(x)
        return self.join(left=u.text, right=lo.text)


class Big(Workflow[Q, A]):
    def __init__(self) -> None:
        super().__init__()
        self.diamond = Diamond()
        self.par = Parallel(merge=Fn(pick_up, input=Both, output=A), up=Upper(), low=Lower())
        self.loop = Loop(Fn(inc, input=A, output=A), until=lambda s: s.score >= 3, max_iter=10)
        self.many = Map(Upper())
        self.guard = Guard(lambda a: a.score > 100, then=Fn(inc, input=A, output=A), otherwise=Fn(ident, input=A, output=A))
        self.sel = Select(A, Q, text="text")

    def forward(self, x):
        d = self.diamond(x)
        g = self.guard(self.loop(self.par(text=d.text)))
        m = self.many(items=[{"text": "z"}, {"text": "q"}])
        return {"text": m.items[1].text, "score": g.score}


# -- parameters -------------------------------------------------------------------------------
def test_pinned_rules_immutable_and_not_a_parameter():
    a = Upper(pinned_rules=["never fabricate"])
    assert a.pinned_rules == ("never fabricate",)
    with pytest.raises(AttributeError):
        a.pinned_rules = ()
    assert {n for n, _ in a.named_parameters()} == {"task", "rules", "examples", "config"}
    assert "never fabricate" in static_prefix(a)[0]
    wf = Sequential(a, Upper())
    assert wf.pinned_rules_digest() == sha256_hex({"0": ["never fabricate"]}) != Sequential(Upper(), a).pinned_rules_digest()
    a._client = object()
    assert copy.deepcopy(wf)._children["0"]._client is None and a._client is not None  # a live client is never copied


async def test_parameter_identity_persists_across_calls_and_writes():
    a = Upper()
    assert Upper.task == a.task == "Upper-case the text."  # plain subclass value re-wrapped as ParamField
    p = dict(a.named_parameters())["task"]
    p.grad, before = "be terser", static_prefix(a)
    await a(Q(text="x"))
    a.task = "Shout."
    assert dict(a.named_parameters())["task"] is p and p.value == "Shout." and p.grad == "be terser"
    a.rules = ["one"]
    with pytest.raises(AttributeError):  # tuples: in-place edits cannot silently bypass `set`
        a.rules.append("two")
    assert a.to_spec().nodes[0].params["rules"]["value"] == ["one"]
    assert static_prefix(a) != before and "Shout." in static_prefix(a)[0]


def test_cache_versions_are_per_module_and_propagate_to_parents():
    a, b, judge = Upper(), Upper(), Lower()
    inner = Parallel(x=a, y=b)
    root = Parallel(inner=inner, j=judge)
    prefix_a, spec_judge, digest = static_prefix(a)[0], judge.to_spec(), root.spec_digest
    b.task = "Changed."  # sibling write: a's prefix object and judge's spec stay cached
    assert static_prefix(a)[0] is prefix_a and judge.to_spec() is spec_judge
    assert root.spec_digest != digest  # grandchild write invalidates the root (through `inner`)
    spec = root.to_spec()
    assert root.to_spec() is spec
    b.requires_grad = True
    assert root.to_spec() is not spec
    inner.y = c = Upper()  # replacing a child unlinks the old one
    spec = root.to_spec()
    b.task = "Detached."
    assert root.to_spec() is spec and b not in inner._children.values()
    c.rules = ["r"]
    assert root.to_spec() is not spec
    twin = copy.deepcopy(root)  # copies re-link parents among themselves
    spec = twin.to_spec()
    twin.inner.x.task = "Twin."
    assert twin.to_spec() is not spec and root.inner.x.task == "Upper-case the text."



def test_child_shared_by_two_slots_stays_linked_after_one_is_replaced():
    a = Upper()
    wf = Parallel(x=a, y=a)
    wf.y = Lower()
    digest = wf.spec_digest
    a.task = "Changed."
    assert wf.spec_digest != digest


def test_requires_grad_default_false_and_patterns():
    wf = Diamond()
    assert not any(p.requires_grad for p in wf.parameters())
    digest = wf.spec_digest
    wf.mark_trainable("*.task", "join.rules")
    assert wf.spec_digest == digest  # training flags are not workflow identity
    on = {n for n, p in wf.named_parameters() if p.requires_grad}
    assert on == {"up.task", "low.task", "join.task", "join.rules"}
    wf.freeze_parameters("up.*")
    assert {n for n, p in wf.named_parameters() if p.requires_grad} == on - {"up.task"}
    wf.freeze_parameters()
    assert not any(p.requires_grad for p in wf.parameters())


def test_zero_phantom_params_on_transform_and_composite_nodes():
    big = Big().build()
    for path, m in big.named_modules():
        if m.node_kind != "cognitive":
            assert m._params == {}, path
    assert all(n.rsplit(".", 1)[-1] in {"task", "rules", "examples", "config"} for n, _ in big.named_parameters())


def test_agent_without_examples_never_parametrizes_example():
    from operad.core.parameters import Example

    class Q(BaseModel):
        q: str

    def made() -> bool:  # pydantic caches `Example[In, Out]` weakly: one per Agent() would cost ~1 ms after a GC
        return any(Q in c.__pydantic_generic_metadata__["args"] for c in Example.__subclasses__())

    FakeLeaf(input=Q, output=Q)
    assert not made()
    kept = FakeLeaf(input=Q, output=Q, examples=[{"input": {"q": "a"}, "output": {"q": "b"}}])
    assert made() and isinstance(kept.examples[0].input, Q)


def test_config_write_rebinds_client():
    a = Upper()
    assert a.config == Configuration()
    a._client = object()
    a.config = Configuration(model="fast")
    assert a._client is None
    a._client = object()
    dict(a.named_parameters())["config"].set({"model": "nano"})
    assert a._client is None and a.config.model == "nano"


def test_reasoning_effort_is_checked_per_model():
    assert Configuration(model="sol", reasoning_effort="max").reasoning_effort == "max"
    assert Configuration(model="other-llm", reasoning_effort="low")  # no effort table: the gateway drops it
    for model, effort in (("sol", "none"), ("mini", "max"), ("gpt-6.2-sol", "none")):  # by family, not version
        with pytest.raises(ValueError, match=f"reasoning_effort={effort!r} is not supported"):
            Configuration(model=model, reasoning_effort=effort)
    with pytest.raises(ValueError, match="literal_error"):  # no model accepts "minimal"
        Configuration(model="gpt-6-luna", reasoning_effort="minimal")
    bad = Upper(config=Configuration(model="terra", reasoning_effort="none").model_copy(update={"model": "sol"}))
    with pytest.raises(BuildError, match="invalid_spec.*'gpt-6.1-sol'"):  # `model_copy` skips validation: `build()` re-checks
        bad.build()


# -- tracing ----------------------------------------------------------------------------------
async def test_fieldmap_multi_ancestor_wiring_runs_in_parallel():
    wf = Diamond().build()
    (edge,) = [e for e in wf.to_spec().edges if e.step == "join"]
    assert edge.depends_on == ["up", "low"]
    wf.up.delay = wf.low.delay = 0.2
    t0 = time.perf_counter()
    out = await wf(Q(text="Ab"))
    assert time.perf_counter() - t0 < 0.35  # serial would be >= 0.4
    assert out.response.text == "AB|ab" and out.output is out.response
    assert out.trace.frames[0].node_path == "" and len(out.trace.by_path("join")) == 1


def test_single_consumer_steps_share_one_task_chain():
    chains = lambda wf: [[s.id for s in c] for c in wf.build()._chains]  # noqa: E731
    assert chains(Diamond()) == [["up"], ["low"], ["join"]]  # fan-out/fan-in: one task per step
    assert chains(Big()) == [["diamond", "par", "loop", "guard"], ["many"]]
    assert chains(from_spec(Big().to_spec())) == chains(Big())


def test_child_assigned_inside_forward_is_traced():
    class Late(Workflow[Q, A]):
        def forward(self, x):
            self.up = Upper()
            return self.up(x)

    assert [s.child for s in Late().build()._graph[:-1]] == ["up"]


def _if(self, x):
    if x.text:
        return self.up(x)


def _for(self, x):
    for _ in x.text:
        pass


def _while(self, x):
    while x.text == "a":
        pass


def _missing(self, x):
    return self.join(left=x.text)


def _bad_field(self, x):
    return self.join(left=x.text, right=x.nope)


def _bad_port(self, x):
    return self.join(x)


@pytest.mark.parametrize(
    ("fwd", "reason"),
    [(_if, "payload_branch"), (_for, "payload_branch"), (_while, "payload_branch"),
     (_missing, "port_mismatch"), (_bad_field, "port_mismatch"), (_bad_port, "port_mismatch")],
)  # fmt: skip
def test_build_rejects_payload_branches_and_port_mismatches(fwd, reason):
    W = type("W", (Diamond,), {"forward": fwd})
    with pytest.raises(BuildError) as e:
        W().build()
    assert e.value.reason == reason


async def test_router_exhaustive_and_records_branches():
    r = Router(Pick(), {"a": Upper(), "b": Lower()})
    out = await r(Q(text="aB"))
    (frame,) = out.trace.by_path("")
    assert out.response.text == "AB" and frame.fired_branches == ["a"] and frame.unfired_branches == ["b"]
    with pytest.raises(BuildError) as e:
        Router(Pick(), {"a": Upper()}).build()
    assert e.value.reason == "router_miss"
    with pytest.raises(BuildError, match="takes no merge") as e:  # one route fires: a merge would be ignored
        Router(Pick(), {"a": Upper(), "b": Lower()}, merge=Upper()).build()
    assert e.value.reason == "invalid_spec"


async def test_concurrent_invokes_in_one_run_get_their_own_traces():
    up, low = Upper(), Lower()
    async with run_context() as ctx:
        a, b = await gather([up(Q(text="a")), low(Q(text="B"))])
    assert [f.node_class for f in a.trace.frames] == ["Upper"] and [f.node_class for f in b.trace.frames] == ["Lower"]
    assert a.trace is not ctx.trace and len(ctx.trace.frames) == 2


def test_compatible_and_field_types():
    assert compatible(int, float) and compatible(list[int], Sequence[float]) and compatible(int | str, str | int | None)
    assert not compatible(float, int) and not compatible(int | None, int) and not compatible(list[str], Sequence[int])
    assert field_type(tuple[int, str], 1) is str and field_type(tuple[int, ...], 5) is int
    W = type("W", (Diamond,), {"forward": lambda self, x: self.join(left=x.text, right=3)})
    with pytest.raises(BuildError) as e:  # constants are type-checked against the target field
        W().build()
    assert e.value.reason == "port_mismatch"


# -- spec IR ----------------------------------------------------------------------------------
async def test_spec_json_round_trip_without_rerunning_forward(monkeypatch):
    wf = Big()
    wf.diamond.up.task = "Custom."
    wf.mark_trainable("diamond.*.task")
    spec = wf.to_spec()
    assert spec.spec_digest == spec.compute_digest() and "flowchart" in wf.to_mermaid()
    monkeypatch.setattr(Big, "forward", lambda self, x: pytest.fail("forward re-run"))
    wf2 = Workflow.from_spec(spec.model_dump_json())
    assert type(wf2) is Big and wf2.to_spec().spec_digest == spec.spec_digest
    assert wf2.diamond.up.task == "Custom." and wf2.diamond.up._params["task"].requires_grad
    o1, o2 = await wf(Q(text="Ab")), await wf2(Q(text="Ab"))
    assert o1.response == o2.response == A(text="Q", score=3) and o1.hash_content == o2.hash_content
    assert o1.spec_digest == spec.spec_digest


class Chain(Workflow[Q, A]):
    def __init__(self) -> None:
        super().__init__()
        self.llm, self.join, self.post = Agent(input=Q, output=A), Joiner(), Fn(ident, input=A, output=A)

    def forward(self, x):
        return self.post(self.join(left=x.text, right=x.text))


class LLMChain(Chain):  # `join` also reads the real (gateway) LLM leaf
    def forward(self, x):
        return self.post(self.join(left=x.text, right=self.llm(x).text))


@pytest.mark.parametrize("cls", [Chain, LLMChain])
@pytest.mark.parametrize("source", ["post", "ghost"])  # a cycle (join <-> post), an unknown step
async def test_cyclic_or_dangling_spec_edges_are_invalid_spec_before_any_provider_call(cls, source):
    spec = cls().to_spec().model_dump(mode="json")
    (edge,) = [e for e in spec["edges"] if e["step"] == "join"]
    edge["binding"]["fields"]["left"] = {"source": "step", "step": source, "path": ["text"]}
    edge["depends_on"], spec["spec_digest"] = sorted({source, *edge["depends_on"]}), ""
    with respx.mock(assert_all_called=False) as gw, pytest.raises(BuildError) as e:
        gw.route().respond(500)
        await from_spec(spec).invoke(Q(text="x"))
    assert e.value.reason == "invalid_spec" and e.value.path == "join" and not gw.calls
    edge["depends_on"] = [d for d in edge["depends_on"] if d != source]  # deps must match the binding's refs
    with pytest.raises(BuildError, match="invalid_spec"):
        from_spec(spec)
    loop = from_spec(Big().to_spec())  # Loop back-edges (node-level `is_back_edge`) stay legal
    assert any(n.is_back_edge for n in loop.to_spec().nodes)
    assert (await loop(Q(text="Ab"))).response == A(text="Q", score=3)


@pytest.mark.parametrize("case", ["path", "parent", "gap"])
def test_loaded_spec_port_types_edge_parents_and_call_ids_are_checked_at_load(case):
    spec = Chain().to_spec().model_dump(mode="json")
    post, out = (next(e for e in spec["edges"] if e["step"] == s) for s in ("post", "__output__"))
    if case == "path":  # a binding into a field the source port lacks
        post["binding"]["path"] = ["nope"]
    elif case == "parent":  # an edge of no node (it would be dropped silently)
        spec["edges"].append({**post, "parent": "ghost"})
    else:  # `post#7` with no `post` .. `post#6` before it
        post["step"] = out["binding"]["step"] = "post#7"
        out["depends_on"] = ["post#7"]
    spec["spec_digest"] = ""
    with pytest.raises(BuildError) as e:
        from_spec(spec)
    assert e.value.reason == ("port_mismatch" if case == "path" else "invalid_spec")


async def test_bundle_save_load_round_trip_and_tamper_is_schema_drift(tmp_path):
    wf = Big()
    wf.diamond.up.task, wf.diamond.up.rules = "Trained.", ["Cite receipts."]
    wf.diamond.low.config = Configuration(model="fast", temperature=0.25)
    wf.mark_trainable("diamond.*")
    path = wf.save(tmp_path / "wf.json", run="t1", operad_version="spoof")
    bundle = WorkflowBundle.load(path)
    assert bundle.metadata["run"] == "t1" and bundle.metadata["operad_version"] != "spoof" and "created_at" in bundle.metadata
    wf2 = operad.load(path)
    assert type(wf2) is Big and wf2.to_spec().model_dump() == wf.to_spec().model_dump()  # values + requires_grad
    o1, o2 = await wf(Q(text="Ab")), await wf2(Q(text="Ab"))
    assert o1.response == o2.response and o1.hash_content == o2.hash_content and o2.spec_digest == wf.spec_digest
    for old, new in (("Trained.", "Tampered."), (wf.spec_digest, "")):
        path.write_text(path.read_text().replace(old, new, 1))
        with pytest.raises(BuildError) as e:
            Workflow.load(path)
        assert e.value.reason == "schema_drift"


def test_summary_rows_and_counts():
    wf = Big().mark_trainable("diamond.*.task")
    head, blank, cols, rule, *rows = wf.summary().splitlines()
    assert head == f"**Big** · 17 nodes · 3/24 trainable params · spec_digest `{wf.spec_digest[:12]}`"
    assert cols.split(" | ")[1:3] == ["class", "kind"] and len(rows) == len(wf.to_spec().nodes) == 17
    assert "| diamond.up | Upper | cognitive | gpt-6-luna | 1/4 | 0 |" in rows and rows[0].startswith("| (root) | Big | graph |")


def test_zero_pickle_and_lambdas_not_serializable():
    root = Path(operad.__file__).parent
    for pkg in ("core", "ir", "runtime", "platform", "utils"):
        for f in (root / pkg).rglob("*.py"):
            assert not re.search(r"\bimport pickle|\bfrom pickle\b|\bpickle\.", f.read_text()), f
    with pytest.raises(BuildError) as e:
        Fn(lambda a: a, input=A, output=A).to_spec()
    assert e.value.reason == "not_serializable"


def test_from_spec_rejects_untrusted_import_paths(monkeypatch):
    spec = Fn(inc, input=A, output=A).to_spec().model_dump()
    spec["nodes"][0]["attrs"]["func"], spec["spec_digest"] = "subprocess:getoutput", ""  # a callable, imported or not
    with pytest.raises(BuildError, match="untrusted import path 'subprocess:getoutput'"):
        from_spec(spec)
    with pytest.raises(BuildError, match="untrusted"):  # rejected before the module is imported
        load("operad_unregistered_pkg.mod:Thing")
    for path in ("operad.ir.spec:os.sys.exit", "operad.ir.spec:Path", "operad.ir.spec:load.__globals__",
                 "operad.ir.spec:TypeSpec[operad.ir.spec:TypeSpec]"):  # stdlib via module globals; not a generic
        with pytest.raises(BuildError, match="invalid_spec"):
            load(path)
    monkeypatch.setenv("OPERAD_TRUSTED_IMPORTS", " os , json")
    assert load("json:dumps") is json.dumps


def test_moved_spec_paths_still_load_and_unresolvable_ones_are_invalid_spec():
    from operad.agents import retrieval

    assert load("operad.agents.patterns:SearchScreenRead") is retrieval.SearchScreenRead  # moved in Wave 9
    for path in ("operad.agents.patterns:Gone", "operad.agents.nope:X"):
        with pytest.raises(BuildError, match="invalid_spec"):
            load(path)


def test_cassette_survives_a_torn_tail(tmp_path):
    path = tmp_path / "c.jsonl"
    path.write_text(canonical_json({"key": "a", "kind": "llm", "response": {"v": 1}}) + '\n{"key":"a","kind":"llm","resp')
    rec = CassetteSession(path)
    rec.put("b", "llm", {"v": 2})  # the torn line must not swallow the new one
    rec.close()
    replay = CassetteSession(path)
    assert (replay.get("a"), replay.get("b"), replay.get("zz")) == ({"v": 1}, {"v": 2}, None)  # torn duplicate falls back


class NeedsArg(Module):
    input = output = Q

    def __init__(self, k: int) -> None:
        super().__init__()

    async def forward(self, x):
        return x


async def test_spec_safety_and_isolation():
    with pytest.raises(BuildError) as e:  # required __init__ args but no _spec_attrs/_from_spec overrides
        NeedsArg(1).to_spec()
    assert e.value.reason == "not_serializable" and (await NeedsArg(1)(Q(text="x"))).spec_digest == ""
    spec = Diamond().to_spec().model_dump()
    spec["nodes"][0]["class_path"], spec["spec_digest"] = "pathlib:Path", ""
    with pytest.raises(BuildError) as e:
        from_spec(spec)
    assert e.value.reason == "invalid_spec"
    spec = Diamond().to_spec()
    spec.types[next(iter(spec.types))].json_schema["title"] = "corrupted"
    assert "corrupted" not in str(type_spec(Q).json_schema)  # the process-wide schema cache is not shared


async def test_lambda_fn_still_runs_with_empty_digest():
    out = await Sequential(Upper(), Fn(lambda a: inc(a), input=A, output=A))(Q(text="x"))
    assert out.response == A(text="X", score=1) and out.spec_digest == ""


# -- operators --------------------------------------------------------------------------------
async def test_map_runs_body_without_clone():
    m = Map(Upper())
    params = m.parameters()
    out = await m(m.input(items=[{"text": t} for t in "abc"]))
    assert [a.text for a in out.response.items] == ["A", "B", "C"]
    assert m.body._calls == 3 and all(p is q for p, q in zip(params, m.parameters()))
    assert sorted(f.iteration_or_item_index for f in out.trace.by_path("body")) == [0, 1, 2]


async def test_map_leader_primes_a_cold_prompt_once_per_process(monkeypatch):
    monkeypatch.setenv("OPERAD_PRIMER_MS", "2000")
    m = Map(FakeLeaf(lambda x: {"text": x.text}, delay=0.05, input=Q, output=A, task="Echo (Map priming test)."))

    async def wall() -> float:
        t0 = time.perf_counter()
        await m(m.input(items=[{"text": t} for t in "abc"]))
        return time.perf_counter() - t0

    assert await wall() >= 0.1 and await wall() < 0.09  # cold: the leader ran alone; then warm: all items at once


async def test_map_descendant_frames_inherit_item_index():
    out = await Map(Sequential(Upper(), Fn(inc, input=A, output=A)))(MapIn[Q](items=[{"text": t} for t in "abc"]))
    for path in ("body.0", "body.1"):
        assert sorted(f.iteration_or_item_index for f in out.trace.by_path(path)) == [0, 1, 2]
    assert [f.node_path for f in out.trace.frames[:2]] == ["", "body"]  # parents start (and are listed) first


async def _call(text: str, delay: float) -> str:  # "empty": a 0-hit result; "tomb": a replayed trim tombstone
    await asyncio.sleep(delay)
    if text in ("miss", "tomb"):
        raise (Trimmed if text == "tomb" else CassetteMiss)("never recorded")
    return "" if text == "empty" else text


@pytest.mark.parametrize(("s", "calls", "got"), [
    (0.05, [("hit", 0), ("hang", 30)], ["hit", None]),  # trimmed ~s after the first hit
    (0.05, [("hang", 30), ("hit", 0)], [None, "hit"]),  # whichever started first
    (0.05, [("hit", 0), ("slow", 0.01)], ["hit", "slow"]),  # finished within the grace
    (0.05, [("empty", 0), ("slow", 0.2)], ["", "slow"]),  # a 0-hit result starts no grace
    (None, [("hit", 0), ("slow", 0.2)], ["hit", "slow"]),  # unbounded
    (0.05, [("tomb", 0), ("hit", 0.01)], [None, "hit"]),  # replaying a run that trimmed the first call live
])  # fmt: skip
async def test_grace_trims_stragglers_after_a_sibling_hit(s, calls, got):
    start = time.perf_counter()
    with grace(s):
        assert await gather(bounded(_call(*c)) for c in calls) == got
        if s is not None:  # started after the hit, no sibling hits while it runs: never trimmed
            assert await bounded(_call("late", 0.08)) == "late"
        with pytest.raises(CassetteMiss, match="never recorded"):  # a stale cassette is never a silent trim
            await bounded(_call("miss", 0))
    assert time.perf_counter() - start < 0.5
    assert asyncio.all_tasks() == {asyncio.current_task()}  # stragglers cancelled and awaited


async def test_agent_parses_the_first_json_object_and_repairs_once(monkeypatch):
    ok = '{"text": "a", "score": 1}'
    dup = ok + ' \n垃圾{"text": "b"}</final>'  # orch-optim W4 F6: a valid object, then degenerate text + a copy
    texts = [dup, f"```json\n{ok}\n```", f"Sure: {ok} hope this helps", f"Use {{x}}: {ok}", '{"text": 1}', ok, "", "not json"]
    reqs = []

    async def complete(self, req):
        reqs.append(req)
        return req, LLMResponse(text=texts.pop(0), model="f")

    monkeypatch.setattr(operad.Agent, "_complete", complete)
    leaf = operad.Agent(input=Q, output=A, config=Configuration(model="gpt-5.4-nano", reasoning_effort="none"))
    for _ in range(5):  # trailing text, fences, preamble (with a non-JSON brace); a schema failure gets one repair turn
        assert (await leaf(Q(text="x"))).response == A(text="a", score=1)
    assert len(reqs) == 6 and reqs[5].messages[:2] == reqs[4].messages
    assert reqs[5].messages[2:] == [{"role": "assistant", "content": '{"text": 1}'}, {"role": "user", "content": (
        "That reply is not a valid A (text: string_type). Reply with the corrected JSON object only.")}]  # stable types
    with pytest.raises(ValidationError):  # still unparsable after the repair: raises
        await leaf(Q(text="x"))
    assert len(reqs) == 8


@pytest.mark.parametrize("truncated", [False, True])
async def test_hop_auditor_unparsable_twice_stops_the_loop_with_a_note(monkeypatch, truncated):
    from operad.agents.leaves import HopAudit, HopAuditor
    from operad.utils.errors import OutputTruncated

    async def complete(self, req):
        if truncated:
            raise OutputTruncated("HopAudit", 64, 64)
        return req, LLMResponse(text="not json", model="f")

    monkeypatch.setattr(operad.Agent, "_complete", complete)
    out = await HopAuditor().invoke({"question": "q", "evidence": "e", "searched": ["q"]})
    assert out.response == HopAudit(missing_bridge="", sufficient=True, next_query="")  # `next_hop` keeps the evidence
    frame = out.trace.frames[-1]  # not `external_service:`: the Blamer may fault the auditor
    assert (frame.status, frame.error) == ("ok", "hop audit unparsable (fallback: stop)")


async def test_tombstones_trim_only_inside_a_grace_scope(tmp_path):
    async def leg(text: str, delay: float) -> dict:
        async def call() -> dict:
            await asyncio.sleep(delay)
            return {"text": text}

        return await effect("tool", {"text": text}, call)

    async def run(mode: str, s: float | None) -> list:
        async with run_context(cassette=CassetteSession(tmp_path / "t.jsonl", mode)):  # type: ignore[arg-type]
            with grace(s):
                return await gather(bounded(leg(*c)) for c in (("hit", 0), ("slow", 0.2)))

    assert await run("record", 0.01) == [{"text": "hit"}, None]  # the trimmed call left a tombstone
    assert await run("replay", 0.01) == [{"text": "hit"}, None]  # a graced replay / resume trims it again
    with pytest.raises(CassetteMiss) as miss:  # outside a grace scope a tombstone is a miss ...
        await run("replay", None)
    assert type(miss.value) is CassetteMiss
    assert await run("record_missing", None) == [{"text": "hit"}, {"text": "slow"}]  # ... run live


@pytest.mark.parametrize("max_iter", [0, -1])
def test_loop_max_iter_below_one_is_invalid_spec(max_iter):
    with pytest.raises(BuildError, match="invalid_spec"):
        Loop(Fn(inc, input=A, output=A), until=lambda s: s.score >= 1, max_iter=max_iter)


@pytest.mark.parametrize(("bound", "max_iter", "score", "iters"), [(3, 10, 3, 3), (100, 4, 4, 4)])
async def test_loop_stops_by_predicate_or_max_iter(bound, max_iter, score, iters):
    loop = Loop(Fn(inc, input=A, output=A), until=lambda s: s.score >= bound, max_iter=max_iter)
    out = await loop(A(text="t"))
    assert out.response.score == score and len(out.trace.by_path("body")) == iters
    assert next(n for n in loop.to_spec().nodes if n.path == "body").is_back_edge


async def test_parallel_runs_branches_concurrently():
    par = Parallel(a=Upper(delay=0.2), b=Lower(delay=0.2), c=Upper(delay=0.2))
    t0 = time.perf_counter()
    out = await par(Q(text="Hi"))
    assert time.perf_counter() - t0 < 0.4  # serial would be >= 0.6
    assert (out.response.a.text, out.response.b.text) == ("HI", "hi")
    assert Parallel(a=Upper(), b=Lower()).output is Parallel(a=Upper(), b=Lower()).output


async def test_parallel_failure_cancels_siblings_and_propagates_unwrapped():
    par = Parallel(a=Boom(), b=Lower(delay=0.3))
    t0 = time.perf_counter()
    async with run_context() as ctx:
        with pytest.raises(ZeroDivisionError):
            await par(Q(text="x"))
    (b,) = ctx.trace.by_path("b")
    assert time.perf_counter() - t0 < 0.25 and b.status == "error" and "CancelledError" in b.error
    assert {s["name"]: s["status"]["code"] for s in ctx.trace.to_otel_spans()} == {"Parallel": 2, "a": 2, "b": 2}


@pytest.mark.parametrize("name", ["input", "selector", "build", "_x"])
def test_reserved_branch_names(name):
    for make in (lambda: Parallel(**{name: Upper(), "ok": Upper()}), lambda: Router(Pick(), {name: Upper(), "b": Lower()})):
        with pytest.raises(BuildError, match="reserved"):
            make()


# -- streaming + OTLP spans ----------------------------------------------------------------------
class Bump(FakeLeaf):
    input, output, fn = A, A, staticmethod(inc)


async def test_stream_yields_node_events_then_run_end_and_failures_reraise():
    evs = [e async for e in Sequential(Upper(), Bump()).stream(Q(text="Hi"), max_cost_microusd=10)]
    order = [("node_start", ""), ("node_start", "0"), ("node_end", "0"), ("node_start", "1"), ("node_end", "1"), ("node_end", "")]
    assert [(e["type"], e.get("node_path")) for e in evs] == [*order, ("run_end", None)]
    end, leaf_end = evs[-1], evs[2]
    assert end["status"] == "ok" and end["error"] is None and end["output"].response == A(text="HI", score=1)
    assert end["run_id"] == evs[0]["run_id"] == end["output"].run_id and leaf_end["status"] == "ok"
    assert {"latency_ms", "cost_microusd", "model", "error", "composite_kind", "iteration_or_item_index"} <= leaf_end.keys()
    seen = []
    with pytest.raises(ZeroDivisionError):
        async for e in Sequential(Upper(), Bump(fn=lambda x: 1 / 0)).stream(Q(text="x")):
            seen.append(e)
    assert seen[-1]["type"] == "run_end" and seen[-1]["error"].startswith("ZeroDivisionError")
    assert seen[-1]["output"].response is None and [f.status for f in seen[-1]["output"].trace.frames] == ["error", "ok", "error"]


async def test_stream_closed_early_cancels_and_awaits_the_run():
    slow, before = Sequential(Upper(), Bump(delay=10)), asyncio.all_tasks()
    async with contextlib.aclosing(slow.stream(Q(text="x"))) as events:
        async for e in events:
            if e["node_path"] == "1":
                break
    assert asyncio.all_tasks() == before  # aclose: cancelled and awaited before returning
    async for _ in slow.stream(Q(text="x")):
        break  # plain break: the loop's async-generator finalizer closes it
    for _ in range(20):
        await asyncio.sleep(0)
    assert asyncio.all_tasks() == before


async def test_stream_inside_a_running_node_is_isolated_and_shares_the_budget():
    budgets = []
    inner = Upper(fn=lambda x: budgets.append(current_context().budget) or {"text": x.text.upper()})

    class Streams(FakeLeaf):
        input, output = Q, A

        async def forward(self, x):
            return [e async for e in inner.stream(x)][-1]["output"].response

    async with run_context(max_cost_microusd=10) as ctx:
        out = await Sequential(Streams(), Bump()).invoke(Q(text="x"))
    assert [f.node_path for f in out.trace.frames] == ["", "0", "1"] and budgets == [ctx.budget]
    with pytest.raises(TypeError, match="bogus"):
        async for e in inner.stream(Q(text="x"), bogus=1):
            pytest.fail(f"no event before a bad ctx_kw: {e}")


async def test_otel_span_ids_are_unique_per_run_and_seq_less_frames_are_roots():
    async with run_context():
        a, b = await Upper().invoke(Q(text="x")), await Upper().invoke(Q(text="x"))
    assert not {s["spanId"] for s in a.trace.to_otel_spans()} & {s["spanId"] for s in b.trace.to_otel_spans()}
    tr = (await Sequential(Sequential(Upper(), Bump()), Bump()).invoke(Q(text="x"))).trace

    def parents(t: WorkflowTrace) -> dict[str, str | None]:
        spans = t.to_otel_spans()
        name = {s["spanId"]: s["name"] for s in spans}
        return {s["name"]: name.get(s.get("parentSpanId")) for s in spans}

    assert parents(tr) == {"Sequential": None, "0": "Sequential", "0.0": "0", "0.1": "0", "1": "Sequential"}
    old = tr.model_copy(update={"frames": [f.model_copy(update={"seq": None, "parent_seq": None}) for f in tr.frames]})
    assert len({s["spanId"] for s in old.to_otel_spans()}) == 5 and set(parents(old).values()) == {None}


async def test_otel_spans_join_the_callers_w3c_trace():
    tp = "00-" + "ab" * 16 + "-" + "cd" * 8 + "-01"
    async with run_context(traceparent=tp):
        out = await Sequential(Upper(), Bump()).invoke(Q(text="x"))
    spans = out.trace.to_otel_spans()
    root = next(s for s in spans if s["name"] == "Sequential")
    assert {s["traceId"] for s in spans} == {"ab" * 16} and root["parentSpanId"] == "cd" * 8
    assert all(s["parentSpanId"] != "cd" * 8 for s in spans if s is not root)  # children keep their own parents


async def test_otel_spans_are_deterministic_and_link_concurrent_map_items_and_loop_iterations(monkeypatch):
    monkeypatch.setenv("OPERAD_PRIMER_MS", "0")  # no prompt-cache leader: items run concurrently
    wf = Map(Loop(Sequential(Bump(delay=0.001), Bump()), until=lambda s: s.score >= 4, max_iter=5))
    out = await wf(MapIn[A](items=[{"text": t} for t in "ab"]))
    tr, spans = out.trace, out.trace.to_otel_spans()
    texts = [f.input_dump["text"] for f in tr.frames[1:]]
    assert texts != sorted(texts)  # the two items' frames interleave
    assert spans == WorkflowTrace.model_validate_json(tr.model_dump_json()).to_otel_spans()
    by_id = {s["spanId"]: f for s, f in zip(spans, tr.frames)}
    assert len(by_id) == len(spans) == 1 + 2 * (1 + 2 * 3)  # Map + per item: Loop + 2 iterations x (Sequential + 2)
    for s, f in zip(spans[1:], tr.frames[1:]):
        p = by_id[s["parentSpanId"]]  # Map items hang off the root; below: same item (text), same iteration
        assert p is tr.frames[0] if f.node_path == "body" else p.input_dump["text"] == f.input_dump["text"]
        assert f.node_path.startswith(p.node_path)
        assert p.node_class in ("Map", "Loop") or p.iteration_or_item_index == f.iteration_or_item_index
    root, leaf = spans[0], spans[-1]
    assert root["traceId"] == out.run_id and "parentSpanId" not in root and root["status"] == {"code": 1}
    attrs = {a["key"]: a["value"] for a in leaf["attributes"]}
    assert attrs["operad.node_class"] == {"stringValue": "Bump"} and attrs["operad.iteration_or_item_index"] == {"intValue": "1"}
    assert attrs["operad.spec_digest"] == {"stringValue": out.spec_digest} and attrs["operad.minted_citations_count"] == {"intValue": "0"}
    assert {"operad.cost_microusd", "operad.replayed_cost_microusd", "operad.cached_input_tokens", "operad.output_tokens"} <= attrs.keys()



async def test_stream_inherits_run_slots_cassette_identity_and_unwinds_under_repeated_cancel(tmp_path):
    from operad.runtime.slots import SlotRegistry

    seen, unwound = [], asyncio.Event()
    probe = Upper(fn=lambda x: seen.append(current_context()) or {"text": x.text})
    slots, sess = SlotRegistry(), CassetteSession(tmp_path / "c.jsonl")
    async with run_context(slots=slots, cassette=sess, caller="u-1"):
        [e async for e in probe.stream(Q(text="x"))]
    assert (seen[0].slots, seen[0].cassette, seen[0].caller) == (slots, sess, "u-1")

    class Stubborn(FakeLeaf):  # swallows the first cancel: only the re-issued one ends the run
        input, output = Q, A

        async def forward(self, x):
            try:
                with contextlib.suppress(asyncio.CancelledError):
                    await asyncio.sleep(10)
                await asyncio.sleep(10)
            finally:
                unwound.set()

    async def consume():
        async for _ in Stubborn().stream(Q(text="x")):
            pass

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.001)
    for _ in range(2):  # cancelled again while `stream` waits for the run in its `finally`
        task.cancel()
        await asyncio.sleep(0)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 1)
    assert unwound.is_set()


def test_otel_attrs_bools_late_parents_and_uthereal_fields():
    from operad.runtime.trace import _attr, new_frame

    assert _attr("b", True) == {"key": "b", "value": {"boolValue": True}} and _attr("i", 2)["value"] == {"intValue": "2"}
    root = new_frame(node_path="", node_kind="composite", node_class="Wf", seq=0, latency_ms=12.4)
    leaf = new_frame(node_path="a", node_kind="cognitive", node_class="L", seq=1, parent_seq=0, model="m",
                     input_tokens=10, output_tokens=5, status="error", error="GatewayError: gateways_ai 503: x")  # fmt: skip
    tid = "722917c9-4a07-8cea-8136-a856c1e7254c"
    spans = WorkflowTrace(run_id="r", tenant=tid, frames=[leaf, root]).to_otel_spans()  # child listed first
    assert spans[0]["parentSpanId"] == spans[1]["spanId"]
    attrs = [{a["key"]: next(iter(a["value"].values())) for a in s["attributes"]} for s in spans]
    assert {k: v for k, v in attrs[0].items() if k.startswith("uthereal.")} == {
        "uthereal.service": "agents", "uthereal.operation": "agents.model_call", "uthereal.model": "m",
        "uthereal.outcome": "failed", "uthereal.duration_ms": "0", "uthereal.error.code": "upstream_unavailable",
        "uthereal.units.tokens_input": "10", "uthereal.units.tokens_output": "5", "uthereal.account": tid}  # fmt: skip
    assert attrs[0]["operad.node_path"] == "a"
    assert attrs[1]["uthereal.operation"] == "agents.run" and attrs[1]["uthereal.duration_ms"] == "12"
    assert "uthereal.error.code" not in attrs[1] and attrs[1]["operad.node_path"] == "Wf"
    # Non-UUID tenant is not emitted as uthereal.account
    non_uuid_attrs = {a["key"] for a in WorkflowTrace(run_id="r", tenant="acme", frames=[root]).to_otel_spans()[0]["attributes"]}
    assert "uthereal.account" not in non_uuid_attrs
