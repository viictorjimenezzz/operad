# Brief — `orch-engine` Wave 22 (Knowledge Concurrency/Slot Knee & Non-Starving Hedge Speedup, CLI Cold-Start Optimization, & `uthereal-src` Drop-In Integration Spec)

**Base:** trunk `feature/foundry-workflows-trunk` (Wave 21 merged — **530/530 tests green**, Engine `8,077 LOC`, `import operad` `2.3 ms`, `operad check` + `WorkflowClient.export_otlp` + real Wave 5 Studio verified with 0 errors!). Fast-forward `feature/workflows-engine` from trunk before starting.

## Ownership Boundary (Strict — Zero Merge Conflicts)
- **You own:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`, `.conductor/foundry-workflows/11-UTHEREAL-SRC-INTEGRATION-SPEC.md`.
- **Do NOT touch:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/` (owned by `orch-optim` Wave 6).

## Discipline & Resource Rules
- Keep Engine LOC **`<= 8,080`** (no line-packing!) and `import operad` **`<= 5 ms` cumulative** (`fastapi` and `httpx` NOT loaded by `import operad`).
- Keep code DRY, first-principles, zero backwards-compatibility shims, zero legacy leftovers.
- Always use `uv run --no-sync`. Never rebuild deps, Rust, Docker, or `node_modules`.
- Never restart shared `live_bridge` (`:18443` / `:18500`).
- Clean up throwaway scripts by explicit literal file path only (never `rm -rf $VAR/...`).

---

## Track A — Knowledge Concurrency Knee & Non-Starving Hedge Speed Breakthrough (`operad/runtime/slots.py`, `operad/platform/knowledge.py`)

Look at a huge latency bottleneck uncovered by Wave 10 §6 #4 + Wave 21 §6 #4 + `orch-optim` Wave 5 Gate 1:
- `SlotRegistry`'s default `knowledge` limit is **`4`**.
- When `evaluate(concurrency=4)` runs 4 `SearchScreenRead(expand=True)` workflows simultaneously (each issuing 3–4 parallel searches, plus lexical hedges after 10s = **24–32 simultaneous Knowledge calls!**), all those searches queue behind just `4` slots — AND slow hedged secondary calls can occupy slots and **starve primary searches**!
- That self-inflicted queueing made structured DAGs look slower on wall p50 than monolithic Baseline A (`1` sequential tool call/question) during live 23 Dec runs!

Measure empirically and fix cleanly:
1. **Empirical Live Concurrency Knee Benchmark on `:18500` (`enterpriserag` fresh uncached queries, 4–6 concurrent runs):**
   - Measure `knowledge` slot limits **`4` vs `8` vs `12` vs `16`** under realistic 4-way concurrent `SearchScreenRead(expand=True)` load against `:18500` (with empty `.kcache` per arm, ABBA or interleaved):
     - Record wall p50, wall p95, throughput (runs/min), wire call count, and upstream `503`/timeout error rate!
   - **Also test non-starving hedging:** make sure a lexical hedge (fired after `OPERAD_HEDGE_AFTER_S`) either reuses the primary's slot or skips hedging when the `knowledge` semaphore already has queued primary waiters (so hedges NEVER double queue depth on a busy bridge!).
   - Set `SlotRegistry`'s default `knowledge` limit (and `OPERAD_KNOWLEDGE_SLOTS` env override if not already present) to the **empirically measured optimal knee** (highest speedup with `0` extra `503`s!).
2. **Offline Invariant Tests:** verify slot non-starvation (a slow hedged call never starves queued primary calls), `OPERAD_KNOWLEDGE_SLOTS` env override, and zero leaked slots on cancellation/timeout.

---

## Track B — First-Use Cold-Start & CLI Speed (`operad check` / `operad inspect` / `from operad import Agent, Workflow`)

Wave 21 §4 measured `operad check` core execution at `7–14 ms`, while the whole CLI process took `250–390 ms` due to eager first-use imports in `operad.core` / `operad.ir` / `operad.agents`:
1. Profile `uv run --no-sync python -X importtime -m operad.cli check <bundle.json>` and `python -X importtime -c "from operad import Agent, Workflow"`.
2. Eliminate any unnecessary eager imports during offline `check`/`inspect`/`openapi` (e.g., `httpx`, `operad.platform.gateways`, `operad.platform.knowledge`, `operad.platform.foundry`, `operad.ir.intent` should NOT be imported merely to validate or inspect a bundle unless the bundle actually contains those nodes!).
3. Report exact BEFORE → AFTER wall ms and `-X importtime` breakdown for:
   - `import operad` (keep `<= 5 ms` cumulative)
   - `from operad import Agent, Workflow`
   - `operad check <bundle.json>` (offline)
   - `operad inspect <bundle.json>` (offline)
   - `operad openapi` (offline)
   with zero API changes and zero regressions!

---

## Track C — Production `uthereal-src` Drop-In Integration Spec & `pyproject.toml` Packaging Audit

Prepare `operad` for seamless promotion into `uthereal-src/services/foundry/workflows` (aligned with `plans/foundry/vision` and `uthereal-src/services/foundry/{predict,solve,research,shared}`):
1. Audit `pyproject.toml` (dependencies, optional extras like `[service]` / `[dev]`, `requires-python = ">=3.12"`, console entry point `operad = "operad.cli:main"`, wheel build cleanliness — do NOT run heavy builds or install new deps, just inspect `pyproject.toml` and verify `import operad` + `operad --help` + `operad openapi`!).
2. Write a crisp, information-dense, ASD-STE100 integration blueprint at **`.conductor/foundry-workflows/11-UTHEREAL-SRC-INTEGRATION-SPEC.md`** (organized with tables, zero fluff) covering:
   - Exact module/file map (`operad/` → `uthereal-src/services/foundry/workflows/`),
   - Production ASGI mount (`create_app(studio=False)`, `uvicorn --timeout-graceful-shutdown 5`, `DRAIN_S=10`),
   - Auth/Admission middleware wiring point (Entra v2 Bearer + `X-Uthereal-Tenant` + `X-Uthereal-Caller-Scope` + `x-uthereal-caller`),
   - Complete environment variable contract table (`GATEWAYS_AI_URL`, `KNOWLEDGE_QUERY_URL`, `OPERAD_MAX_RUNS`, `OPERAD_KNOWLEDGE_SLOTS`, `OPERAD_HEDGE_AFTER_S`, `OTEL_EXPORTER_OTLP_*`, `FOUNDRY_URL`, etc.),
   - OpenAPI 3.1.0 schema export for Cortex tool codegen (`operad openapi`) & CI bundle gating (`operad check`),
   - Known multi-replica scaling checklist (shared Redis/DB idempotency store + shared blob/Postgres run store vs current single-replica local store).
3. Keep Engine LOC **`<= 8,080`** and verify all ASD-STE100 READMEs are accurate and tested offline.

---

## Exit Gate
1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` passes (`fastapi` and `httpx` NOT loaded by `import operad`).
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` passes (100% green, lean invariant tests only).
3. `ruff check --select F` on all engine/CLI/Studio files = `0` findings.
4. `operad openapi` deterministic OpenAPI 3.1.0 JSON clean; `operad check` fast & clean.
5. Engine LOC `<= 8,080`.
6. Clean `git status`, zero throwaway scripts left behind.
7. Write high-signal completion report to `.conductor/foundry-workflows/reports/orch-engine-wave22.md` and commit cleanly on `feature/workflows-engine`.
