"""Shared loopback-bridge transport: keep-alive pools, the bearer `Secret`, env credentials, the retrying `send`.

`httpx` is imported on first use, keeping it off the `import operad` path.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

from operad.runtime.context import current_slots, current_tenant, outbound_headers
from operad.utils.errors import error_text

if TYPE_CHECKING:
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

    def fingerprint(self) -> str:
        """Short digest for cache keys (keys never hold the raw token)."""
        return hashlib.sha256(self._value.encode()).hexdigest()[:16]

    def __repr__(self) -> str:
        return "***"

    __str__ = __repr__


def credentials(token: str | None, token_env: str, tenant: str | None = None) -> tuple[Secret, str]:
    """(bearer, tenant): explicit args, else env (`token_env`, `UTHEREAL_TENANT`), else the local defaults."""
    secret = Secret(token or os.environ.get(token_env) or PLACEHOLDER_TOKEN)
    return secret, tenant or os.environ.get("UTHEREAL_TENANT") or DEFAULT_TENANT


def headers(token: Secret, default_tenant: str, operation: str) -> dict[str, str]:
    """Bearer + tenant headers (the active run's `tenant`, else the client's `default_tenant`) plus the run's caller /
    trace-context `outbound_headers()`; per request only: never part of effect, cassette or cache keys."""
    tenant = current_tenant(default_tenant)
    return {**outbound_headers(), "Authorization": f"Bearer {token.get()}", "X-Uthereal-Tenant": tenant,
            "x-uth-attribution": f"tenant={tenant};operation={operation}"}  # fmt: skip


def pool(base_url: str, limits: dict[str, Any]) -> httpx.AsyncClient:
    """One pooled HTTP/1.1 keep-alive client per (running event loop, base_url); `limits` are `httpx.Limits` kwargs."""
    pools = _POOLS.setdefault(asyncio.get_running_loop(), {})
    http = pools.get(base_url)
    if http is None or http.is_closed:
        import httpx

        http = pools[base_url] = httpx.AsyncClient(base_url=base_url, limits=httpx.Limits(**limits))
    return http


async def send(
    kind: str, base: str, lane: str, limits: dict[str, Any], method: str, path: str, *,
    backoff: Callable[[httpx.Response | None, Exception | None], float | None], error: type[Exception], **kw: Any,
) -> httpx.Response:  # fmt: skip
    """One request per attempt on a `kind`/`lane` slot; a failure (>= 400 or transport) sleeps `backoff(resp, exc)`
    seconds (slot released) and retries, or raises `error(status or 0, text)` when it returns None."""
    import httpx

    while True:
        resp, exc = None, None
        async with current_slots().acquire(kind, base, lane):
            try:
                resp = await pool(base, limits).request(method, path, **kw)
            except httpx.TransportError as e:
                exc = e
        if resp is not None and resp.status_code < 400:
            return resp
        delay = backoff(resp, exc)
        if delay is None:
            if resp is None:
                raise error(0, error_text(exc)) from exc
            raise error(resp.status_code, resp.text[:500])
        await asyncio.sleep(delay)
