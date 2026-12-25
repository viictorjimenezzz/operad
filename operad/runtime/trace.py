"""Canonical `WorkflowTrace` contract: produced by the engine, consumed by the optimizer and Studio."""

from __future__ import annotations

import os
import re
from typing import Any, Literal
from urllib.parse import unquote

from pydantic import BaseModel, Field

from operad.utils.errors import error_code
from operad.utils.hashing import REDACT, sha256_hex

NodeKind = Literal["cognitive", "platform", "transform", "composite"]
CompositeKind = Literal["sequential", "parallel", "router", "map", "loop", "pattern", "graph"]


class TraceFrame(BaseModel):
    """One node execution. `rendered_prompt` is the user suffix when `prompt_cache_key` is in the trace's
    `prompt_registry` (read via `WorkflowTrace.full_prompt`); `seq` is the start order, `parent_seq` the parent's."""

    node_path: str
    node_kind: NodeKind
    composite_kind: CompositeKind | None = None
    node_class: str
    iteration_or_item_index: int | None = None
    input_dump: Any = None
    output_dump: Any = None
    rendered_prompt: str | None = None
    prompt_cache_key: str | None = None
    model: str | None = None
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    minted_citations: list[str] = Field(default_factory=list)
    effect_keys: list[str] = Field(default_factory=list)
    cost_microusd: int = 0
    replayed_cost_microusd: int = 0
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: float = 0.0
    started_at: float = 0.0
    status: Literal["ok", "error", "paused"] = "ok"
    error: str | None = None
    fired_branches: list[str] = Field(default_factory=list)
    unfired_branches: list[str] = Field(default_factory=list)
    converged: bool | None = None
    seq: int | None = None
    parent_seq: int | None = None


# Every field in `model_fields` order (dumps follow `__dict__` order); required ones are always passed by callers.
_DEFAULTS = {k: None if f.is_required() or f.default_factory else f.default for k, f in TraceFrame.model_fields.items()}
_FACTORIES = tuple((k, f.default_factory) for k, f in TraceFrame.model_fields.items() if f.default_factory is not None)
# Shared by every fast frame: all fields count as set, and pydantic's `fields_set.add(name)` on assignment
# never grows it (names are already present), so frames carry no per-instance set.
_ALL_FIELDS = set(TraceFrame.model_fields)


def trace_dump(x: BaseModel) -> Any:
    """A frame's `input_dump` / `output_dump`: JSON mode, blobs (`ImagePart` data) redacted to `blob_ref`s."""
    return x.model_dump(mode="json", context=REDACT)


def new_frame(**fields: Any) -> TraceFrame:
    """Unvalidated `TraceFrame` for the hot path (~2x `__init__`; `model_construct` is slower on pydantic 2.13)."""
    d = _DEFAULTS.copy()
    d.update(fields)
    for k, factory in _FACTORIES:
        if k not in fields:
            d[k] = factory()  # type: ignore[call-arg]  # fresh per frame: no shared mutable defaults
    frame = object.__new__(TraceFrame)
    object.__setattr__(frame, "__dict__", d)
    object.__setattr__(frame, "__pydantic_fields_set__", _ALL_FIELDS)
    object.__setattr__(frame, "__pydantic_extra__", None)
    object.__setattr__(frame, "__pydantic_private__", None)
    return frame


_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_OTEL_OUTCOME = {"ok": "ok", "error": "failed", "paused": "ok"}


def _otel_operation(f: TraceFrame) -> str:
    """Map a frame onto Foundry's closed `uth/infra/telemetry/api.py:OPERATIONS` allowlist."""
    if f.node_kind == "composite":
        return "agents.run"
    if f.node_kind == "cognitive":
        if "decision" in (f.model or "").lower() or "decision" in f.node_class.lower():
            return "agents.decision"
        return "agents.model_call"
    return "agents.tool_call"


class WorkflowTrace(BaseModel):
    run_id: str
    spec_digest: str | None = None
    tenant: str | None = None  # the run's per-request Uthereal tenant (`uthereal.account` on spans)
    traceparent: str | None = None  # the caller's W3C trace context: spans join its trace under its span
    frames: list[TraceFrame] = Field(default_factory=list)
    edges: list[tuple[str, str]] = Field(default_factory=list)
    prompt_registry: dict[str, str] = Field(default_factory=dict)  # prompt_cache_key -> static prefix

    def full_prompt(self, frame: TraceFrame) -> str | None:
        """The exact prompt sent: registered static prefix + "\n\n" + suffix (or `rendered_prompt` as is)."""
        prefix = self.prompt_registry.get(frame.prompt_cache_key) if frame.prompt_cache_key else None
        if prefix is None or frame.rendered_prompt is None:
            return frame.rendered_prompt
        return f"{prefix}\n\n{frame.rendered_prompt}"

    @property
    def unfired(self) -> dict[str, list[str]]:
        return {f.node_path: [f"{f.node_path}.{b}" if f.node_path else b for b in f.unfired_branches]
                for f in self.frames if f.unfired_branches}

    def by_path(self, path: str) -> list[TraceFrame]:
        return [f for f in self.frames if f.node_path == path]

    def _leaf_sum(self, attr: str) -> int:
        return sum(getattr(f, attr) for f in self.frames if f.node_kind != "composite")

    # Run totals over leaf frames (composites only aggregate their children).
    cost_microusd = property(lambda self: self._leaf_sum("cost_microusd"))
    replayed_cost_microusd = property(lambda self: self._leaf_sum("replayed_cost_microusd"))
    input_tokens = property(lambda self: self._leaf_sum("input_tokens"))
    cached_input_tokens = property(lambda self: self._leaf_sum("cached_input_tokens"))
    output_tokens = property(lambda self: self._leaf_sum("output_tokens"))

    def to_otel_spans(self) -> list[dict[str, Any]]:
        """Zero-dependency OTLP/JSON spans, one per frame (`to_otlp` wraps them); ids, attributes: README section 12."""
        caller = re.fullmatch(r"[0-9a-f]{2}-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}", self.traceparent or "")
        tid = caller[1] if caller else self.run_id if re.fullmatch(r"[0-9a-f]{32}", self.run_id) else sha256_hex(self.run_id)[:32]
        sids = [sha256_hex([self.run_id, f.seq if f.seq is not None else f"#{i}"])[:16] for i, f in enumerate(self.frames)]
        by_seq = {f.seq: sid for f, sid in zip(self.frames, sids) if f.seq is not None}
        account = self.tenant if self.tenant and _UUID_RE.fullmatch(self.tenant) else None
        spans = []
        for f, sid in zip(self.frames, sids):
            error = f.status == "error"
            attrs = {
                "operad.node_path": f.node_path or f.node_class,
                "operad.node_kind": f.node_kind, "operad.composite_kind": f.composite_kind, "operad.node_class": f.node_class,
                "operad.model": f.model, "operad.cost_microusd": f.cost_microusd,
                "operad.replayed_cost_microusd": f.replayed_cost_microusd, "operad.input_tokens": f.input_tokens,
                "operad.cached_input_tokens": f.cached_input_tokens, "operad.output_tokens": f.output_tokens,
                "operad.spec_digest": self.spec_digest or None, "operad.minted_citations_count": len(f.minted_citations),
                "operad.iteration_or_item_index": f.iteration_or_item_index,
                "uthereal.service": "agents", "uthereal.operation": _otel_operation(f),
                "uthereal.model": f.model, "uthereal.outcome": _OTEL_OUTCOME.get(f.status, "failed"),
                "uthereal.duration_ms": round(f.latency_ms),
                "uthereal.units.tokens_input": f.input_tokens or None,
                "uthereal.units.tokens_cached_input": f.cached_input_tokens or None,
                "uthereal.units.tokens_output": f.output_tokens or None,
                "uthereal.error.code": error_code(f.error or "") if error else None, "uthereal.account": account,
            }  # fmt: skip
            start = int(f.started_at * 1e9)
            span = {"traceId": tid, "spanId": sid, "name": f.node_path or f.node_class, "kind": 1}  # SPAN_KIND_INTERNAL
            if (parent := by_seq.get(f.parent_seq, caller[2] if caller else None)) is not None:  # type: ignore[arg-type]
                span["parentSpanId"] = parent
            spans.append(span | {
                "startTimeUnixNano": str(start), "endTimeUnixNano": str(start + int(f.latency_ms * 1e6)),
                "status": {"code": 2, "message": f.error or ""} if error else {"code": 1},
                "attributes": [_attr(k, v) for k, v in attrs.items() if v is not None],
            })  # fmt: skip
        return spans

    def to_otlp(self, service_name: str | None = None) -> dict[str, Any]:
        """The standard OTLP/JSON `ExportTraceServiceRequest` body (`POST <collector>/v1/traces`)."""
        name = service_name or os.environ.get("OTEL_SERVICE_NAME") or "operad"
        resource = {"attributes": [_attr("service.name", name)]}
        return {"resourceSpans": [{"resource": resource, "scopeSpans": [{"scope": {"name": "operad"}, "spans": self.to_otel_spans()}]}]}

    async def export_otlp(self, endpoint: str | None = None, *, headers: dict[str, str] | None = None, timeout_s: float = 5.0) -> bool:
        """`post_otlp(self.to_otlp(), ...)`."""
        return await post_otlp(self.to_otlp(), endpoint, headers=headers, timeout_s=timeout_s)


async def post_otlp(body: dict[str, Any], endpoint: str | None = None, *, headers: dict[str, str] | None = None, timeout_s: float = 5.0) -> bool:
    """POST an OTLP/JSON body (endpoint, headers: README section 12) -> a 2xx; False with no endpoint or on any failure."""
    from operad.platform._http import pooled
    env = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_HEADERS") or os.environ.get("OTEL_EXPORTER_OTLP_HEADERS") or ""
    base = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    url = endpoint or os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") or base and f"{base.rstrip('/')}/v1/traces"
    try:  # `k=v,k2=v2`, URL-encoded
        pairs = (h.partition("=") for h in env.split(",") if "=" in h)
        sent = {unquote(k).strip(): unquote(v).strip() for k, _, v in pairs} | (headers or {})
        return bool(url) and (await pooled("otlp", url).post(url, json=body, headers=sent, timeout=timeout_s)).is_success
    except Exception:  # noqa: BLE001 - telemetry never fails a run
        return False


def _attr(key: str, value: str | int | bool) -> dict[str, Any]:
    """OTLP/JSON `KeyValue` (int64 values are JSON strings, per the proto3 JSON mapping; a bool is no int)."""
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    return {"key": key, "value": {"intValue": str(value)} if isinstance(value, int) else {"stringValue": value}}
