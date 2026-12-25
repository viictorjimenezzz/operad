"""Foundry sibling-service nodes (Predict, Solve, Office) aligned with Foundry Vision PR #11878 wire contracts."""

from __future__ import annotations

import asyncio
import os
import time
from typing import Any, ClassVar, Literal
from urllib.parse import quote

from pydantic import BaseModel, Field

from operad.platform import gateways
from operad.platform._http import ServiceNode, configure_transport as configure_transport, credentials, headers, send, tenant_key
from operad.platform.sidecar import ArtifactSidecar, KnowledgeTableRef, StorageFileVersionRef
from operad.runtime.context import current_context
from operad.runtime.effects import effect, effect_digest
from operad.utils.errors import GatewayError
from operad.utils.hashing import sha256_hex

TIMEOUT_S = 300.0  # synchronous Solve / async poll ceiling
POLL_INTERVAL_S = 0.5
_TERMINAL_STATES = frozenset({"succeeded", "completed", "done", "failed", "error", "cancelled", "rejected"})
_SERVICE_URL_ENV = {"predict": "FOUNDRY_PREDICT_URL", "solve": "FOUNDRY_SOLVE_URL", "office": "FOUNDRY_OFFICE_URL"}
# A table or file bound in this run: its ref (identical to the bound one), `[T#]`/`[F#]` alias or handle.
TableArg = KnowledgeTableRef | str
FileArg = StorageFileVersionRef | str
OfficeKind = Literal["word", "sheet", "slides"]


class PredictIn(BaseModel):
    """Closed wire contract matching `services/foundry/predict/api/schemas.py:PredictRequest`."""

    inputs: list[dict[str, Any]]
    as_of: str | None = None
    version: int | None = None
    explain: bool = False
    max_cost_microusd: int | None = None
    tier: Literal["fast", "balanced", "research"] | None = None


class PredictOut(BaseModel):
    endpoint_id: str = ""
    version: int | str = ""
    alias: str | None = None
    as_of_effective: str | None = None
    predictions: list[dict[str, Any]] = Field(default_factory=list)
    scorecard: dict[str, Any] | None = None
    spent_microusd: int = 0
    cost_microusd: int = 0
    error: str | None = None  # fail-soft service error (empty output)


class SolveIn(BaseModel):
    """Closed wire contract matching `services/foundry/solve/api/schemas.py:SnapshotRunInput`."""

    inputs: dict[str, Any] = Field(default_factory=dict)
    id: str | None = None
    time_limit: float | None = None
    async_run: bool = False


class SolveOut(BaseModel):
    status: str = ""
    objective: float | None = None
    solution: dict[str, Any] = Field(default_factory=dict)
    run_id: str = ""
    state: str = ""
    cost_microusd: int = 0
    error: str | None = None


class OfficeIn(BaseModel):
    """Closed wire contract matching `services/foundry/office/api/schemas.ts:DeliverableRequest`."""

    kind: OfficeKind = "word"
    brief: str
    title: str | None = None
    evidence: list[str] | None = None  # bound aliases / handles; None: `[C#]` markers cited in `brief`
    tables: list[TableArg] = Field(default_factory=list)
    files: list[FileArg] = Field(default_factory=list)
    max_cost_microusd: int | None = None


class OfficeOut(BaseModel):
    build_id: str = ""
    state: str = ""
    doc_id: str | None = None
    provenance: dict[str, Any] | None = None
    citation_count: int = 0
    spent_microusd: int = 0
    cost_microusd: int = 0
    error: str | None = None


def _base_url(kind: str) -> tuple[str, str]:
    gateway = (os.environ.get("GATEWAYS_AI_URL") or gateways.GATEWAY_URL).rstrip("/")
    specific = os.environ.get(_SERVICE_URL_ENV[kind])
    base = (specific or os.environ.get("FOUNDRY_URL") or gateway).rstrip("/")
    fallback = "GATEWAYS_AI_TOKEN" if base == gateway else "FOUNDRY_TOKEN"
    return base, fallback


def _extract_cost(data: dict[str, Any], header_val: str | None) -> int | None:
    """Prefer Foundry JSON `spent_microusd` (>= 0), else `x-uth-cost-microusd` header; never negative."""
    if isinstance(spent := data.get("spent_microusd"), int) and not isinstance(spent, bool) and spent >= 0:
        return spent
    if header_val and header_val.isascii() and header_val.isdigit():
        return int(header_val)
    return None


class _FoundryNode(ServiceNode):
    """One service call per invoke (with 202 async job polling when needed); `fail_soft`: see `ServiceNode`."""

    _errors = GatewayError
    effect_kind: ClassVar[Literal["predict", "solve", "office"]]

    def _extra_headers(self) -> dict[str, str]:
        return {}

    def _poll_path(self, data: dict[str, Any]) -> str | None:
        return None

    async def _call(self, sc: ArtifactSidecar, x: BaseModel) -> BaseModel:
        path, body = self._request(sc, x)
        kind = self.effect_kind

        async def call() -> dict[str, Any]:
            base, fallback = _base_url(kind)
            token, default_tenant = credentials(os.environ.get("FOUNDRY_TOKEN"), fallback)
            base_hdrs = {**headers(token, default_tenant, kind), **self._extra_headers()}
            sent = {**base_hdrs, "Idempotency-Key": effect_digest()}
            resp = await send(
                "foundry", base, kind, "POST", path, json=body, timeout=TIMEOUT_S, headers=sent,
                retry=lambda s: s == 429, retry_errors=("ConnectError", "ConnectTimeout"),
                delays=gateways._RETRY_DELAYS, error=GatewayError,
            )
            data = resp.json()
            if resp.status_code == 202 and (poll_path := self._poll_path(data)):
                data, resp = await self._poll(base, kind, poll_path, base_hdrs)
            data.pop("cost_microusd", None)
            if (cost := _extract_cost(data, resp.headers.get("x-uth-cost-microusd"))) is not None:
                data["cost_microusd"] = cost
            elif kind == "solve":
                data["cost_microusd"] = 0
            return data

        key = tenant_key({"route": path, "input_hash": sha256_hex(body)})
        return self.output.model_validate(await effect(kind, body, call, key=key))

    async def _poll(self, base: str, kind: str, poll_path: str, hdrs: dict[str, str]) -> tuple[dict[str, Any], Any]:
        deadline = time.monotonic() + TIMEOUT_S
        while True:
            resp = await send(
                "foundry", base, kind, "GET", poll_path, timeout=TIMEOUT_S, headers=hdrs,
                retry=lambda s: s in (429, 502, 503, 504), retry_errors=("ConnectError", "ConnectTimeout"),
                delays=gateways._RETRY_DELAYS, error=GatewayError,
            )
            data = resp.json()
            state = str(data.get("state") or data.get("status") or "").lower()
            if state in _TERMINAL_STATES:
                if state in ("failed", "error", "cancelled", "rejected"):
                    raise GatewayError(502, f"{kind} job {state}: {data.get('error') or data}")
                if isinstance(data.get("result"), dict):
                    merged = {**data["result"], **{k: v for k, v in data.items() if k != "result" and k not in data["result"]}}
                    return merged, resp
                return data, resp
            if time.monotonic() >= deadline:
                raise GatewayError(504, f"{kind} job {poll_path} timed out after {TIMEOUT_S}s")
            await asyncio.sleep(POLL_INTERVAL_S)


class PredictNode(_FoundryNode):
    """Features -> a deployed Foundry Predict v3 endpoint (`POST /predict/endpoints/{ref}/predict`)."""

    input, output, effect_kind = PredictIn, PredictOut, "predict"
    _spec_keys = ("endpoint_id", "workspace", "fail_soft")

    def __init__(self, endpoint_id: str, *, workspace: str = "account", fail_soft: bool = False) -> None:
        super().__init__(fail_soft=fail_soft)
        self.endpoint_id = endpoint_id
        self.workspace = workspace

    def _extra_headers(self) -> dict[str, str]:
        ctx = current_context()
        if ctx is not None and ctx.caller_scope:
            return {}
        return {"X-Uthereal-Workspace": self.workspace}

    def _request(self, sc: ArtifactSidecar, x: PredictIn) -> tuple[str, dict[str, Any]]:
        return f"/predict/endpoints/{quote(self.endpoint_id, safe='')}/predict", x.model_dump(mode="json", exclude_none=True)


class SolveNode(_FoundryNode):
    """Decision inputs -> one run on a sealed Foundry Solve snapshot (`POST /solve/snapshots/{id}/runs`)."""

    input, output, effect_kind = SolveIn, SolveOut, "solve"
    _spec_keys = ("snapshot_id", "fail_soft")

    def __init__(self, snapshot_id: str, *, fail_soft: bool = False) -> None:
        super().__init__(fail_soft=fail_soft)
        self.snapshot_id = snapshot_id

    def _poll_path(self, data: dict[str, Any]) -> str | None:
        run_id = data.get("run_id") or data.get("id")
        return f"/solve/jobs/{quote(str(run_id), safe='')}" if run_id else None

    def _request(self, sc: ArtifactSidecar, x: SolveIn) -> tuple[str, dict[str, Any]]:
        return f"/solve/snapshots/{quote(self.snapshot_id, safe='')}/runs", x.model_dump(mode="json", exclude_none=True)


class OfficeNode(_FoundryNode):
    """Brief + verified citation/table/file handles -> Foundry Office deliverable (`POST /office/v1/deliverables`)."""

    input, output, effect_kind = OfficeIn, OfficeOut, "office"

    def _poll_path(self, data: dict[str, Any]) -> str | None:
        build_id = data.get("build_id")
        return f"/office/v1/deliverables/{quote(str(build_id), safe='')}" if build_id else None

    def _request(self, sc: ArtifactSidecar, x: OfficeIn) -> tuple[str, dict[str, Any]]:
        if unknown := sc.unknown_markers(x.brief) or [a for a in x.evidence or () if not sc.is_bound(a)]:
            raise ValueError(f"unknown citations {unknown}: cite only [C#] aliases / handles bound in this run")
        if x.evidence is None:
            bound = sc.resolve_markers(x.brief)
        else:
            bound = list({b.handle: b for b in map(sc.get, x.evidence)}.values())

        def resolve_table(t: TableArg) -> dict[str, Any]:
            ref = sc.table(t if isinstance(t, str) else t.handle)
            if not isinstance(t, str) and t != ref:
                raise ValueError(f"table {t.handle!r} differs from the one bound in this run")
            return ref.to_wire()

        def resolve_file(f: FileArg) -> dict[str, Any]:
            return sc.verify_file(f).to_wire()

        wire: dict[str, Any] = {
            "kind": x.kind,
            "brief": x.brief,
            "evidence": [b.to_wire() for b in bound],
            "tables": [*map(resolve_table, x.tables), *map(resolve_file, x.files)],
        }
        if x.title is not None:
            wire["title"] = x.title
        if x.max_cost_microusd is not None:
            wire["max_cost_microusd"] = x.max_cost_microusd
        return "/office/v1/deliverables", wire
