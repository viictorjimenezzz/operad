"""Foundry sibling-service nodes (Predict, Solve, Office) over the loopback bridge.

Base URL: `FOUNDRY_URL`, else `GATEWAYS_AI_URL`, else the gateway default; bearer: `FOUNDRY_TOKEN`, else
`GATEWAYS_AI_TOKEN` only when the base is the gateway's, else the local placeholder (never another service's secret).
Every call is one priced `effect` (kind `predict` / `solve` / `office`): the `x-uth-cost-microusd` response header
(missing or not a non-negative integer: no cost reported) is charged to the frame and the run's `BudgetMeter`, and a
cassette replays it at $0. Keys hold the route and body (plus a per-request tenant, as Knowledge's), never the token or
caller / trace headers. Each POST carries `Idempotency-Key: <effect digest>` and retries only unsent requests (connect
error, 429). Tables travel as `KnowledgeTableRef` objects bound in the run's sidecar, never as CSV prose.
"""

from __future__ import annotations

import os
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, Field

from operad.core.module import Module
from operad.platform import gateways
from operad.platform._http import credentials, headers, send
from operad.platform.sidecar import KnowledgeTableRef
from operad.runtime.context import current_context, current_frame, current_tenant
from operad.runtime.effects import effect, effect_digest
from operad.utils.errors import GatewayError, error_text
from operad.utils.hashing import sha256_hex

TIMEOUT_S = 300.0  # synchronous Solve runs answer within 300 s
_RETRY_DELAYS = (0.5, 1.0)  # 3 attempts; only for requests the service never processed (connect, 429)
_LIMITS = {"max_connections": 64, "max_keepalive_connections": 32, "keepalive_expiry": 60.0}  # `httpx.Limits`


async def foundry_call(kind: Literal["predict", "solve", "office"], path: str, body: dict[str, Any]) -> dict[str, Any]:
    """POST `body` to `{base}{path}` as one `kind` effect: the response JSON plus `cost_microusd` when reported."""
    key = {"route": path, "input_hash": sha256_hex(body)}
    if (tenant := current_tenant()) is not None:
        key["tenant"] = tenant

    async def call() -> dict[str, Any]:
        import httpx

        gateway = (os.environ.get("GATEWAYS_AI_URL") or gateways.DEFAULT_URL).rstrip("/")
        base = (os.environ.get("FOUNDRY_URL") or gateway).rstrip("/")
        fallback = "GATEWAYS_AI_TOKEN" if base == gateway else "FOUNDRY_TOKEN"  # unset: the local placeholder
        token, default_tenant = credentials(os.environ.get("FOUNDRY_TOKEN"), fallback)
        delays = iter(_RETRY_DELAYS)

        def backoff(resp: httpx.Response | None, exc: Exception | None) -> float | None:
            unsent = isinstance(exc, httpx.ConnectError) if resp is None else resp.status_code == 429
            return next(delays, None) if unsent else None

        sent = {**headers(token, default_tenant, kind), "Idempotency-Key": effect_digest()}
        resp = await send("foundry", base, kind, _LIMITS, "POST", path, json=body, timeout=TIMEOUT_S, headers=sent,
                          backoff=backoff, error=GatewayError)  # fmt: skip
        data = resp.json()
        if (cost := resp.headers.get("x-uth-cost-microusd", "")).isascii() and cost.isdigit():
            data["cost_microusd"] = int(cost)
        return data

    return await effect(kind, body, call, key=key)


# A table bound in this run: its ref (identical to the bound one), `[T#]` alias or handle (resolved before the call).
TableArg = KnowledgeTableRef | str


class PredictIn(BaseModel):
    inputs: list[dict[str, Any]]  # one feature row per prediction
    table_ref: TableArg | None = None


class PredictOut(BaseModel):
    predictions: list[dict[str, Any]] = Field(default_factory=list)
    model_version: str = ""
    cost_microusd: int = 0
    error: str | None = None  # fail-soft service error (empty output)


class SolveIn(BaseModel):
    payload: dict[str, Any]  # decision data for the sealed snapshot's model
    table_refs: list[TableArg] = Field(default_factory=list)


class SolveOut(BaseModel):
    status: str = ""
    objective: float | None = None
    solution: dict[str, Any] = Field(default_factory=dict)
    run_id: str = ""
    cost_microusd: int = 0
    error: str | None = None


class OfficeSection(BaseModel):
    heading: str
    body: str  # may cite `[C#]` markers


class OfficeIn(BaseModel):
    title: str
    kind: Literal["docx", "pptx", "xlsx", "pdf"]
    sections: list[OfficeSection]
    citations: list[str] | None = None  # bound aliases / handles; None: the `[C#]` markers cited in `sections`
    table_refs: list[TableArg] = Field(default_factory=list)


class OfficeOut(BaseModel):
    deliverable_id: str = ""
    download_url: str = ""
    citation_count: int = 0
    cost_microusd: int = 0
    error: str | None = None


class _FoundryNode(Module):
    """One service call per invoke. `fail_soft`: a terminal service error (not a client 4xx) marks the frame
    `error="external_service: ..."` and returns the empty output carrying that `error` (as Knowledge nodes)."""

    node_kind = "platform"
    effect_kind: ClassVar[Literal["predict", "solve", "office"]]

    def __init__(self, *, fail_soft: bool = False) -> None:
        super().__init__()
        self.fail_soft = fail_soft

    def _spec_attrs(self) -> dict[str, Any]:
        return {"fail_soft": True} if self.fail_soft else {}

    def _request(self, x: Any) -> tuple[str, dict[str, Any]]:
        raise NotImplementedError

    async def forward(self, x: BaseModel) -> BaseModel:
        sc = current_context().sidecar  # type: ignore[union-attr]  # nodes always run inside invoke()

        def ref(t: TableArg) -> KnowledgeTableRef:  # fail closed: never an unverified table
            bound = sc.table(t if isinstance(t, str) else t.handle)
            if not isinstance(t, str) and t != bound:
                raise ValueError(f"table {t.handle!r} differs from the one bound in this run")
            return bound

        x = x.model_copy(update={k: [ref(t) for t in v] if isinstance(v, list) else ref(v)
                                 for k in ("table_ref", "table_refs") if (v := getattr(x, k, None))})  # fmt: skip
        try:
            return self.output.model_validate(await foundry_call(self.effect_kind, *self._request(x)))
        except GatewayError as exc:
            if not self.fail_soft or (400 <= exc.status < 500 and exc.status not in (408, 429)):
                raise
            msg = f"external_service: {error_text(exc)}"
            if (frame := current_frame()) is not None:  # `node_frame` exit keeps it: no exception escapes
                frame.status, frame.error = "error", msg
            return self.output(error=msg)


class PredictNode(_FoundryNode):
    """Features (+ an optional verified table by reference) -> a deployed Predict endpoint's predictions."""

    input, output, effect_kind = PredictIn, PredictOut, "predict"

    def __init__(self, endpoint_id: str, *, fail_soft: bool = False) -> None:
        super().__init__(fail_soft=fail_soft)
        self.endpoint_id = endpoint_id

    def _spec_attrs(self) -> dict[str, Any]:
        return {"endpoint_id": self.endpoint_id, **super()._spec_attrs()}

    def _request(self, x: PredictIn) -> tuple[str, dict[str, Any]]:
        return f"/predict/endpoints/{self.endpoint_id}/predict", x.model_dump(mode="json", exclude_none=True)


class SolveNode(_FoundryNode):
    """Decision payload (+ verified tables by reference) -> one run on a sealed Solve snapshot."""

    input, output, effect_kind = SolveIn, SolveOut, "solve"

    def __init__(self, snapshot_id: str, *, fail_soft: bool = False) -> None:
        super().__init__(fail_soft=fail_soft)
        self.snapshot_id = snapshot_id

    def _spec_attrs(self) -> dict[str, Any]:
        return {"snapshot_id": self.snapshot_id, **super()._spec_attrs()}

    def _request(self, x: SolveIn) -> tuple[str, dict[str, Any]]:
        return f"/solve/snapshots/{self.snapshot_id}/runs", x.model_dump(mode="json")


class OfficeNode(_FoundryNode):
    """Sections + verified citations (bindings resolved from the run's sidecar) + tables -> an Office deliverable."""

    input, output, effect_kind = OfficeIn, OfficeOut, "office"

    def _request(self, x: OfficeIn) -> tuple[str, dict[str, Any]]:
        sc = current_context().sidecar  # type: ignore[union-attr]  # nodes always run inside invoke()
        text = "\n".join(s.body for s in x.sections)
        if unknown := sc.unknown_markers(text) or [a for a in x.citations or () if not sc.is_bound(a)]:
            raise ValueError(f"unknown citations {unknown}: cite only [C#] aliases / handles bound in this run")
        if x.citations is None:
            bound = sc.resolve_markers(text)
        else:  # distinct, in request order
            bound = list({b.handle: b for b in map(sc.get, x.citations)}.values())
        cites = [b.model_dump(mode="json") for b in bound]
        return "/office/v1/deliverables", {**x.model_dump(mode="json"), "citations": cites}
