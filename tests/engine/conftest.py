"""Offline kernel helpers: `FakeLeaf` is a cognitive `Agent` whose forward never touches a provider."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from operad.core.agent import Agent
from operad.core.build import coerce
from operad.ir.spec import allow_imports


class FakeLeaf(Agent):
    """`forward` returns `fn(x)` (dict or model) after optional `delay` seconds; counts calls."""

    fn: Callable[[Any], Any] = staticmethod(lambda x: {})
    delay: float = 0.0

    def __init__(self, fn: Callable[[Any], Any] | None = None, *, delay: float | None = None, **kw: Any) -> None:
        if fn is not None:
            self.fn = fn
        if delay is not None:
            self.delay = delay
        super().__init__(**kw)
        self._calls = 0

    async def forward(self, x: Any) -> Any:
        self._calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        return coerce(self.output, self.fn(x))

allow_imports("tests")  # test-local classes round-trip through `from_spec`
