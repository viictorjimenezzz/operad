"""Foundry service contract: `/healthz`, `/readyz` and `/workflows/v1/*` as `workflows_router(store)`, mountable on any
FastAPI app over a `WorkflowStore` (Studio's `Store`, or Foundry's own). FastAPI is imported lazily, so `import operad`
never needs it (`pip install 'operad[dashboard]'`). Contract: `.conductor/foundry-workflows/design/studio-api-wave2.md`.
"""

# No `from __future__ import annotations`: FastAPI resolves the route signatures' local (lazily imported) names.
import asyncio
import json
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field

from operad.core.module import WorkflowOutput
from operad.ir.spec import WorkflowBundle
from operad.runtime.context import _CALLER_HEADERS, _check_header, check_tenant
from operad.utils.errors import BudgetExceeded, GatewayError, KnowledgeError, error_text
from operad.utils.hashing import sha256_hex

KEEPALIVE_S = 15.0  # SSE `: keepalive` period while a run is quiet
IDEMPOTENCY_MAX = 1024  # remembered Idempotency-Keys (oldest dropped first)
TENANT = "X-Uthereal-Tenant"
Code = Literal["invalid_request", "not_found", "conflict", "budget_exceeded", "upstream_unavailable", "internal_error"]
_CODES: dict[int, Code] = {400: "invalid_request", 402: "budget_exceeded", 404: "not_found", 405: "invalid_request",
                           409: "conflict", 413: "invalid_request", 422: "invalid_request", 502: "upstream_unavailable",
                           503: "upstream_unavailable"}  # fmt: skip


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
    """What the router needs from a backing store (`operad_dashboard.store.Store` implements it)."""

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
    """HTTP status of a failed run (its request already validated): 402 budget, 502 Gateways/Knowledge, else 500."""
    if isinstance(exc, BudgetExceeded):
        return 402
    return 502 if isinstance(exc, (GatewayError, KnowledgeError)) else 500


def _result(summary: dict[str, Any], out: dict[str, Any] | None) -> dict[str, Any]:
    out = out or {}
    return {"run_id": summary["run_id"], "digest": summary["digest"], "status": summary["status"],
            "output": out.get("response"), "citations": out.get("citations", []),
            "tables": out.get("artifacts", {}).get("tables", []), "cost_microusd": summary["cost_microusd"],
            "duration_ms": summary["latency_ms"], "error": summary.get("error")}  # fmt: skip


def workflows_router(store: WorkflowStore) -> Any:
    """The `APIRouter`; every `/workflows/v1` error (request validation included) is an `ErrorResponse`."""
    from fastapi import APIRouter, Header, Query, Request
    from fastapi.concurrency import run_in_threadpool
    from fastapi.encoders import jsonable_encoder
    from fastapi.exceptions import RequestValidationError
    from fastapi.responses import JSONResponse, Response, StreamingResponse
    from fastapi.routing import APIRoute
    from starlette.exceptions import HTTPException

    def error(status: int, message: str, details: dict[str, Any] | None = None, headers: Any = None) -> JSONResponse:
        body = ErrorResponse(code=_CODES.get(status, "internal_error"), message=message, details=details)
        return JSONResponse(body.model_dump(mode="json"), status, headers=headers)

    class ErrorRoute(APIRoute):
        def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
            handler = super().get_route_handler()

            async def route(request: Request) -> Response:
                try:
                    return await handler(request)
                except ApiError as e:
                    return error(e.status, e.message, e.details)
                except RequestValidationError as e:
                    return error(422, "invalid request", {"errors": jsonable_encoder(e.errors())})
                except HTTPException as e:
                    return error(e.status_code, str(e.detail))
                except ValueError as e:  # unsafe digest, malformed tenant, an input the workflow rejects
                    return error(422, str(e))
                except Exception as e:  # noqa: BLE001 - the contract answers every failure as an ErrorResponse
                    return error(500, error_text(e))

            return route

    errs = {s: {"model": ErrorResponse} for s in (404, 409, 422, 500)}
    router = APIRouter(route_class=ErrorRoute)
    seen: OrderedDict[tuple[str, str, str], tuple[str, asyncio.Task[tuple[int, bytes, dict[str, str]]]]] = OrderedDict()

    async def idempotent(request: Request, op: str, fingerprint: Any, make: Callable[[], Awaitable[Response]]) -> Response:
        """Same `Idempotency-Key` (per op and tenant) + same request: the first response again (a run that started is
        never repeated, a failed one included); + a different request: 409. A request rejected before any work forgets
        its key. The work runs as a task: a client disconnect never cancels it."""
        if not (key := request.headers.get("Idempotency-Key")):
            return await make()
        slot, fp = (op, request.headers.get(TENANT) or "", key), sha256_hex(jsonable_encoder(fingerprint))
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
            if len(seen) > IDEMPOTENCY_MAX:
                seen.popitem(last=False)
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
        return {"status": "ready"} if ok else error(503, "workflow store is not accessible or not writable")

    @router.get("/workflows/v1", operation_id="workflows_workflows_list", response_model=list[WorkflowInfo], responses=errs)
    def list_workflows() -> Any:
        return store.workflows()

    @router.post("/workflows/v1/import", operation_id="workflows_workflows_import", response_model=Imported, responses=errs)
    async def import_workflow(bundle: WorkflowBundle, request: Request, name: str | None = None) -> Any:
        async def make() -> Response:
            try:
                name_, digest = await run_in_threadpool(store.import_bundle, bundle, name)
            except FileExistsError as e:
                raise ApiError(409, str(e)) from None
            return JSONResponse({"name": name_, "digest": digest})

        return await idempotent(request, "import", [bundle.model_dump(mode="json"), name], make)

    @router.post("/workflows/v1/{digest}/invoke", operation_id="workflows_runs_invoke", response_model=RunResult,
                 responses={202: {"model": Accepted}, 402: {"model": ErrorResponse}, 502: {"model": ErrorResponse}, **errs})  # fmt: skip
    async def invoke(digest: str, body: InvokeBody, request: Request, prefer: str | None = Header(None)) -> Any:
        """Sync: 200 `RunResult`. `Prefer: respond-async`: 202 + `Location` (poll it or stream its events). A failed
        run: 402/502/500 `ErrorResponse` with `details.run_id`. Sync responses carry X-Uth-Cost-Microusd."""
        respond_async = "respond-async" in (prefer or "").lower()
        tenant = check_tenant(request.headers.get(TENANT))
        context = {k: _check_header(k, request.headers.get(h)) for k, h in _CALLER_HEADERS.items()}  # -> run_context

        async def make() -> Response:
            try:
                run_id, execute = store.new_run(digest, body.input, body.max_cost_microusd, None, tenant, **context)
            except KeyError:
                raise ApiError(404, f"unknown workflow {digest}") from None
            if respond_async:
                store.spawn(execute)
                return JSONResponse({"run_id": run_id, "status": "running"}, 202, headers={
                    "Location": f"/workflows/v1/runs/{run_id}", "Preference-Applied": "respond-async", "X-Operad-Run-Id": run_id})  # fmt: skip
            summary, out, exc = await asyncio.shield(store.spawn(execute))
            headers = {"X-Uth-Cost-Microusd": str(summary["cost_microusd"]), "X-Operad-Run-Id": run_id}
            if exc is not None:
                return error(run_status(exc), summary["error"], {"run_id": run_id}, headers)
            return JSONResponse(_result(summary, out.model_dump(mode="json")), headers=headers)

        return await idempotent(request, "invoke", [digest, body, respond_async], make)

    @router.get("/workflows/v1/runs/{run_id}", operation_id="workflows_runs_get", response_model=RunResult, responses=errs)
    def get_run(run_id: str) -> Any:
        doc = find_run(run_id)
        cost = str(doc["summary"]["cost_microusd"])
        return JSONResponse(_result(doc["summary"], doc["output"]), headers={"X-Uth-Cost-Microusd": cost})

    @router.get("/workflows/v1/runs/{run_id}/events/stream", operation_id="workflows_runs_events_stream",
                response_class=StreamingResponse, responses={200: {"content": {"text/event-stream": {}}}, **errs})  # fmt: skip
    def stream_events(run_id: str, after: int = Query(0, ge=0), last_event_id: int | None = Header(None, ge=0)) -> Any:
        """Resumable SSE `id: <seq>` / `event: node_start|node_end|run_end` / `data: <json>`: only events after
        max(`?after`, `Last-Event-ID`); `: keepalive` while quiet; ends after `run_end`."""
        find_run(run_id)
        start = max(after, last_event_id or 0)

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
                    yield f"id: {ev['seq']}\nevent: {ev['event']}\ndata: {json.dumps(ev['data'], default=str)}\n\n"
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
