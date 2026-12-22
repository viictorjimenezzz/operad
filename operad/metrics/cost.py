"""Cost / token estimation metrics and observers."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from ..runtime.trace import Trace


# Live `127.0.0.1:18443` GlobalStandard rates, USD per 1M tokens (input, cached input, output).
# FALLBACK only: a live `cost_microusd` (`uth.cost_microusd.total`) on the output always wins.
# `s1-decision` has no cache tier, so cached input bills at the input rate.
PRICE_TABLE: dict[str, tuple[float, float, float]] = {
    "gateways_ai:s1-decision": (0.042, 0.042, 0.0),
    "gateways_ai:gpt-6-luna": (0.10, 0.01, 0.50),
    "gateways_ai:gpt-5.4-nano": (0.20, 0.02, 1.25),
    "gateways_ai:gpt-5.4-mini": (0.75, 0.075, 4.50),
    "gateways_ai:gpt-6.1-terra": (1.00, 0.10, 5.00),
    "gateways_ai:gpt-6.1-sol": (2.00, 0.20, 10.00),
}


@dataclass(frozen=True)
class Pricing:
    """USD per 1M tokens for one `backend:model` pair (equivalently micro-USD per token)."""

    input_per_1m: float
    cached_input_per_1m: float
    output_per_1m: float


class CostReport(BaseModel):
    """Trace-level totals + per-step breakdown."""

    run_id: str
    prompt_tokens: int
    cached_input_tokens: int
    completion_tokens: int
    cost_microusd: int
    per_step: list[dict[str, float | int | str]] = []


def _default_tokenizer(text: str) -> int:
    return max(0, len(text) // 4)


def cost_estimate(
    trace: Trace,
    *,
    pricing: dict[str, Pricing] | None = None,
    tokenizer: Callable[[str], int] = _default_tokenizer,
) -> CostReport:
    """Estimate total tokens and USD spend for a completed `Trace`."""
    prompt_total = 0
    cached_total = 0
    completion_total = 0
    cost_total = 0
    per_step: list[dict[str, float | int | str]] = []

    for step in trace.steps:
        out = step.output
        p_toks = out.prompt_tokens
        c_toks = out.completion_tokens
        if p_toks is None:
            p_toks = tokenizer("")
        if c_toks is None:
            c_toks = 0
        cached = getattr(out, "cached_input_tokens", None) or 0
        cost = getattr(out, "cost_microusd", None)
        if cost is None:
            cost = _price_microusd(_lookup_rate(pricing, _pricing_key_for_step(out)), p_toks, cached, c_toks)

        prompt_total += p_toks
        cached_total += cached
        completion_total += c_toks
        cost_total += cost

        per_step.append(
            {
                "agent_path": step.agent_path,
                "prompt_tokens": int(p_toks),
                "cached_input_tokens": int(cached),
                "completion_tokens": int(c_toks),
                "cost_microusd": int(cost),
            }
        )

    return CostReport(
        run_id=trace.run_id,
        prompt_tokens=prompt_total,
        cached_input_tokens=cached_total,
        completion_tokens=completion_total,
        cost_microusd=cost_total,
        per_step=per_step,
    )


def _pricing_key_for_step(out: Any) -> str:
    backend = getattr(out, "backend", "") or "unknown"
    model = getattr(out, "model", "") or "unknown"
    return f"{backend}:{model}"


def _lookup_rate(pricing: dict[str, Pricing] | None, key: str) -> Pricing:
    if pricing is not None and key in pricing:
        return pricing[key]
    if key in PRICE_TABLE:
        return Pricing(*PRICE_TABLE[key])
    return Pricing(0.0, 0.0, 0.0)


def _price_microusd(rate: Pricing, prompt_tokens: int, cached_input_tokens: int, completion_tokens: int) -> int:
    """`prompt_tokens` includes `cached_input_tokens` (provider convention)."""
    return round(
        (prompt_tokens - cached_input_tokens) * rate.input_per_1m
        + cached_input_tokens * rate.cached_input_per_1m
        + completion_tokens * rate.output_per_1m
    )


@dataclass
class CostTracker:
    """Accumulates token and micro-USD totals keyed by ``run_id``."""

    pricing: dict[str, Pricing] | None = None
    _totals: dict[str, dict[str, int]] = field(
        default_factory=lambda: defaultdict(
            lambda: {"prompt_tokens": 0, "cached_input_tokens": 0, "completion_tokens": 0, "cost_microusd": 0}
        )
    )

    def add(
        self,
        *,
        run_id: str,
        backend: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        cached_input_tokens: int = 0,
        cost_microusd: int | None = None,
    ) -> None:
        """A live `cost_microusd` wins; otherwise the price table is the fallback."""
        if cost_microusd is None:
            rate = _lookup_rate(self.pricing, f"{backend}:{model}")
            cost_microusd = _price_microusd(rate, prompt_tokens, cached_input_tokens, completion_tokens)
        bucket = self._totals[run_id]
        bucket["prompt_tokens"] += prompt_tokens
        bucket["cached_input_tokens"] += cached_input_tokens
        bucket["completion_tokens"] += completion_tokens
        bucket["cost_microusd"] += cost_microusd

    async def on_event(self, event: Any) -> None:
        if getattr(event, "kind", None) != "end":
            return
        out = getattr(event, "output", None)
        if out is None:
            return
        self.add(
            run_id=getattr(out, "run_id", "") or getattr(event, "run_id", ""),
            backend=getattr(out, "backend", "") or "unknown",
            model=getattr(out, "model", "") or "unknown",
            prompt_tokens=int(getattr(out, "prompt_tokens", None) or 0),
            completion_tokens=int(getattr(out, "completion_tokens", None) or 0),
            cached_input_tokens=int(getattr(out, "cached_input_tokens", None) or 0),
            cost_microusd=getattr(out, "cost_microusd", None),
        )

    def totals(self) -> dict[str, dict[str, float]]:
        """Per-run counters plus a derived ``cost_usd`` for display."""
        return {run_id: {**v, "cost_usd": v["cost_microusd"] / 1e6} for run_id, v in self._totals.items()}


@dataclass
class CostObserver:
    """Observer that accumulates token + USD spend per ``run_id``."""

    tracker: CostTracker = field(default_factory=CostTracker)
    pricing: dict[str, Pricing] | None = None

    async def on_event(self, event: Any) -> None:
        if self.tracker.pricing is None:
            self.tracker.pricing = self.pricing
        await self.tracker.on_event(event)

    def totals(self) -> dict[str, dict[str, float]]:
        return self.tracker.totals()


__all__ = [
    "CostObserver",
    "CostReport",
    "CostTracker",
    "PRICE_TABLE",
    "Pricing",
    "cost_estimate",
]
