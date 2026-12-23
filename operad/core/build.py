"""Symbolic tracing: `PortProxy`, static port checks, and the traced-graph `Workflow` composite."""

from __future__ import annotations

import asyncio
import functools
import json
import types
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from functools import partialmethod
from typing import Any, Literal, Union, get_args, get_origin

from pydantic import BaseModel, TypeAdapter, ValidationError

from operad.core.module import TRACER, In, Module, Out
from operad.ir.expr import Const, FieldMap, PredicateExpr, RefExpr, as_predicate, evaluate, refs, step_deps
from operad.ir.spec import OUTPUT_STEP, EdgeSpec, from_spec, join
from operad.runtime.fanout import gather
from operad.utils.errors import BuildError, BuildReason

_UNIONS = (Union, types.UnionType)
TraceGraph = tuple[list[str], list[str], list[tuple[str, str]]]  # `_trace_graph`: (entry paths, exit paths, dataflow edges)


# -- static types ---------------------------------------------------------------------------
def _strip_optional(tp: Any) -> Any:
    if get_origin(tp) in _UNIONS:
        args = [a for a in get_args(tp) if a is not type(None)]
        if len(args) == 1:
            return args[0]
    return tp


def field_type(tp: Any, key: str | int) -> Any:
    """Static type of `tp[key]` / `tp.key`, or BuildError("port_mismatch")."""
    tp = _strip_optional(tp)
    if tp is Any:
        return Any
    if isinstance(key, str) and isinstance(tp, type) and issubclass(tp, BaseModel):
        if key in tp.model_fields:
            return tp.model_fields[key].annotation
    origin, args = get_origin(tp), get_args(tp)
    if isinstance(key, int) and origin in (list, tuple) and args:
        if origin is list or args[-1] is Ellipsis:
            return args[0]
        if -len(args) <= key < len(args):  # heterogeneous tuple: the indexed element's own type
            return args[key]
    if isinstance(key, str) and origin is dict and args:
        return args[1]
    name = getattr(tp, "__name__", repr(tp))
    raise BuildError("port_mismatch", f"{name} has no {'item' if isinstance(key, int) else 'field'} {key!r}")


def compatible(src: Any, dst: Any) -> bool:
    """Can a value statically typed `src` flow into a slot typed `dst`?"""
    if src is Any or dst is Any or src == dst or (src is int and dst is float):
        return True
    so, do = get_origin(src), get_origin(dst)
    if so in _UNIONS:
        return all(compatible(a, dst) for a in get_args(src))
    if do in _UNIONS:
        return any(compatible(src, a) for a in get_args(dst))
    if so is Literal:
        vals = get_args(src)
        return set(vals) <= set(get_args(dst)) if do is Literal else all(compatible(type(v), dst) for v in vals)
    if so is not None or do is not None:  # generics: origin subclass (list -> Sequence) and pairwise args
        s, d, sa, da = so or src, do or dst, get_args(src), get_args(dst)
        if not (isinstance(s, type) and isinstance(d, type) and issubclass(s, d)):
            return False
        return not da or (len(sa) == len(da) and all(compatible(a, b) for a, b in zip(sa, da)))
    return isinstance(src, type) and isinstance(dst, type) and issubclass(src, dst)


def _require(ok: object, msg: str, path: str | None = None, reason: BuildReason = "port_mismatch") -> None:
    if not ok:
        raise BuildError(reason, msg, path=path)


def check_fieldmap(target: type[BaseModel], provided: dict[str, Any], where: str) -> None:
    """Every provided field exists with a compatible type; every required field is provided."""
    fields = target.model_fields
    for k, tp in provided.items():
        _require(k in fields, f"{target.__name__} has no field {k!r}", where)
        if tp is not None:
            _require(compatible(tp, fields[k].annotation), f"{k}: {tp} -> {fields[k].annotation}", where)
    missing = [k for k, f in fields.items() if f.is_required() and k not in provided]
    _require(not missing, f"{target.__name__} missing required fields {missing}", where)


def coerce(tp: type[BaseModel], v: Any) -> BaseModel:
    return v if isinstance(v, tp) else tp.model_validate(v)


# -- symbolic ports -------------------------------------------------------------------------
def _branch(*_: Any) -> Any:
    raise BuildError("payload_branch", "branch/loop on a symbolic port: use Router, Guard, Map or Loop")


class PortProxy:
    """Symbolic value during tracing: `.field` / `[i]` extend the ref; comparisons build predicates."""

    __slots__ = ("_ref", "_type")

    def __init__(self, ref: RefExpr, tp: Any) -> None:
        self._ref, self._type = ref, tp

    def __repr__(self) -> str:
        return f"PortProxy({self._ref.source}:{self._ref.step or ''}{''.join(f'.{p}' for p in self._ref.path)})"

    def _at(self, key: str | int) -> PortProxy:
        r = self._ref
        return PortProxy(RefExpr(source=r.source, step=r.step, path=(*r.path, key)), field_type(self._type, key))

    def __getattr__(self, name: str) -> PortProxy:
        if name.startswith("__"):
            raise AttributeError(name)
        return self._at(name)

    def __getitem__(self, key: str | int) -> PortProxy:
        return self._at(key)

    def _cmp(self, op: str, other: Any) -> PredicateExpr:
        rhs = other._ref if isinstance(other, PortProxy) else Const(value=other)
        return PredicateExpr(op=op, args=[self._ref, rhs])  # type: ignore[arg-type]

    __eq__ = partialmethod(_cmp, "eq")  # type: ignore[assignment]
    __ne__ = partialmethod(_cmp, "ne")  # type: ignore[assignment]
    __lt__ = partialmethod(_cmp, "lt")
    __le__ = partialmethod(_cmp, "le")
    __gt__ = partialmethod(_cmp, "gt")
    __ge__ = partialmethod(_cmp, "ge")

    def _logic(self, op: Callable[..., PredicateExpr], *other: Any) -> PredicateExpr:
        return op(as_predicate(self), *other)

    __and__ = partialmethod(_logic, PredicateExpr.__and__)
    __or__ = partialmethod(_logic, PredicateExpr.__or__)
    __invert__ = partialmethod(_logic, PredicateExpr.__invert__)

    __hash__ = None  # type: ignore[assignment]
    __bool__ = __iter__ = __len__ = __index__ = __contains__ = __str__ = __format__ = _branch


def trace_predicate(fn: Callable[[Any], Any] | PredicateExpr, source: Literal["input", "state"], tp: type) -> PredicateExpr:
    """Trace `lambda x: <predicate>` over a symbolic port of type `tp`."""
    return fn if isinstance(fn, PredicateExpr) else as_predicate(fn(PortProxy(RefExpr(source=source), tp)))


# -- traced graphs --------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Step:
    id: str  # child name, `name#2` on reuse; OUTPUT_STEP for the output binding
    child: str
    binding: RefExpr | FieldMap
    deps: tuple[str, ...]


def _binding(target: type[BaseModel], x: Any, fields: dict[str, Any], where: str) -> RefExpr | FieldMap:
    _require(x is None or not fields, "pass either a whole port or keyword fields, not both", where)
    if x is not None:
        _require(isinstance(x, PortProxy), f"whole-port argument must be a traced value, got {type(x).__name__}", where)
        _require(compatible(x._type, target), f"{x._type} -> {target.__name__}", where)
        return x._ref
    check_fieldmap(target, {k: v._type if isinstance(v, PortProxy) else None for k, v in fields.items()}, where)
    ann = target.model_fields
    return FieldMap(fields={k: v._ref if isinstance(v, PortProxy) else _const(v, ann[k].annotation, where) for k, v in fields.items()})


_adapter = functools.cache(TypeAdapter)  # one TypeAdapter per constant type


def _const(v: Any, tp: Any, where: str) -> Const:
    try:
        json.dumps(v)
    except (TypeError, ValueError):
        raise BuildError("port_mismatch", f"constants must be plain JSON (no ports inside containers): {v!r}", path=where) from None
    try:
        _adapter(tp).validate_python(v)
    except ValidationError as e:
        raise BuildError("port_mismatch", f"constant {v!r} is not a valid {tp}: {e.errors()[0]['msg']}", path=where) from None
    return Const(value=v)


class _Tracer:
    def __init__(self, owner: Workflow) -> None:
        self.owner = owner
        self.steps: list[Step] = []
        self.calls: dict[str, int] = {}
        self.names: dict[int, str] = {}  # id(child) -> its first registered name (O(1) per traced call)
        for n, c in owner._children.items():
            self.names.setdefault(id(c), n)

    def call(self, child: Module, x: Any, fields: dict[str, Any]) -> PortProxy:
        if (name := self.names.get(id(child))) is None:  # a child assigned in forward(), after the names were cached
            if (name := next((n for n, c in self.owner._children.items() if c is child), None)) is None:
                raise BuildError("trace_failed", f"{type(child).__name__} is not a registered child of {type(self.owner).__name__}")
            self.names[id(child)] = name
        n = self.calls[name] = self.calls.get(name, 0) + 1
        sid = name if n == 1 else f"{name}#{n}"
        b = _binding(child.input, x, fields, sid)
        self.steps.append(Step(sid, name, b, tuple(step_deps(b))))
        return PortProxy(RefExpr(source="step", step=sid), child.output)


def _task_chains(steps: list[Step]) -> tuple[tuple[Step, ...], ...]:
    """Group steps into task chains: a step whose single dep feeds only it runs right after it, in its task."""
    users = Counter(d for s in steps for d in s.deps)
    chains: list[list[Step]] = []
    owner: dict[str, list[Step]] = {}
    for s in steps:
        if len(s.deps) == 1 and users[s.deps[0]] == 1:
            chain = owner[s.deps[0]]
        else:
            chain = []
            chains.append(chain)
        chain.append(s)
        owner[s.id] = chain
    return tuple(map(tuple, chains))


class Workflow(Module[In, Out]):
    """Graph composite: write a sync `def forward(self, x)` over children; it is traced once at build."""

    composite_kind = "graph"
    from_spec = staticmethod(from_spec)
    _graph: tuple[Step, ...] = ()
    _chains: tuple[tuple[Step, ...], ...] = ()  # `_graph` steps (minus the output) grouped by `_task_chains`

    @staticmethod
    async def from_intent(goal: str, **kw: Any) -> Module:
        """Lazy seam: `operad.ir.intent` imports agents and platform nodes."""
        from operad.ir.intent import from_intent

        return await from_intent(goal, **kw)

    def _build(self) -> None:
        tracer = _Tracer(self)
        token = TRACER.set(tracer)
        try:
            out = self.forward(PortProxy(RefExpr(source="input"), self.input))
        finally:
            TRACER.reset(token)
        binding = _binding(self.output, *((None, out) if isinstance(out, dict) else (out, {})), OUTPUT_STEP)
        self._set_graph((*tracer.steps, Step(OUTPUT_STEP, OUTPUT_STEP, binding, tuple(step_deps(binding)))))

    def _set_graph(self, graph: tuple[Step, ...]) -> None:
        from operad.core.operators import _no_gate  # lazy: operators imports this module
        seen, calls = set[str](), Counter[str]()
        for s in graph:  # topological dataflow (a loaded spec too): each step reads only earlier, known steps
            calls[s.child] += 1
            last, n = s is graph[-1], calls[s.child]
            known = (s.id == OUTPUT_STEP) == last and (last or s.child in self._children)
            reads = {r.step for r in refs(s.binding) if r.source != "input"}  # no `state` refs
            if not known or s.id != (f"{s.child}#{n}" if n > 1 else s.child) or not seen >= set(s.deps) == reads:
                raise BuildError("invalid_spec", "unknown step, a `#n` gap, or a cyclic / out-of-order edge", path=s.id)
            seen.add(s.id)
            b, port = s.binding, self.output if last else self._children[s.child].input  # port-checked as traced
            fields = {k: v.value if isinstance(v, Const) else self._port(v) for k, v in getattr(b, "fields", {}).items()}
            _binding(port, self._port(b) if isinstance(b, RefExpr) else None, fields, s.id)
            if "#" in s.id:  # a child called again runs at the same node_path
                _no_gate(self._children[s.child], s.id)
        self._graph = graph
        self.__dict__["_chains"] = _task_chains(list(graph[:-1]))

    def _port(self, ref: RefExpr) -> PortProxy:
        """A binding's ref as the traced port it reads: the input's or a step's output type, along its path."""
        tp = self.input if ref.source == "input" else self._children[ref.step.split("#")[0]].output  # type: ignore[union-attr]
        return functools.reduce(PortProxy._at, ref.path, PortProxy(RefExpr(source=ref.source, step=ref.step), tp))

    def forward(self, x: Any) -> Any:  # type: ignore[override]
        raise NotImplementedError(f"{type(self).__name__}.forward")

    async def _forward(self, x: Any, path: str) -> Any:
        env: dict[str, Any] = {"input": x}
        ready = {c[-1].id: asyncio.Event() for c in self._chains}  # only chain tails have outside dependents

        async def run(chain: tuple[Step, ...]) -> None:
            for d in chain[0].deps:
                await ready[d].wait()
            for s in chain:
                child = self._children[s.child]
                env[s.id] = await child._run(coerce(child.input, evaluate(s.binding, env)), join(path, s.child))
            ready[chain[-1].id].set()

        await gather(run(c) for c in self._chains)  # a failing step cancels (and awaits) every other chain
        return coerce(self.output, evaluate(self._graph[-1].binding, env))

    def _spec_edges(self, path: str) -> list[EdgeSpec]:
        return [EdgeSpec(parent=path, step=s.id, binding=s.binding, depends_on=list(s.deps)) for s in self._graph]

    def _load_edges(self, edges: list[EdgeSpec]) -> None:
        self._set_graph(tuple(Step(e.step, e.step.split("#")[0], e.binding, tuple(e.depends_on)) for e in edges))
        self.__dict__["_built"] = True

    def _trace_graph(self, path: str = "") -> TraceGraph:
        if not self._graph:
            return [path], [path], []
        *steps, out = self._graph
        graphs = {c: self._children[c]._trace_graph(join(path, c)) for c in dict.fromkeys(s.child for s in steps)}
        exits_of = {s.id: graphs[s.child][1] for s in steps}
        entries, edges = [], [e for _, _, sub in graphs.values() for e in sub]
        for s in steps:
            ent = graphs[s.child][0]
            if not s.deps:
                entries += ent
            edges += [(u, v) for d in s.deps for u in exits_of[d] for v in ent if u != v]
        exits = [u for d in out.deps for u in exits_of[d]]
        return list(dict.fromkeys(entries)), list(dict.fromkeys(exits)), list(dict.fromkeys(edges))
