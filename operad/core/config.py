"""Model configuration and tier aliases."""

from __future__ import annotations

import os
from typing import Literal, Self
from urllib.parse import urlsplit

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
# Model family (a `-`-separated name token: `gpt-6.2-sol` is a sol) -> accepted `reasoning_effort` values, per the :18443
# gateway (2026-12 probe; none accepts "minimal"). Models of no listed family take no effort: the gateway drops it.
_ALL: tuple[str, ...] = ("none", "low", "medium", "high", "xhigh", "max")
REASONING_EFFORTS: dict[str, tuple[str, ...]] = {
    "sol": _ALL[1:], "luna": _ALL, "terra": _ALL, "mini": _ALL[:-1], "nano": _ALL[:-1],
}


def resolve_model(name: str) -> str:
    return TIERS.get(name, name)


def reasoning_efforts(model: str) -> tuple[str, ...] | None:
    """Efforts `model` (tier alias or name) accepts; None: its requests carry no reasoning effort."""
    return next((v for t in resolve_model(model).split("-") if (v := REASONING_EFFORTS.get(t)) is not None), None)


GATEWAY_URL = "http://127.0.0.1:18443"  # `GATEWAYS_AI_URL` overrides it


def check_host(host: str | None) -> None:
    """SSRF guard: ValueError unless `host` is None, or an http(s) URL with no userinfo whose origin is the gateway's or
    whose origin or host name is listed in `OPERAD_ALLOWED_GATEWAY_HOSTS` (comma-separated, case-insensitive)."""
    names = [os.environ.get("GATEWAYS_AI_URL") or GATEWAY_URL, *os.environ.get("OPERAD_ALLOWED_GATEWAY_HOSTS", "").split(",")]
    allowed = {f"{(u := urlsplit(n)).scheme}://{u.netloc}" if "://" in n else n for n in (n.strip().lower() for n in names) if n}
    u = urlsplit((host or "").strip().lower())
    ok = u.scheme in ("http", "https") and "@" not in u.netloc and {f"{u.scheme}://{u.netloc}", u.hostname} & allowed
    if host is not None and not ok:
        raise ValueError(f"host {host!r} is not the gateway's or in OPERAD_ALLOWED_GATEWAY_HOSTS")


def check_reasoning(model: str, effort: str | None) -> None:
    """ValueError when `model` takes reasoning efforts but not `effort` (it would answer HTTP 400)."""
    if effort is not None and (allowed := reasoning_efforts(model)) is not None and effort not in allowed:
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
    def _check(self) -> Self:
        check_reasoning(self.model, self.reasoning_effort)
        check_host(self.host)  # a bundle's host: README section 9
        return self
