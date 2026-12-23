# Brief — `orch-engine` Wave 20 (Live TCP `WorkflowClient` + OTLP Collector E2E Proof, Python 3.12+ Portability & Multi-Hop KV-Cache, Studio Expandable Vision Gates UX, & Engine Diet `<= 8,050 LOC`)

**Base:** trunk `feature/foundry-workflows-trunk` (Wave 19 merged — **486/486 tests green**, `WorkflowClient` + `export_otlp` + 21/21 Gate 2 build-time graph validation + Python 3.12/3.13 import fix!). Fast-forward `feature/workflows-engine` from trunk before starting.

## Ownership Boundary (Strict — Zero Merge Conflicts)
- **You own:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`.
- **Do NOT touch:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/` (owned by `orch-optim` Wave 5).

## Discipline & Resource Rules
- Target **Engine LOC `<= 8,050`** (no line packing, no public API regressions) and **`import operad` `< 60 ms`** (`fastapi` and `httpx` NOT loaded by `import operad`).
- Keep code DRY, first-principles, zero backwards-compatibility shims, zero legacy leftovers.
- Always use `uv run --no-sync`. Never rebuild deps, Rust, Docker, or `node_modules`.
- Never restart shared `live_bridge` (`:18443` / `:18500`).
- Clean up throwaway scripts by explicit literal file path only (never `rm -rf $VAR/...`).

---

## Track A — Live Full-Stack TCP Production Proof (`WorkflowClient` ↔ `operad studio --service-only` ↔ Live `:18443`/`:18500` + OTLP Collector)

Prove the ENTIRE Foundry Workflows delivery surface end-to-end over real TCP sockets (no ASGI shortcuts, no mocks for LLM/Knowledge!):
1. Start a real `uvicorn` `--service-only` server + a tiny local HTTP OTLP receiver (`POST /v1/traces`, verifies valid OTLP JSON & returns `200`).
2. Drive the entire journey exclusively via **`WorkflowClient`**:
   - `healthz()` + `readyz()`
   - Compile a live workflow with `Workflow.from_intent()` (`enterpriserag` or `t2-ragbench`), `save()`, `client.import_bundle()` (verify `planned_<12hex>`, idempotent double-import, `envelope`),
   - Async invoke (`async_=True`, `tenant="t-prod"`, `caller_scope="cortex-1"`, `traceparent="00-..."`) → `client.stream_events()` live SSE frames until `run_end` → `client.get_run()` → `client.get_otel()` (verify `uthereal.*` attrs + caller `traceId` join!) → push spans via `export_otlp()` to the local collector and verify receipt!
   - Gated workflow (`SearchScreenRead` → `ApprovalGate` → `VerifiedSynthesizer`) via `WorkflowClient`: `invoke` → `status="paused"` → `stream_events` → `resume(approved=True)` → verify `0` prefix Knowledge calls & `$0` prefix replay!
   - Cross-tenant probe (`tenant="t-other"`) → `FoundryServiceError(404, "not_found")`.
3. Fix any wire/client/SSE/OTel defect surfaced live and delete the throwaway driver script by literal path after verification.

---

## Track B — Python 3.12+ Strict Portability Audit + `HopAuditor` / Multi-Turn KV-Cache Check

1. **Strict Python 3.12+ Compatibility Audit (Closes Wave 19's Latent-Bug Class Repo-Wide):**
   - Audit EVERY `.py` file under `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, and `apps/dashboard/operad_dashboard/` for:
     - Missing `from __future__ import annotations` when using PEP 585/604 or `TYPE_CHECKING`-only annotations,
     - Any Python 3.13/3.14-only stdlib or syntax features (remember `pyproject.toml` declares `requires-python = ">=3.12"`!).
   - Verify with an automated AST check across all engine + Studio files (and keep a tiny 15-line invariant test in `tests/engine/test_import.py` asserting zero unguarded `TYPE_CHECKING` annotations in non-`__future__` modules!).
2. **Multi-Turn `HopAuditor` KV-Cache Probe (Only Ship If Measurable Win!):**
   - Check whether `IterativeRetrieve`'s `HopAuditor` across hops 1 → 2 → 3 shares enough prefix (`>= 1,024` tokens) to benefit from `render_last` message-boundary KV-caching (like `PATCH_RULE` `-69..-88.5%` and `ReAct` `-81%`!).
   - Measure live on 3 multi-hop `frames` runs: ONLY ship the change if Hop 2/3 actually hits the gateway cache (`cached_tokens >= 1,024`) with a real cost cut; otherwise document the negative measurement and leave `HopAuditor` untouched!

---

## Track C — Studio Expandable Vision Gates UX + Structural Engine Code Diet (`<= 8,050 LOC`)

1. **Studio Expandable Vision Gates Criteria UX (`apps/dashboard/frontend/src/`):**
   - On the `/benchmarks` Vision Gates 1–5 banner, make each Gate card expandable (click to toggle a compact criteria table showing each Vision §3 criterion's exact pass/fail/pending status, measured value, threshold, and evidence file) so any reviewer or Foundry engineer can inspect Gate 1–5 evidence directly in the UI!
   - Verify with `pnpm typecheck && pnpm lint && pnpm build` + headless Chrome across all 5 rails on REAL merged `benchmarks/foundry_workflows/` (clicking Gate 3 & Gate 5 to expand criteria, `0` console errors!).
2. **Structural Engine Code Diet (Target: `8,200 → <= 8,050 LOC`):**
   - Deduplicate shared HTTP/header/error helpers across `operad/platform/{_http,client,service,foundry,gateways,knowledge}.py` and tighten verbose internal helpers across `operad/{core,ir,runtime,agents}/` — zero line-packing, zero public API removal, zero microbenchmark regression!
   - Re-verify `import operad` cumulative import time (`<= 10 ms`, whole process `< 60 ms`) and core microbenchmarks (`Sequential(20)`, `Workflow(20)`, `Map(5000)`, `CassetteSession` 5k load, `to_otel_spans`).

---

## Exit Gate
1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train"` passes (`fastapi` and `httpx` NOT loaded by `import operad`).
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` passes (100% green, lean invariant tests only).
3. `ruff check --select F` on all engine/CLI/Studio files = `0` findings.
4. `pnpm typecheck && pnpm lint && pnpm build` clean + headless Chrome 5 rails on REAL merged benchmarks + expandable Vision Gate criteria click-test = `0` console errors.
5. `operad openapi` deterministic OpenAPI 3.1.0 JSON clean.
6. Engine LOC `<= 8,050` (no line-packing).
7. Update `README.md`, `operad/README.md`, and `apps/dashboard/README.md` (ASD-STE100) if behavior/UI changed.
8. Clean `git status`, zero throwaway scripts left behind.
9. Write high-signal completion report to `.conductor/foundry-workflows/reports/orch-engine-wave20.md` and commit cleanly on `feature/workflows-engine`.
