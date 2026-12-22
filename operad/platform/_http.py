"""Shared loopback-bridge transport bits: per-(loop, base_url) keep-alive pools and the bearer `Secret`."""

from __future__ import annotations

import asyncio
from weakref import WeakKeyDictionary

import httpx

DEFAULT_TENANT = "722917c9-4a07-8cea-8136-a856c1e7254c"
PLACEHOLDER_TOKEN = "local-benchmark-token"
_POOLS: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, httpx.AsyncClient]] = WeakKeyDictionary()


class Secret:
    """A credential whose repr/str is `***`, so tracebacks with locals never show it; read via `get()`."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def get(self) -> str:
        return self._value

    def __repr__(self) -> str:
        return "***"

    __str__ = __repr__


def pool(base_url: str, limits: httpx.Limits) -> httpx.AsyncClient:
    """One pooled HTTP/1.1 keep-alive client per (running event loop, base_url)."""
    pools = _POOLS.setdefault(asyncio.get_running_loop(), {})
    http = pools.get(base_url)
    if http is None or http.is_closed:
        http = pools[base_url] = httpx.AsyncClient(base_url=base_url, limits=limits)
    return http
