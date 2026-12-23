"""Typed async client of the Foundry `/workflows/v1` routes (`service.py`, README section 16). `**who` keywords set the
request headers: tenant, caller_scope, caller, traceparent, tracestate, idempotency_key."""

import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from operad.platform import _http
from operad.platform.service import _CODES, KEEPALIVE_S, Accepted, ErrorResponse, Imported, RunResult, Status, WorkflowBundle, WorkflowInfo

V1 = "/workflows/v1"
_HEADERS = {"tenant": "X-Uthereal-Tenant", "caller_scope": "X-Uthereal-Caller-Scope", "caller": "x-uthereal-caller",
            "traceparent": "traceparent", "tracestate": "tracestate", "idempotency_key": "Idempotency-Key"}  # fmt: skip


class FoundryServiceError(Exception):
    """A non-2xx answer: its `ErrorResponse`; a body that is none: the status's code and the body text."""

    def __init__(self, status: int, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(f"{status} {code}: {message}")
        self.status, self.code, self.message, self.details = status, code, message, details


class WorkflowClient:
    """Over the running loop's pooled keep-alive client of `base_url`, or a client of its own over `transport` (tests).
    No timeout but on event streams: a sync run takes what it takes. `invoke` / `resume` with `async_`: 202 `Accepted`."""

    def __init__(self, base_url: str, *, token: str | None = None, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.base_url, self._token = base_url.rstrip("/"), token and _http.Secret(token)
        self._own = transport and httpx.AsyncClient(base_url=self.base_url, transport=transport)

    async def _call(self, method: str, path: str, who: dict[str, Any], *, headers: Any = (), timeout: float | None = None,
                    stream: bool = False, **kw: Any) -> httpx.Response:  # fmt: skip
        http = self._own or _http.pooled("foundry", self.base_url)
        auth = {"Authorization": f"Bearer {self._token.get()}"} if self._token else {}
        headers = auth | {_HEADERS[k]: v for k, v in who.items() if v is not None} | dict(headers)
        resp = await http.send(http.build_request(method, path, headers=headers, timeout=timeout, **kw), stream=stream)
        if resp.is_success:
            return resp
        await resp.aread()
        err = {"code": _CODES.get(resp.status_code, "internal_error"), "message": resp.text[:500]}
        with contextlib.suppress(ValueError):
            err = ErrorResponse.model_validate_json(resp.content).model_dump()
        raise FoundryServiceError(resp.status_code, **err)

    async def healthz(self) -> Status:
        return Status.model_validate((await self._call("GET", "/healthz", {})).json())

    async def readyz(self) -> Status:
        return Status.model_validate((await self._call("GET", "/readyz", {})).json())

    async def list_workflows(self, **who: str | None) -> list[WorkflowInfo]:
        return [WorkflowInfo.model_validate(w) for w in (await self._call("GET", V1, who)).json()]

    async def import_bundle(self, bundle: WorkflowBundle, *, name: str | None = None, **who: str | None) -> Imported:
        resp = await self._call("POST", f"{V1}/import", who, json=bundle.model_dump(mode="json"), params={"name": name} if name else None)
        return Imported.model_validate(resp.json())

    async def invoke(self, digest: str, input: dict[str, Any], *, max_cost_microusd: int | None = None, async_: bool = False,
                     **who: str | None) -> RunResult | Accepted:  # fmt: skip
        return await self._run(f"{V1}/{digest}/invoke", {"input": input, "max_cost_microusd": max_cost_microusd}, async_, who)

    async def resume(self, run_id: str, *, approved: bool, comment: str | None = None, override: dict[str, Any] | None = None,
                     async_: bool = False, **who: str | None) -> RunResult | Accepted:  # fmt: skip
        body = {"approved": approved, "comment": comment, "override": override}
        return await self._run(f"{V1}/runs/{run_id}/resume", body, async_, who)

    async def _run(self, path: str, body: dict[str, Any], async_: bool, who: dict[str, Any]) -> RunResult | Accepted:
        resp = await self._call("POST", path, who, json=body, headers={"Prefer": "respond-async"} if async_ else {})
        return (Accepted if async_ else RunResult).model_validate(resp.json())

    async def get_run(self, run_id: str, **who: str | None) -> RunResult:
        return RunResult.model_validate((await self._call("GET", f"{V1}/runs/{run_id}", who)).json())

    async def get_otel(self, run_id: str, **who: str | None) -> dict[str, Any]:
        return (await self._call("GET", f"{V1}/runs/{run_id}/otel", who)).json()

    async def stream_events(self, run_id: str, *, after: int = 0, reconnect: bool = True, **who: str | None) -> AsyncIterator[tuple[int, str, Any]]:
        """`(seq, event, data)` after `after` until `run_end`, `run_paused` or a 204. A dropped stream (or one quiet over
        two keepalives) re-opens with `Last-Event-ID` = the last seq; `reconnect=False` stops instead. Connect errors raise."""
        while True:
            with contextlib.suppress(httpx.ReadError, httpx.ReadTimeout, httpx.RemoteProtocolError):
                resp = await self._call("GET", f"{V1}/runs/{run_id}/events/stream", who, headers={"Last-Event-ID": str(after)},
                                        timeout=2 * KEEPALIVE_S, stream=True)  # fmt: skip
                async with contextlib.aclosing(resp):
                    if resp.status_code == 204:
                        return
                    frame: dict[str, str] = {}
                    async for line in resp.aiter_lines():
                        if line:  # `id: <seq>` / `event: <name>` / `data: <json>`, or a `: keepalive` comment
                            key, _, value = line.partition(": ")
                            frame[key] = value
                        elif "id" in frame:
                            after = int(frame["id"])
                            yield after, frame["event"], json.loads(frame["data"])
                            if frame["event"] in ("run_end", "run_paused"):
                                return
                            frame = {}
            if not reconnect:
                return
