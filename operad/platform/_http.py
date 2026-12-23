"""Shared loopback-bridge transport bits: per-(loop, base_url) keep-alive pools, the bearer `Secret`, env credentials.

`httpx` is imported on first use (by `pool` and the senders), keeping it off the `import operad` path.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from typing import TYPE_CHECKING, Any
from weakref import WeakKeyDictionary

from operad.runtime.context import current_tenant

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


def tenant_headers(default: str, operation: str) -> dict[str, str]:
    """Per-request tenant headers: the active run's `tenant`, else the client's `default`."""
    tenant = current_tenant(default)
    return {"X-Uthereal-Tenant": tenant, "x-uth-attribution": f"tenant={tenant};operation={operation}"}


def pool(base_url: str, limits: dict[str, Any]) -> httpx.AsyncClient:
    """One pooled HTTP/1.1 keep-alive client per (running event loop, base_url); `limits` are `httpx.Limits` kwargs."""
    pools = _POOLS.setdefault(asyncio.get_running_loop(), {})
    http = pools.get(base_url)
    if http is None or http.is_closed:
        import httpx

        http = pools[base_url] = httpx.AsyncClient(base_url=base_url, limits=httpx.Limits(**limits))
    return http
