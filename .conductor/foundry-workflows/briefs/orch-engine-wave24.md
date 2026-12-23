# Brief — `orch-engine` Wave 24 (Failure-Run Trace & OTLP Observability, `WorkflowStore` Promotion Conformance Contract, & Engine Hygiene `<= 8,150 LOC`)

**Base:** trunk `feature/foundry-workflows-trunk` (Wave 23 merged — **542/542 tests green** = 529 `tests/ + apps/dashboard/tests` + 13 `apps/uthereal/tests`! Engine `8,127 LOC`, `import operad` `2.6 ms`, all 5 in-repo `uthereal-src` promotion hooks CLOSED!). Fast-forward `feature/workflows-engine` from trunk before starting.

## Ownership Boundary (Strict — Zero Merge Conflicts)
- **You own:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`, `.conductor/foundry-workflows/11-UTHEREAL-SRC-INTEGRATION-SPEC.md`.
- **Do NOT touch:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/` (owned by `orch-optim` Wave 6).

## Discipline & Resource Rules
- Keep Engine LOC **`<= 8,150`** (no line-packing!) and `import operad` **`<= 5 ms` cumulative** (`fastapi` and `httpx` NOT loaded by `import operad`).
- Keep code DRY, first-principles, zero backwards-compatibility shims, zero legacy leftovers.
- Always use `uv run --no-sync`. Never rebuild deps, Rust, Docker, or `node_modules`.
- Never restart shared `live_bridge` (`:18443` / `:18500`).
- Clean up throwaway scripts by explicit literal file path only (never `rm -rf $VAR/...`).

---

## Track A — Failure & Rejected Run Trace Persistence + Full OTLP Error Observability (Wave 23 §6 #1)

In production Foundry services, the runs engineers inspect MOST in OpenTelemetry and Studio are **failed, budget-exceeded, and approval-rejected runs**. Today `Store` drops traces on `error` / `rejected` runs, so `/otel` returns `409` and `OPERAD_OTLP_AUTO_EXPORT=1` only exports `ok` runs.

1. **Preserve Partial Trace on Failure (`operad/core/module.py`, `operad/runtime/context.py`, `apps/dashboard/operad_dashboard/store.py`):**
   - Just like `WorkflowPaused.partial` already captures the run's partial `WorkflowTrace` and spend on pause, ensure the run executor captures the active `RunContext`'s partial `WorkflowTrace` on `ApprovalRejected`, `BudgetExceeded`, and terminal node exceptions (preserving `trace.frames`, `trace.tenant`, `trace.traceparent`, `cost_microusd`, `replayed_cost_microusd`)!
   - Persist that trace cleanly on `error` and `rejected` runs in `Store` so:
     - `GET /workflows/v1/runs/{run_id}/otel` returns real OTLP/JSON spans (with `uthereal.outcome="error"` and `uthereal.error.code` matching Foundry snake_case codes like `budget_exceeded` / `upstream_unavailable` / `invalid_request`!) instead of `409`!
     - `OPERAD_OTLP_AUTO_EXPORT=1` automatically exports `ok`, `error`, AND `rejected` run traces to the configured OTLP collector!
     - Studio's Runs rail renders the exact failed-run frame waterfall & error detail drawer!
   - Make sure `tests/optim/` (which inspects failed runs via `evaluate.py`) remains 100% green and unaffected!
2. **Verify Offline + Headless Chrome:**
   - Offline tests covering: `BudgetExceeded` run → `GET /otel` returns `200` with `uthereal.outcome="error"` & `uthereal.error.code="budget_exceeded"` + auto-OTLP collector receives the spans; `ApprovalRejected` run → `GET /otel` returns `200` with prefix spans; Studio headless Chrome opens a failed run page and renders its frame waterfall with `0` console errors!

---

## Track B — Self-Contained `WorkflowStore` Promotion Conformance Suite (`tests/engine/test_store_contract.py` & `operad/platform/service.py`)

Prepare for smooth multi-replica Postgres/Redis/Blob promotion in `uthereal-src`:
1. Audit `WorkflowStore` Protocol in `operad/platform/service.py` to confirm it has ZERO hidden coupling to `apps/dashboard/operad_dashboard/store.py` (all types, return shapes, and error contracts explicitly typed in `service.py`!).
2. Add a clean, reusable **store conformance test suite** (`apps/dashboard/tests/test_store_contract.py`, ~90–120 LOC) parameterized over `Store` (so when `uthereal-src` implements `PostgresWorkflowStore`, it plugs straight into this exact contract suite!) verifying:
   - Tenant registry namespace isolation + shared catalog visibility,
   - Run ownership isolation (`get`, `stream`, `otel`, `resume`, `erasure`),
   - Idempotency (`import`, `invoke`, `resume`, `erasure`, conflicting-body `409`),
   - Pause/resume checkpoint continuity + `$0` prefix replay + `checkpoint_drift` `409`,
   - GDPR erasure deleting all tenant runs/cassettes/workflows while leaving other tenants + shared catalog untouched,
   - Failure-run trace persistence + OTel `200` on `ok`, `error`, and `rejected`!

---

## Track C — Integration Spec Update & Engine Hygiene (`<= 8,150 LOC`)

1. Update `.conductor/foundry-workflows/11-UTHEREAL-SRC-INTEGRATION-SPEC.md` + `README.md`, `operad/README.md`, and `apps/dashboard/README.md` (ASD-STE100) for failure-run OTLP export and the `WorkflowStore` conformance test suite.
2. Trim any redundant lines so **Engine LOC stays strictly `<= 8,150`** (`import operad` `<= 5 ms` cumulative, `fastapi` and `httpx` NOT loaded), Python 3.12 AST portability test green, `operad openapi` deterministic OpenAPI 3.1.0, `ruff --select F` = `0`.

---

## Exit Gate
1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` passes (`fastapi` and `httpx` NOT loaded by `import operad`).
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` passes (100% green, lean invariant tests only).
3. `ruff check --select F` on all engine/CLI/Studio files = `0` findings.
4. `pnpm typecheck && pnpm lint && pnpm build` clean (if frontend touched) + headless Chrome 5 rails + failed-run waterfall = `0` console errors.
5. `operad openapi` deterministic OpenAPI 3.1.0 JSON clean.
6. Engine LOC `<= 8,150`.
7. Clean `git status`, zero throwaway scripts left behind.
8. Write high-signal completion report to `.conductor/foundry-workflows/reports/orch-engine-wave24.md` and commit cleanly on `feature/workflows-engine`.
