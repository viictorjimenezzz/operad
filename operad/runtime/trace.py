"""Canonical `WorkflowTrace` contract (C4.2): produced by the engine, consumed by `orch-optim`."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

NodeKind = Literal["cognitive", "platform", "transform", "composite"]
CompositeKind = Literal["sequential", "parallel", "router", "map", "loop", "pattern", "graph"]


class TraceFrame(BaseModel):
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


class WorkflowTrace(BaseModel):
    run_id: str
    spec_digest: str | None = None
    frames: list[TraceFrame] = Field(default_factory=list)
    edges: list[tuple[str, str]] = Field(default_factory=list)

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
    def input_tokens(self) -> int:
        return self._leaf_sum("input_tokens")

    @property
    def cached_input_tokens(self) -> int:
        return self._leaf_sum("cached_input_tokens")

    @property
    def output_tokens(self) -> int:
        return self._leaf_sum("output_tokens")
