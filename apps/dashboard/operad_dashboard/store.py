"""Studio state under one data dir: `WorkflowRegistry`, run JSON files, in-memory jobs and SSE event logs."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
import uuid
from collections import deque
from pathlib import Path
from collections.abc import Coroutine
from typing import Any

from operad import WorkflowOutput, WorkflowRegistry, WorkflowSpec, cassette_context, from_spec
from operad.ir.spec import WorkflowBundle
from operad.platform.registry import _check
from operad.runtime.context import BudgetMeter
from operad.utils.errors import error_text
from operad.utils.files import atomic_write

FINISHED_MAX = 256  # finished runs' SSE logs and finished jobs kept in memory
_NODE_KEYS = ("node_path", "node_kind", "status", "latency_ms", "cost_microusd")  # `Module.stream` node event subset


def _retire(done: deque[str], key: str, *tables: dict[str, Any]) -> None:
    """Mark `key` finished; drop the oldest finished entry of `tables` beyond `FINISHED_MAX` (live ones stay)."""
    done.append(key)
    if len(done) > FINISHED_MAX:
        old = done.popleft()
        for table in tables:
            table.pop(old, None)


def _short(class_path: str) -> str:
    return class_path.rpartition(":")[2]


class Store:
    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.registry = WorkflowRegistry(self.root / "registry")
        self.runs_dir = self.root / "runs"
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.registry.root.mkdir(parents=True, exist_ok=True)
        self.jobs: dict[str, dict[str, Any]] = {}
        self.live: dict[str, dict[str, Any]] = {}  # in-flight run summaries
        self._index: dict[str, tuple[int, dict[str, Any]]] = {}  # file stem -> (mtime_ns, persisted run summary)
        self._events: dict[str, list[dict[str, Any]]] = {}
        self._signal: dict[str, asyncio.Event] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._done_runs: deque[str] = deque()
        self._done_jobs: deque[str] = deque()

    # -- workflows ----------------------------------------------------------------------------
    def workflows(self) -> list[dict[str, Any]]:
        out = []
        for folder in sorted(p for p in self.registry.root.iterdir() if p.is_dir()):
            aliases = {p.name[1:]: p.read_text(encoding="utf-8").strip() for p in folder.glob("@*")}
            for digest in self.registry.versions(folder.name):
                path = folder / f"{digest}.json"
                spec = WorkflowBundle.load(path).spec
                out.append({
                    "name": folder.name,
                    "digest": digest,
                    "aliases": {a: d for a, d in aliases.items() if d == digest},
                    "root": _short(spec.root),
                    "nodes": len(spec.nodes),
                    "created_at": path.stat().st_mtime,
                })  # fmt: skip
        return out

    def find(self, digest: str) -> tuple[str, WorkflowSpec]:
        """(name, spec) of a published digest (KeyError if unknown, ValueError if not a digest)."""
        _check("digest", digest)
        for folder in self.registry.root.iterdir():
            if (path := folder / f"{digest}.json").is_file():
                return folder.name, WorkflowBundle.load(path).spec
        raise KeyError(digest)

    # -- runs ---------------------------------------------------------------------------------
    def _run_path(self, run_id: str) -> Path:
        return self.runs_dir / f"{Path(run_id).name}.json"

    def runs(self) -> list[dict[str, Any]]:
        """Live + persisted summaries (copies), newest first. A run file is re-parsed only when its mtime changed."""
        mtimes = {p.stem: p.stat().st_mtime_ns for p in self.runs_dir.glob("*.json")}
        for gone in self._index.keys() - mtimes.keys():
            self._index.pop(gone, None)
        for stem, mtime in mtimes.items():
            if (cached := self._index.get(stem)) is None or cached[0] < mtime:
                summary = json.loads(self._run_path(stem).read_text(encoding="utf-8"))["summary"]
                if self._index.get(stem, (mtime,))[0] <= mtime:  # else a racing `save` indexed a newer write
                    self._index[stem] = (mtime, summary)
        live = {k: dict(s) for k, s in list(self.live.items())}  # handlers run in a worker thread: snapshot
        done = [dict(s) for k, (_, s) in list(self._index.items()) if k not in live]  # saved, not yet retired from `live`
        return sorted([*live.values(), *done], key=lambda s: s["started_at"], reverse=True)

    def run(self, run_id: str) -> dict[str, Any]:
        """Persisted `{summary, spec_digest, output, input}` (`input`: the raw request input of a Studio run, None
        when ingested); in-flight runs have `output: None` (KeyError if unknown)."""
        if (live := self.live.get(run_id)) is not None:
            return {"summary": dict(live), "spec_digest": live["digest"], "output": None}
        path = self._run_path(run_id)
        if not path.is_file():
            raise KeyError(run_id)
        return json.loads(path.read_text(encoding="utf-8"))

    def save(self, summary: dict[str, Any], out: WorkflowOutput | None, x: dict[str, Any] | None = None) -> None:
        if out is not None:
            summary |= {
                "latency_ms": out.latency_ms,
                "cost_microusd": out.cost_microusd,
                "cached_input_tokens": out.cached_input_tokens,
                "citations": len(out.citations),
            }
        doc = {"summary": summary, "spec_digest": summary["digest"], "output": out and out.model_dump(mode="json"), "input": x}
        path = self._run_path(summary["run_id"])
        atomic_write(path, json.dumps(doc))
        self._index[path.stem] = (path.stat().st_mtime_ns, dict(summary))

    def publish(self, name: str, spec: WorkflowSpec, alias: str = "draft") -> str:
        """Registry publish; an empty `spec_digest` is computed, a forged one is a ValueError."""
        spec.spec_digest = spec.spec_digest or spec.compute_digest()
        return self.registry.publish(name, spec, alias=alias)

    def ingest(self, spec: WorkflowSpec, output: dict[str, Any], name: str | None = None) -> str:
        out = WorkflowOutput.model_validate(output)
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

    def new_run(
        self, digest: str, x: dict[str, Any], cap: int | None, cassette: dict[str, Any] | None, tenant: str | None
    ) -> tuple[str, Coroutine[Any, Any, tuple[dict[str, Any], WorkflowOutput | None, Exception | None]]]:
        """(run_id, execute): awaiting (or `spawn`ing) `execute` runs and persists the run -> (summary, output, error).
        An `x` the workflow input rejects is a ValidationError here, before any run exists."""
        name, spec = self.find(digest)
        module = from_spec(spec)
        model = module.input.model_validate(x)
        run_id = uuid.uuid4().hex
        summary = self.live[run_id] = self._summary(run_id, digest, name, cap, tenant)
        self._events[run_id], self._signal[run_id] = [], asyncio.Event()

        async def execute() -> tuple[dict[str, Any], WorkflowOutput | None, Exception | None]:
            out, error, budget = None, None, BudgetMeter(cap)
            try:
                tape = cassette_context(cassette["path"], cassette["mode"]) if cassette else contextlib.nullcontext()
                with tape:
                    async for ev in module.stream(model, run_id=run_id, budget=budget, tenant=tenant):
                        if ev["type"] == "run_end":
                            out = ev["output"]
                        else:
                            self.emit(run_id, ev["type"], **{k: ev[k] for k in _NODE_KEYS})
                summary["status"] = "ok"
            except BaseException as e:  # the run fails (or is cancelled), the server does not
                cancelled = isinstance(e, asyncio.CancelledError)
                summary["status"], summary["error"] = "cancelled" if cancelled else "error", error_text(e)
                summary["cost_microusd"] = budget.spent_microusd  # spent before the failure
                if not isinstance(e, Exception):
                    raise
                error = e
            finally:
                try:
                    self.save(summary, out, x)
                finally:
                    self.live.pop(run_id, None)
                    self.emit(run_id, "run_end", node_path="", node_kind=None, status=summary["status"],
                              latency_ms=summary["latency_ms"], cost_microusd=summary["cost_microusd"])  # fmt: skip
                    _retire(self._done_runs, run_id, self._events)
            return summary, out, error

        return run_id, execute()

    def spawn(self, coro: Any) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # -- SSE fan-out (runs and jobs: `{event, data}` logs keyed by run/job id) ----------------
    def _push(self, key: str, event: str, data: dict[str, Any], end: bool = False) -> None:
        self._events[key].append({"event": event, "data": data})
        self._signal.pop(key).set()
        if not end:
            self._signal[key] = asyncio.Event()

    def emit(self, run_id: str, event: str, **data: Any) -> None:
        self._push(run_id, event, {"run_id": run_id, **data}, end=event == "run_end")

    async def follow(self, key: str) -> Any:
        """Replay a live/recent log, then follow it until its terminal event (`run_end` / `job_end`)."""
        i, log = 0, self._events[key]
        while True:
            signal = self._signal.get(key)  # None only once the terminal event is logged
            while i < len(log):
                i += 1
                yield log[i - 1]
            if signal is None:
                return
            await signal.wait()

    async def events(self, run_id: str) -> Any:
        """Replay this run's events, then follow live ones until `run_end`."""
        if run_id not in self._events:
            s = self.run(run_id)["summary"]
            yield {"event": "run_end", "data": {"run_id": run_id, "node_path": "", "node_kind": None, "status": s["status"],
                                                "latency_ms": s["latency_ms"], "cost_microusd": s["cost_microusd"]}}  # fmt: skip
            return
        async for ev in self.follow(run_id):
            yield ev

    # -- jobs (repair / fit) ------------------------------------------------------------------
    def start_job(self, kind: str, work: Any) -> str:
        job_id = uuid.uuid4().hex
        job = self.jobs[job_id] = {"job_id": job_id, "kind": kind, "status": "running", "events": [], "result": None, "error": None}
        self._events[job_id], self._signal[job_id] = [], asyncio.Event()

        def emit(ev: dict[str, Any]) -> None:  # polled log + SSE (`GET /api/jobs/{id}/events`)
            job["events"].append(ev)
            self._push(job_id, str(ev.get("event", "event")), {"job_id": job_id, **ev})

        async def execute() -> None:
            try:
                job["result"] = jsonable(await work(emit))
                job["status"] = "ok"
            except Exception as e:  # noqa: BLE001 - the job fails, the server does not
                job["status"], job["error"] = "error", error_text(e)
            finally:
                self._push(job_id, "job_end", {"job_id": job_id, "status": job["status"], "error": job["error"]}, end=True)
                _retire(self._done_jobs, job_id, self.jobs, self._events)

        self.spawn(execute())
        return job_id


def jsonable(x: Any) -> Any:
    """JSON-safe copy: pydantic models dumped, NaN/inf -> None (strict JSON responses reject them)."""
    text = json.dumps(x, default=lambda o: o.model_dump(mode="json") if hasattr(o, "model_dump") else str(o))
    return json.loads(text, parse_constant=lambda _: None)
