"""Structured fan-out: siblings are cancelled and awaited when one fails; the first error propagates unwrapped.

`grace(s)` scopes a straggler-bounded fan-out: each `bounded` call in it still running `s` seconds after both its own
start and a sibling's first hit is cancelled (and awaited) and yields None."""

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
        self.s, self.hit = s, asyncio.Event()

    async def expire(self) -> None:
        await self.hit.wait()
        await asyncio.sleep(self.s)


_GRACE: ContextVar[_Grace | None] = ContextVar("grace", default=None)


@contextlib.contextmanager
def grace(s: float | None) -> Iterator[None]:
    """Scope the `bounded` calls started inside (tasks inherit it); None: unbounded."""
    token = _GRACE.set(None if s is None else _Grace(s))
    try:
        yield
    finally:
        _GRACE.reset(token)


async def bounded(aw: Awaitable[T], hit: Callable[[T], Any] = bool) -> T | None:
    """`aw`'s result (a `hit` one starts the scope's grace), or None when trimmed. Replaying, a `CassetteMiss` (a call
    never recorded: trimmed live) is None too."""
    g = _GRACE.get()
    if g is None:
        return await aw
    task, timer = asyncio.ensure_future(aw), asyncio.ensure_future(g.expire())
    try:
        await asyncio.wait((task, timer), return_when=asyncio.FIRST_COMPLETED)
    finally:
        for t in (task, timer):  # no-op once done; an outer cancel cancels (and awaits) both
            t.cancel()
        await asyncio.gather(task, timer, return_exceptions=True)
    if task.cancelled() or isinstance(task.exception(), CassetteMiss):
        return None
    if hit(y := task.result()):
        g.hit.set()
    return y


def note_trimmed(n: int) -> None:
    """Stamp the enclosing frame (its status stays ok) with the count of trimmed stragglers."""
    if n and (frame := current_frame()) is not None:
        frame.error = f"trimmed stragglers: {n}"
