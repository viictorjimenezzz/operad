"""Studio state under one data dir: `WorkflowRegistry`, run JSON files, in-memory jobs and SSE event logs."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Any

from operad import WorkflowOutput, WorkflowRegistry, WorkflowSpec, cassette_context, from_spec, run_context
from operad.ir.spec import WorkflowBundle
from operad.platform.registry import _atomic_write, _check

FINISHED_MAX = 256  # finished runs' SSE logs and finished jobs kept in memory


def _retire(table: dict[str, Any], done: deque[str], key: str) -> None:
    """Mark `key` finished; drop the oldest finished entry of `table` beyond `FINISHED_MAX` (live ones stay)."""
    done.append(key)
    if len(done) > FINISHED_MAX:
        table.pop(done.popleft(), None)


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
        done = [json.loads(p.read_text(encoding="utf-8"))["summary"] for p in self.runs_dir.glob("*.json")]
        live = [dict(s) for s in list(self.live.values())]  # handlers run in a worker thread: snapshot
        return sorted([*live, *done], key=lambda s: s["started_at"], reverse=True)

    def run(self, run_id: str) -> dict[str, Any]:
        """Persisted `{summary, spec_digest, output}`; in-flight runs have `output: None` (KeyError if unknown)."""
        if (live := self.live.get(run_id)) is not None:
            return {"summary": dict(live), "spec_digest": live["digest"], "output": None}
        path = self._run_path(run_id)
        if not path.is_file():
            raise KeyError(run_id)
        return json.loads(path.read_text(encoding="utf-8"))

    def save(self, summary: dict[str, Any], out: WorkflowOutput | None) -> None:
        if out is not None:
            summary |= {
                "latency_ms": out.latency_ms,
                "cost_microusd": out.cost_microusd,
                "cached_input_tokens": out.cached_input_tokens,
                "citations": len(out.citations),
            }
        doc = {"summary": summary, "spec_digest": summary["digest"], "output": out and out.model_dump(mode="json")}
        _atomic_write(self._run_path(summary["run_id"]), json.dumps(doc))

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
    def _summary(run_id: str, digest: str, name: str, cap: int | None) -> dict[str, Any]:
        return {
            "run_id": run_id, "digest": digest, "name": name, "status": "running", "started_at": time.time(),
            "latency_ms": 0.0, "cost_microusd": 0, "cached_input_tokens": 0, "citations": 0,
            "budget_cap_microusd": cap, "error": None,
        }  # fmt: skip

    def start_run(self, digest: str, x: dict[str, Any], cap: int | None, cassette: dict[str, Any] | None) -> str:
        name, spec = self.find(digest)
        module = from_spec(spec)
        run_id = uuid.uuid4().hex
        summary = self.live[run_id] = self._summary(run_id, digest, name, cap)
        self._events[run_id], self._signal[run_id] = [], asyncio.Event()

        def observe(ev: dict[str, Any]) -> None:
            f = ev["frame"]
            self.emit(run_id, ev["type"], node_path=f.node_path, node_kind=f.node_kind, status=f.status,
                      latency_ms=f.latency_ms, cost_microusd=f.cost_microusd)  # fmt: skip

        async def execute() -> None:
            out = None
            try:
                tape = cassette_context(cassette["path"], cassette["mode"]) if cassette else contextlib.nullcontext()
                with tape:
                    async with run_context(run_id=run_id, max_cost_microusd=cap, observers=[observe]):
                        out = await module.invoke(x)
                summary["status"] = "ok"
            except BaseException as e:  # the run fails (or is cancelled), the server does not
                cancelled = isinstance(e, asyncio.CancelledError)
                summary["status"], summary["error"] = "cancelled" if cancelled else "error", f"{type(e).__name__}: {e}"
                if not isinstance(e, Exception):
                    raise
            finally:
                try:
                    self.save(summary, out)
                finally:
                    self.live.pop(run_id, None)
                    self.emit(run_id, "run_end", node_path="", node_kind=None, status=summary["status"],
                              latency_ms=summary["latency_ms"], cost_microusd=summary["cost_microusd"])  # fmt: skip
                    _retire(self._events, self._done_runs, run_id)

        self.spawn(execute())
        return run_id

    def spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # -- SSE fan-out --------------------------------------------------------------------------
    def emit(self, run_id: str, event: str, **data: Any) -> None:
        self._events[run_id].append({"event": event, "data": {"run_id": run_id, **data}})
        self._signal.pop(run_id).set()
        if event != "run_end":
            self._signal[run_id] = asyncio.Event()

    async def events(self, run_id: str) -> Any:
        """Replay this run's events, then follow live ones until `run_end`."""
        if run_id not in self._events:
            s = self.run(run_id)["summary"]
            yield {"event": "run_end", "data": {"run_id": run_id, "node_path": "", "node_kind": None, "status": s["status"],
                                                "latency_ms": s["latency_ms"], "cost_microusd": s["cost_microusd"]}}  # fmt: skip
            return
        i, log = 0, self._events[run_id]
        while True:
            signal = self._signal.get(run_id)  # None only once `run_end` is logged, which the drain returns on
            while i < len(log):
                i += 1
                yield log[i - 1]
                if log[i - 1]["event"] == "run_end":
                    return
            await signal.wait()  # type: ignore[union-attr]

    # -- jobs (repair / fit) ------------------------------------------------------------------
    def start_job(self, kind: str, work: Any) -> str:
        job_id = uuid.uuid4().hex
        job = self.jobs[job_id] = {"job_id": job_id, "kind": kind, "status": "running", "events": [], "result": None, "error": None}

        async def execute() -> None:
            try:
                job["result"] = jsonable(await work(job["events"].append))
                job["status"] = "ok"
            except Exception as e:  # noqa: BLE001 - the job fails, the server does not
                job["status"], job["error"] = "error", f"{type(e).__name__}: {e}"
            finally:
                _retire(self.jobs, self._done_jobs, job_id)

        self.spawn(execute())
        return job_id


def jsonable(x: Any) -> Any:
    """JSON-safe copy: pydantic models dumped, NaN/inf -> None (strict JSON responses reject them)."""
    text = json.dumps(x, default=lambda o: o.model_dump(mode="json") if hasattr(o, "model_dump") else str(o))
    return json.loads(text, parse_constant=lambda _: None)
