"""`workflows_router` (`/healthz`, `/readyz`, `/workflows/v1/*` incl. tenant erasures) over a `WorkflowStore`; lazy FastAPI; README section 16."""

# No `from __future__ import annotations`: FastAPI resolves the route signatures' local (lazily imported) names.
import asyncio
import contextlib
import inspect
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from typing import Any, Literal, Protocol

from pydantic import AwareDatetime, BaseModel, Field

from operad.core.module import WorkflowOutput
from operad.ir.spec import WorkflowBundle
from operad.ir.views import Envelope, execution_envelope
from operad.runtime.context import _check_header, check_tenant
from operad.utils.errors import ErrorCode, error_code, error_text
from operad.utils.hashing import sha256_hex

KEEPALIVE_S = 15.0  # SSE `: keepalive` period while a run is quiet
IDEMPOTENCY_MAX = 1024  # remembered Idempotency-Keys per process (oldest finished dropped first; running ones stay)
IMPORT_MAX_BYTES = 5 * 1024 * 1024  # bundle import body cap (413 beyond)
INVOKE_MAX_BYTES = 64 * 1024 * 1024  # any other POST (invoke inputs may carry ImagePart images)
_CODES: dict[int, ErrorCode] = {
    400: "invalid_request", 401: "unauthorized", 402: "budget_exceeded", 403: "forbidden", 404: "not_found",
    405: "method_not_allowed", 409: "conflict", 413: "payload_too_large", 415: "unsupported_media_type",
    422: "invalid_request", 429: "upstream_unavailable", 502: "upstream_unavailable", 503: "upstream_unavailable",
}
_IDEMPOTENCY_KEY_MAX = 200


def _check_idempotency_key(value: str | None) -> str | None:
    if value is None:
        return None
    if not (1 <= len(value) <= _IDEMPOTENCY_KEY_MAX) or any(ord(c) < 0x20 or ord(c) > 0x7E for c in value):
        raise ValueError(f"Idempotency-Key must be 1..{_IDEMPOTENCY_KEY_MAX} printable ASCII characters")
    return value


def _sanitize_validation_errors(errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Strip raw `input`, `url` and `ctx` from Pydantic validation errors (matching Foundry `shared/src/app.py`)."""
    return [{"location": list(e.get("loc", ())), "type": str(e.get("type", "")), "message": str(e.get("msg", ""))}
            for e in errors]


class ErrorResponse(BaseModel):
    code: ErrorCode
    message: str
    details: dict[str, Any] | None = None


class Status(BaseModel):
    status: str


class Imported(BaseModel):
    name: str
    digest: str
    envelope: Envelope


class WorkflowInfo(Imported):
    envelope: Envelope | None  # type: ignore[assignment]  # None: `execution_envelope` failed on this spec
    aliases: dict[str, str]
    root: str
    nodes: int
    created_at: float


class InvokeBody(BaseModel):
    input: dict[str, Any] = Field(default_factory=dict)
    max_cost_microusd: int | None = Field(None, ge=0)
    cassette: str | None = None
    cassette_mode: Literal["replay", "record", "record_missing"] = "replay"


class FromIntentBody(BaseModel):
    goal: str
    knowledge: list[str] = Field(default_factory=list)
    tools: list[str] = Field(default_factory=list)
    name: str | None = None
    approval: bool = False
    cascade: bool = False
    foundry: list[str] = Field(default_factory=list)


class FromIntentResult(BaseModel):
    digest: str
    name: str
    spec: dict[str, Any]
    io_graph: dict[str, Any]


class Accepted(BaseModel):
    run_id: str
    status: str = "running"


class ResumeBody(BaseModel):
    approved: bool
    comment: str | None = None
    override: dict[str, Any] | None = None  # gate input fields to replace (validated as its input type)


class Checkpoint(BaseModel):
    """The `ApprovalGate` a paused run waits at: its `payload` (input) and what the run bound so far."""

    checkpoint_id: str
    node_path: str
    prompt: str
    payload: Any = None
    citations: list[dict[str, Any]] = Field(default_factory=list)
    tables: list[dict[str, Any]] = Field(default_factory=list)


class RunResult(BaseModel):
    run_id: str
    digest: str
    status: Literal["running", "ok", "error", "cancelled", "paused", "rejected"]
    output: Any = None
    citations: list[dict[str, Any]] = Field(default_factory=list)
    tables: list[dict[str, Any]] = Field(default_factory=list)
    cost_microusd: int = 0
    replayed_cost_microusd: int = 0  # the part of `cost_microusd` replayed from the cassette at $0 (a resumed prefix)
    duration_ms: float = 0.0
    error: str | None = None
    checkpoint: Checkpoint | None = None  # set while `paused`


class Erasure(BaseModel):
    """A tenant erasure's receipt (`WorkflowStore.erase`): counts only, nothing erased is kept."""

    erasure_id: str
    tenant: str
    status: Literal["completed"]
    deleted_runs: int
    deleted_workflows: int
    completed_at: AwareDatetime


class WorkflowStore(Protocol):
    """The router's backing store (`operad_dashboard.store.Store`; conformance: `apps/dashboard/tests/test_store_contract.py`):
    README section 16. Raises KeyError -> 404 (unknown id; a digest outside `namespace`, `...`: every one), ValueError -> 422,
    FileExistsError (import name taken) -> 409, ApiError as is, OSError (`ready`) -> 503. `workflows` rows: `WorkflowInfo`
    fields; `erase` / `erasure`: `Erasure`; `run`: `{summary, output: WorkflowOutput JSON | None, input}`."""

    def ready(self) -> bool: ...
    def workflows(self, tenant: str | None) -> list[dict[str, Any]]: ...
    def import_bundle(self, bundle: WorkflowBundle, name: str | None, tenant: str | None) -> tuple[str, str]: ...
    async def new_run(self, digest: str, x: dict[str, Any], cap: int | None, cassette: dict[str, Any] | None, tenant: str | None,
                      run_id: str | None = None, *, namespace: Any = ..., **context: Any,
                      ) -> tuple[str, Coroutine[Any, Any, tuple[dict[str, Any], WorkflowOutput | None, BaseException | None]]]: ...  # fmt: skip
    def spawn(self, coro: Coroutine[Any, Any, Any], *, name: str | None = None) -> asyncio.Task[Any]: ...  # any coroutine; a run: name=run_id
    def run(self, run_id: str) -> dict[str, Any]: ...
    def events(self, run_id: str, after: int = 0) -> AsyncIterator[dict[str, Any]]: ...
    async def erase(self, tenant: str) -> dict[str, Any]: ...
    def erasure(self, erasure_id: str) -> dict[str, Any]: ...
    # Optional multi-replica / lifecycle extensions (in-memory / legacy fallbacks apply when absent):
    # def get_idempotency(self, key: tuple[str, str, str, str]) -> dict[str, Any] | None: ...
    # def set_idempotency(self, key: tuple[str, str, str, str], val: dict[str, Any]) -> None: ...
    # def is_erasing(self, tenant: str) -> bool: ...
    # def list_runs(self, tenant: str | None = None, caller_scope: str | None = None, limit: int = 100) -> list[dict[str, Any]]: ...
    # def cancel_run(self, run_id: str, tenant: str | None, caller_scope: str | None = None) -> dict[str, Any] | None: ...
    # def get_workflow(self, digest: str, tenant: str | None = None) -> dict[str, Any]: ...


class ApiError(Exception):
    """`ApiError(status, message, details=None)`: answered as that `ErrorResponse`."""


def run_status(exc: Exception) -> int:
    """HTTP status of a failed run (its request already validated), by `error_code`: 402 budget, 502 upstream, else 500."""
    return {"budget_exceeded": 402, "upstream_unavailable": 502}.get(error_code(exc), 500)


def jsonable(x: Any) -> Any:
    """JSON-safe copy: pydantic models dumped, NaN/inf -> None (strict JSON responses reject them)."""
    text = json.dumps(x, default=lambda o: o.model_dump(mode="json") if hasattr(o, "model_dump") else str(o))
    return json.loads(text, parse_constant=lambda _: None)


def _result(summary: dict[str, Any], out: dict[str, Any] | None) -> dict[str, Any]:
    out, cp = out or {}, summary.get("checkpoint")
    bound = {"citations": out.get("citations", []), "tables": out.get("artifacts", {}).get("tables", [])}
    return jsonable({"run_id": summary["run_id"], "digest": summary["digest"], "status": summary["status"],
                     "output": out.get("response"), **bound, "cost_microusd": summary["cost_microusd"],
                     "replayed_cost_microusd": summary.get("replayed_cost_microusd", 0), "duration_ms": summary["latency_ms"],
                     "error": summary.get("error"), "checkpoint": cp and cp | bound})  # fmt: skip


def _live_cost(summary: dict[str, Any]) -> str:
    """`X-Uth-Cost-Microusd`: the live spend (cassette replays are $0)."""
    return str(summary["cost_microusd"] - summary.get("replayed_cost_microusd", 0))


async def read_capped(request: Any) -> int | None:
    """Read a POST body once, bounded (FastAPI then parses `request._body`) -> the cap it exceeds (a 413), else None.
    The cap: `IMPORT_MAX_BYTES` for an `/import` path, else `INVOKE_MAX_BYTES`."""
    cap, raw = IMPORT_MAX_BYTES if request.url.path.endswith("/import") else INVOKE_MAX_BYTES, bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > cap:
            return cap
    request._body = bytes(raw)
    return None


def _error(status: int, message: str, details: dict[str, Any] | None = None, headers: Any = None, *, code: str | None = None) -> Any:
    from fastapi.responses import JSONResponse

    body = ErrorResponse(code=code or _CODES.get(status, "internal_error"), message=message, details=details)
    hdrs = dict(headers) if headers else {}
    if status in (429, 503) and details and "retry_after" in details and "Retry-After" not in hdrs:
        hdrs["Retry-After"] = str(details["retry_after"])
    return JSONResponse(body.model_dump(mode="json", exclude_none=True), status, headers=hdrs or None)


def add_error_handler(app: Any) -> None:
    """Unmatched (404 / 405) contract paths answer an `ErrorResponse` too (router at the app root); others keep FastAPI's."""
    from fastapi.exception_handlers import http_exception_handler
    from starlette.exceptions import HTTPException

    async def handle(request: Any, exc: HTTPException) -> Any:
        path = request.url.path
        if path in ("/healthz", "/readyz", "/workflows/v1") or path.startswith("/workflows/v1/"):
            return _error(exc.status_code, str(exc.detail), headers=exc.headers)
        return await http_exception_handler(request, exc)

    app.add_exception_handler(HTTPException, handle)


def workflows_router(
    store: WorkflowStore, *, include_health: bool = True, include_erasures: bool = True, require_positive_budget: bool = False
) -> Any:
    """The `APIRouter`; every `/workflows/v1` error (request validation included) is an `ErrorResponse`.
    `include_health=False`: no `/healthz` / `/readyz` (the host owns them); `include_erasures=False`: no `/erasures`
    routes (the Foundry host mounts `build_erasure_router`); `require_positive_budget`: invoke needs `max_cost_microusd > 0`."""
    from fastapi import APIRouter, Depends, Header, Query, Request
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
                    if request.method == "POST" and (cap := await read_capped(request)):
                        return _error(413, f"request body exceeds {cap} bytes")
                    return await handler(request)
                except ApiError as e:
                    return _error(*e.args)
                except RequestValidationError as e:
                    return _error(422, "invalid request", {"errors": _sanitize_validation_errors(list(e.errors()))})
                except HTTPException as e:
                    return _error(e.status_code, str(e.detail))
                except Exception as e:  # noqa: BLE001 - the contract answers every failure as an ErrorResponse
                    return _error(500, error_text(e))

            return route

    errs = lambda *extra: {s: {"model": ErrorResponse} for s in (*extra, 404, 409, 422, 500)}
    router = APIRouter(route_class=ErrorRoute)
    Sent = tuple[int, bytes, dict[str, str]]  # (status, body, headers): immutable, a fresh Response per send
    Who = tuple[str | None, str | None]  # (tenant, caller scope): a run's owner; absent is None
    seen: dict[tuple[str, Who, str], tuple[str, asyncio.Task[Sent]]] = {}  # insertion-ordered: oldest first
    erasing: set[str] = set()  # in-process erasure fence fallback when store lacks `is_erasing`
    get_idem = getattr(store, "get_idempotency", None)
    set_idem = getattr(store, "set_idempotency", None)
    store_is_erasing = getattr(store, "is_erasing", None)

    async def maybe_await(v: Any) -> Any:
        return await v if inspect.isawaitable(v) else v

    async def check_not_erasing(tenant: str | None) -> None:
        if not tenant:
            return
        active = tenant in erasing or bool(store_is_erasing is not None and await maybe_await(store_is_erasing(tenant)))
        if active:
            raise ApiError(409, f"erasure_in_progress: tenant {tenant} is being erased",
                           {"reason": "erasure_in_progress", "tenant": tenant})

    async def idempotent(key: str | None, who: Who, op: str, fingerprint: Any, make: Callable[[], Coroutine[Any, Any, Response]]) -> Response:
        """`make()` under an `Idempotency-Key`, kept as bytes (middleware rewrites a Response): README section 16."""
        key = invalid(_check_idempotency_key, key)
        if not key:
            return await make()
        slot, fp = (op, who, key), sha256_hex(jsonable_encoder(fingerprint))
        store_key = (op, who[0] or "", who[1] or "", key)
        hit = seen.get(slot)
        if hit is None and get_idem is not None:
            cached = await maybe_await(get_idem(store_key))
            if cached is not None:
                if cached.get("fingerprint") != fp:
                    raise ApiError(409, "Idempotency-Key reused with a different request", {"idempotency_key": key})
                raw = cached["body"]
                return Response(raw.encode("utf-8") if isinstance(raw, str) else raw, int(cached["status"]),
                                dict(cached.get("headers") or {}))
        if hit is not None and hit[0] != fp:
            raise ApiError(409, "Idempotency-Key reused with a different request", {"idempotency_key": key})
        if hit is None:

            async def sent() -> Sent:
                r = await make()
                hdrs = {k: v for k, v in r.headers.items() if k not in ("content-length", "content-encoding")}
                body_bytes = bytes(r.body)
                if set_idem is not None:
                    await maybe_await(set_idem(store_key, {
                        "fingerprint": fp, "status": r.status_code,
                        "body": body_bytes.decode("utf-8", errors="replace"), "headers": hdrs,
                    }))
                return r.status_code, body_bytes, hdrs

            def forget(t: asyncio.Task[Any]) -> None:
                if (t.cancelled() or t.exception() is not None) and seen.get(slot, (None, None))[1] is t:
                    del seen[slot]
            hit = seen[slot] = (fp, store.spawn(sent()))
            hit[1].add_done_callback(forget)
            if len(seen) > IDEMPOTENCY_MAX and (old := next((k for k, (_, t) in seen.items() if t.done()), None)):
                del seen[old]  # the oldest finished; running entries are never evicted
        status, body, headers = await asyncio.shield(hit[1])
        return Response(body, status, headers)

    async def started(new_run: Awaitable[tuple[str, Coroutine[Any, Any, Any]]], what: str) -> tuple[str, Coroutine[Any, Any, Any]]:
        """`await store.new_run(...)`: its KeyError (an unknown id) a 404 (`what`), its ValueError a 422."""
        try:
            return await new_run
        except KeyError:
            raise ApiError(404, f"unknown {what}") from None
        except ValueError as e:
            raise ApiError(422, str(e)) from None

    def owned(run_id: str, who: Who) -> dict[str, Any]:
        """`store.run(run_id)` of `who`'s run; unknown (KeyError), or another tenant's / caller scope's: 404."""
        with contextlib.suppress(KeyError):
            if ((doc := store.run(run_id))["summary"].get("tenant"), doc["summary"].get("caller_scope")) == who:
                return doc
        raise ApiError(404, f"unknown run {run_id}")

    if include_health:

        @router.get("/healthz", operation_id="workflows_health_get", response_model=Status)
        def healthz() -> dict[str, str]:
            return {"status": "ok"}

        @router.get("/readyz", operation_id="workflows_readiness_get", response_model=Status, responses={503: {"model": ErrorResponse}})
        def readyz() -> Any:
            try:
                ok = store.ready()
            except OSError:
                ok = False
            return {"status": "ok"} if ok else _error(503, "workflow store is not accessible or not writable")

    idem = Header(None, alias="Idempotency-Key")
    tenant_h = Header(None, alias="X-Uthereal-Tenant", description="Per-request tenant (`x-uth-attribution` account)")

    @router.get("/workflows/v1", operation_id="workflows_workflows_list", response_model=list[WorkflowInfo], responses=errs())
    def list_workflows(tenant: str | None = tenant_h) -> Any:
        """The request tenant's namespace, then the shared one (no tenant: the shared one alone)."""
        return store.workflows(invalid(check_tenant, tenant))

    def owner(tenant: str | None = tenant_h, caller_scope: str | None = Header(None, alias="X-Uthereal-Caller-Scope")) -> Who:
        """The request's (tenant, caller scope): a run is visible only to the pair that started it (absent matches absent)."""
        return invalid(check_tenant, tenant), invalid(_check_header, "caller_scope", caller_scope)

    who_h = Depends(owner)

    @router.post("/workflows/v1/import", operation_id="workflows_workflows_import", response_model=Imported, responses=errs(413))
    async def import_workflow(bundle: WorkflowBundle, name: str | None = None, idempotency_key: str | None = idem,
                              tenant: str | None = tenant_h) -> Any:  # fmt: skip
        async def make() -> Response:
            try:
                name_, digest = await asyncio.to_thread(invalid, store.import_bundle, bundle, name, invalid(check_tenant, tenant))
            except FileExistsError as e:
                raise ApiError(409, str(e)) from None
            return JSONResponse(Imported(name=name_, digest=digest, envelope=execution_envelope(bundle.spec)).model_dump(mode="json"))

        return await idempotent(idempotency_key, (invalid(check_tenant, tenant), None), "import", [bundle.model_dump(mode="json"), name], make)

    @router.post("/workflows/v1/from_intent", operation_id="workflows_from_intent", response_model=FromIntentResult, responses=errs(413))
    async def from_intent_endpoint(body: FromIntentBody, idempotency_key: str | None = idem,
                                   tenant: str | None = tenant_h) -> Any:  # fmt: skip
        """Compile a workflow from `{goal, knowledge, tools?}`, save it to the tenant store, return `{digest, name, spec, io_graph}`."""
        t = invalid(check_tenant, tenant)
        await check_not_erasing(t)

        async def make() -> Response:
            from operad.core.build import Workflow
            from operad.ir.spec import load as load_symbol
            from operad.utils.errors import BuildError

            try:
                resolved_tools = [load_symbol(p) for p in body.tools]
                wf = await Workflow.from_intent(
                    body.goal, knowledge=body.knowledge, tools=resolved_tools,
                    approval=body.approval, cascade=body.cascade, foundry=body.foundry,
                )
                spec = wf.to_spec()
            except (BuildError, ValueError) as e:
                raise ApiError(422, str(e)) from None
            bundle = WorkflowBundle.stamped(spec)
            try:
                name_, digest = await asyncio.to_thread(invalid, store.import_bundle, bundle, body.name, t)
            except FileExistsError as e:
                raise ApiError(409, str(e)) from None
            res = FromIntentResult(digest=digest, name=name_, spec=spec.model_dump(mode="json"), io_graph=wf.to_io_graph())
            return JSONResponse(res.model_dump(mode="json"))

        return await idempotent(idempotency_key, (t, None), "from_intent", [body.model_dump(mode="json")], make)

    @router.get("/workflows/v1/runs", operation_id="workflows_runs_list", response_model=list[dict[str, Any]], responses=errs())
    async def list_runs(limit: int = Query(100, ge=1, le=1000), who: Who = who_h) -> Any:
        """Runs belonging to `(tenant, caller_scope)`, newest first."""
        if (fn := getattr(store, "list_runs", None)) is not None:
            return jsonable(await maybe_await(fn(tenant=who[0], caller_scope=who[1], limit=limit)))
        if (fn := getattr(store, "runs", None)) is not None:
            rows = [r for r in fn() if (r.get("tenant"), r.get("caller_scope")) == who]
            return jsonable(rows[:limit])
        return []

    @router.post("/workflows/v1/runs/{run_id}/cancel", operation_id="workflows_runs_cancel", response_model=dict[str, Any], responses=errs())
    async def cancel_run(run_id: str, who: Who = who_h) -> Any:
        """Cancel a run belonging to `(tenant, caller_scope)`."""
        if (fn := getattr(store, "cancel_run", None)) is not None:
            res = await maybe_await(fn(run_id, who[0], who[1]))
            if res is None:
                raise ApiError(404, f"unknown run {run_id}")
            return JSONResponse(jsonable(res))
        doc = owned(run_id, who)
        summary = dict(doc["summary"])
        for task in list(getattr(store, "_tasks", ())):
            if task.get_name() == run_id and not task.done():
                task.cancel()
        if summary.get("status") in ("running", "paused"):
            summary["status"] = "cancelled"
        return JSONResponse(jsonable(summary))

    def run_headers(prefer: str | None = Header(None, alias="Prefer"), idempotency_key: str | None = idem, who: Who = who_h,
                    caller: str | None = Header(None, alias="x-uthereal-caller"), traceparent: str | None = Header(None, alias="traceparent"),
                    tracestate: str | None = Header(None, alias="tracestate")) -> dict[str, Any]:  # fmt: skip
        """Invoke / resume headers. Caller headers: printable ASCII, <= 4096 characters (tracestate <= 512), else 422."""
        return {"async": "respond-async" in (prefer or "").lower(), "key": idempotency_key, "who": who, "tenant": who[0],
                "context": {"caller_scope": who[1]} | {k: invalid(_check_header, k, v) for k, v in  # -> run_context
                (("caller", caller), ("traceparent", traceparent), ("tracestate", tracestate))}}  # fmt: skip

    run_h = Depends(run_headers)

    async def answer(h: dict[str, Any], op: str, fingerprint: list[Any], start: Callable[[], Awaitable[tuple[str, Coroutine[Any, Any, Any]]]]) -> Response:
        """`await start()` -> (run_id, execute) under the Idempotency-Key, answered as `invoke` documents."""

        async def make() -> Response:
            run_id, execute = await start()
            try:  # the run started: from here every failure is a cached response, never a re-run
                if h["async"]:
                    store.spawn(execute, name=run_id)
                    return JSONResponse({"run_id": run_id, "status": "running"}, 202, headers={
                        "Location": f"/workflows/v1/runs/{run_id}", "Preference-Applied": "respond-async", "X-Operad-Run-Id": run_id})  # fmt: skip
                summary, out, exc = await asyncio.shield(store.spawn(execute, name=run_id))
                headers = {"X-Uth-Cost-Microusd": _live_cost(summary), "X-Operad-Run-Id": run_id}
                if isinstance(exc, ApiError):
                    return _error(*exc.args, headers=headers)
                if exc is not None:
                    return _error(run_status(exc), summary["error"], {"run_id": run_id}, headers)
                return JSONResponse(_result(summary, out and out.model_dump(mode="json")), headers=headers)
            except Exception as e:  # noqa: BLE001
                return _error(500, error_text(e), {"run_id": run_id}, {"X-Operad-Run-Id": run_id})

        return await idempotent(h["key"], h["who"], op, [*fingerprint, h["async"]], make)

    @router.post("/workflows/v1/{digest}/invoke", operation_id="workflows_runs_invoke", response_model=RunResult,
                 responses={202: {"model": Accepted}, **errs(402, 502)})  # fmt: skip
    async def invoke(digest: str, body: InvokeBody, h: dict[str, Any] = run_h) -> Any:
        """Sync: 200 `RunResult`. `Prefer: respond-async`: 202 + `Location` (poll it or stream its events). A failed
        run: 402/502/500 `ErrorResponse` with `details.run_id`. Sync responses carry X-Uth-Cost-Microusd (the live
        spend: cassette replays are $0). A run that reaches an `ApprovalGate` answers `status: "paused"` with its
        `checkpoint`: decide it with `POST /workflows/v1/runs/{run_id}/resume`. 404: a digest the tenant cannot see."""
        await check_not_erasing(h["tenant"])
        if require_positive_budget and not body.max_cost_microusd:
            raise ApiError(422, "max_cost_microusd must be > 0")
        cas = {"path": body.cassette, "mode": body.cassette_mode} if body.cassette else None
        return await answer(h, "invoke", [digest, body], lambda: started(store.new_run(
            digest, body.input, body.max_cost_microusd, cas, h["tenant"], namespace=h["tenant"], **h["context"]), f"workflow {digest}"))  # fmt: skip

    @router.post("/workflows/v1/runs/{run_id}/resume", operation_id="workflows_runs_resume", response_model=RunResult,
                 responses={202: {"model": Accepted}, **errs(402, 502)})  # fmt: skip
    async def resume(run_id: str, body: ResumeBody, h: dict[str, Any] = run_h) -> Any:
        """Decide a paused run's checkpoint; answered as invoke. The run continues as the same `run_id`: the same input
        re-runs under its cassette (`record_missing`) with every decision so far, so the prefix replays at $0
        (`replayed_cost_microusd`) with the same [C#] / [T#] and only the nodes after the gate run live (the budget cap
        less its live spend so far). A rejection ends it `rejected`. 404: unknown run, or another tenant's / caller
        scope's (`X-Uthereal-Tenant`, `X-Uthereal-Caller-Scope`; absent matches absent); 409: not paused; 422: an
        `override` the gate rejects (still paused). 409 `checkpoint_drift` (`details.old` / `new`): it re-paused at a
        decided gate whose payload changed (a recorded failed / cancelled pre-gate effect re-ran live): now paused at
        `new`. Re-open the event stream after resuming."""
        await check_not_erasing(h["tenant"])

        async def start() -> tuple[str, Coroutine[Any, Any, Any]]:
            doc = owned(run_id, h["who"])
            s, cp = doc["summary"], doc["summary"].get("checkpoint")
            if s["status"] != "paused":
                raise ApiError(409, f"run is {s['status']}, not paused", {"run_id": run_id})
            decision = body.model_dump(exclude_none=True) | {"checkpoint_id": cp["checkpoint_id"]}
            approvals = {**s.get("approvals", {}), cp["node_path"]: decision}
            _, execute = await started(store.new_run(s["digest"], doc["input"], s["budget_cap_microusd"], s["cassette"],
                                                     s["tenant"], run_id=run_id, approvals=approvals, **h["context"]), f"run {run_id}")  # fmt: skip

            async def checked() -> Any:  # never a silent re-pause
                summary, out, exc = await execute
                if exc is None and (new := summary.get("checkpoint")) and (old := approvals.get(new["node_path"])):
                    exc = ApiError(409, f"checkpoint drift at {new['node_path']}: its payload changed", {"run_id": run_id,
                                   "reason": "checkpoint_drift", "old": old["checkpoint_id"], "new": new["checkpoint_id"]})  # fmt: skip
                return summary, out, exc

            return run_id, checked()

        return await answer(h, "resume", [run_id, body], start)

    @router.get("/workflows/v1/runs/{run_id}", operation_id="workflows_runs_get", response_model=RunResult, responses=errs())
    def get_run(run_id: str, who: Who = who_h) -> Any:
        doc = owned(run_id, who)
        return JSONResponse(_result(doc["summary"], doc["output"]), headers={"X-Uth-Cost-Microusd": _live_cost(doc["summary"])})

    @router.get("/workflows/v1/runs/{run_id}/events/stream", operation_id="workflows_runs_events_stream",
                response_class=StreamingResponse, responses={200: {"content": {"text/event-stream": {}}},
                                                             204: {"description": "finished or paused run: nothing after the cursor"}, **errs()})  # fmt: skip
    def stream_events(run_id: str, after: int = Query(0, ge=0),
                      last_event_id: int | None = Header(None, ge=0, alias="Last-Event-ID"), who: Who = who_h) -> Any:  # fmt: skip
        """Resumable SSE `id: <seq>` / `event: node_start|node_end|run_end|run_paused|run_resumed` / `data: <json>`:
        only events after max(`?after`, `Last-Event-ID`); `: keepalive` while quiet; ends after `run_end` or
        `run_paused`. A finished or paused run with nothing after the cursor: 204 (ends an `EventSource`'s
        reconnects); after a resume, re-open it from the cursor: `run_resumed`, its events, `run_end`."""
        summary = owned(run_id, who)["summary"]
        start = max(after, last_event_id or 0)
        if summary["status"] != "running" and start >= summary.get("last_seq", 1):
            return Response(status_code=204)

        async def body() -> AsyncIterator[str]:
            events = aiter(store.events(run_id, start))
            nxt = asyncio.ensure_future(anext(events, None))
            try:
                while True:
                    if not (await asyncio.wait({nxt}, timeout=KEEPALIVE_S))[0]:
                        yield ": keepalive\n\n"
                        continue
                    if (ev := nxt.result()) is None:
                        return
                    yield f"id: {ev['seq']}\nevent: {ev['event']}\ndata: {json.dumps(jsonable(ev['data']))}\n\n"
                    if ev["event"] in ("run_end", "run_paused"):
                        return
                    nxt = asyncio.ensure_future(anext(events, None))
            finally:
                nxt.cancel()

        return StreamingResponse(body(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @router.get("/workflows/v1/runs/{run_id}/otel", operation_id="workflows_runs_otel", responses=errs())
    def otel(run_id: str, who: Who = who_h) -> dict[str, Any]:
        """OTLP/JSON `ExportTraceServiceRequest` of the run's trace (409 while running or without output)."""
        doc = owned(run_id, who)
        if doc["output"] is None:
            raise ApiError(409, f"run is {doc['summary']['status']} with no output", {"run_id": run_id})
        return WorkflowOutput.model_validate(doc["output"]).trace.to_otlp()

    if include_erasures:

        @router.post("/workflows/v1/erasures", operation_id="workflows_erasures_create", response_model=Erasure, responses=errs())
        async def create_erasure(idempotency_key: str | None = idem, tenant: str | None = tenant_h) -> Any:
            """Erase the `X-Uthereal-Tenant` (else 422): its live runs cancelled, its runs (files, cassettes, events) and
            its registry namespace deleted (never the shared one or another tenant's) -> the receipt."""
            if not (tenant := invalid(check_tenant, tenant)):
                raise ApiError(422, "an erasure needs X-Uthereal-Tenant")

            async def make() -> Response:
                erasing.add(tenant)
                try:
                    for slot in [s for s in seen if s[1][0] == tenant and s[0] != "erase"]:  # its cached invoke / import answers
                        del seen[slot]
                    return JSONResponse(Erasure.model_validate(await store.erase(tenant)).model_dump(mode="json"))
                finally:
                    erasing.discard(tenant)

            return await idempotent(idempotency_key, (tenant, None), "erase", [], make)

        @router.get("/workflows/v1/erasures/{erasure_id}", operation_id="workflows_erasures_get", response_model=Erasure, responses=errs())
        def get_erasure(erasure_id: str, tenant: str | None = tenant_h) -> Any:
            """The receipt; unknown, or another tenant's: 404."""
            with contextlib.suppress(KeyError):
                if (doc := store.erasure(erasure_id))["tenant"] == invalid(check_tenant, tenant):
                    return doc
            raise ApiError(404, f"unknown erasure {erasure_id}")

    @router.get("/workflows/v1/{digest}", operation_id="workflows_get", response_model=dict[str, Any], responses=errs())
    async def get_workflow(digest: str, tenant: str | None = tenant_h) -> Any:
        """Saved workflow metadata and spec (when available) for `digest` visible to `tenant`."""
        t = invalid(check_tenant, tenant)
        if (fn := getattr(store, "get_workflow", None)) is not None:
            try:
                return jsonable(await maybe_await(fn(digest, t)))
            except KeyError:
                raise ApiError(404, f"unknown workflow {digest}") from None
        if (find := getattr(store, "find", None)) is not None:
            try:
                _, name, spec = find(digest, t)
            except KeyError:
                raise ApiError(404, f"unknown workflow {digest}") from None
            info = next((w for w in store.workflows(t) if w.get("digest") == digest), {})
            return jsonable({**info, "name": name, "digest": digest, "spec": spec.model_dump(mode="json"),
                             "envelope": execution_envelope(spec).model_dump(mode="json")})
        for w in store.workflows(t):
            if w.get("digest") == digest:
                return jsonable(w)
        raise ApiError(404, f"unknown workflow {digest}")

    return router


def openapi() -> dict[str, Any]:
    """OpenAPI 3.1 document of `workflows_router` alone (no store, network or provider is touched)."""
    from importlib.metadata import version

    from fastapi import FastAPI

    app = FastAPI(title="operad workflows", version=version("operad"), openapi_version="3.1.0")
    app.include_router(workflows_router(None))  # type: ignore[arg-type]  # schema only: no handler runs
    return app.openapi()
