# Brief — `orch-engine` Wave 23 (Zero-Friction `uthereal-src` Drop-In Hooks: `include_health`, `require_positive_budget`, Tenant GDPR Erasures, Auto-OTLP Hook, & `fail_soft` Compiled Searches)

**Base:** trunk `feature/foundry-workflows-trunk` (Wave 22 merged — **535/535 tests green**, Engine `8,078 LOC`, empirical 8-slot + non-starving hedge cut live wall p50 **`-24.8 s` (`-37%`)** & p95 **`-28.1 s`** at **`+56%` throughput** with `503`s cut in half, and `11-UTHEREAL-SRC-INTEGRATION-SPEC.md` written!). Fast-forward `feature/workflows-engine` from trunk before starting.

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

## Track A — Close ALL In-Repo `uthereal-src` Promotion Gaps (From Wave 22 §4)

Make mounting `operad` into `uthereal-src/services/foundry/workflows` a literal zero-workaround drop-in:

1. **Host-Owned Health Routes & Positive Budget Escrow (`operad/platform/service.py`, `apps/dashboard/operad_dashboard/app.py`):**
   - Extend `workflows_router(store, *, include_health: bool = True, require_positive_budget: bool = False)` (and `create_app(..., include_health: bool = True, require_positive_budget: bool = False)`):
     - `include_health=False` omits `/healthz` and `/readyz` from the router so `uthereal-src`'s host app owns its own probes (with Entra Admission readiness checks) without route shadowing!
     - `require_positive_budget=True` enforces Foundry's positive escrow requirement on `POST /workflows/v1/{digest}/invoke` (`422 invalid_request` if `max_cost_microusd` is `None` or `<= 0`).
2. **Tenant GDPR Erasure Endpoints (`POST /workflows/v1/erasures` + `GET /workflows/v1/erasures/{erasure_id}`):**
   - Match `uthereal-src/services/foundry/shared/api/erasures.py` cleanly:
     - `POST /workflows/v1/erasures` (`operation_id="workflows_erasures_create"`, requires `X-Uthereal-Tenant` else `422 invalid_request`, honors `Idempotency-Key`): cancels any active runs for that tenant, deletes ALL runs, per-run cassettes, run-index entries, and tenant-namespaced registry entries belonging strictly to that tenant (NEVER touching shared operator catalog or any other tenant's data!), persists a minimal erasure receipt (`{erasure_id, tenant, status: "completed", deleted_runs, deleted_workflows, completed_at}`), and returns `200`!
     - `GET /workflows/v1/erasures/{erasure_id}` (`operation_id="workflows_erasures_get"`, tenant-scoped `404` for other tenants): returns the erasure receipt.
   - Add matching `WorkflowClient.create_erasure(*, tenant, idempotency_key=None)` & `get_erasure(erasure_id, *, tenant)` (`operad/platform/client.py`).
   - Verify OpenAPI 3.1.0 (`operad openapi`) includes both erasure operations deterministically!
3. **Optional Automatic Background OTLP Export (`operad/platform/service.py` / `apps/dashboard/operad_dashboard/store.py`):**
   - When `OPERAD_OTLP_AUTO_EXPORT=1` (opt-in, default off!) AND `OTEL_EXPORTER_OTLP[_TRACES]_ENDPOINT` is set, fire a tracked, non-blocking background `trace.export_otlp()` push upon terminal run completion (`ok` / `error` / `rejected`), drained cleanly during lifespan shutdown and swallowing collector errors without ever failing a run!
   - Verify offline with a mock collector + lifespan shutdown drain test!

---

## Track B — Resilient `fail_soft=True` Compiled Search Nodes (Wave 22 §6 #2)

Wave 22 §2 & §6 #2 found that under Compass strain, a single failed expanded query (`primary + lexical retry 503`) aborted an entire `from_intent()` workflow even when 2 sibling queries already succeeded with 30+ grounded citations!
1. Wire `fail_soft=True` on compiled `SearchScreenRead` / `IterativeRetrieve` search steps in `operad/ir/intent.py` (or `SearchScreenRead(..., fail_soft=True)` default — check whether `tests/engine/` or `tests/optim/` asserts `fail_soft=False` on `SearchScreenRead` first, and keep `tests/optim/` 100% green!).
2. Verify cleanly offline: when 1 of 3 parallel searches in `SearchScreenRead` fails with `503` (primary + lexical retry), the workflow does NOT crash — it keeps the 2 healthy searches' citations, records `external_service:` on the failed frame (`degraded` pill in Studio!), and produces a grounded answer! And when ALL searches fail with 503, the writer abstains cleanly with `0` fabricated citations!

---

## Track C — Update Integration Spec + Docs + Clean Full-Repo Verification

1. Update `.conductor/foundry-workflows/11-UTHEREAL-SRC-INTEGRATION-SPEC.md` (marking health-route ownership, positive budget escrow, GDPR erasures, and auto-OTLP export as **CLOSED**, leaving only Entra/Admission middleware & multi-replica Postgres/Redis/Blob store as host-side promotion steps!).
2. Update `README.md`, `operad/README.md`, and `apps/dashboard/README.md` (ASD-STE100) cleanly for the new router flags, `/workflows/v1/erasures`, `OPERAD_OTLP_AUTO_EXPORT`, and `WorkflowClient` erasure methods.
3. Verify ALL exit gates: Engine LOC **`<= 8,150`**, `import operad` **`<= 5 ms` cumulative** (`fastapi` and `httpx` NOT loaded), Python 3.12 AST test green, `operad openapi` deterministic OpenAPI 3.1.0, `ruff --select F` = `0`, headless Chrome 5 rails = `0` console errors.

---

## Exit Gate
1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` passes (`fastapi` and `httpx` NOT loaded by `import operad`).
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` passes (100% green, lean invariant tests only).
3. `ruff check --select F` on all engine/CLI/Studio files = `0` findings.
4. `operad openapi` deterministic OpenAPI 3.1.0 JSON clean (with `workflows_erasures_create` & `workflows_erasures_get`).
5. Engine LOC `<= 8,150`.
6. Clean `git status`, zero throwaway scripts left behind.
7. Write high-signal completion report to `.conductor/foundry-workflows/reports/orch-engine-wave23.md` and commit cleanly on `feature/workflows-engine`.
