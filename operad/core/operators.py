"""Structural operators. All are composites except the zero-LLM transforms `Select` and `Fn`."""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import os
from collections.abc import Callable, Iterable
from typing import Any, Generic, Literal, Self, TypeVar, get_args, get_origin

from pydantic import BaseModel, create_model

from operad.core.agent import Agent
from operad.core.build import _require, check_fieldmap, coerce, compatible, field_type, trace_predicate
from operad.core.config import resolve_model
from operad.core.module import Module
from operad.core.render import prompt_cache_key
from operad.ir.expr import PredicateExpr, RefExpr, evaluate, resolve
from operad.ir.spec import NodeSpec, import_path, join, load
from operad.runtime.context import current_context, current_frame
from operad.runtime.fanout import gather
from operad.utils.cassette import current_cassette
from operad.utils.errors import BuildError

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
    frame = current_frame()
    if frame is not None:
        frame.fired_branches = fired
        frame.unfired_branches = [n for n in all_names if n not in fired]


def _check_merge(m: Module, joined: type[BaseModel]) -> None:
    """`merge.input` is matched field-by-field against the joined branch outputs (FieldMap semantics)."""
    if m.merge is not None:
        check_fieldmap(m.merge.input, {k: f.annotation for k, f in joined.model_fields.items()}, "merge")


async def _merged(m: Any, outs: dict[str, Any], path: str) -> Any:
    if m.merge is None:
        return m._joined(**outs)
    return await m.merge._run(m.merge.input.model_validate(outs), join(path, "merge"))


class Select(Module):
    """Zero-LLM projection: `Select(QA, SearchIn, query="question")` (dotted paths into the input)."""

    def __init__(self, input: type[BaseModel], output: type[BaseModel], **paths: str) -> None:
        super().__init__()
        self.input, self.output, self.paths = input, output, paths
        self._refs = {k: RefExpr(source="input", path=tuple(int(s) if s.isdigit() else s for s in p.split("."))) for k, p in paths.items()}

    def _build(self) -> None:
        types = {}
        for k, ref in self._refs.items():
            tp: Any = self.input
            for key in ref.path:
                tp = field_type(tp, key)
            types[k] = tp
        check_fieldmap(self.output, types, "select")

    async def forward(self, x: BaseModel) -> BaseModel:
        env = {"input": x}
        return self.output.model_validate({k: resolve(r, env) for k, r in self._refs.items()})

    def _spec_attrs(self) -> dict[str, Any]:
        return {"input": import_path(self.input), "output": import_path(self.output), "paths": self.paths}

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        a = node.attrs
        return cls(load(a["input"]), load(a["output"]), **a["paths"])


class Fn(Module):
    """Deterministic transform; `func` (sync or async) is serialized by import path."""

    def __init__(self, func: Callable[[Any], Any], *, input: type[BaseModel], output: type[BaseModel]) -> None:
        super().__init__()
        self.func, self.input, self.output = func, input, output
        self._async = inspect.iscoroutinefunction(func)

    async def forward(self, x: BaseModel) -> BaseModel:
        y = self.func(x)
        if self._async:
            y = await y
        return coerce(self.output, y)

    def _spec_attrs(self) -> dict[str, Any]:
        return {"func": import_path(self.func), "input": import_path(self.input), "output": import_path(self.output)}

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        a = node.attrs
        return cls(load(a["func"]), input=load(a["input"]), output=load(a["output"]))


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

    def _trace_graph(self, path: str = "") -> tuple[list[str], list[str], list[tuple[str, str]]]:
        edges: list[tuple[str, str]] = []
        first_entries: list[str] = []
        prev_exits: list[str] = []
        for n, m in self._children.items():
            ent, ex, sub = m._trace_graph(join(path, n))
            edges.extend(sub)
            if not first_entries:
                first_entries = ent
            for u in prev_exits:
                for v in ent:
                    edges.append((u, v))
            prev_exits = ex
        return first_entries, prev_exits, edges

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

    def _trace_graph(self, path: str = "") -> tuple[list[str], list[str], list[tuple[str, str]]]:
        entries, branch_exits, edges = [], [], []
        for k in self._branches:
            ent, ex, sub = self._children[k]._trace_graph(join(path, k))
            entries.extend(ent)
            branch_exits.extend(ex)
            edges.extend(sub)
        if self.merge is None:
            return entries, branch_exits, edges
        m_ent, m_ex, m_sub = self.merge._trace_graph(join(path, "merge"))
        edges.extend(m_sub)
        for u in branch_exits:
            for v in m_ent:
                edges.append((u, v))
        return entries, m_ex, edges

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

    def _trace_graph(self, path: str = "") -> tuple[list[str], list[str], list[tuple[str, str]]]:
        s_ent, s_ex, edges = self.selector._trace_graph(join(path, "selector"))
        route_exits: list[str] = []
        for k in self._routes:
            r_ent, r_ex, r_sub = self._children[k]._trace_graph(join(path, k))
            edges.extend(r_sub)
            for u in s_ex:
                for v in r_ent:
                    edges.append((u, v))
            route_exits.extend(r_ex)
        if self.merge is None:
            return s_ent, route_exits, edges
        m_ent, m_ex, m_sub = self.merge._trace_graph(join(path, "merge"))
        edges.extend(m_sub)
        for u in route_exits:
            for v in m_ent:
                edges.append((u, v))
        return s_ent, m_ex, edges

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        selector, merge = children.pop("selector"), children.pop("merge", None)
        return cls(selector, children, merge=merge)


class Guard(Module):
    """`Guard(when=lambda x: x.score >= 0.8, then=A, otherwise=B)`; `when` is traced to a predicate."""

    node_kind = "composite"
    composite_kind = "router"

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

    def _trace_graph(self, path: str = "") -> tuple[list[str], list[str], list[tuple[str, str]]]:
        t_ent, t_ex, t_sub = self.then._trace_graph(join(path, "then"))
        o_ent, o_ex, o_sub = self.otherwise._trace_graph(join(path, "otherwise"))
        return [*t_ent, *o_ent], [*t_ex, *o_ex], [*t_sub, *o_sub]

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        return cls(node.predicate, children["then"], children["otherwise"])  # type: ignore[arg-type]


class MapIn(BaseModel, Generic[I]):
    items: list[I]


class MapOut(BaseModel, Generic[O]):
    items: list[O]


_WARM: set[tuple[str, str]] = set()  # process-level (model, prompt_cache_key) pairs already primed


class Map(Module):
    """Run `body` over `items` concurrently (no clones: same Parameters); frames carry the item index."""

    node_kind = "composite"
    composite_kind = "map"

    def __init__(self, body: Module, *, concurrency: int | None = None) -> None:
        super().__init__()
        self.body, self.concurrency = body, concurrency
        self.input, self.output = MapIn[body.input], MapOut[body.output]  # type: ignore[name-defined]

    def _cold_keys(self) -> set[tuple[str, str]]:
        keys = {(resolve_model(m.config.model), prompt_cache_key(m)) for _, m in self.body.named_modules() if isinstance(m, Agent)}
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

    def _trace_graph(self, path: str = "") -> tuple[list[str], list[str], list[tuple[str, str]]]:
        return self.body._trace_graph(join(path, "body"))

    def _spec_attrs(self) -> dict[str, Any]:
        return {"concurrency": self.concurrency}

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        return cls(children["body"], **node.attrs)


class Loop(Module):
    """Do-while over `body: Module[S, S]` until the traced `until(state)` holds, at most `max_iter` times."""

    node_kind = "composite"
    composite_kind = "loop"
    _back_edges = ("body",)

    def __init__(
        self,
        body: Module,
        *,
        until: Callable[[Any], Any] | PredicateExpr,
        max_iter: int,
        init: Module | None = None,
        finalize: Module | None = None,
    ) -> None:
        if max_iter < 1:
            raise ValueError("max_iter must be >= 1")
        super().__init__()
        self.init, self.body, self.finalize, self.max_iter = init, body, finalize, max_iter
        self.input = init.input if init is not None else body.input
        self.output = finalize.output if finalize is not None else body.output
        self._predicate = trace_predicate(until, "state", body.output)

    def _build(self) -> None:
        body = self.body
        _require(compatible(body.output, body.input), "body must map state -> state", "body")
        if self.init is not None:
            _require(compatible(self.init.output, body.input), "init output -> body input", "init")
        if self.finalize is not None:
            _require(compatible(body.output, self.finalize.input), "body output -> finalize input", "finalize")

    async def _forward(self, x: Any, path: str) -> Any:
        body, init, fin = self.body, self.init, self.finalize
        s = x if init is None else await init._run(x, join(path, "init"))
        hit = False
        for i in range(self.max_iter):
            s = await body._run(coerce(body.input, s), join(path, "body"), i)
            if evaluate(self._predicate, {"state": s}):
                hit = True
                break
        if not hit and (frame := current_frame()) is not None:
            frame.converged = False
        return s if fin is None else await fin._run(coerce(fin.input, s), join(path, "finalize"))

    def _trace_graph(self, path: str = "") -> tuple[list[str], list[str], list[tuple[str, str]]]:
        stages = [(n, m) for n, m in (("init", self.init), ("body", self.body), ("finalize", self.finalize)) if m is not None]
        edges: list[tuple[str, str]] = []
        first_entries: list[str] = []
        prev_exits: list[str] = []
        for n, m in stages:
            ent, ex, sub = m._trace_graph(join(path, n))
            edges.extend(sub)
            if not first_entries:
                first_entries = ent
            for u in prev_exits:
                for v in ent:
                    edges.append((u, v))
            prev_exits = ex
        return first_entries, prev_exits, edges

    def _spec_attrs(self) -> dict[str, Any]:
        return {"max_iter": self.max_iter}

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        return cls(
            children["body"], until=node.predicate, max_iter=node.attrs["max_iter"],  # type: ignore[arg-type]
            init=children.get("init"), finalize=children.get("finalize"),
        )  # fmt: skip
