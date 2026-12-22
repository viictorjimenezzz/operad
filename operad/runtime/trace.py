"""Canonical `WorkflowTrace` contract (C4.2): produced by the engine, consumed by `orch-optim`."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

NodeKind = Literal["cognitive", "platform", "transform", "composite"]
CompositeKind = Literal["sequential", "parallel", "router", "map", "loop", "pattern", "graph"]


class TraceFrame(BaseModel):
    """One node execution.

    `rendered_prompt` is the dynamic user suffix whenever `prompt_cache_key` is registered in the owning
    `WorkflowTrace.prompt_registry` (the static prefix is stored there once); otherwise it is the whole
    prompt. Read prompts via `WorkflowTrace.full_prompt(frame)`.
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
