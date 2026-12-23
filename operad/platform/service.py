"""Foundry service contract: `/healthz`, `/readyz` and `/workflows/v1/*` as `workflows_router(store)`, mountable on any
FastAPI app over a `WorkflowStore` (Studio's `Store`, or Foundry's own). FastAPI is imported lazily, so `import operad`
never needs it (`pip install 'operad[dashboard]'`). Contract: `.conductor/foundry-workflows/design/studio-api-wave2.md`.
"""

# No `from __future__ import annotations`: FastAPI resolves the route signatures' local (lazily imported) names.
import asyncio
import json
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from typing import Any, Protocol

from pydantic import BaseModel, Field

from operad.core.module import WorkflowOutput
from operad.ir.spec import WorkflowBundle
from operad.runtime.context import _check_header, check_tenant
from operad.utils.errors import ErrorCode, error_code, error_text
from operad.utils.hashing import sha256_hex

KEEPALIVE_S = 15.0  # SSE `: keepalive` period while a run is quiet
IDEMPOTENCY_MAX = 1024  # remembered Idempotency-Keys per process (oldest finished dropped first; running ones stay)
IMPORT_MAX_BYTES = 5 * 1024 * 1024  # bundle import body cap (413 beyond)
INVOKE_MAX_BYTES = 64 * 1024 * 1024  # any other POST (invoke inputs may carry ImagePart images)
TENANT = "X-Uthereal-Tenant"
Code = ErrorCode
_CODES: dict[int, Code] = {400: "invalid_request", 402: "budget_exceeded", 404: "not_found", 405: "invalid_request",
                           409: "conflict", 413: "invalid_request", 422: "invalid_request", 502: "upstream_unavailable",
                           503: "upstream_unavailable"}  # fmt: skip
_STATUS: dict[Code, int] = {"budget_exceeded": 402, "upstream_unavailable": 502}


class ErrorResponse(BaseModel):
    code: Code
    message: str
    details: dict[str, Any] | None = None


class Status(BaseModel):
    status: str


class WorkflowInfo(BaseModel):
    name: str
    digest: str
    aliases: dict[str, str]
    root: str
    nodes: int
    created_at: float


class Imported(BaseModel):
    name: str
    digest: str


class InvokeBody(BaseModel):
    input: dict[str, Any] = Field(default_factory=dict)
    max_cost_microusd: int | None = Field(None, ge=0)


class Accepted(BaseModel):
    run_id: str
    status: str = "running"


class RunResult(BaseModel):
    run_id: str
    digest: str
    status: str
    output: Any = None
    citations: list[dict[str, Any]] = Field(default_factory=list)
    tables: list[dict[str, Any]] = Field(default_factory=list)
    cost_microusd: int = 0
    duration_ms: float = 0.0
    error: str | None = None


class WorkflowStore(Protocol):
    """What the router needs from a backing store (`operad_dashboard.store.Store` implements it). `run(id)["summary"]`
    holds `status` and, once finished, `last_seq` (its `run_end` seq; absent: 1)."""

    def ready(self) -> bool: ...
    def workflows(self) -> list[dict[str, Any]]: ...
    def import_bundle(self, bundle: WorkflowBundle, name: str | None = None) -> tuple[str, str]: ...
    def new_run(self, digest: str, x: dict[str, Any], cap: int | None, cassette: dict[str, Any] | None,
                tenant: str | None, **context: str | None) -> tuple[str, Coroutine[Any, Any, Any]]: ...  # fmt: skip
    def spawn(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]: ...
    def run(self, run_id: str) -> dict[str, Any]: ...
    def events(self, run_id: str, after: int = 0) -> AsyncIterator[dict[str, Any]]: ...


class ApiError(Exception):
    def __init__(self, status: int, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.status, self.message, self.details = status, message, details


def run_status(exc: Exception) -> int:
    """HTTP status of a failed run (its request already validated), by `error_code`: 402 budget, 502 upstream, else 500."""
    return _STATUS.get(error_code(exc), 500)


def jsonable(x: Any) -> Any:
    """JSON-safe copy: pydantic models dumped, NaN/inf -> None (strict JSON responses reject them)."""
    text = json.dumps(x, default=lambda o: o.model_dump(mode="json") if hasattr(o, "model_dump") else str(o))
    return json.loads(text, parse_constant=lambda _: None)


def _result(summary: dict[str, Any], out: dict[str, Any] | None) -> dict[str, Any]:
    out = out or {}
    return jsonable({"run_id": summary["run_id"], "digest": summary["digest"], "status": summary["status"],
                     "output": out.get("response"), "citations": out.get("citations", []),
                     "tables": out.get("artifacts", {}).get("tables", []), "cost_microusd": summary["cost_microusd"],
                     "duration_ms": summary["latency_ms"], "error": summary.get("error")})  # fmt: skip


def _error(status: int, message: str, details: dict[str, Any] | None = None, headers: Any = None) -> Any:
    from fastapi.responses import JSONResponse

    body = ErrorResponse(code=_CODES.get(status, "internal_error"), message=message, details=details)
    return JSONResponse(body.model_dump(mode="json"), status, headers=headers)


def _contract_path(path: str) -> bool:
    return path in ("/healthz", "/readyz", "/workflows/v1") or path.startswith("/workflows/v1/")


def add_error_handler(app: Any) -> None:
    """App-level: requests no route matches (404 / 405) under the contract paths answer an `ErrorResponse` too;
    any other path keeps FastAPI's handler. For an app that mounts `workflows_router` at its root."""
    from fastapi.exception_handlers import http_exception_handler
    from starlette.exceptions import HTTPException

    async def handle(request: Any, exc: HTTPException) -> Any:
        if _contract_path(request.url.path):
            return _error(exc.status_code, str(exc.detail), headers=exc.headers)
        return await http_exception_handler(request, exc)

    app.add_exception_handler(HTTPException, handle)


def workflows_router(store: WorkflowStore) -> Any:
    """The `APIRouter`; every `/workflows/v1` error (request validation included) is an `ErrorResponse`."""
    from fastapi import APIRouter, Header, Query, Request
    from fastapi.concurrency import run_in_threadpool
    from fastapi.encoders import jsonable_encoder
    from fastapi.exceptions import RequestValidationError
    from fastapi.responses import JSONResponse, Response, StreamingResponse
    from fastapi.routing import APIRoute
    from starlette.exceptions import HTTPException

    def invalid(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """`fn(...)`, its ValueError (a request the contract rejects) a 422; any later ValueError is a 500."""
        try:
            return fn(*args, **kwargs)
        except ValueError as e:
            raise ApiError(422, str(e)) from None

    class ErrorRoute(APIRoute):
        def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
            handler = super().get_route_handler()

            async def route(request: Request) -> Response:
                try:
                    if request.method == "POST":  # bounded body, read once (FastAPI parses `request._body`)
                        cap = IMPORT_MAX_BYTES if request.url.path.endswith("/import") else INVOKE_MAX_BYTES
                        raw = bytearray()
                        async for chunk in request.stream():
                            raw += chunk
                            if len(raw) > cap:
                                return _error(413, f"request body exceeds {cap} bytes")
                        request._body = bytes(raw)
                    return await handler(request)
                except ApiError as e:
                    return _error(e.status, e.message, e.details)
                except RequestValidationError as e:
                    return _error(422, "invalid request", {"errors": jsonable_encoder(e.errors())})
                except HTTPException as e:
                    return _error(e.status_code, str(e.detail))
                except Exception as e:  # noqa: BLE001 - the contract answers every failure as an ErrorResponse
                    return _error(500, error_text(e))

            return route

    errs = {s: {"model": ErrorResponse} for s in (404, 409, 422, 500)}
    router = APIRouter(route_class=ErrorRoute)
    seen: OrderedDict[tuple[str, str, str], tuple[str, asyncio.Task[tuple[int, bytes, dict[str, str]]]]] = OrderedDict()

    async def idempotent(key: str | None, tenant: str | None, op: str, fingerprint: Any,
                         make: Callable[[], Awaitable[Response]]) -> Response:  # fmt: skip
        """Same `Idempotency-Key` (per op and tenant, in this process) + same request: the first response again (a run
        that started is never repeated: `make` answers its failures itself); + a different request: 409. A request
        `make` rejects (raises) before any work forgets its key. The work runs as a task: a disconnect never cancels it."""
        if not key:
            return await make()
        slot, fp = (op, tenant or "", key), sha256_hex(jsonable_encoder(fingerprint))
        if (hit := seen.get(slot)) is not None and hit[0] != fp:
            raise ApiError(409, "Idempotency-Key reused with a different request", {"idempotency_key": key})
        if hit is None:

            async def work() -> tuple[int, bytes, dict[str, str]]:
                r = await make()
                return r.status_code, bytes(r.body), {k: v for k, v in r.headers.items() if k != "content-length"}

            def forget(t: asyncio.Task[Any]) -> None:
                if (t.cancelled() or t.exception() is not None) and seen.get(slot, (None, None))[1] is t:
                    del seen[slot]

            hit = seen[slot] = (fp, store.spawn(work()))
            hit[1].add_done_callback(forget)
            if len(seen) > IDEMPOTENCY_MAX and (old := next((k for k, (_, t) in seen.items() if t.done()), None)):
                del seen[old]  # the oldest finished; running entries are never evicted
        status, body, headers = await asyncio.shield(hit[1])
        return Response(body, status, headers)

    def find_run(run_id: str) -> dict[str, Any]:
        try:
            return store.run(run_id)
        except KeyError:
            raise ApiError(404, f"unknown run {run_id}") from None

    @router.get("/healthz", operation_id="workflows_health_get", response_model=Status)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @router.get("/readyz", operation_id="workflows_readiness_get", response_model=Status, responses={503: {"model": ErrorResponse}})
    def readyz() -> Any:
        try:
            ok = store.ready()
        except OSError:
            ok = False
        return {"status": "ready"} if ok else _error(503, "workflow store is not accessible or not writable")

    @router.get("/workflows/v1", operation_id="workflows_workflows_list", response_model=list[WorkflowInfo], responses=errs)
    def list_workflows() -> Any:
        return store.workflows()

    idem = Header(None, alias="Idempotency-Key")
    tenant_h = Header(None, alias=TENANT, description="Per-request tenant (`x-uth-attribution` account)")

    @router.post("/workflows/v1/import", operation_id="workflows_workflows_import", response_model=Imported,
                 responses={413: {"model": ErrorResponse}, **errs})  # fmt: skip
    async def import_workflow(bundle: WorkflowBundle, name: str | None = None, idempotency_key: str | None = idem,
                              tenant: str | None = tenant_h) -> Any:  # fmt: skip
        async def make() -> Response:
            try:
                name_, digest = await run_in_threadpool(store.import_bundle, bundle, name)
            except FileExistsError as e:
                raise ApiError(409, str(e)) from None
            except ValueError as e:
                raise ApiError(422, str(e)) from None
            return JSONResponse({"name": name_, "digest": digest})

        return await idempotent(idempotency_key, tenant, "import", [bundle.model_dump(mode="json"), name], make)

    @router.post("/workflows/v1/{digest}/invoke", operation_id="workflows_runs_invoke", response_model=RunResult,
                 responses={202: {"model": Accepted}, 402: {"model": ErrorResponse}, 502: {"model": ErrorResponse}, **errs})  # fmt: skip
    async def invoke(digest: str, body: InvokeBody, prefer: str | None = Header(None, alias="Prefer"),
                     idempotency_key: str | None = idem, tenant: str | None = tenant_h,
                     caller_scope: str | None = Header(None, alias="X-Uthereal-Caller-Scope"),
                     caller: str | None = Header(None, alias="x-uthereal-caller"),
                     traceparent: str | None = Header(None, alias="traceparent"),
                     tracestate: str | None = Header(None, alias="tracestate")) -> Any:  # fmt: skip
        """Sync: 200 `RunResult`. `Prefer: respond-async`: 202 + `Location` (poll it or stream its events). A failed
        run: 402/502/500 `ErrorResponse` with `details.run_id`. Sync responses carry X-Uth-Cost-Microusd. Caller
        headers: printable ASCII, <= 4096 characters (tracestate <= 512), else 422."""
        respond_async = "respond-async" in (prefer or "").lower()
        who = invalid(check_tenant, tenant)
        context = {k: invalid(_check_header, k, v) for k, v in  # -> run_context
                   (("caller_scope", caller_scope), ("caller", caller), ("traceparent", traceparent), ("tracestate", tracestate))}  # fmt: skip

        async def make() -> Response:
            try:
                run_id, execute = invalid(store.new_run, digest, body.input, body.max_cost_microusd, None, who, **context)
            except KeyError:
                raise ApiError(404, f"unknown workflow {digest}") from None
            try:  # the run started: from here every failure is a cached response, never a re-run
                if respond_async:
                    store.spawn(execute)
                    return JSONResponse({"run_id": run_id, "status": "running"}, 202, headers={
                        "Location": f"/workflows/v1/runs/{run_id}", "Preference-Applied": "respond-async", "X-Operad-Run-Id": run_id})  # fmt: skip
                summary, out, exc = await asyncio.shield(store.spawn(execute))
                headers = {"X-Uth-Cost-Microusd": str(summary["cost_microusd"]), "X-Operad-Run-Id": run_id}
                if exc is not None:
                    return _error(run_status(exc), summary["error"], {"run_id": run_id}, headers)
                return JSONResponse(_result(summary, out.model_dump(mode="json")), headers=headers)
            except Exception as e:  # noqa: BLE001
                return _error(500, error_text(e), {"run_id": run_id}, {"X-Operad-Run-Id": run_id})

        return await idempotent(idempotency_key, tenant, "invoke", [digest, body, respond_async], make)

    @router.get("/workflows/v1/runs/{run_id}", operation_id="workflows_runs_get", response_model=RunResult, responses=errs)
    def get_run(run_id: str) -> Any:
        doc = find_run(run_id)
        cost = str(doc["summary"]["cost_microusd"])
        return JSONResponse(_result(doc["summary"], doc["output"]), headers={"X-Uth-Cost-Microusd": cost})

    @router.get("/workflows/v1/runs/{run_id}/events/stream", operation_id="workflows_runs_events_stream",
                response_class=StreamingResponse, responses={200: {"content": {"text/event-stream": {}}},
                                                             204: {"description": "finished run: nothing after the cursor"}, **errs})  # fmt: skip
    def stream_events(run_id: str, after: int = Query(0, ge=0),
                      last_event_id: int | None = Header(None, ge=0, alias="Last-Event-ID")) -> Any:  # fmt: skip
        """Resumable SSE `id: <seq>` / `event: node_start|node_end|run_end` / `data: <json>`: only events after
        max(`?after`, `Last-Event-ID`); `: keepalive` while quiet; ends after `run_end`. A finished run with nothing
        after the cursor: 204 (ends an `EventSource`'s reconnects)."""
        summary = find_run(run_id)["summary"]
        start = max(after, last_event_id or 0)
        if summary["status"] != "running" and start >= summary.get("last_seq", 1):
            return Response(status_code=204)

        async def body() -> AsyncIterator[str]:
            events = aiter(store.events(run_id, start))
            nxt = asyncio.ensure_future(anext(events))
            try:
                while True:
                    if not (await asyncio.wait({nxt}, timeout=KEEPALIVE_S))[0]:
                        yield ": keepalive\n\n"
                        continue
                    try:
                        ev = nxt.result()
                    except StopAsyncIteration:
                        return
                    yield f"id: {ev['seq']}\nevent: {ev['event']}\ndata: {json.dumps(jsonable(ev['data']))}\n\n"
                    if ev["event"] == "run_end":
                        return
                    nxt = asyncio.ensure_future(anext(events))
            finally:
                nxt.cancel()

        headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
        return StreamingResponse(body(), media_type="text/event-stream", headers=headers)

    @router.get("/workflows/v1/runs/{run_id}/otel", operation_id="workflows_runs_otel", responses=errs)
    def otel(run_id: str) -> dict[str, Any]:
        """OTLP/JSON `ExportTraceServiceRequest` of the run's trace (409 while running or without output)."""
        doc = find_run(run_id)
        if doc["output"] is None:
            raise ApiError(409, f"run is {doc['summary']['status']} with no output", {"run_id": run_id})
        return WorkflowOutput.model_validate(doc["output"]).trace.to_otlp()

    return router


def openapi() -> dict[str, Any]:
    """OpenAPI 3.1 document of `workflows_router` alone (no store, network or provider is touched)."""
    from importlib.metadata import version

    from fastapi import FastAPI

    app = FastAPI(title="operad workflows", version=version("operad"), openapi_version="3.1.0")
    app.include_router(workflows_router(None))  # type: ignore[arg-type]  # schema only: no handler runs
    return app.openapi()
