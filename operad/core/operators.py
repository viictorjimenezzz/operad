"""Structural operators. All are composites except the zero-LLM transforms `Select`, `Fn` and `ApprovalGate`."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import os
from collections.abc import Callable, Iterable
from typing import Any, Generic, Literal, Self, TypeVar, get_args, get_origin

from pydantic import BaseModel, ConfigDict, create_model

from operad.core.agent import Agent
from operad.core.build import TraceGraph, _require, check_fieldmap, coerce, compatible, field_type, trace_predicate
from operad.core.config import resolve_model
from operad.core.module import Module
from operad.core.render import static_prefix
from operad.ir.expr import PredicateExpr, RefExpr, evaluate, resolve
from operad.ir.spec import NodeSpec, join
from operad.runtime.context import current_context, current_frame
from operad.runtime.fanout import gather
from operad.runtime.trace import trace_dump
from operad.utils.cassette import current_cassette
from operad.utils.errors import ApprovalRejected, BuildError, WorkflowPaused
from operad.utils.hashing import sha256_hex

I = TypeVar("I")  # noqa: E741
O = TypeVar("O")  # noqa: E741


@functools.cache
def dynamic_model(name: str, fields: tuple[tuple[str, Any], ...], optional: bool = False) -> type[BaseModel]:
    """Cached so identical construction yields the identical class (stable schema digests)."""
    return create_model(name, **{k: (tp | None, None) if optional else (tp, ...) for k, tp in fields})


_RESERVED = frozenset({"input", "output", "merge", "selector"})


def _check_names(cls: type, names: Iterable[str]) -> None:
    """Branch/route names become child attributes: they must not shadow ports or Module members."""
    bad = sorted(n for n in names if n in _RESERVED or n.startswith("_") or hasattr(cls, n))
    _require(not bad, f"reserved name(s) {bad} for {cls.__name__} branches/routes")


def _same_port(a: Module, b: Module, where: str) -> None:
    _require(compatible(b.input, a.input) and compatible(b.output, a.output), f"{where}: branches must share input/output types")


def _record_branches(fired: list[str], all_names: tuple[str, ...]) -> None:
    if (frame := current_frame()) is not None:
        frame.fired_branches = fired
        frame.unfired_branches = [n for n in all_names if n not in fired]


def _check_merge(m: Module, joined: type[BaseModel]) -> None:
    """`merge.input` is matched field-by-field against the joined branch outputs (FieldMap semantics)."""
    if m.merge is not None:
        check_fieldmap(m.merge.input, {k: f.annotation for k, f in joined.model_fields.items()}, "merge")


def _chain(stages: Iterable[tuple[str, Module]], path: str) -> TraceGraph:
    """Stages in order: the first stage's entries, the last stage's exits, each exit linked to the next entries."""
    edges: list[tuple[str, str]] = []
    first: list[str] = []
    exits: list[str] = []
    for n, m in stages:
        ent, ex, sub = m._trace_graph(join(path, n))
        edges += sub
        first = first or ent
        edges += [(u, v) for u in exits for v in ent]
        exits = ex
    return first, exits, edges


def _side(graphs: Iterable[TraceGraph]) -> TraceGraph:
    """Graphs side by side: all their entries, exits and edges, in order."""
    gs = list(graphs)
    return [p for g in gs for p in g[0]], [p for g in gs for p in g[1]], [e for g in gs for e in g[2]]


def _then_merge(m: Module, path: str, entries: list[str], exits: list[str], edges: list[tuple[str, str]]) -> TraceGraph:
    """`(entries, exits, edges)` of the branches, followed by the optional `merge` child."""
    if m.merge is None:
        return entries, exits, edges
    m_ent, m_ex, m_sub = m.merge._trace_graph(join(path, "merge"))
    return entries, m_ex, [*edges, *m_sub, *((u, v) for u in exits for v in m_ent)]


async def _merged(m: Any, outs: dict[str, Any], path: str) -> Any:
    if m.merge is None:
        return m._joined(**outs)
    return await m.merge._run(m.merge.input.model_validate(outs), join(path, "merge"))


class Select(Module):
    """Zero-LLM projection: `Select(QA, SearchIn, query="question")` (dotted paths into the input)."""

    _spec_fields = _spec_paths = ("input", "output")

    def __init__(self, input: type[BaseModel], output: type[BaseModel], **paths: str) -> None:
        super().__init__()
        self.input, self.output, self.paths = input, output, paths
        self._refs = {k: RefExpr(source="input", path=tuple(int(s) if s.isdigit() else s for s in p.split("."))) for k, p in paths.items()}

    def _build(self) -> None:
        types = {k: functools.reduce(field_type, ref.path, self.input) for k, ref in self._refs.items()}
        check_fieldmap(self.output, types, "select")

    async def forward(self, x: BaseModel) -> BaseModel:
        env = {"input": x}
        return self.output.model_validate({k: resolve(r, env) for k, r in self._refs.items()})

    def _spec_attrs(self) -> dict[str, Any]:
        return {**super()._spec_attrs(), **self.paths}


class Fn(Module):
    """Deterministic transform; `func` (sync or async) is serialized by import path."""

    _spec_fields = _spec_paths = ("func", "input", "output")

    def __init__(self, func: Callable[[Any], Any], *, input: type[BaseModel], output: type[BaseModel]) -> None:
        super().__init__()
        self.func, self.input, self.output = func, input, output
        self._async = inspect.iscoroutinefunction(func)

    async def forward(self, x: BaseModel) -> BaseModel:
        y = self.func(x)
        if self._async:
            y = await y
        return coerce(self.output, y)


class ApprovalGate(Module):
    """Human checkpoint, `In -> In`, run at most once per run: its decision is `run_context(approvals={node_path:
    decision})` (never inherited by a nested run). None (or one whose `checkpoint_id` differs: the payload changed;
    absent: any payload, the service always pins it) raises `WorkflowPaused`; `{"approved": True, "override"?:
    {field: value}}` passes `x` on (`override`: `In` fields only); any other is `ApprovalRejected`.

    Resume: invoke the same workflow on the same input under the paused run's cassette (`record_missing`) with the
    decision: the prefix replays at $0 and rebinds the same [C#] / [T#]; only the nodes after the gate run live."""

    _spec_fields, _spec_paths = ("input", "prompt"), ("input",)

    def __init__(self, input: type[BaseModel], *, prompt: str = "Approve to continue.") -> None:
        super().__init__()
        self.input = self.output = input
        self.prompt = prompt

    def check_override(self, override: dict[str, Any]) -> None:
        """ValidationError unless each `override` field is an `input` field and its value valid for it."""
        fields = {k: (f.annotation, f) for k, f in self.input.model_fields.items() if k in override}
        create_model(f"{self.input.__name__}Override", __config__=ConfigDict(extra="forbid"), **fields).model_validate(override)

    async def _forward(self, x: BaseModel, path: str) -> BaseModel:
        payload = trace_dump(x)
        cid = sha256_hex({"node_path": path, "payload": payload})
        d = current_context().approvals.get(path)  # type: ignore[union-attr]
        if d is None or d.get("checkpoint_id", cid) != cid:
            raise WorkflowPaused(cid, path, payload, self.prompt)
        if d.get("approved") is not True:
            raise ApprovalRejected(path, d.get("comment"))
        if o := d.get("override"):
            self.check_override(o)
            x = self.input.model_validate({**x.model_dump(), **o})
        return x


def _no_gate(body: Module, path: str = "body") -> None:
    """Approvals are keyed by node_path, which every item / iteration of a body (call of a graph child) shares."""
    if any(isinstance(m, ApprovalGate) for _, m in body.named_modules()):
        raise BuildError("invalid_spec", "an ApprovalGate cannot run inside a Map / Loop body or a twice-called graph child", path=path)


class Sequential(Module):
    node_kind = "composite"
    composite_kind = "sequential"

    def __init__(self, *modules: Module) -> None:
        super().__init__()
        for i, m in enumerate(modules):
            setattr(self, str(i), m)
        self.input, self.output = modules[0].input, modules[-1].output

    def _build(self) -> None:
        ms = list(self._children.values())
        for i, (a, b) in enumerate(zip(ms, ms[1:])):
            _require(compatible(a.output, b.input), f"{a.output.__name__} -> {b.input.__name__}", str(i + 1))

    async def _forward(self, x: Any, path: str) -> Any:
        for n, m in self._children.items():
            x = await m._run(coerce(m.input, x), join(path, n))
        return x

    def _trace_graph(self, path: str = "") -> TraceGraph:
        return _chain(self._children.items(), path)

    def __rshift__(self, other: Module) -> Sequential:
        return Sequential(*self._children.values(), other)

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        return cls(*children.values())


class Parallel(Module):
    """Same input to every branch concurrently; output `{branch: branch.output}` or `merge` of it."""

    node_kind = "composite"
    composite_kind = "parallel"

    def __init__(self, merge: Module | None = None, **branches: Module) -> None:
        _check_names(type(self), branches)
        super().__init__()
        for k, b in branches.items():
            setattr(self, k, b)
        self.merge = merge
        self._branches = tuple(branches)
        self._joined = dynamic_model("ParallelOut", tuple((k, b.output) for k, b in branches.items()))
        self.input = next(iter(branches.values())).input
        self.output = merge.output if merge is not None else self._joined

    def _build(self) -> None:
        for k in self._branches:
            _require(compatible(self.input, self._children[k].input), f"branch {k!r} input differs", k)
        _check_merge(self, self._joined)

    async def _forward(self, x: Any, path: str) -> Any:
        outs = await gather(self._children[k]._run(x, join(path, k)) for k in self._branches)
        return await _merged(self, dict(zip(self._branches, outs)), path)

    def _trace_graph(self, path: str = "") -> TraceGraph:
        return _then_merge(self, path, *_side(self._children[k]._trace_graph(join(path, k)) for k in self._branches))

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        return cls(merge=children.pop("merge", None), **children)


class Router(Module):
    """Selector output `label: Literal[...]` (one route) or `labels: list[Literal[...]]` (multi-label)."""

    node_kind = "composite"
    composite_kind = "router"

    def __init__(self, selector: Module, routes: dict[str, Module], merge: Module | None = None) -> None:
        _check_names(type(self), routes)
        super().__init__()
        self.selector = selector
        for k, m in routes.items():
            setattr(self, k, m)
        self.merge = merge
        self._routes = tuple(routes)
        fields = selector.output.model_fields
        self._multi = "label" not in fields and "labels" in fields
        self.input = selector.input
        if self._multi:
            self._joined = dynamic_model("RouterOut", tuple((k, m.output) for k, m in routes.items()), optional=True)
            self.output = merge.output if merge is not None else self._joined
        else:
            self.output = routes[self._routes[0]].output

    def _build(self) -> None:
        fields = self.selector.output.model_fields
        ann = fields["labels" if self._multi else "label"].annotation if fields.keys() & {"label", "labels"} else None
        if self._multi:
            ann = (get_args(ann) or (None,))[0]
        labels = set(get_args(ann)) if get_origin(ann) is Literal else None
        if labels != set(self._routes):
            raise BuildError("router_miss", f"selector labels {sorted(labels or ())} != routes {sorted(self._routes)}")
        if not self._multi and self.merge is not None:
            raise BuildError("invalid_spec", "a single-label Router runs one route: it takes no merge", path="merge")
        first = self._children[self._routes[0]]
        for k in self._routes:
            route = self._children[k]
            _require(compatible(self.input, route.input), f"route {k!r} input differs", k)
            if not self._multi:
                _same_port(first, route, k)
        if self._multi:
            _check_merge(self, self._joined)

    async def _forward(self, x: Any, path: str) -> Any:
        sel = await self.selector._run(x, join(path, "selector"))
        fired = list(dict.fromkeys(sel.labels)) if self._multi else [sel.label]
        _record_branches(fired, self._routes)
        outs = await gather(self._children[k]._run(x, join(path, k)) for k in fired)
        if not self._multi:
            return outs[0]
        done = dict(zip(fired, outs))
        return await _merged(self, {k: done.get(k) for k in self._routes}, path)

    def _trace_graph(self, path: str = "") -> TraceGraph:
        s_ent, s_ex, edges = self.selector._trace_graph(join(path, "selector"))
        exits: list[str] = []
        for k in self._routes:
            r_ent, r_ex, r_sub = self._children[k]._trace_graph(join(path, k))
            edges += [*r_sub, *((u, v) for u in s_ex for v in r_ent)]
            exits += r_ex
        return _then_merge(self, path, s_ent, exits, edges)

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        return cls(children.pop("selector"), children, merge=children.pop("merge", None))


class Guard(Module):
    """`Guard(when=lambda x: x.score >= 0.8, then=A, otherwise=B)`; `when` is traced to a predicate."""

    node_kind = "composite"
    composite_kind = "router"
    _spec_predicate = "when"

    def __init__(self, when: Callable[[Any], Any] | PredicateExpr, then: Module, otherwise: Module) -> None:
        super().__init__()
        self.then, self.otherwise = then, otherwise
        self.input, self.output = then.input, then.output
        self._predicate = trace_predicate(when, "input", then.input)

    def _build(self) -> None:
        _same_port(self.then, self.otherwise, "otherwise")

    async def _forward(self, x: Any, path: str) -> Any:
        branch = "then" if evaluate(self._predicate, {"input": x}) else "otherwise"
        _record_branches([branch], ("then", "otherwise"))
        return await self._children[branch]._run(x, join(path, branch))

    def _trace_graph(self, path: str = "") -> TraceGraph:
        return _side(self._children[k]._trace_graph(join(path, k)) for k in ("then", "otherwise"))


class MapIn(BaseModel, Generic[I]):
    items: list[I]


class MapOut(BaseModel, Generic[O]):
    items: list[O]


_WARM: set[tuple[str, str]] = set()  # process-level (model, prompt_cache_key) pairs already primed


class Map(Module):
    """Run `body` over `items` concurrently (no clones: same Parameters); frames carry the item index."""

    node_kind = "composite"
    composite_kind = "map"
    _spec_fields = ("concurrency",)

    def __init__(self, body: Module, *, concurrency: int | None = None) -> None:
        super().__init__()
        self.body, self.concurrency = body, concurrency
        self.input, self.output = MapIn[body.input], MapOut[body.output]  # type: ignore[name-defined]

    def _build(self) -> None:
        _no_gate(self.body)

    def _cold_keys(self) -> set[tuple[str, str]]:
        keys = {(resolve_model(m.config.model), static_prefix(m)[1]) for _, m in self.body.named_modules() if isinstance(m, Agent)}
        return keys - _WARM

    async def _item(self, i: int, item: Any, path: str, sem: asyncio.Semaphore | None, lead: asyncio.Event | None, ms: int) -> Any:
        if lead is not None and i:  # followers wait (bounded) for the leader to warm the prompt cache
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(lead.wait(), ms / 1000)
        try:
            async with sem or contextlib.nullcontext():
                return await self.body._run(item, path, i)
        finally:
            if lead is not None and not i:
                lead.set()

    async def _forward(self, x: Any, path: str) -> Any:
        sem = asyncio.Semaphore(self.concurrency) if self.concurrency else None
        ctx = current_context()
        cassette = ctx.cassette if ctx is not None else current_cassette()
        ms, lead = int(os.environ.get("OPERAD_PRIMER_MS", "400")), None
        if len(x.items) > 1 and ms > 0 and (cassette is None or cassette.mode != "replay") and (cold := self._cold_keys()):
            _WARM.update(cold)  # 1-leader: item 0 warms the provider prompt cache for the rest
            lead = asyncio.Event()
        p = join(path, "body")
        return self.output(items=await gather(self._item(i, it, p, sem, lead, ms) for i, it in enumerate(x.items)))

    def _trace_graph(self, path: str = "") -> TraceGraph:
        return self.body._trace_graph(join(path, "body"))


class Loop(Module):
    """Do-while over `body: Module[S, S]` until the traced `until(state)` holds, at most `max_iter` times."""

    node_kind = "composite"
    composite_kind = "loop"
    _back_edges = ("body",)
    _spec_fields, _spec_predicate = ("max_iter",), "until"

    def __init__(self, body: Module, *, until: Callable[[Any], Any] | PredicateExpr, max_iter: int) -> None:
        if max_iter < 1:
            raise ValueError("max_iter must be >= 1")
        super().__init__()
        self.body, self.max_iter = body, max_iter
        self.input, self.output = body.input, body.output
        self._predicate = trace_predicate(until, "state", body.output)

    def _build(self) -> None:
        _no_gate(self.body)
        _require(compatible(self.body.output, self.body.input), "body must map state -> state", "body")

    async def _forward(self, x: Any, path: str) -> Any:
        s = x
        for i in range(self.max_iter):
            s = await self.body._run(coerce(self.body.input, s), join(path, "body"), i)
            if evaluate(self._predicate, {"state": s}):
                break
        else:
            if (frame := current_frame()) is not None:
                frame.converged = False
        return s

    def _trace_graph(self, path: str = "") -> TraceGraph:
        return self.body._trace_graph(join(path, "body"))
