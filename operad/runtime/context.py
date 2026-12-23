"""Task-scoped `ExecutionContext`: run identity, trace, budget, observers, cassette, slots, caller identity.

ContextVars isolate concurrent runs; child tasks inherit the context and append to the same trace, while
`trace_sink()` gives each concurrent `invoke` in one run its own frames.
"""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterable, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from operad.runtime.slots import SLOTS, SlotRegistry
from operad.runtime.trace import TraceFrame, WorkflowTrace, new_frame, trace_dump
from operad.utils.cassette import CassetteSession, current_cassette
from operad.utils.errors import BudgetExceeded, WorkflowPaused, error_text

if TYPE_CHECKING:
    from operad.platform.sidecar import ArtifactSidecar

Observer = Callable[[dict[str, Any]], Any]


BudgetToken = tuple[str, int, "asyncio.Event | None"]
# A probe's reservation before its kind has settled once (micro-USD; absent: 0). Foundry prices are unpublished, so each
# is sized at about one top-tier LLM call: a cap below it fails closed before the call. `llm` / `decision` stay at 0: one
# call costs ~100 to ~50k across the model lattice, so any seed would block cheap tight-cap runs or protect nothing.
FIRST_RESERVE_MICROUSD: dict[str, int] = {"predict": 10_000, "solve": 50_000, "office": 50_000}


@dataclass
class BudgetMeter:
    """Fail-closed spend cap: paid effects `reserve` the largest cost seen for their kind, then `settle`; until a
    kind has settled once, its first call runs alone (the probe, reserving `FIRST_RESERVE_MICROUSD`) and same-kind
    calls wait."""

    max_cost_microusd: int | None = None
    spent_microusd: int = 0
    reserved_microusd: int = 0
    _estimate: dict[str, int] = field(default_factory=dict, repr=False)
    _probe: dict[str, asyncio.Event] = field(default_factory=dict, repr=False)

    def check(self) -> None:
        """Raise BudgetExceeded if max is set and spent >= max."""
        if self.max_cost_microusd is not None and self.spent_microusd >= self.max_cost_microusd:
            raise BudgetExceeded(f"spent {self.spent_microusd} >= max {self.max_cost_microusd} micro-USD")

    async def reserve(self, kind: str) -> BudgetToken:
        mx = self.max_cost_microusd
        if mx is None:
            return kind, 0, None
        while kind not in self._estimate and (pending := self._probe.get(kind)) is not None:
            await pending.wait()
        self.check()
        est = self._estimate.get(kind) or FIRST_RESERVE_MICROUSD.get(kind, 0)  # a learned 0 keeps a seeded kind's seed
        if self.spent_microusd + self.reserved_microusd + est > mx:
            raise BudgetExceeded(f"spent {self.spent_microusd} + reserved {self.reserved_microusd} + {est} > max {mx}")
        probe = None
        if kind not in self._estimate:
            probe = self._probe[kind] = asyncio.Event()
        self.reserved_microusd += est
        return kind, est, probe

    def settle(self, token: BudgetToken, actual: int | None) -> None:
        """Release a reservation; `actual=None` means the call failed (no estimate learned)."""
        kind, est, probe = token
        self.reserved_microusd -= est
        if actual is not None:
            self.spent_microusd += actual
            self._estimate[kind] = max(self._estimate.get(kind, 0), actual)
        if probe is not None:
            del self._probe[kind]
            probe.set()


@dataclass
class ObserverBus:
    observers: list[Observer] = field(default_factory=list)

    @property
    def active(self) -> bool:
        return bool(self.observers)

    def emit(self, event: dict[str, Any]) -> None:
        for observer in self.observers:
            observer(event)


@dataclass
class ExecutionContext:
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    budget: BudgetMeter = field(default_factory=BudgetMeter)
    bus: ObserverBus = field(default_factory=ObserverBus)
    slots: SlotRegistry = SLOTS
    cassette: CassetteSession | None = None
    tenant: str | None = None  # per-request Uthereal tenant; None: each client's env/default tenant
    caller_scope: str | None = None  # per-request caller identity / W3C trace context: `outbound_headers()`
    caller: str | None = None
    traceparent: str | None = None
    tracestate: str | None = None
    approvals: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)  # `ApprovalGate` node_path -> decision
    trace: WorkflowTrace = field(init=False)
    _occurrences: dict[str, int] = field(default_factory=dict, init=False, repr=False)
    _sidecar: ArtifactSidecar | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        self.trace = WorkflowTrace(run_id=self.run_id, tenant=self.tenant)

    @property
    def sidecar(self) -> ArtifactSidecar:
        if self._sidecar is None:
            from operad.platform.sidecar import ArtifactSidecar

            self._sidecar = ArtifactSidecar()
        return self._sidecar


_CONTEXT: ContextVar[ExecutionContext | None] = ContextVar("operad_context", default=None)
_FRAME: ContextVar[TraceFrame | None] = ContextVar("operad_frame", default=None)
_SINKS: ContextVar[tuple[list[TraceFrame], ...]] = ContextVar("operad_sinks", default=())


def current_context() -> ExecutionContext | None:
    return _CONTEXT.get()


def current_frame() -> TraceFrame | None:
    return _FRAME.get()


def current_tenant(default: str | None = None) -> str | None:
    """The effective tenant of a request: the active run's `tenant`, else `default` (a client's env/default tenant;
    None: effect keys of runs without a per-request tenant keep their default form)."""
    ctx = _CONTEXT.get()
    return default if ctx is None or ctx.tenant is None else ctx.tenant


_BAD_TENANT = re.compile(r"[;,=]|[^\x21-\x7e]")  # printable non-space ASCII only


def check_tenant(tenant: str | None) -> str | None:
    """A per-request tenant: "" is None; `;` `,` `=` (which could forge `x-uth-attribution` fields), whitespace,
    control or non-ASCII characters (which fail outbound encoding) are a ValueError."""
    if tenant and (_BAD_TENANT.search(tenant) or len(tenant) > 256):
        raise ValueError(f"invalid tenant {tenant[:64]!r}: printable ASCII without ';', ',', '=' or spaces, <= 256 chars")
    return tenant or None


_BAD_HEADER = re.compile(r"[^\x20-\x7e]")
_HEADER_MAX = {"tracestate": 512}  # W3C tracestate cap; any other header value: 4096 characters
# `ExecutionContext` field -> outbound HTTP header (sent only when set; never part of effect / cassette keys).
_CALLER_HEADERS = {"caller_scope": "X-Uthereal-Caller-Scope", "caller": "x-uthereal-caller",
                  "traceparent": "traceparent", "tracestate": "tracestate"}  # fmt: skip


def _check_header(name: str, value: str | None) -> str | None:
    """A per-request header value: "" is None; anything but printable ASCII (CR/LF could inject headers, non-ASCII
    fails outbound encoding) or over its length cap is a ValueError."""
    if value and (_BAD_HEADER.search(value) or len(value) > _HEADER_MAX.get(name, 4096)):
        raise ValueError(f"invalid {name} {value[:64]!r}: printable ASCII only, <= {_HEADER_MAX.get(name, 4096)} characters")
    return value or None


def outbound_headers() -> dict[str, str]:
    """The active run's caller-identity / trace-context headers (only those set)."""
    ctx = _CONTEXT.get()
    return {} if ctx is None else {h: v for k, h in _CALLER_HEADERS.items() if (v := getattr(ctx, k)) is not None}


def current_slots() -> SlotRegistry:
    """Lane semaphores of the active run (`run_context(slots=...)`), else the process-wide `SLOTS`."""
    ctx = _CONTEXT.get()
    return SLOTS if ctx is None else ctx.slots


@asynccontextmanager
async def run_context(
    *,
    run_id: str | None = None,
    max_cost_microusd: int | None = None,
    budget: BudgetMeter | None = None,
    observers: Iterable[Observer] = (),
    cassette: CassetteSession | None = None,
    slots: SlotRegistry | None = None,
    tenant: str | None = None,
    caller_scope: str | None = None,
    caller: str | None = None,
    traceparent: str | None = None,
    tracestate: str | None = None,
    approvals: Mapping[str, Mapping[str, Any]] | None = None,
) -> AsyncIterator[ExecutionContext]:
    """Open a fresh run (defaults: the active cassette, `SLOTS`, the enclosing run's tenant, caller identity and
    approvals); enclosing `trace_sink()`s are hidden, so a nested run's frames never feed an outer invoke's trace."""
    identity = {"tenant": check_tenant(tenant)} | {k: _check_header(k, v) for k, v in (
        ("caller_scope", caller_scope), ("caller", caller), ("traceparent", traceparent), ("tracestate", tracestate))}
    if (outer := _CONTEXT.get()) is not None:  # a nested run keeps the enclosing request's identity
        identity = {k: getattr(outer, k) if v is None else v for k, v in identity.items()}
    ctx = ExecutionContext(
        approvals=approvals if approvals is not None else outer.approvals if outer is not None else {},
        **identity,
        run_id=run_id or uuid.uuid4().hex,
        budget=budget if budget is not None else BudgetMeter(max_cost_microusd),
        bus=ObserverBus(list(observers)),
        slots=slots if slots is not None else SLOTS,
        cassette=cassette if cassette is not None else current_cassette(),
    )
    ctx_token, frame_token, sinks_token = _CONTEXT.set(ctx), _FRAME.set(None), _SINKS.set(())
    try:
        yield ctx
    finally:
        _SINKS.reset(sinks_token)
        _FRAME.reset(frame_token)
        _CONTEXT.reset(ctx_token)


@contextmanager
def trace_sink() -> Iterator[list[TraceFrame]]:
    """Collect every frame started inside this block (nested sinks also feed their enclosing ones)."""
    sink: list[TraceFrame] = []
    token = _SINKS.set((*_SINKS.get(), sink))
    try:
        yield sink
    finally:
        _SINKS.reset(token)


class node_frame:  # noqa: N801  # a context manager, used as `with node_frame(...) as frame`
    """Record one node execution, appended at start; `index` defaults to the enclosing frame's. A slotted class, not
    `@contextmanager`: it runs once per node and the generator protocol costs ~1 us."""

    __slots__ = ("_bus", "_ctx", "_t0", "_token", "frame")

    def __init__(self, path: str, module: Any, x: BaseModel | None, *, index: int | None = None) -> None:
        ctx = _CONTEXT.get()
        parent = _FRAME.get()
        self.frame = new_frame(
            node_path=path,
            node_kind=module.node_kind,
            composite_kind=getattr(module, "composite_kind", None),
            node_class=type(module).__qualname__,
            iteration_or_item_index=index if index is not None or parent is None else parent.iteration_or_item_index,
            input_dump=None if x is None else trace_dump(x),
            started_at=time.time(),
            parent_seq=None if parent is None else parent.seq,
        )
        self._ctx = ctx
        self._bus = ctx.bus if ctx is not None and ctx.bus.active else None

    def __enter__(self) -> TraceFrame:
        frame = self.frame
        if self._ctx is not None:  # `seq` is the frame's index in the run trace, taken as it is appended
            frames = self._ctx.trace.frames
            frame.__dict__["seq"] = len(frames)
            frames.append(frame)
        for sink in _SINKS.get():
            sink.append(frame)
        self._token = _FRAME.set(frame)
        if self._bus is not None:
            self._bus.emit({"type": "node_start", "run_id": self._ctx.run_id, "frame": frame})  # type: ignore[union-attr]
        self._t0 = time.perf_counter()
        return frame

    def __exit__(self, exc_type: Any, exc: BaseException | None, tb: Any) -> None:
        frame = self.frame
        if isinstance(exc, WorkflowPaused):
            frame.status = "paused"
        elif exc is not None:
            frame.status, frame.error = "error", error_text(exc)
        frame.latency_ms = (time.perf_counter() - self._t0) * 1000
        _FRAME.reset(self._token)
        if self._bus is not None:
            self._bus.emit({"type": "node_end", "run_id": self._ctx.run_id, "frame": frame})  # type: ignore[union-attr]
