"""The single effect boundary: content-addressed keys, cassette record/replay, budget, frame accounting."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Literal

from operad.runtime.context import current_context, current_frame
from operad.utils.cassette import current_cassette
from operad.utils.errors import BudgetExceeded, CassetteMiss
from operad.utils.hashing import sha256_hex

EffectKind = Literal["llm", "decision", "knowledge_query", "knowledge_ask", "tool"]
# Priced kinds report `cost_microusd` (+ token usage); the rest are unmetered (a tool's nested calls meter themselves).
PRICED: frozenset[str] = frozenset({"llm", "decision"})
USAGE = ("cost_microusd", "input_tokens", "cached_input_tokens", "output_tokens")


async def effect(
    kind: EffectKind,
    request: dict[str, Any],
    call: Callable[[], Awaitable[dict[str, Any]]],
    *,
    key: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run `call` (or replay it). `key` is caller-chosen key material and must never hold secrets.

    The cassette key is `sha256(base + ":" + n)` where `base = sha256({"kind", **key})` and `n` counts
    earlier identical effects in this run (start order), so repeated identical calls replay distinctly.
    Only real calls are budgeted (reserve -> call -> settle); a priced call that reports no cost under a
    budget fails closed. Replays are $0 but still stamp the recorded usage on the frame.
    """
    ctx = current_context()
    cassette = ctx.cassette if ctx is not None else current_cassette()
    base = sha256_hex({"kind": kind, **(key or request)})
    n = 0
    if ctx is not None:
        n = ctx._occurrences.get(base, 0)
        ctx._occurrences[base] = n + 1
    digest = sha256_hex(f"{base}:{n}")
    response = cassette.get(digest) if cassette is not None and cassette.mode != "record" else None
    from_cassette = response is not None
    if response is None:
        if cassette is not None and cassette.mode == "replay":
            raise CassetteMiss(f"{kind} effect {digest}")
        budget, token, cost = ctx.budget if ctx is not None else None, None, None
        if budget is not None and kind in PRICED:
            token = await budget.reserve(kind)
        elif budget is not None:
            budget.check()
        try:
            response = await call()
            cost = response.get("cost_microusd")
        finally:
            if token is not None:
                budget.settle(token, cost)  # type: ignore[union-attr]
        if token is not None and cost is None and budget.max_cost_microusd is not None:  # type: ignore[union-attr]
            raise BudgetExceeded(f"{kind} effect: cost not reported")
        if cassette is not None:
            cassette.put(digest, kind, response)
    frame = current_frame()
    if frame is not None:
        if kind in PRICED:
            for k in USAGE:
                setattr(frame, k, getattr(frame, k) + response.get(k, 0))
            if from_cassette:
                frame.replayed_cost_microusd += response.get("cost_microusd", 0)
        frame.effect_keys.append(digest)
    return response
