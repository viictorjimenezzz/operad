"""Model-lane concurrency slots: one semaphore per (backend, host, lane) per event loop."""

from __future__ import annotations

import asyncio
import os
from weakref import WeakKeyDictionary

DEFAULT_LIMITS: dict[str, int] = {
    "s1-decision": 32, "gpt-6-luna": 16, "gpt-5.4-mini": 16, "gpt-5.4-nano": 16, "gpt-6.1-terra": 8, "gpt-6.1-sol": 8,
    "knowledge": 8,  # `OPERAD_KNOWLEDGE_SLOTS` (an int >= 1) overrides it; `knowledge-hedge` (16) never blocks a search
}
DEFAULT_LIMIT = 16


class SlotRegistry:
    """Lazily creates semaphores bound to the running loop, so many loops per process stay safe."""

    def __init__(self, limits: dict[str, int] | None = None) -> None:
        self.limits = dict(DEFAULT_LIMITS if limits is None else limits)
        if limits is None and (n := os.environ.get("OPERAD_KNOWLEDGE_SLOTS", "")).isdecimal() and int(n) >= 1:
            self.limits["knowledge"] = int(n)  # unset, unparsable or < 1: the default
        self._by_loop: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple[str, str, str], asyncio.Semaphore]]
        self._by_loop = WeakKeyDictionary()

    def acquire(self, backend: str, host: str, lane: str) -> asyncio.Semaphore:
        """Return the lane semaphore; use as `async with SLOTS.acquire(...)`."""
        sems = self._by_loop.setdefault(asyncio.get_running_loop(), {})
        if (sem := sems.get(key := (backend, host, lane))) is None:
            sem = sems[key] = asyncio.Semaphore(self.limits.get(lane, DEFAULT_LIMIT))
        return sem


SLOTS = SlotRegistry()
