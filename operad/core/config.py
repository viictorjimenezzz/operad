"""Model configuration and tier aliases."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

TIERS: dict[str, str] = {
    "decision": "s1-decision",
    "nano": "gpt-5.4-nano",
    "fast": "gpt-5.4-mini",
    "mini": "gpt-5.4-mini",
    "balanced": "gpt-6-luna",
    "luna": "gpt-6-luna",
    "thinking_low": "gpt-6-luna",
    "thinking_high": "gpt-6.1-terra",
    "terra": "gpt-6.1-terra",
    "frontier": "gpt-6.1-sol",
    "sol": "gpt-6.1-sol",
}


def resolve_model(name: str) -> str:
    return TIERS.get(name, name)


class Configuration(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    backend: Literal["gateways_ai"] = "gateways_ai"
    model: str = "gpt-6-luna"
    host: str | None = None
    api: Literal["responses", "chat"] = "responses"
    reasoning_effort: Literal["none", "minimal", "low", "medium", "high"] | None = None
    temperature: float | None = None
    max_output_tokens: int | None = None
    timeout_s: float = 120.0
