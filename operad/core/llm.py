"""Provider-neutral LLM / decision wire types and the `ModelClient` protocol."""

from __future__ import annotations

from typing import Any, Protocol

from pydantic import BaseModel, Field


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class LLMRequest(BaseModel):
    model: str
    messages: list[dict[str, Any]]
    json_schema: dict[str, Any] | None = None
    schema_name: str = "Output"
    tools: list[dict[str, Any]] = Field(default_factory=list)
    prompt_cache_key: str | None = None
    reasoning_effort: str | None = None
    temperature: float | None = None
    max_output_tokens: int | None = None
    operation: str = "operad"


class LLMResponse(BaseModel):
    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    model: str
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    cost_microusd: int = 0
    latency_ms: float = 0.0
    truncated: bool = False  # cut at the output-token cap: `text` may be partial JSON, `tool_calls` are dropped


class DecisionResponse(BaseModel):
    answers: dict[str, dict[str, Any]]
    model: str
    input_tokens: int = 0
    cost_microusd: int = 0
    latency_ms: float = 0.0


class ModelClient(Protocol):
    async def generate(self, req: LLMRequest) -> LLMResponse: ...

    async def decide(
        self,
        state: dict[str, Any],
        questions: dict[str, Any],
        *,
        model: str = "s1-decision",
        operation: str = "operad",
    ) -> DecisionResponse: ...
