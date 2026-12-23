"""Model configuration and tier aliases."""

from __future__ import annotations

from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, model_validator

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


Effort = Literal["none", "low", "medium", "high", "xhigh", "max"]
# Model family (a `-`-separated token of the model name, so `gpt-6.2-sol` is a sol) -> accepted `reasoning_effort`
# values, as the :18443 gateway reports them (2026-12 probe; no model accepts "minimal"). Models of no listed family
# take no effort: the gateway drops it.
_ALL: tuple[str, ...] = ("none", "low", "medium", "high", "xhigh", "max")
REASONING_EFFORTS: dict[str, tuple[str, ...]] = {
    "sol": _ALL[1:], "luna": _ALL, "terra": _ALL, "mini": _ALL[:-1], "nano": _ALL[:-1],
}


def resolve_model(name: str) -> str:
    return TIERS.get(name, name)


def reasoning_efforts(model: str) -> tuple[str, ...] | None:
    """Efforts `model` (tier alias or name) accepts; None: its requests carry no reasoning effort."""
    name = resolve_model(model)
    return next((v for t in name.split("-") if (v := REASONING_EFFORTS.get(t)) is not None), None)


def supports_reasoning(model: str) -> bool:
    """Whether a provider request for `model` (tier alias or name) may carry a reasoning effort."""
    return reasoning_efforts(model) is not None


def check_reasoning(model: str, effort: str | None) -> None:
    """ValueError when `model` takes reasoning efforts but not `effort` (it would answer HTTP 400)."""
    allowed = reasoning_efforts(model)
    if effort is not None and allowed is not None and effort not in allowed:
        raise ValueError(f"reasoning_effort={effort!r} is not supported by {resolve_model(model)!r}; use one of {allowed}")


class Configuration(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    backend: Literal["gateways_ai"] = "gateways_ai"
    model: str = "gpt-6-luna"
    host: str | None = None
    api: Literal["responses", "chat"] = "responses"
    reasoning_effort: Effort | None = None
    temperature: float | None = None
    max_output_tokens: int | None = None
    timeout_s: float = 120.0

    @model_validator(mode="after")
    def _check_reasoning(self) -> Self:
        check_reasoning(self.model, self.reasoning_effort)
        return self
