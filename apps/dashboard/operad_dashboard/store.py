"""Studio state under one data dir: `WorkflowRegistry`, run JSON files, erasure receipts, in-memory jobs and SSE logs."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import threading
import time
import uuid
import warnings
from collections import OrderedDict, deque
from datetime import UTC, datetime
from pathlib import Path
from collections.abc import Coroutine
from types import EllipsisType
from typing import Any

from operad import WorkflowOutput, WorkflowRegistry, WorkflowSpec, cassette_context, from_spec
from operad.core.operators import ApprovalGate
from operad.ir.spec import WorkflowBundle
from operad.ir.views import execution_envelope
from operad.platform.registry import _check
from operad.platform.service import ApiError, jsonable
from operad.runtime.context import BudgetMeter
from operad.utils.errors import ApprovalRejected, BuildError, WorkflowPaused, error_text
from operad.utils.files import atomic_write
from operad.utils.hashing import sha256_hex

FINISHED_MAX = 256  # finished runs' SSE logs and finished jobs kept in memory
SPECS_MAX = 512  # `workflows()` spec fields cached (by digest)
INDEX_MAX = 4096  # persisted run summaries cached (by run file)
DRAIN_S = 10.0  # shutdown: how long `drain` awaits the cancelled run / job tasks, then the pending OTLP exports
AUTO_EXPORT_ENV = "OPERAD_OTLP_AUTO_EXPORT"  # "1" (and an OTLP endpoint env var): each finished run's trace is pushed
Namespace = str | None | EllipsisType  # a registry namespace: a tenant's, the shared one (None), or every one (`...`)
_NODE_KEYS = ("node_path", "node_kind", "status", "latency_ms", "cost_microusd")  # `Module.stream` node event subset


TERMINAL = ("ok", "error", "cancelled", "rejected")


def _retire(done: deque[str], key: str, *tables: dict[str, Any]) -> None:
    """Mark `key` finished; drop the oldest finished entry of `tables` beyond `FINISHED_MAX` (live ones stay). A
    dropped signal is set: a follower of that (paused) log wakes up (`Store.follow`)."""
    done.append(key)
    if len(done) > FINISHED_MAX:
        old = done.popleft()
        for table in tables:
            if isinstance(gone := table.pop(old, None), asyncio.Event):
                gone.set()


def _end(s: dict[str, Any]) -> dict[str, Any]:
    """A run's terminal SSE event from its summary: `run_paused` (with `checkpoint`) while paused, else `run_end`."""
    data = {"run_id": s["run_id"], "node_path": "", "node_kind": None, "status": s["status"], "latency_ms": s["latency_ms"],
            "cost_microusd": s["cost_microusd"]}  # fmt: skip
    if s["status"] == "paused":
        return {"event": "run_paused", "data": data | {"checkpoint": s["checkpoint"]}}
    return {"event": "run_end", "data": data}


def _short(class_path: str) -> str:
    return class_path.rpartition(":")[2]


class _Lru(OrderedDict[Any, Any]):
    """A thread-safe mapping of at most `cap` entries: `get` and assignment mark a key recent, the least recent drops."""

    def __init__(self, cap: int) -> None:
        super().__init__()
        self.cap, self._lock = cap, threading.Lock()

    def get(self, key: Any, default: Any = None) -> Any:
        with self._lock:
            if key in self:
                self.move_to_end(key)
            return super().get(key, default)

    def __setitem__(self, key: Any, value: Any) -> None:
        with self._lock:
            super().__setitem__(key, value)
            self.move_to_end(key)
            if len(self) > self.cap:
                self.popitem(last=False)


def default_name(spec: WorkflowSpec) -> str:
    """A bundle's registry name when none is given: its root class name (generics stripped); a `PlannedWorkflow` root
    (every `from_intent` plan shares that class) is `planned_<first 12 hex of its spec digest>`."""
    root = spec.root.partition("[")[0]
    return f"planned_{spec.spec_digest[:12]}" if root == "operad.ir.intent:PlannedWorkflow" else root.rpartition(":")[2]


def name_ok(name: Any) -> bool:
    """A registry-safe workflow name (`[\\w.-]+`, no `..`, not ".")."""
    try:
        return isinstance(name, str) and name != "." and bool(_check("name", name))
    except ValueError:
        return False


def max_runs() -> int | None:
    """`OPERAD_MAX_RUNS`: unset is no cap; anything but an integer >= 1 warns and is no cap."""
    if not (raw := os.environ.get("OPERAD_MAX_RUNS")):
        return None
    if raw.strip().isdigit() and int(raw) >= 1:
        return int(raw)
    warnings.warn(f"OPERAD_MAX_RUNS={raw!r} is not an integer >= 1: finished runs are kept", stacklevel=2)
    return None


class Store:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.max_runs = max_runs()  # read once
        self.registry = WorkflowRegistry(self.root / "registry")
        self.runs_dir = self.root / "runs"
        self.tenants_dir = self.root / "tenants"
        self.erasures_dir = self.root / "erasures"
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.registry.root.mkdir(parents=True, exist_ok=True)
        self.tenants_dir.mkdir(exist_ok=True)
        self.erasures_dir.mkdir(exist_ok=True)
        self.jobs: dict[str, dict[str, Any]] = {}
        self.live: dict[str, dict[str, Any]] = {}  # in-flight run summaries
        self._index = _Lru(INDEX_MAX)  # file stem -> (mtime_ns, persisted run summary)
        self._specs = _Lru(SPECS_MAX)  # digest -> its `workflows()` spec fields (a digest never changes)
        self._events: dict[str, list[dict[str, Any]]] = {}  # run/job id -> `{seq, event, data}` log (seq from 1)
        self._signal: dict[str, asyncio.Event] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._exports: set[asyncio.Task[Any]] = set()  # auto OTLP pushes (`_export`), drained after the run tasks
        self._done_runs: deque[str] = deque()
        self._done_jobs: deque[str] = deque()

    def ready(self) -> bool:
        """The registry and runs dirs exist and are writable (`GET /readyz`)."""
        return all(p.is_dir() and os.access(p, os.W_OK | os.X_OK) for p in (self.registry.root, self.runs_dir))

    # -- workflows ----------------------------------------------------------------------------
    def namespace(self, tenant: str | None) -> WorkflowRegistry:
        """The registry `tenant` publishes to: `registry/` when None (the shared namespace), else
        `tenants/<sha256(tenant)>/` (one path-safe, case-exact segment per tenant)."""
        return self.registry if tenant is None else WorkflowRegistry(self.tenants_dir / sha256_hex(tenant))

    def _visible(self, tenant: Namespace) -> list[WorkflowRegistry]:
        """The namespaces `tenant` sees: its own, then the shared one (None: the shared one alone); `...`: every one."""
        if tenant is ...:
            return [self.registry, *(WorkflowRegistry(p) for p in sorted(self.tenants_dir.iterdir()))]
        return [self.namespace(tenant), self.registry] if tenant else [self.registry]

    def workflows(self, tenant: Namespace = ...) -> list[dict[str, Any]]:
        """The `WorkflowInfo` rows of the namespaces `tenant` sees (`_visible`; default: every one)."""
        out = []
        for folder in (f for r in self._visible(tenant) for f in sorted(p for p in r.root.glob("*") if p.is_dir())):
            aliases = {p.name[1:]: p.read_text(encoding="utf-8").strip() for p in folder.glob("@*")}
            for digest in WorkflowRegistry(folder.parent).versions(folder.name):
                path = folder / f"{digest}.json"
                if (info := self._specs.get(digest)) is None:
                    spec = WorkflowBundle.load(path).spec
                    try:
                        envelope = execution_envelope(spec)
                    except Exception:  # noqa: BLE001 - a spec the envelope cannot bound never fails the listing
                        envelope = None
                    info = self._specs[digest] = {"root": _short(spec.root), "nodes": len(spec.nodes), "envelope": envelope}
                out.append({
                    "name": folder.name,
                    "digest": digest,
                    "aliases": {a: d for a, d in aliases.items() if d == digest},
                    **info,
                    "created_at": path.stat().st_mtime,
                })  # fmt: skip
        return out

    def find(self, digest: str, tenant: Namespace = ...) -> tuple[WorkflowRegistry, str, WorkflowSpec]:
        """(namespace, name, spec) of a digest published where `tenant` sees (`_visible`; default: anywhere). KeyError
        if unknown there, ValueError if not a digest."""
        _check("digest", digest)
        for path in (p for r in self._visible(tenant) for p in r.root.glob(f"*/{digest}.json")):
            return WorkflowRegistry(path.parent.parent), path.parent.name, WorkflowBundle.load(path).spec
        raise KeyError(digest)

    # -- runs ---------------------------------------------------------------------------------
    def _run_path(self, run_id: str) -> Path:
        """ValueError unless `run_id` is one safe file-name segment (no separators, ".", "..")."""
        if not name_ok(run_id):
            raise ValueError(f"invalid run_id {run_id!r}")
        return self.runs_dir / f"{run_id}.json"

    def _saved(self) -> dict[str, tuple[int, dict[str, Any]]]:
        """File stem -> (mtime_ns, summary) of every run file. A file is re-parsed only when its mtime changed or its
        summary left the `INDEX_MAX` most recently used ones; one evicted meanwhile (or unreadable) is skipped."""
        saved = {}
        for path in self.runs_dir.glob("*.json"):
            try:
                mtime = path.stat().st_mtime_ns
                if (cached := self._index.get(path.stem)) is None or cached[0] < mtime:
                    cached = (mtime, json.loads(path.read_text(encoding="utf-8"))["summary"])
                    if self._index.get(path.stem, (mtime,))[0] <= mtime:  # else a racing `save` indexed a newer write
                        self._index[path.stem] = cached
            except (OSError, ValueError, KeyError, TypeError):
                continue
            saved[path.stem] = cached
        return saved

    def runs(self) -> list[dict[str, Any]]:
        """Live + persisted summaries (copies), newest first (`_saved`)."""
        saved = {k: s for k, (_, s) in self._saved().items()}
        live = {k: dict(s) for k, s in list(self.live.items())}  # handlers run in a worker thread: snapshot
        done = [dict(s) for k, s in saved.items() if k not in live]  # saved, not yet retired from `live`
        return sorted([*live.values(), *done], key=lambda s: s["started_at"], reverse=True)

    def run(self, run_id: str) -> dict[str, Any]:
        """Persisted `{summary, spec_digest, output, input}` (`input`: the raw request input of a Studio run, None
        when ingested; `output`: a paused, `error` or `rejected` run's is the run so far, `response` None); in-flight
        and `cancelled` runs have `output: None` (KeyError if unknown)."""
        if (live := self.live.get(run_id)) is not None:
            return {"summary": dict(live), "spec_digest": live["digest"], "output": None}
        try:
            text = self._run_path(run_id).read_text(encoding="utf-8")
        except (ValueError, FileNotFoundError, IsADirectoryError):  # an unsafe id, no run file, or one evicted meanwhile
            raise KeyError(run_id) from None
        return json.loads(text)

    def save(self, summary: dict[str, Any], out: WorkflowOutput | None, x: dict[str, Any] | None = None) -> None:
        if out is not None:
            summary |= {
                "latency_ms": out.latency_ms,
                "cost_microusd": out.cost_microusd,
                "cached_input_tokens": out.cached_input_tokens,
                "citations": len(out.citations),
                "replayed_cost_microusd": out.trace.replayed_cost_microusd,  # the part of `cost_microusd` served at $0
            }
        doc = {"summary": summary, "spec_digest": summary["digest"], "output": out and out.model_dump(mode="json"), "input": x}
        path = self._run_path(summary["run_id"])
        atomic_write(path, json.dumps(doc))
        try:  # the run is saved: indexing and `max_runs` retention never fail it
            self._index[path.stem] = (path.stat().st_mtime_ns, dict(summary))
            if summary["status"] in TERMINAL and self.max_runs:  # oldest finished first; the run just saved stays
                done = sorted((m, k) for k, (m, s) in self._saved().items() if k != path.stem and s.get("status") in TERMINAL)
                for _, stem in done[: max(0, len(done) + 1 - self.max_runs)]:
                    (self.runs_dir / f"{stem}.json").unlink(missing_ok=True)
                    (self.runs_dir / f"{stem}.jsonl").unlink(missing_ok=True)
                    self._index.pop(stem, None)
        except Exception as e:  # noqa: BLE001
            warnings.warn(f"run {summary['run_id']} saved; indexing / retention failed: {error_text(e)}", stacklevel=2)

    def publish(self, name: str, spec: WorkflowSpec, alias: str = "draft", tenant: str | None = None) -> str:
        """Publish to `tenant`'s namespace; an empty `spec_digest` is computed, a forged one is a ValueError."""
        spec.spec_digest = spec.spec_digest or spec.compute_digest()
        return self.namespace(tenant).publish(name, spec, alias=alias)

    def import_bundle(self, bundle: WorkflowBundle, name: str | None = None, tenant: str | None = None) -> tuple[str, str]:
        """Publish a bundle as `draft` in `tenant`'s namespace -> (name, digest). Without `name`: its registry-safe
        metadata name, else `default_name`, and a name that already holds other workflows there is a FileExistsError.
        ValueError: an unsafe `name`, schema_drift (tampered/missing digest), untrusted or unloadable imports."""
        try:
            if not bundle.spec.spec_digest:
                raise BuildError("schema_drift", "bundle has no spec_digest")
            from_spec(bundle.spec)
        except (BuildError, KeyError, ValueError, ImportError, AttributeError) as e:
            raise ValueError(error_text(e)) from e
        if name is None:
            suggested = bundle.metadata.get("name")
            name, registry = suggested if name_ok(suggested) else default_name(bundle.spec), self.namespace(tenant)
            if (registry.root / name).is_dir() and bundle.spec.spec_digest not in registry.versions(name):
                raise FileExistsError(f"workflow {name!r} already exists: import with an explicit ?name=")
        elif not name_ok(name):
            raise ValueError(f"invalid name {name!r}")
        return name, self.publish(name, bundle.spec, tenant=tenant)

    def ingest(self, spec: WorkflowSpec, output: dict[str, Any], name: str | None = None) -> str:
        out = WorkflowOutput.model_validate(output)
        self._run_path(out.run_id)  # an unsafe run_id is a ValueError before anything is published
        name = name or _short(spec.root)
        self.publish(name, spec, alias="ingested")
        first = min((f.started_at for f in out.trace.frames), default=time.time())
        status = "error" if any(f.status == "error" for f in out.trace.frames) else "ok"
        summary = self._summary(out.run_id, spec.spec_digest, name, None) | {"status": status, "started_at": first}
        self.save(summary, out)
        return out.run_id

    @staticmethod
    def _summary(run_id: str, digest: str, name: str, cap: int | None, tenant: str | None = None) -> dict[str, Any]:
        return {
            "run_id": run_id, "digest": digest, "name": name, "status": "running", "started_at": time.time(),
            "latency_ms": 0.0, "cost_microusd": 0, "cached_input_tokens": 0, "citations": 0,
            "budget_cap_microusd": cap, "error": None, "tenant": tenant,
        }  # fmt: skip

    async def new_run(
        self, digest: str, x: dict[str, Any], cap: int | None, cassette: dict[str, Any] | None, tenant: str | None,
        run_id: str | None = None, *, namespace: Namespace = ..., **context: Any,
    ) -> tuple[str, Coroutine[Any, Any, tuple[dict[str, Any], WorkflowOutput | None, BaseException | None]]]:
        """(run_id, execute): awaiting (or `spawn`ing) `execute` runs and persists the run -> (summary, output, error).
        `digest` must be published where `namespace` sees (`_visible`; default: anywhere), else a KeyError.
        An `x` the workflow input rejects, or an `approvals` override its gate rejects, is a ValidationError here,
        before any run exists. `context`: further `run_context` kwargs (caller_scope, caller, traceparent, tracestate,
        approvals; the summary keeps caller_scope, caller and approvals). A workflow with an `ApprovalGate` always records to
        `runs/<run_id>.jsonl` (`record_missing`), so a pause can resume at $0: a user `cassette` only seeds it (never
        written; its misses run live). `run_id`: resume that paused run (same id and cassette, the cap less its
        earlier live spend; its SSE log continues after `run_paused`; no longer paused: ApiError 409). The run ends
        `paused` (`checkpoint` set), `rejected` (not an error), `ok`, `error` or `cancelled`. The blocking loads
        (registry scan, spec JSON, `from_spec`, validation) run in a worker thread; the run's state stays on the loop."""

        def load() -> tuple[str, Any, Any, dict[str, ApprovalGate]]:
            _, name, spec = self.find(digest, namespace)
            module = from_spec(spec)
            model = module.input.model_validate(x)
            gates = {p: m for p, m in module.named_modules() if isinstance(m, ApprovalGate)}
            for path, d in context.get("approvals", {}).items():
                gates[path].check_override(d.get("override") or {})
            return name, module, model, gates

        name, module, model, gates = await asyncio.to_thread(load)
        paused = self.run(run_id)["summary"] if run_id else None
        if paused and paused["status"] != "paused":  # resumed (or finished) by a concurrent request meanwhile
            raise ApiError(409, f"run is {paused['status']}, not paused", {"run_id": run_id})
        run_id = run_id or uuid.uuid4().hex
        if gates:
            private = self.runs_dir / f"{run_id}.jsonl"
            if cassette and not private.exists() and Path(cassette["path"]).is_file():
                shutil.copyfile(cassette["path"], private)
            cassette = {"path": str(private), "mode": "record_missing"}
        keep = {k: context.get(k) for k in ("caller_scope", "caller")} | {"approvals": context.get("approvals") or {}}
        summary = self.live[run_id] = self._summary(run_id, digest, name, cap, tenant) | {"cassette": cassette, "checkpoint": None, **keep}
        spent = paused.get("spent_microusd", 0) if paused else 0  # live spend of the run's earlier segments
        if run_id not in self._events:  # a paused log evicted (or lost to a restart): seeded with its `run_paused`
            self._events[run_id], self._signal[run_id] = [{"seq": paused["last_seq"], **_end(paused)}] if paused else [], asyncio.Event()
        elif run_id in self._done_runs:  # live again: never evicted mid-run
            self._done_runs.remove(run_id)

        async def execute() -> tuple[dict[str, Any], WorkflowOutput | None, BaseException | None]:
            out, error, budget = None, None, BudgetMeter(None if cap is None else max(cap - spent, 0))
            try:
                if paused:
                    self.emit(run_id, "run_resumed", node_path=paused["checkpoint"]["node_path"], node_kind=None, status="running")
                tape = cassette_context(cassette["path"], cassette["mode"]) if cassette else contextlib.nullcontext()
                with tape:
                    async for ev in module.stream(model, run_id=run_id, budget=budget, tenant=tenant, **context):
                        if ev["type"] in ("run_end", "run_paused"):
                            out, summary["checkpoint"] = ev["output"], ev.get("checkpoint")
                        else:
                            self.emit(run_id, ev["type"], **{k: ev[k] for k in _NODE_KEYS})
                summary["status"] = "paused" if summary["checkpoint"] else "ok"
            except BaseException as e:  # the run fails (or is cancelled), the server does not: only a cancel propagates
                summary["status"] = ("cancelled" if isinstance(e, asyncio.CancelledError) else
                                     "rejected" if isinstance(e, ApprovalRejected) else "error")  # fmt: skip
                summary["error"] = error_text(e)  # cost: earlier segments (replayed as the prefix) + this segment's live spend
                summary["cost_microusd"], summary["replayed_cost_microusd"] = spent + budget.spent_microusd, spent
                if isinstance(e, asyncio.CancelledError):
                    raise
                error = None if summary["status"] == "rejected" else e
            finally:
                summary["spent_microusd"] = spent + budget.spent_microusd
                summary["last_seq"] = self._events[run_id][-1]["seq"] + 1 if self._events[run_id] else 1  # its terminal event
                try:
                    self.save(summary, out, x)
                finally:
                    self.live.pop(run_id, None)
                    end = _end(summary)
                    self._push(run_id, end["event"], end["data"], end=summary["status"] != "paused")
                    _retire(self._done_runs, run_id, self._events, self._signal)  # a resume re-seeds a paused log
                    self._export(summary, out)
            return summary, out, error

        return run_id, execute()

    def spawn(self, coro: Any, *, name: str | None = None) -> asyncio.Task[Any]:
        """A tracked task. A run's task is named its `run_id` from creation: `erase` cancels it even before it starts."""
        task = asyncio.create_task(coro, name=name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _export(self, summary: dict[str, Any], out: WorkflowOutput | None) -> None:
        """`AUTO_EXPORT_ENV`: push a finished run's trace (`export_otlp`, never raises) in a tracked background task. Only
        a run with an output has a trace: `ok`, `error` and `rejected` ones (the partial `run_end` output; a `cancelled`
        run has none, as `/otel`)."""
        endpoint = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT") or os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
        if out is not None and summary["status"] in TERMINAL and endpoint and os.environ.get(AUTO_EXPORT_ENV) == "1":
            task = asyncio.create_task(out.trace.export_otlp())
            self._exports.add(task)
            task.add_done_callback(self._exports.discard)

    async def drain(self, timeout: float = DRAIN_S) -> None:
        """Shutdown: cancel every spawned run / job task and await them, then the pending OTLP exports (at most `timeout`
        s in all; exports left then are cancelled). A run still live then (cancelled before it started, or past the
        timeout) is persisted `cancelled`: its run id never 404s later."""
        start = time.monotonic()
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.wait(list(self._tasks), timeout=timeout)
        if self._exports:
            for task in (await asyncio.wait(list(self._exports), timeout=max(0.0, timeout - time.monotonic() + start)))[1]:
                task.cancel()
        for run_id in list(self.live):
            try:  # one failed save never skips the others
                self.save(self.live.pop(run_id) | {"status": "cancelled", "error": "server shutdown"}, None)
            except Exception as e:  # noqa: BLE001
                warnings.warn(f"run {run_id} not persisted at shutdown: {error_text(e)}", stacklevel=2)

    # -- erasure ------------------------------------------------------------------------------
    async def erase(self, tenant: str) -> dict[str, Any]:
        """Erase `tenant`: cancel its live run tasks (awaited, <= `DRAIN_S`), delete its runs (files, per-run cassettes,
        index entries, SSE logs) and its registry namespace (never the shared one or another tenant's) -> the receipt,
        persisted as `erasures/<erasure_id>.json` (counts only). A run that starts concurrently is not fenced."""
        if tasks := [t for t in self._tasks if self.live.get(t.get_name(), {}).get("tenant") == tenant]:
            for task in tasks:
                task.cancel()
            await asyncio.wait(tasks, timeout=DRAIN_S)
        summaries = {k: s for k, (_, s) in self._saved().items()} | dict(self.live)  # a live one not yet started too
        runs = {k for k, s in summaries.items() if s.get("tenant") == tenant}
        for run_id in runs:
            self.live.pop(run_id, None)
            self._index.pop(run_id, None)
            self._events.pop(run_id, None)
            if (signal := self._signal.pop(run_id, None)) is not None:
                signal.set()  # a follower of its (paused) log ends
            for path in (self.runs_dir / f"{run_id}.json", self.runs_dir / f"{run_id}.jsonl"):
                path.unlink(missing_ok=True)
        namespace = self.tenants_dir / sha256_hex(tenant)  # `self.namespace(tenant).root`, never the shared `registry/`
        workflows = len(list(namespace.glob("*/*.json")))
        shutil.rmtree(namespace, ignore_errors=True)
        receipt = {"erasure_id": uuid.uuid4().hex, "tenant": tenant, "status": "completed", "deleted_runs": len(runs),
                   "deleted_workflows": workflows, "completed_at": datetime.now(UTC).isoformat()}  # fmt: skip
        atomic_write(self.erasures_dir / f"{receipt['erasure_id']}.json", json.dumps(receipt))
        return receipt

    def erasure(self, erasure_id: str) -> dict[str, Any]:
        """An erasure receipt (KeyError if unknown or not a safe id)."""
        if not name_ok(erasure_id) or not (path := self.erasures_dir / f"{erasure_id}.json").is_file():
            raise KeyError(erasure_id)
        return json.loads(path.read_text(encoding="utf-8"))

    # -- SSE fan-out (runs and jobs: `{seq, event, data}` logs keyed by run/job id) ----------
    def _push(self, key: str, event: str, data: dict[str, Any], end: bool = False) -> None:
        log = self._events[key]
        log.append({"seq": (log[-1]["seq"] if log else 0) + 1, "event": event, "data": data})
        self._signal.pop(key).set()
        if not end:
            self._signal[key] = asyncio.Event()

    def emit(self, run_id: str, event: str, **data: Any) -> None:
        self._push(run_id, event, {"run_id": run_id, **data}, end=event == "run_end")

    async def follow(self, key: str, after: int = 0) -> Any:
        """Replay a live/recent log from `seq > after`, then follow it until its terminal event (`run_end` / `job_end`)
        or its eviction (a paused log already re-seeded by a resume is followed on). A resumed run's log may start
        after seq 1 (seeded with its `run_paused`)."""
        i = max(after, 0)
        while True:
            signal, log = self._signal.get(key), self._events.get(key, [])  # no signal: terminal event logged, or evicted
            for ev in log[max(i + 1 - log[0]["seq"], 0) if log else 0 :]:
                i = ev["seq"]
                yield ev
            if signal is None:
                return
            await signal.wait()

    async def events(self, run_id: str, after: int = 0) -> Any:
        """Replay this run's events with `seq > after`, then follow live ones until `run_end` (a paused run's log stays
        open: `run_paused`, then its resume). A retired (or ingested) run's log is gone: its terminal event rebuilt
        from the summary, numbered its `last_seq` (1 when ingested), only if `after` precedes it."""
        if run_id not in self._events:
            s = self.run(run_id)["summary"]
            if after < (seq := s.get("last_seq", 1)):
                yield {"seq": seq, **_end(s)}
            return
        async for ev in self.follow(run_id, after):
            yield ev

    # -- jobs (repair / fit) ------------------------------------------------------------------
    def start_job(self, kind: str, work: Any) -> str:
        job_id = uuid.uuid4().hex
        job = self.jobs[job_id] = {"job_id": job_id, "kind": kind, "status": "running", "result": None, "error": None}
        self._events[job_id], self._signal[job_id] = [], asyncio.Event()

        def emit(ev: dict[str, Any]) -> None:  # the job's one log: SSE (`GET /api/jobs/{id}/events`) and `job()`
            self._push(job_id, str(ev.get("event", "event")), {"job_id": job_id, **ev})

        async def execute() -> None:
            try:
                job["result"] = jsonable(await work(emit))
                job["status"] = "ok"
            except WorkflowPaused as e:  # a gated workflow (the routes reject them up front)
                job["status"], job["error"] = "error", f"workflow paused at {e.node_path}: gated workflows cannot be fit/repaired"
            except Exception as e:  # noqa: BLE001 - the job fails, the server does not
                job["status"], job["error"] = "error", error_text(e)
            finally:
                self._push(job_id, "job_end", {"job_id": job_id, "status": job["status"], "error": job["error"]}, end=True)
                _retire(self._done_jobs, job_id, self.jobs, self._events)

        self.spawn(execute())
        return job_id

    def job(self, job_id: str) -> dict[str, Any]:
        """The job with `events`: its log's payloads before `job_end` (KeyError if unknown or retired)."""
        return {**self.jobs[job_id], "events": [e["data"] for e in self._events.get(job_id, ()) if e["event"] != "job_end"]}

