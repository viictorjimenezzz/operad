# orch-engine — Wave 30 Brief (Final Offline Speed/Scale Benchmark Suite + `uthereal-src` Drop-In Smoke + ASD-STE100 & Studio Verification)

**Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-engine` (`feature/workflows-engine`, fast-forwarded to merged Optim Wave 10 trunk `de296bb`).
**Owned paths:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`, `.conductor/foundry-workflows/11-UTHEREAL-SRC-INTEGRATION-SPEC.md`.
**Hard limits:** Engine LOC **`<= 8,150`** (`8,145` now), `import operad <= 5 ms` cumulative, `0` new deps, `0` backwards-compat shims.

---

## Why Wave 30 Exists

Optim Wave 10 merged cleanly (`621/621` tests green, Studio `errors == []`, **Gates 2, 3, 4, and 5 ALL `PASS`!**). With ~10 hours remaining before the 48-hour minimum horizon (`18:56 CET`), Wave 30 produces the **definitive, reproducible final performance, scale, security, and Studio verification record** for the Engine/Platform/Studio stack (100% offline/local — zero live network or wall-clock sleep sensitivity!).

---

## Track A — Definitive Final Performance, Scale & Isolation Benchmark Table (Offline/Local)

Run a reproducible benchmark script against HEAD (`de296bb`) and record the exact measured numbers in `.conductor/foundry-workflows/reports/orch-engine-wave30.md` (delete any throwaway script by literal path after):
1. **Cold import & lazy loading:** `import operad` cumulative median over 11 fresh processes (`<= 5 ms`); confirm `pydantic`, `httpx`, `fastapi`, `asyncio` are NOT in `sys.modules` after `import operad`.
2. **Graph dispatch overhead:** `Sequential` 20-node and 100-node dispatch (`µs/node`).
3. **Large `Map` scale & memory:** 5,000-item `Map` throughput (`µs/item`) and peak `tracemalloc` MiB.
4. **Cassette I/O & replay:** 5,000-line `CassetteSession` load (`ms`) + `$0` replay throughput (`wf/s`).
5. **Observability, grounding & static analysis:** `WorkflowTrace.to_otel_spans()` (`µs/span`), `ArtifactSidecar.expand()` (`µs/draft`), `execution_envelope(spec)` (`µs/workflow`).
6. **CLI & OpenAPI:** `operad check BUNDLE` latency (`ms`), `operad openapi` latency (`ms`) + OpenAPI 3.1.0 11-op byte-identity over 2 runs.
7. **100-way concurrent Foundry `/workflows/v1` service stress (in-process ASGI / localhost `--service-only` with `FakeLeaf`):**
   - Multi-tenant sync + async invoke + `ApprovalGate` pause/resume + `POST /workflows/v1/erasures` + `OPERAD_MAX_RUNS` retention + `GET /otel`.
   - Assert **`0` leaked asyncio tasks**, **`0` cross-tenant leaks**, **`0` errors**, flat `tracemalloc` delta, and record achieved `wf/s`!

*(Only modify engine code if Track A uncovers an actual regression or bug! Zero speculative churn!)*

## Track B — Final Real Merged Wave 10 Studio Headless Chrome Check + `uthereal-src` Readiness

1. Run `pnpm typecheck && pnpm lint && pnpm build` (confirm clean, `0` new npm deps).
2. Run live `operad studio` + headless Chrome across all 6 routes (`/`, `/workflows`, `/runs`, `/fit`, `/benchmarks`, `/cassettes`) on the REAL merged Wave 10 `benchmarks/foundry_workflows/` directory:
   - Assert **`errors == []`**
   - Assert **0 console, page, log, or network errors**
   - Expand all 5 Vision Gate cards and verify DOM matches `/api/benchmarks` (`0` mismatches; Gates 2, 3, 4, 5 ALL `PASS`!).
3. Verify `apps/dashboard/tests/test_store_contract.py` (8-case `WorkflowStore` promotion conformance suite) passes cleanly.

## Track C — Final ASD-STE100 Documentation Verification

Audit EVERY Engine/Platform/Studio doc (`README.md`, `operad/README.md`, `apps/dashboard/README.md`, `.conductor/foundry-workflows/11-UTHEREAL-SRC-INTEGRATION-SPEC.md`):
- Update `apps/dashboard/README.md` `Live check` row to Wave 10 (exact JSON file count, 4/5 Gates `PASS`, W10 graphrag Gate 5 stats, Chrome result).
- Confirm zero sentences > 35 words, zero broken symbol/import/env references, zero stale counts.

## Exit Gate

1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` + `import operad` cumulative **`<= 5 ms`**.
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` AND `uv run --no-sync pytest apps/uthereal/tests -q` — 100% green.
3. `ruff check --select F` = `0` findings on owned paths.
4. `pnpm typecheck && pnpm lint && pnpm build` + headless Chrome 6-route verification (`0` errors, `0` DOM mismatches).
5. Engine LOC **`<= 8,150`**, clean `git status`, all throwaway `/tmp` files removed by literal path.
6. Write concise ASD-STE100 final report to `.conductor/foundry-workflows/reports/orch-engine-wave30.md` and commit on `feature/workflows-engine`.
