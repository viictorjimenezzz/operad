"""Canonical `WorkflowTrace` contract (C4.2): produced by the engine, consumed by `orch-optim`."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from operad.utils.hashing import sha256_hex

NodeKind = Literal["cognitive", "platform", "transform", "composite"]
CompositeKind = Literal["sequential", "parallel", "router", "map", "loop", "pattern", "graph"]


class TraceFrame(BaseModel):
    """One node execution.

    `rendered_prompt` is the dynamic user suffix whenever `prompt_cache_key` is registered in the owning
    `WorkflowTrace.prompt_registry` (the static prefix is stored there once); otherwise it is the whole
    prompt. Read prompts via `WorkflowTrace.full_prompt(frame)`. `seq` is the frame's start order in its run and
    `parent_seq` the enclosing frame's `seq` (exact span parents even for concurrent Map items / Loop iterations).
    """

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
    status: Literal["ok", "error"] = "ok"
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


def new_frame(**fields: Any) -> TraceFrame:
    """Unvalidated `TraceFrame` for the engine hot path (callers pass well-typed values); ~2x `__init__`.

    `model_construct` is slower than validation on pydantic 2.13, so the instance state is set directly.
    """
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


class WorkflowTrace(BaseModel):
    run_id: str
    spec_digest: str | None = None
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
        out: dict[str, list[str]] = {}
        for f in self.frames:
            if f.unfired_branches:
                prefix = f"{f.node_path}." if f.node_path else ""
                out[f.node_path] = [f"{prefix}{b}" for b in f.unfired_branches]
        return out

    def by_path(self, path: str) -> list[TraceFrame]:
        return [f for f in self.frames if f.node_path == path]

    def _leaf_sum(self, attr: str) -> int:
        return sum(getattr(f, attr) for f in self.frames if f.node_kind != "composite")

    @property
    def cost_microusd(self) -> int:
        return self._leaf_sum("cost_microusd")

    @property
    def replayed_cost_microusd(self) -> int:
        return self._leaf_sum("replayed_cost_microusd")

    @property
    def input_tokens(self) -> int:
        return self._leaf_sum("input_tokens")

    @property
    def cached_input_tokens(self) -> int:
        return self._leaf_sum("cached_input_tokens")

    @property
    def output_tokens(self) -> int:
        return self._leaf_sum("output_tokens")

    def to_otel_spans(self) -> list[dict[str, Any]]:
        """Zero-dependency OTLP/JSON spans, one per frame (see `to_otlp` for the export envelope).

        `traceId` is `run_id` (sha256-derived when it is not 32 hex); `spanId` is sha256(run_id, seq)[:16] (unique per
        run, so invokes sharing a run never collide) and, for seq-less (pre-`seq`) frames, sha256(run_id, node_path,
        iteration_or_item_index, n)[:16], n counting earlier such frames with the same path and index: the same trace
        always yields the same ids. `parentSpanId` follows `parent_seq` (absent for the root); a seq-less frame hangs
        off the nearest preceding frame at its longest strict path prefix, preferring one with the same index.
        """
        tid = self.run_id if re.fullmatch(r"[0-9a-f]{32}", self.run_id) else sha256_hex(self.run_id)[:32]
        seen: dict[tuple[str, int | None], int] = {}
        by_seq: dict[int, str] = {}
        last: dict[tuple[str, int | None] | str, str] = {}  # (path, index) and path -> latest span id
        spans = []
        for f in self.frames:
            key = (f.node_path, f.iteration_or_item_index)
            parent = by_seq.get(f.parent_seq)  # type: ignore[arg-type]
            if f.seq is not None:
                sid = by_seq[f.seq] = sha256_hex([self.run_id, f.seq])[:16]
            else:
                n = seen[key] = seen.get(key, -1) + 1
                sid = sha256_hex([self.run_id, f.node_path, f.iteration_or_item_index, n])[:16]
                parts = f.node_path.split(".") if f.node_path else []
                prefixes = (".".join(parts[:i]) for i in range(len(parts) - 1, -1, -1))  # longest first
                parent = next((p for q in prefixes if (p := last.get((q, key[1])) or last.get(q))), None)
            last[key] = last[f.node_path] = sid
            attrs = {
                "operad.node_kind": f.node_kind, "operad.composite_kind": f.composite_kind, "operad.node_class": f.node_class,
                "operad.model": f.model, "operad.cost_microusd": f.cost_microusd,
                "operad.replayed_cost_microusd": f.replayed_cost_microusd, "operad.input_tokens": f.input_tokens,
                "operad.cached_input_tokens": f.cached_input_tokens, "operad.output_tokens": f.output_tokens,
                "operad.spec_digest": self.spec_digest or None, "operad.minted_citations_count": len(f.minted_citations),
                "operad.iteration_or_item_index": f.iteration_or_item_index,
            }  # fmt: skip
            start = int(f.started_at * 1e9)
            span = {"traceId": tid, "spanId": sid, "name": f.node_path or f.node_class, "kind": 1}  # SPAN_KIND_INTERNAL
            if parent is not None:
                span["parentSpanId"] = parent
            spans.append(span | {
                "startTimeUnixNano": str(start),
                "endTimeUnixNano": str(start + int(f.latency_ms * 1e6)),
                "status": {"code": 2, "message": f.error or ""} if f.status == "error" else {"code": 1},
                "attributes": [_attr(k, v) for k, v in attrs.items() if v is not None],
            })  # fmt: skip
        return spans

    def to_otlp(self) -> dict[str, Any]:
        """The standard OTLP/JSON `ExportTraceServiceRequest` body (`POST <collector>/v1/traces`)."""
        resource = {"attributes": [_attr("service.name", "operad")]}
        return {"resourceSpans": [{"resource": resource, "scopeSpans": [{"scope": {"name": "operad"}, "spans": self.to_otel_spans()}]}]}


def _attr(key: str, value: str | int) -> dict[str, Any]:
    """OTLP/JSON `KeyValue` (int64 values are JSON strings, per the proto3 JSON mapping)."""
    return {"key": key, "value": {"intValue": str(value)} if isinstance(value, int) else {"stringValue": value}}
