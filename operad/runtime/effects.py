"""The single effect boundary: content-addressed keys, cassette record/replay, budget, frame accounting."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any, Literal

from operad.runtime.context import current_context, current_frame
from operad.runtime.fanout import _GRACE, Trimmed, trimming
from operad.utils.cassette import current_cassette
from operad.utils.errors import BudgetExceeded, CassetteMiss, GatewayError, KnowledgeError
from operad.utils.hashing import sha256_hex

EffectKind = Literal["llm", "decision", "knowledge_query", "knowledge_ask", "tool", "predict", "solve", "office"]
# Priced kinds report `cost_microusd` (+ token usage); the rest are unmetered (a tool's nested calls meter themselves).
# Foundry services are one kind each: `BudgetMeter` learns a reservation per kind, and their costs differ widely.
PRICED: frozenset[str] = frozenset({"llm", "decision", "predict", "solve", "office"})
USAGE = ("cost_microusd", "input_tokens", "cached_input_tokens", "output_tokens")
# Service errors a cassette records as `{"__error__": type name, "message", "status"}` (tool bodies record their own):
# a subclass records its base name, so replay never needs it importable (`OutputTruncated` is raised by `Agent` after
# its effects return, never inside one).
RECORDED_ERRORS: dict[str, type[GatewayError | KnowledgeError]] = {"GatewayError": GatewayError, "KnowledgeError": KnowledgeError}


_DIGEST: ContextVar[str] = ContextVar("effect_digest")


def effect_digest() -> str:
    """The running effect's cassette key, read inside its `call`: an idempotency key for a non-idempotent POST."""
    return _DIGEST.get()


def _replayed(err: dict[str, Any]) -> GatewayError | KnowledgeError:
    """The recorded error with its recorded `str(exc)` verbatim; an unknown name replays as a `GatewayError`."""
    name, msg = err["__error__"], err.get("message", "")
    cls = RECORDED_ERRORS.get(name)
    if cls is None:
        cls, msg = GatewayError, f"{name}: {msg}"
    exc = cls.__new__(cls)
    exc.args, exc.status = (msg,), err.get("status", 0)
    return exc


async def effect(
    kind: EffectKind, request: dict[str, Any], call: Callable[[], Awaitable[dict[str, Any]]], *,
    key: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run `call` (or replay it); `key` is caller-chosen key material and must never hold secrets.

    Cassette key: `sha256(base:n)`, `base = sha256({"kind", **key})`, `n` = earlier identical effects in the run.
    Only live calls are budgeted (a priced one reporting no cost under a budget is charged its reservation, then fails
    closed); replays stamp the recorded usage at $0. `RECORDED_ERRORS` are recorded: `replay` re-raises them,
    `record_missing` retries live (re-raises them under `replay_errors`); so are the tombstones `{"__trimmed__": true}`
    of calls a `fanout.bounded` trim cancelled (in a `grace` scope both modes raise `Trimmed`: a resumed run trims
    exactly what its paused run trimmed; outside one a tombstone is a miss).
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
    if response is not None and "__trimmed__" in response:
        if _GRACE.get() is not None:
            raise Trimmed(f"{kind} effect {digest}")
        response = None
    if response is not None and "__error__" in response:
        if cassette.replay_errors:  # type: ignore[union-attr]
            raise _replayed(response)
        response = None  # record_missing: retry live
    from_cassette = response is not None
    if response is None:
        if cassette is not None and cassette.mode == "replay":
            raise CassetteMiss(f"{kind} effect {digest}")
        budget, token, cost = ctx.budget if ctx is not None else None, None, None
        running = _DIGEST.set(digest)
        try:
            if budget is not None and kind in PRICED:
                token = await budget.reserve(kind)
            elif budget is not None:
                budget.check()
            response = await call()
            cost = response.get("cost_microusd")
        except (GatewayError, KnowledgeError) as exc:
            if cassette is not None:
                name = next(n for n, c in RECORDED_ERRORS.items() if isinstance(exc, c))
                cassette.put(digest, kind, {"__error__": name, "message": str(exc), "status": getattr(exc, "status", 0)})
            raise
        except asyncio.CancelledError:
            if cassette is not None and trimming():
                cassette.put(digest, kind, {"__trimmed__": True})
            raise
        finally:
            _DIGEST.reset(running)
            if token is not None:
                budget.settle(token, token[1] if response is not None and cost is None else cost)  # type: ignore[union-attr]
        if token is not None and cost is None and budget.max_cost_microusd is not None:  # type: ignore[union-attr]
            raise BudgetExceeded(f"{kind} effect: cost not reported")
        if cassette is not None:
            cassette.put(digest, kind, response)
    if (frame := current_frame()) is not None:
        if kind in PRICED:
            for k in USAGE:
                setattr(frame, k, getattr(frame, k) + response.get(k, 0))
            if from_cassette:
                frame.replayed_cost_microusd += response.get("cost_microusd", 0)
        frame.effect_keys.append(digest)
    return response
