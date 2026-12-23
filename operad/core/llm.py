"""Provider-neutral LLM / decision wire types and the `ModelClient` protocol."""

from __future__ import annotations

from typing import Any, Literal, Protocol, Self

from pydantic import BaseModel, Field, SerializationInfo, field_serializer, model_validator

from operad.utils.hashing import blob_ref


class ImagePart(BaseModel):
    """An image in an `Agent` input (a top-level field, or a list of them): sent as an image content block, its
    place in the text JSON taking a `"<image n>"` placeholder. Exactly one of `url` / `data_base64` is set."""

    url: str | None = None
    data_base64: str | None = None
    media_type: str = "image/png"
    detail: Literal["low", "high", "auto"] = "auto"

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if (self.url is None) == (self.data_base64 is None):
            raise ValueError("ImagePart needs exactly one of url / data_base64")
        return self

    @field_serializer("data_base64")
    def _redact(self, v: str | None, info: SerializationInfo) -> str | None:
        return blob_ref(v) if v is not None and (info.context or {}).get("redact_blobs") else v

    @property
    def src(self) -> str:
        """`url`, or a `data:` URL of the base64 payload."""
        return self.url or f"data:{self.media_type};base64,{self.data_base64}"


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class LLMRequest(BaseModel):
    """`messages` are provider-neutral; a user `content` with images is a block list:
    `{"type": "text", "text"}` and `{"type": "image", "url": <URL or data: URL>, "detail"}`."""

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
        self, state: dict[str, Any], questions: dict[str, Any], *, model: str = "s1-decision", operation: str = "operad"
    ) -> DecisionResponse: ...
