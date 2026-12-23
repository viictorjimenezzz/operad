"""The single effect boundary: content-addressed keys, cassette record/replay, budget, frame accounting."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, Literal

from operad.runtime.context import current_context, current_frame
from operad.utils.cassette import current_cassette
from operad.utils.errors import BudgetExceeded, CassetteMiss, GatewayError, KnowledgeError
from operad.utils.hashing import sha256_hex

EffectKind = Literal["llm", "decision", "knowledge_query", "knowledge_ask", "tool"]
# Priced kinds report `cost_microusd` (+ token usage); the rest are unmetered (a tool's nested calls meter themselves).
PRICED: frozenset[str] = frozenset({"llm", "decision"})
USAGE = ("cost_microusd", "input_tokens", "cached_input_tokens", "output_tokens")
# Service errors a cassette records as `{"__error__": base type, "message", "status"}` (tool bodies record their own);
# a subclass records its base name here, so replay never depends on the subclass being importable.
RECORDED_ERRORS: dict[str, type[GatewayError | KnowledgeError]] = {"GatewayError": GatewayError, "KnowledgeError": KnowledgeError}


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
    A `RECORDED_ERRORS` failure is recorded as an error envelope and re-raised; `replay` re-raises the recorded
    error, `record_missing` retries it live (a success overwrites it). Failures are never charged.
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
    if response is not None and "__error__" in response:
        if cassette.mode == "replay":  # type: ignore[union-attr]
            exc = RECORDED_ERRORS[response["__error__"]](response.get("status", 0), "")
            exc.args = (response["message"],)  # the recorded `str(exc)`, verbatim
            raise exc
        response = None  # record_missing: retry live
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
        except (GatewayError, KnowledgeError) as exc:
            if cassette is not None:
                name = next(n for n, c in RECORDED_ERRORS.items() if isinstance(exc, c))
                cassette.put(digest, kind, {"__error__": name, "message": str(exc), "status": getattr(exc, "status", 0)})
            raise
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
