"""`Module[In, Out]`: the universal node (child registry, parameter store, build, invoke, spec)."""

from __future__ import annotations

import asyncio
import copy
import inspect
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextvars import ContextVar
from fnmatch import fnmatch
from functools import partialmethod
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Generic, Self, TypeVar, get_args, get_origin
from weakref import WeakSet

from pydantic import BaseModel, Field

import operad.ir.spec as ir_spec
from operad.core.parameters import Parameter, ParamField
from operad.ir.expr import PredicateExpr
from operad.runtime.context import current_context, node_frame, run_context, trace_sink
from operad.runtime.effects import USAGE
from operad.runtime.trace import CompositeKind, NodeKind, WorkflowTrace, trace_dump
from operad.utils.errors import BuildError, WorkflowPaused, error_text
from operad.utils.hashing import sha256_hex

if TYPE_CHECKING:
    from operad.ir.spec import EdgeSpec, NodeSpec, WorkflowSpec
    from operad.ir.views import Envelope

__all__ = ["CompositeKind", "Module", "NodeKind", "WorkflowOutput"]

In = TypeVar("In", bound=BaseModel)
Out = TypeVar("Out")

# Active graph tracer (set by `operad.core.build` while tracing a Workflow.forward).
TRACER: ContextVar[Any] = ContextVar("operad_tracer", default=None)
# Private attributes that feed `to_spec` (everything else private is runtime state and never versions).
_SPEC_PRIVATE = frozenset({"_predicate", "_graph"})


class WorkflowOutput(BaseModel, Generic[Out]):
    response: Out
    run_id: str
    spec_digest: str
    hash_content: str
    latency_ms: float
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    cost_microusd: int = 0
    citations: list[Any] = Field(default_factory=list)
    artifacts: dict[str, Any] = Field(default_factory=dict)
    trace: WorkflowTrace

    @property
    def output(self) -> Out:
        return self.response


def _stream_event(ev: dict[str, Any]) -> dict[str, Any]:
    """`ObserverBus` event -> `Module.stream` event (copied at emit time: frames keep mutating)."""
    f = ev["frame"]
    out = {"type": ev["type"], "run_id": ev["run_id"], "node_path": f.node_path, "node_kind": f.node_kind,
           "composite_kind": f.composite_kind, "iteration_or_item_index": f.iteration_or_item_index,
           "status": f.status, "latency_ms": f.latency_ms, "cost_microusd": f.cost_microusd}  # fmt: skip
    if ev["type"] == "node_end":
        out |= {"model": f.model, "error": f.error}
    return out


class Module(Generic[In, Out]):
    input: type[BaseModel]
    output: type[BaseModel]
    node_kind: ClassVar[NodeKind] = "transform"  # "composite" by default once a class sets `composite_kind`
    composite_kind: ClassVar[CompositeKind | None] = None
    _param_fields: ClassVar[dict[str, ParamField]] = {}
    _back_edges: ClassVar[tuple[str, ...]] = ()
    _spec_fields: ClassVar[tuple[str, ...]] = ()  # attributes stored as spec `attrs` (constructor kwargs of that name)
    _spec_paths: ClassVar[tuple[str, ...]] = ()  # `attrs` keys holding import paths (or lists of them)
    _spec_predicate: ClassVar[str] = ""  # the constructor kwarg taking the traced predicate (Loop `until`)
    _predicate: PredicateExpr | None = None

    def __init_subclass__(cls, **kw: Any) -> None:
        super().__init_subclass__(**kw)
        inherited = dict(cls._param_fields)
        for name, v in list(vars(cls).items()):
            if isinstance(v, ParamField):
                inherited[name] = v
            elif name in inherited:  # plain `task = "..."` overriding a declared ParamField
                f = ParamField(inherited[name].cls, v, inherited[name].constraint)
                f.__set_name__(cls, name)
                setattr(cls, name, f)
                inherited[name] = f
        cls._param_fields = inherited
        for base in getattr(cls, "__orig_bases__", ()):  # `class X(Workflow[Q, A])` -> input/output
            origin, args = get_origin(base), get_args(base)
            if isinstance(origin, type) and issubclass(origin, Module) and len(args) == 2:
                for attr, tp in zip(("input", "output"), args):
                    if isinstance(tp, type) and issubclass(tp, BaseModel) and attr not in vars(cls):
                        setattr(cls, attr, tp)
        if cls.composite_kind is not None and "node_kind" not in vars(cls):
            cls.node_kind = "composite"

    def __init__(self, **param_overrides: Any) -> None:
        d = self.__dict__
        d["_children"] = {}
        d["_built"] = False
        d["_version"] = 0  # cache key for this module's prefix/spec; bumped by `_touch` (self + ancestors)
        d["_parents"] = WeakSet()
        if unknown := set(param_overrides) - set(self._param_fields):
            raise TypeError(f"{type(self).__name__}: unknown parameters {sorted(unknown)}")
        d["_params"] = {n: f.make(self, *([param_overrides[n]] if n in param_overrides else [])) for n, f in self._param_fields.items()}

    # -- child registry -------------------------------------------------------------------
    def __setattr__(self, name: str, value: Any) -> None:
        d = self.__dict__
        if (children := d.get("_children")) is None:  # still inside __init__: nothing is cached yet
            object.__setattr__(self, name, value)
            return
        public = not name.startswith("_")
        if public:
            old = children.pop(name, None)
            if old is not None and all(c is not old for c in children.values()):  # `Sequential(a, a)`: still linked
                old._parents.discard(self)
            if old is not None or isinstance(value, Module):
                d["_built"] = False
            if isinstance(value, Module):
                d.pop(name, None)
                children[name] = value
                value._parents.add(self)
                self._touch()
                return
        object.__setattr__(self, name, value)
        if public or name in _SPEC_PRIVATE:
            self._touch()

    def __deepcopy__(self, memo: dict[int, Any]) -> Self:
        """Copies link only to copied parents (a copied subtree root starts parentless) and bind their own model client."""
        new = object.__new__(type(self))
        memo[id(self)] = new
        d = new.__dict__
        d.update({k: None if k == "_client" else copy.deepcopy(v, memo) for k, v in self.__dict__.items() if k != "_parents"})
        d["_parents"] = WeakSet()
        for c in d["_children"].values():
            c._parents.add(new)
        return new

    def __getattr__(self, name: str) -> Any:
        children = self.__dict__.get("_children")
        if children is not None and name in children:
            return children[name]
        raise AttributeError(f"{type(self).__name__!r} has no attribute {name!r}")

    def named_modules(self, prefix: str = "") -> Iterator[tuple[str, Module]]:
        yield prefix, self
        for n, c in self._children.items():
            yield from c.named_modules(f"{prefix}.{n}" if prefix else n)

    def named_parameters(self, prefix: str = "") -> Iterator[tuple[str, Parameter]]:
        for path, m in self.named_modules(prefix):
            for n, p in m._params.items():
                yield (f"{path}.{n}" if path else n), p

    def parameters(self) -> list[Parameter]:
        return [p for _, p in self.named_parameters()]

    def all_pinned_rules(self) -> dict[str, tuple[str, ...]]:
        return {p: tuple(m.pinned_rules) for p, m in self.named_modules() if getattr(m, "pinned_rules", ())}

    def pinned_rules_digest(self) -> str:
        """SHA-256 of `all_pinned_rules()` (canonical JSON): one fingerprint proving no pinned rule moved."""
        return sha256_hex(self.all_pinned_rules())

    def _set_grad(self, flag: bool, *patterns: str) -> Self:
        """`requires_grad = flag` on the parameters whose path matches a glob pattern (all without patterns)."""
        for path, p in self.named_parameters():
            if not patterns or any(fnmatch(path, pat) for pat in patterns):
                p.requires_grad = flag
        return self

    mark_trainable = partialmethod(_set_grad, True)
    freeze_parameters = partialmethod(_set_grad, False)

    def _touch(self) -> None:
        """Invalidate cached prefix/spec of this module and every registered ancestor (never siblings)."""
        self.__dict__["_version"] += 1
        for p in self._parents:
            p._touch()

    def _on_param_write(self, name: str) -> None:
        """Owner hook called by `Parameter.set`."""

    # -- build ------------------------------------------------------------------------------
    def build(self) -> Self:
        """Recursive, idempotent zero-token checks; composites trace/verify ports here."""
        for c in self._children.values():
            c.build()
        if not self._built:
            self._build()
            self.__dict__["_built"] = True
        return self

    async def abuild(self) -> Self:
        return self.build()

    def _build(self) -> None:
        """Per-class build hook (children are already built)."""

    # -- execution --------------------------------------------------------------------------
    def __call__(self, x: Any = None, /, **fields: Any) -> Any:
        if (tracer := TRACER.get()) is not None:
            return tracer.call(self, x, fields)
        return self.invoke(self.input(**fields) if fields else x)

    async def invoke(self, x: Any) -> WorkflowOutput:
        self.build()
        if not isinstance(x, self.input):
            x = self.input.model_validate(x)
        if (ctx := current_context()) is None:
            async with run_context() as ctx:
                return await self._invoke(ctx, x)
        return await self._invoke(ctx, x)

    async def stream(self, x: Any, **ctx_kw: Any) -> AsyncIterator[dict[str, Any]]:
        """`invoke(x)` in its own `run_context(**ctx_kw)`, yielding `node_start` / `node_end`, then `run_end` or
        `run_paused`; closing it early cancels the run. Events and endings: `operad/README.md` section 12."""
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        run_id = ctx_kw.pop("run_id", None) or uuid.uuid4().hex
        observers = [*ctx_kw.pop("observers", ()), lambda ev: queue.put_nowait(_stream_event(ev))]
        if (outer := current_context()) is not None:  # tenant / caller fields are inherited by `run_context` itself
            if not {"budget", "max_cost_microusd"} & ctx_kw.keys():
                ctx_kw["budget"] = outer.budget
            ctx_kw.setdefault("slots", outer.slots)
            ctx_kw.setdefault("cassette", outer.cassette)
        cm = run_context(run_id=run_id, observers=observers, **ctx_kw)  # binds the arguments now

        async def run() -> WorkflowOutput:
            async with cm:
                return await self.invoke(x)

        task = asyncio.create_task(run())
        task.add_done_callback(lambda _: queue.put_nowait(None))
        try:
            while (ev := await queue.get()) is not None:
                yield ev
            error = task.exception()  # CancelledError (cancelled from elsewhere) propagates without `run_end`
            if isinstance(error, WorkflowPaused):
                yield {"type": "run_paused", "run_id": run_id, "status": "paused", "output": error.partial,
                       "checkpoint": {k: getattr(error, k) for k in ("checkpoint_id", "node_path", "prompt", "payload")}}  # fmt: skip
                if outer is not None:  # nested: the enclosing run pauses too
                    raise error
                return
            out = getattr(error, "partial", None) if error else task.result()  # failed: the run so far
            msg = None if error is None else error_text(error)
            yield {"type": "run_end", "run_id": run_id, "status": "error" if error else "ok", "output": out, "error": msg}
            if error is not None:
                raise error
        finally:
            task.cancel()  # no-op once done
            cancelled = False
            while not task.done():  # the run unwinds fully before the caller moves on, even if cancelled again
                try:
                    await asyncio.wait([task])
                except asyncio.CancelledError:
                    cancelled = True
                    task.cancel()  # an external cancel always reaches the run, even one that swallowed the first
            if not task.cancelled():
                task.exception()  # mark retrieved: no "exception was never retrieved" warning
            if cancelled:
                raise asyncio.CancelledError

    async def _invoke(self, ctx: Any, x: BaseModel) -> WorkflowOutput:
        t0 = time.perf_counter()
        with trace_sink() as frames:  # this invoke's own frames, even when sharing a run with others
            try:
                y = await self._run(x, "")
            except (Exception, WorkflowPaused) as e:  # a pause or failure keeps the run so far; the outermost invoke wins
                e.partial = self._output(ctx, frames, None, t0)  # type: ignore[union-attr]
                raise
        return self._output(ctx, frames, y, t0)

    def _output(self, ctx: Any, frames: list[Any], y: Any, t0: float) -> WorkflowOutput:
        digest = self._digest()
        ctx.trace.spec_digest = digest
        reg = ctx.trace.prompt_registry
        prompts = {k: reg[k] for k in {f.prompt_cache_key for f in frames} if k in reg} if reg else {}
        trace = WorkflowTrace(run_id=ctx.run_id, spec_digest=digest, tenant=ctx.tenant, traceparent=ctx.traceparent,
                              frames=frames, edges=self._edges(), prompt_registry=prompts)  # fmt: skip
        sidecar = getattr(ctx, "_sidecar", None)
        artifacts: dict[str, Any] = {}
        if sidecar is not None:
            if sidecar.tables():
                artifacts["tables"] = list(sidecar.tables())
            if sidecar.files():
                artifacts["files"] = list(sidecar.files())
        return WorkflowOutput(
            response=y, run_id=ctx.run_id, spec_digest=digest, latency_ms=(time.perf_counter() - t0) * 1000,
            hash_content=sha256_hex(frames[0].output_dump),  # the root frame already holds y's JSON dump
            **{k: getattr(trace, k) for k in USAGE}, citations=list(sidecar.citations()) if sidecar is not None else [],
            artifacts=artifacts, trace=trace,
        )  # fmt: skip

    def _trace_graph(self, path: str = "") -> tuple[list[str], list[str], list[tuple[str, str]]]:
        """Return (entry_paths, exit_paths, dataflow_edges) for `WorkflowTrace.edges`."""
        return [path], [path], []

    def _edges(self) -> list[tuple[str, str]]:
        """Root `_trace_graph` edges, cached per `_version` (structure only; `WorkflowTrace` copies the list)."""
        if (cached := self.__dict__.get("_edges_cache")) is None or cached[0] != self._version:
            cached = self.__dict__["_edges_cache"] = (self._version, self._trace_graph("")[2])
        return cached[1]

    async def _run(self, x: Any, path: str, index: int | None = None) -> Any:
        with node_frame(path, self, x, index=index) as frame:
            y = await self._forward(x, path)
            frame.output_dump = trace_dump(y)
        return y

    async def _forward(self, x: Any, path: str) -> Any:
        """Composites override this (they need `path` to address children); leaves use `forward`."""
        return await self.forward(x)

    async def forward(self, x: Any) -> Any:
        raise NotImplementedError(f"{type(self).__name__}.forward")

    # -- spec ---------------------------------------------------------------------------------
    def to_spec(self) -> WorkflowSpec:
        """Cached per `_version` (covers descendants); a `not_serializable` failure is cached (and re-raised) too."""
        version, cached = self.__dict__.get("_spec_cache") or (None, None)
        if version != self._version:
            try:
                cached = ir_spec.to_spec(self)
            except BuildError as e:
                if e.reason != "not_serializable":
                    raise
                cached = e
            self.__dict__["_spec_cache"] = (self._version, cached)
        if isinstance(cached, BuildError):
            raise cached.with_traceback(None)
        return cached  # type: ignore[return-value]

    def envelope(self) -> Envelope:
        """Static $0 worst-case bounds of one run (`operad.ir.views.execution_envelope` of `to_spec()`)."""
        return import_module("operad.ir.views").execution_envelope(self.to_spec())  # views import lazily

    @property
    def spec_digest(self) -> str:
        return self.to_spec().spec_digest

    def _digest(self) -> str:
        """Spec digest, or "" when the tree holds non-serializable callables (they still run)."""
        try:
            return self.spec_digest
        except BuildError as e:
            if e.reason != "not_serializable":
                raise
            return ""

    def to_mermaid(self) -> str:
        return import_module("operad.ir.views").to_mermaid(self.to_spec())

    def to_io_graph(self) -> dict[str, Any]:
        return import_module("operad.ir.views").to_io_graph(self.to_spec())

    def summary(self) -> str:
        """Markdown table, one row per node: kind, resolved model, trainable/total params, pinned rules."""
        g = self.to_io_graph()
        rows, trainable, total = [], 0, 0
        for n in g["nodes"]:
            on = sum(p["requires_grad"] for p in n["trainable_params"])
            trainable, total = trainable + on, total + len(n["trainable_params"])
            cells = [n["path"] or "(root)", n["class"], n["composite_kind"] or n["node_kind"], n["model"] or "-"]
            cells += [f"{on}/{len(n['trainable_params'])}", str(len(n["pinned_rules"]))]
            rows.append("| " + " | ".join(c.replace("|", "\\|") for c in cells) + " |")  # `|` would split a cell
        head = f"**{g['root']}** · {len(rows)} nodes · {trainable}/{total} trainable params · spec_digest `{g['spec_digest'][:12]}`"
        return "\n".join([head, "", "| path | class | kind | model | trainable | pinned |", "|---|---|---|---|---|---|", *rows])

    def save(self, path: str | Path, **metadata: Any) -> Path:
        """Write a zero-pickle `WorkflowBundle.stamped` JSON atomically."""
        return ir_spec.WorkflowBundle.stamped(self.to_spec(), **metadata).save(path)

    @staticmethod
    def load(path: str | Path) -> Module:
        """Rebuild a `save`d bundle; BuildError("schema_drift") unless its spec_digest matches the content."""
        spec = ir_spec.WorkflowBundle.load(path).spec
        if not spec.spec_digest:  # `from_spec` checks a present digest; a bundle must carry one
            raise BuildError("schema_drift", f"{path}: bundle has no spec_digest")
        return ir_spec.from_spec(spec)

    def _spec_attrs(self) -> dict[str, Any]:
        """JSON constructor state (not params, not children): the `_spec_fields`, `_spec_paths` ones as import paths."""
        attrs = {k: getattr(self, k) for k in self._spec_fields}
        for k in self._spec_paths:
            if (v := attrs.get(k)) is not None:
                attrs[k] = [*map(ir_spec.import_path, v)] if isinstance(v, list | tuple) else ir_spec.import_path(v)
        return attrs

    def _spec_edges(self, path: str) -> list[EdgeSpec]:
        return []

    def _load_edges(self, edges: list[EdgeSpec]) -> None:
        raise BuildError("invalid_spec", f"{type(self).__name__} has no graph edges")

    @classmethod
    def _spec_kwargs(cls, attrs: dict[str, Any], children: dict[str, Module], predicate: Any) -> dict[str, Any]:
        """Default `_from_spec` constructor kwargs: the children `__init__` names, `attrs`, the predicate."""
        params = inspect.signature(cls).parameters
        kw = {**{n: c for n, c in children.items() if n in params}, **attrs}
        return kw | {cls._spec_predicate: predicate} if cls._spec_predicate else kw

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        """`cls(**_spec_kwargs(...))` (`_spec_paths` attrs loaded), then every loaded child set by name."""
        load, paths = ir_spec.load, cls._spec_paths
        attrs = {k: ([*map(load, v)] if isinstance(v, list) else load(v)) if k in paths else v for k, v in node.attrs.items()}
        m = cls(**cls._spec_kwargs(attrs, children, node.predicate))
        for n, c in children.items():
            setattr(m, n, c)
        return m

    def __rshift__(self, other: Module) -> Module:
        return import_module("operad.core.operators").Sequential(self, other)  # operators import this module

    # -- optimizer seam: resolved lazily, never imported at module import time ---------
    async def evaluate(self, *a: Any, **kw: Any) -> Any:
        return await import_module("operad.eval").evaluate(self, *a, **kw)

    async def repair(self, *a: Any, **kw: Any) -> Any:
        return await import_module("operad.train").repair(self, *a, **kw)

    async def fit(self, *a: Any, **kw: Any) -> Any:
        return await import_module("operad.train").fit(self, *a, **kw)
