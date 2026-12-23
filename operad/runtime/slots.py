"""Model-lane concurrency slots: one semaphore per (backend, host, lane) per event loop."""

from __future__ import annotations

import asyncio
from weakref import WeakKeyDictionary

DEFAULT_LIMITS: dict[str, int] = {
    "s1-decision": 32,
    "gpt-6-luna": 16,
    "gpt-5.4-mini": 16,
    "gpt-5.4-nano": 16,
    "gpt-6.1-terra": 8,
    "gpt-6.1-sol": 8,
    "knowledge": 4,
    "knowledge-hedge": 4,  # lexical hedges of slow hybrid searches: never queued behind them
}
DEFAULT_LIMIT = 16


class SlotRegistry:
    """Lazily creates semaphores bound to the running loop, so many loops per process stay safe."""

    def __init__(self, limits: dict[str, int] | None = None) -> None:
        self.limits = dict(DEFAULT_LIMITS if limits is None else limits)
        if "knowledge" in self.limits:  # hedges get the search lane's width unless set explicitly
            self.limits.setdefault("knowledge-hedge", self.limits["knowledge"])
        self._by_loop: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple[str, str, str], asyncio.Semaphore]]
        self._by_loop = WeakKeyDictionary()

    def acquire(self, backend: str, host: str, lane: str) -> asyncio.Semaphore:
        """Return the lane semaphore; use as `async with SLOTS.acquire(...)`."""
        sems = self._by_loop.setdefault(asyncio.get_running_loop(), {})
        key = (backend, host, lane)
        sem = sems.get(key)
        if sem is None:
            sem = sems[key] = asyncio.Semaphore(self.limits.get(lane, DEFAULT_LIMIT))
        return sem


SLOTS = SlotRegistry()
