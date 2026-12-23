"""Structured fan-out: siblings are cancelled and awaited when one fails; the first error propagates unwrapped.

`grace(s)` scopes a straggler-bounded fan-out: each `bounded` call in it still running `s` seconds after the first hit
of a sibling that ran alongside it (a hit before its start never counts) is cancelled (and awaited) and yields None.
A recording cassette keeps a tombstone for each effect a trim cancelled (`trimming`): replay trims exactly those
calls, and any other miss still raises."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextvars import ContextVar
from typing import Any, TypeVar

from operad.runtime.context import current_frame
from operad.utils.errors import CassetteMiss

T = TypeVar("T")


async def gather(aws: Iterable[Awaitable[T]]) -> list[T]:
    try:
        async with asyncio.TaskGroup() as tg:
            tasks = [tg.create_task(a) for a in aws]  # type: ignore[arg-type]
    except BaseExceptionGroup as eg:
        first = eg.exceptions[0]
        while isinstance(first, BaseExceptionGroup):
            first = first.exceptions[0]
        raise first from None
    return [t.result() for t in tasks]


class _Grace:
    def __init__(self, s: float) -> None:
        self.s, self.running = s, set()  # each running call's "a sibling hit" asyncio.Event

    async def expire(self, hit: asyncio.Event) -> None:
        await hit.wait()
        await asyncio.sleep(self.s)


_GRACE: ContextVar[_Grace | None] = ContextVar("grace", default=None)
_TRIM: ContextVar[list[bool]] = ContextVar("trim", default=[False])


class Trimmed(CassetteMiss):
    """Replay of an effect a live run trimmed (its cassette tombstone)."""


def trimming() -> bool:
    """True inside a `bounded` call being trimmed: an effect it cancels records a tombstone."""
    return _TRIM.get()[0]


@contextlib.contextmanager
def grace(s: float | None) -> Iterator[None]:
    """Scope the `bounded` calls started inside (tasks inherit it); None: unbounded."""
    token = _GRACE.set(None if s is None else _Grace(s))
    try:
        yield
    finally:
        _GRACE.reset(token)


async def bounded(aw: Awaitable[T], hit: Callable[[T], Any] = bool) -> T | None:
    """`aw`'s result (a `hit` one starts the grace of the calls still running), or None when trimmed (live, or its
    replayed tombstone)."""
    g = _GRACE.get()
    if g is None:
        return await aw
    flag = [False]
    token = _TRIM.set(flag)
    task = asyncio.ensure_future(aw)  # its context (and every task it starts) sees `flag`
    _TRIM.reset(token)
    g.running.add(seen := asyncio.Event())
    timer = asyncio.ensure_future(g.expire(seen))
    try:
        await asyncio.wait((task, timer), return_when=asyncio.FIRST_COMPLETED)
    finally:
        flag[0] = timer.done() and not task.done()  # a trim, never an outer cancel
        for t in (task, timer):  # no-op once done; an outer cancel cancels (and awaits) both
            t.cancel()
        await asyncio.gather(task, timer, return_exceptions=True)
        g.running.discard(seen)
    if task.cancelled() or isinstance(task.exception(), Trimmed):
        return None
    if hit(y := task.result()):
        for e in g.running:
            e.set()
    return y


def note_trimmed(n: int) -> None:
    """Stamp the enclosing frame (its status stays ok) with the count of trimmed stragglers, as an external-service
    note (the blamer's `external_service:` class)."""
    if n and (frame := current_frame()) is not None:
        frame.error = f"external_service: trimmed stragglers: {n}"
