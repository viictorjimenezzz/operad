"""Typed async client of the Foundry `/workflows/v1` routes (`service.py`; `**who` headers, rules: README section 16)."""

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator, Sequence
from typing import Any, Literal

import httpx

from operad.platform import _http
from operad.platform.service import (
    _CODES, KEEPALIVE_S, Accepted, Erasure, FromIntentResult, Imported, RunResult, Status, WorkflowBundle, WorkflowInfo,
)  # fmt: skip
from operad.runtime.context import _CALLER_HEADERS, _check_header, check_tenant
from operad.runtime.trace import post_otlp

V1 = "/workflows/v1"
_HEADERS = {"tenant": "X-Uthereal-Tenant", **_CALLER_HEADERS, "idempotency_key": "Idempotency-Key"}
TIMEOUT = httpx.Timeout(300.0, connect=10.0, pool=30.0)  # a sync invoke may read long; connect / pool waits stay bounded


class FoundryServiceError(Exception):
    """A non-2xx answer: its `ErrorResponse` (any `code`), else the status's code and the body text; status 0: no answer."""

    def __init__(self, status: int, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.message, self.details = status, code, message, details


class WorkflowClient(contextlib.AbstractAsyncContextManager):
    """Over the loop's pooled client of `base_url`, or its own over `transport` (`aclose()`); timeouts: README section 16."""

    def __init__(self, base_url: str, *, token: str | None = None, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.base_url, self._token = base_url.rstrip("/"), token and _http.Secret(token)
        self._own = transport and httpx.AsyncClient(base_url=self.base_url, transport=transport)

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        if self._own:  # the loop's pooled client stays (`_http.aclose_all`)
            await self._own.aclose()

    async def _call(self, method: str, path: str, who: dict[str, Any], *, headers: Any = (), timeout: httpx.Timeout = TIMEOUT,
                    stream: bool = False, **kw: Any) -> httpx.Response:  # fmt: skip
        if bad := who.keys() - _HEADERS.keys():
            raise TypeError(f"unknown header keyword {min(bad)!r}: one of {', '.join(_HEADERS)}")
        http = self._own or _http.pooled("foundry", self.base_url)
        auth = {"Authorization": f"Bearer {self._token.get()}"} if self._token else {}
        sent = {_HEADERS[k]: h for k, v in who.items() if (h := check_tenant(v) if k == "tenant" else _check_header(k, v))}
        req = http.build_request(method, path, headers=auth | sent | dict(headers), timeout=timeout, **kw)
        resp = await http.send(req, stream=stream)
        if resp.is_success:
            return resp
        await resp.aread()
        err = {"code": _CODES.get(resp.status_code, "internal_error"), "message": resp.text[:500]}
        with contextlib.suppress(ValueError, TypeError, KeyError):  # an `ErrorResponse`; an unknown `code` stays verbatim
            body = resp.json()
            err = {"code": str(body["code"]), "message": str(body["message"]), "details": body.get("details")}
        raise FoundryServiceError(resp.status_code, **err)

    async def healthz(self) -> Status:
        return Status.model_validate((await self._call("GET", "/healthz", {})).json())

    async def readyz(self) -> Status:
        return Status.model_validate((await self._call("GET", "/readyz", {})).json())

    async def list_workflows(self, **who: str | None) -> list[WorkflowInfo]:
        return [WorkflowInfo.model_validate(w) for w in (await self._call("GET", V1, who)).json()]

    async def get_workflow(self, digest: str, **who: str | None) -> dict[str, Any]:
        return (await self._call("GET", f"{V1}/{digest}", who)).json()

    async def import_bundle(self, bundle: WorkflowBundle, *, name: str | None = None, **who: str | None) -> Imported:
        params = {"name": name} if name else None
        resp = await self._call("POST", f"{V1}/import", who, json=bundle.model_dump(mode="json"), params=params)
        return Imported.model_validate(resp.json())

    async def from_intent(
        self, goal: str, *, knowledge: Sequence[str] = (), tools: Sequence[str] = (), name: str | None = None,
        approval: bool = False, cascade: bool = False, foundry: Sequence[str] = (), **who: str | None,
    ) -> FromIntentResult:
        body: dict[str, Any] = {
            "goal": goal, "knowledge": list(knowledge), "tools": list(tools),
            "name": name, "approval": approval, "cascade": cascade, "foundry": list(foundry),
        }
        return FromIntentResult.model_validate((await self._call("POST", f"{V1}/from_intent", who, json=body)).json())

    async def invoke(
        self, digest: str, input: dict[str, Any], *, max_cost_microusd: int | None = None,
        cassette: str | None = None, cassette_mode: Literal["replay", "record", "record_missing"] = "replay",
        async_: bool = False, **who: str | None,
    ) -> RunResult | Accepted:  # fmt: skip
        body: dict[str, Any] = {"input": input, "max_cost_microusd": max_cost_microusd}
        if cassette is not None:
            body |= {"cassette": cassette, "cassette_mode": cassette_mode}
        return await self._run(f"{V1}/{digest}/invoke", body, async_, who)

    async def list_runs(self, *, limit: int = 100, **who: str | None) -> list[dict[str, Any]]:
        return (await self._call("GET", f"{V1}/runs", who, params={"limit": limit})).json()

    async def cancel_run(self, run_id: str, **who: str | None) -> dict[str, Any]:
        return (await self._call("POST", f"{V1}/runs/{run_id}/cancel", who)).json()

    async def resume(self, run_id: str, *, approved: bool, comment: str | None = None, override: dict[str, Any] | None = None,
                     async_: bool = False, **who: str | None) -> RunResult | Accepted:  # fmt: skip
        return await self._run(f"{V1}/runs/{run_id}/resume", {"approved": approved, "comment": comment, "override": override},
                               async_, who)

    async def _run(self, path: str, body: dict[str, Any], async_: bool, who: dict[str, Any]) -> RunResult | Accepted:
        resp = await self._call("POST", path, who, json=body, headers={"Prefer": "respond-async"} if async_ else {})
        return (Accepted if async_ else RunResult).model_validate(resp.json())

    async def get_run(self, run_id: str, **who: str | None) -> RunResult:
        return RunResult.model_validate((await self._call("GET", f"{V1}/runs/{run_id}", who)).json())

    async def get_otel(self, run_id: str, **who: str | None) -> dict[str, Any]:
        return (await self._call("GET", f"{V1}/runs/{run_id}/otel", who)).json()

    async def export_otlp(self, run_id: str, endpoint: str | None = None, *, headers: dict[str, str] | None = None, timeout_s: float = 5.0, **who: str | None) -> bool:
        """POST `get_otel(run_id)` by `WorkflowTrace.export_otlp` rules -> a 2xx; False on any failure (a 404 run too), never raises."""
        try:
            body = await self.get_otel(run_id, **who)
        except Exception:  # noqa: BLE001 - telemetry never fails the caller
            return False
        return await post_otlp(body, endpoint, headers=headers, timeout_s=timeout_s)

    async def create_erasure(self, *, tenant: str, idempotency_key: str | None = None) -> Erasure:
        return Erasure.model_validate((await self._call("POST", f"{V1}/erasures", {"tenant": tenant, "idempotency_key": idempotency_key})).json())

    async def get_erasure(self, erasure_id: str, *, tenant: str) -> Erasure:
        return Erasure.model_validate((await self._call("GET", f"{V1}/erasures/{erasure_id}", {"tenant": tenant})).json())

    async def stream_events(self, run_id: str, *, after: int = 0, reconnect: bool = True, **who: str | None) -> AsyncIterator[tuple[int, str, Any]]:
        """`(seq, event, data)` after `after` until `run_end`, `run_paused` or a 204; re-opens: README section 16."""
        tries = 0
        while True:
            resp = await self._call("GET", f"{V1}/runs/{run_id}/events/stream", who, headers={"Last-Event-ID": str(after)},
                                    timeout=httpx.Timeout(2 * KEEPALIVE_S, connect=10.0, pool=30.0), stream=True)  # fmt: skip
            async with contextlib.aclosing(resp):
                if resp.status_code == 204:
                    return
                frame: dict[str, str] = {}
                with contextlib.suppress(httpx.ReadError, httpx.ReadTimeout, httpx.RemoteProtocolError):
                    async for line in resp.aiter_lines():
                        if line:  # `id: <seq>` / `event: <name>` / `data: <json>`, or a `: keepalive` comment
                            key, _, value = line.partition(": ")
                            frame[key] = value
                        elif "id" in frame:
                            after, tries = int(frame["id"]), 0
                            yield after, frame["event"], json.loads(frame["data"])
                            if frame["event"] in ("run_end", "run_paused"):
                                return
                            frame = {}
            if not reconnect:
                return
            if (tries := tries + 1) > 5:  # re-opens in a row without an event, after 0.5 s doubling to 8 s
                raise FoundryServiceError(0, "upstream_unavailable", f"event stream of run {run_id}: 5 re-opens without an event")
            await asyncio.sleep(min(0.5 * 2 ** (tries - 1), 8.0))
