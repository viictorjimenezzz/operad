"""Shared loopback-bridge transport and the fail-soft `ServiceNode` base; `httpx` is imported on first use."""

from __future__ import annotations

import asyncio
import email.utils
import hashlib
import math
import os
import re
import time
import uuid
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any, ClassVar, Literal
from weakref import WeakKeyDictionary

from pydantic import BaseModel

from operad.core.module import Module
from operad.runtime.context import current_context, current_frame, current_slots, current_tenant, outbound_headers
from operad.utils.errors import GatewayError, KnowledgeError, error_text, is_external_error

if TYPE_CHECKING:
    import httpx

DEFAULT_TENANT = "722917c9-4a07-8cea-8136-a856c1e7254c"
PLACEHOLDER_TOKEN = "local-benchmark-token"
# `httpx.Limits` per service `kind` (the first client opened for a base URL sets its pool's limits).
_LIMITS = {kind: {"max_connections": n, "max_keepalive_connections": n // 2, "keepalive_expiry": 60.0}
           for kind, n in (("gateways", 256), ("gateways_ai", 256), ("knowledge", 64), ("foundry", 64), ("otlp", 8))}  # fmt: skip
_POOLS_MAX = 32  # base URLs pooled per loop (spec hosts are open-ended): the oldest is dropped beyond
_POOLS: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[Any, httpx.AsyncClient]] = WeakKeyDictionary()
TransportKind = Literal["gateways", "knowledge", "foundry"]
_TRANSPORT_ALIASES = {"gateways_ai": "gateways"}
_TRANSPORT_FACTORIES: dict[str, Callable[[str], httpx.AsyncClient]] = {}


def configure_transport(kind: TransportKind, factory: Callable[[str], httpx.AsyncClient] | None) -> None:
    """Register (or clear with None) an `httpx.AsyncClient` factory `(base_url) -> AsyncClient` for `kind`."""
    canon = _TRANSPORT_ALIASES.get(kind, kind)
    if canon not in ("gateways", "knowledge", "foundry"):
        raise ValueError(f"unknown transport kind {kind!r}: expected 'gateways', 'knowledge' or 'foundry'")
    if factory is None:
        _TRANSPORT_FACTORIES.pop(canon, None)
    else:
        _TRANSPORT_FACTORIES[canon] = factory
    for pools in list(_POOLS.values()):
        for k in [k for k in pools if isinstance(k, tuple) and k[0] == canon]:
            pools.pop(k, None)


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


_ATTR_RE = re.compile(r"[^a-z0-9_-]+")
_RETRY_AFTER_MIN_S = 0.25
_RETRY_AFTER_MAX_S = 10.0


def _attr_label(value: str, fallback: str) -> str:
    """Sanitize a `gateways-ai` `x-uth-attribution` label to `^[a-z0-9_-]{1,64}$` (matching Foundry `shared/src/gateway.py`)."""
    cleaned = _ATTR_RE.sub("_", value.strip().lower()).strip("_")[:64]
    return cleaned or fallback


def _retry_after_seconds(resp: httpx.Response) -> float | None:
    """Parse numeric or HTTP-date `Retry-After` clamped to `[0.25, 10.0]` seconds."""
    raw = (resp.headers.get("retry-after") or "").strip()
    if not raw:
        return None
    try:
        secs = float(raw)
    except ValueError:
        try:
            dt = email.utils.parsedate_to_datetime(raw)
        except (TypeError, ValueError):
            return None
        secs = dt.timestamp() - time.time()
    if not math.isfinite(secs):
        return None
    return min(max(secs, _RETRY_AFTER_MIN_S), _RETRY_AFTER_MAX_S)


def headers(token: Secret, default_tenant: str, operation: str) -> dict[str, str]:
    """Bearer, tenant (the run's, else `default_tenant`) and attribution headers + `outbound_headers()`; never in any key."""
    tenant = current_tenant(default_tenant)
    attr = f"tenant={_attr_label(tenant, 'unknown')};operation={_attr_label(operation, 'operad')}"
    return {**outbound_headers(), "Authorization": f"Bearer {token.get()}", "X-Uthereal-Tenant": tenant,
            "x-uth-attribution": attr}  # fmt: skip


def tenant_key(key: dict[str, Any]) -> dict[str, Any]:
    """Effect `key` plus the run's per-request `tenant`, when set (runs without one keep their default keys)."""
    return key if (tenant := current_tenant()) is None else {**key, "tenant": tenant}


def pooled(kind: str, base: str) -> httpx.AsyncClient:
    """The running loop's HTTP/1.1 keep-alive client of `(kind, base)` (custom factory if configured, else pooled)."""
    import httpx

    canon = _TRANSPORT_ALIASES.get(kind, kind)
    pool_key = (canon, base)
    pools = _POOLS.setdefault(asyncio.get_running_loop(), {})
    if (http := pools.get(pool_key)) is None or http.is_closed:
        if len(pools) >= _POOLS_MAX:  # the oldest closes in 300 s (a sync Foundry read's cap): in-flight calls finish
            old = pools.pop(next(iter(pools)))
            asyncio.get_running_loop().call_later(300.0, lambda: asyncio.ensure_future(old.aclose()))
        factory = _TRANSPORT_FACTORIES.get(canon)
        http = pools[pool_key] = (
            factory(base) if factory is not None else httpx.AsyncClient(base_url=base, limits=httpx.Limits(**_LIMITS[kind]))
        )
    return http


async def send(
    kind: str, base: str, lane: str, method: str, path: str, *, retry: Callable[[int], bool], delays: Iterable[float],
    error: type[Exception], retry_errors: tuple[str, ...] = (), budget_s: float = math.inf,
    on_response: Callable[[httpx.Response], None] | None = None, **kw: Any,
) -> httpx.Response:  # fmt: skip
    """One request per attempt on a `kind`/`lane` slot over `pooled(kind, base)`; a status >= 400 that `retry` accepts, or
    a transport error named in `retry_errors`, sleeps the next `delays` (honoring `Retry-After`, slot released) within
    `budget_s`; else `error`."""
    import httpx

    delays, deadline = iter(delays), time.monotonic() + budget_s
    retryable = tuple(getattr(httpx, name) for name in retry_errors)
    base_headers = dict(kw.pop("headers", None) or {})
    while True:
        resp, exc = None, None
        req_headers = base_headers if any(k.lower() == "x-request-id" for k in base_headers) else {
            **base_headers, "X-Request-ID": uuid.uuid4().hex
        }
        async with current_slots().acquire(kind, base, lane):
            try:
                resp = await pooled(kind, base).request(method, path, headers=req_headers, **kw)
            except httpx.TransportError as e:
                exc = e
        if resp is not None:
            if on_response is not None:
                on_response(resp)
            if resp.status_code < 400:
                return resp
        retried = isinstance(exc, retryable) if resp is None else retry(resp.status_code)
        delay = next(delays, None) if retried else None
        if delay is not None and resp is not None and (ra := _retry_after_seconds(resp)) is not None:
            delay = max(delay, ra)
        if delay is None or time.monotonic() + delay > deadline:
            if resp is None:
                raise error(0, error_text(exc)) from exc
            raise error(resp.status_code, resp.text[:500])
        await asyncio.sleep(delay)


async def aclose_all() -> None:
    """Close the running loop's pooled clients (an app's shutdown); the next `send` opens new ones."""
    await asyncio.gather(*(http.aclose() for http in _POOLS.pop(asyncio.get_running_loop(), {}).values()))


class ServiceNode(Module):
    """A platform node whose `_call(sidecar, x)` reaches one service; `fail_soft` returns `_empty`: README section 9."""

    node_kind = "platform"
    _errors: ClassVar[type[GatewayError | KnowledgeError]]
    _empty: ClassVar[dict[str, Any]] = {}
    _spec_keys: ClassVar[tuple[str, ...]] = ("fail_soft",)  # constructor attributes, in the spec when set

    def __init__(self, *, fail_soft: bool = False, **hypers: Any) -> None:
        super().__init__(**hypers)
        self.fail_soft = fail_soft

    def _spec_attrs(self) -> dict[str, Any]:
        """Every `_spec_keys` attribute that is set (not None, False or empty; tuples as lists)."""
        return {k: list(v) if isinstance(v, tuple) else v for k in self._spec_keys
                if (v := getattr(self, k)) is not None and v is not False and v != ()}

    async def forward(self, x: BaseModel) -> BaseModel:
        try:
            return await self._call(current_context().sidecar, x)  # type: ignore[union-attr]  # nodes run inside invoke()
        except self._errors as exc:
            if not self.fail_soft or not is_external_error(exc):  # a client 4xx is a defect: never soft
                raise
            msg = f"external_service: {error_text(exc)}"
            if (frame := current_frame()) is not None:  # `node_frame` exit keeps it: no exception escapes
                frame.status, frame.error = "error", msg
            return self.output.model_validate({**self._empty, "error": msg})
