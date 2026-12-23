# Wave 10 Brief — `orch-engine` (`feature/workflows-engine`)

> **Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-engine` (synced to trunk `feature/foundry-workflows-trunk` including merged Wave 9 + `orch-optim` Wave 3 — **354/354 repo tests passing in 5.4s**, `operad/` total `9,840 LOC` (`-67.7%`)!).
> **Model discipline:** Delegate performance stress testing, Studio verification, multi-modal testing, and adversarial review to `opus-5.5` and `sonnet-5.5 (medium)` sub-agents.
> **Mandates:** Zero backwards compatibility; delete all superseded code & leftovers; keep tests lean (invariants only); **never** rebuild unnecessary deps/Rust/Docker/`node_modules`; keep disk clean (`uv run --no-sync`). **NEVER** restart the shared `live_bridge`.

---

## Wave 9 Feedback (100% C1–C4 Contract Complete + Leaner!)
`ImagePart` live-verified on BOTH `/v1/responses` and `/v1/chat/completions` with SHA-256 redaction, per-run `X-Uthereal-Tenant` isolation + synchronous `/api/workflows/{digest}/invoke` with `X-Uth-Cost-Microusd`, AND a **-451 LOC** first-principles Code Diet preserving `7.09 µs/node` `Sequential` and `156 ms` `import operad` — **0 conflicts, 354/354 tests passing!**

Now Wave 10 focuses on **Production Scale & Stress Engineering**, **Real Wave 3 Benchmarks Verification in Studio**, and **Real Visual Document (`ImagePart`) Workflow Proof**!

---

## Wave 10 Mission (Disjoint Engine + Studio Scope)

### 1. Systems Scale, Concurrency & Memory Stress Engineering (`operad/`, `apps/dashboard/`)
Launch a dedicated **Systems Performance & Concurrency Stress Sub-Agent** to torture-test the real runtime and Studio under production load — and **fix EVERY bottleneck, leak, or `O(N²)` hotspot discovered**:
1. **100-Way Concurrent Workflow Stress (`invoke` + `stream`):**
   - Run 100 concurrent multi-node `Workflow` invocations (`Sequential` + `Parallel` + `Map` + `DecisionBatchScorer` + `Knowledge` + `ArtifactSidecar`) with mixed tenants (`tenant-a`, `tenant-b`, `tenant-c`), shared `SlotRegistry`, shared `CassetteSession`, and per-run `BudgetMeter`.
   - Measure: wall throughput (workflows/sec), p50/p95/p99 framework overhead, peak `tracemalloc` delta (verify zero unbounded memory growth after GC), zero leaked `asyncio` tasks, zero cross-tenant sidecar/trace/cache leakage, and 0 cassette corruption under 100 concurrent writers!
2. **Large-Graph & Large-Sidecar Scaling (`O(N)` vs `O(N²)` check):**
   - Profile `build()`, `to_spec()`, `from_spec()`, `to_io_graph()`, `to_otel_spans()` on a **50-node composite workflow**, and `ArtifactSidecar` with **2,000 citations + 100 tables** (`bind`, `receipt`, `window`, `resolve_markers`, `unknown_markers`).
   - Fix any quadratic (`O(N²)`) or >10ms hotspot!
3. **Studio ASGI Concurrency Stress (`apps/dashboard/`):**
   - Run 50 concurrent `/invoke`, `/runs`, `/runs/{id}/events` (SSE), and `/runs/{id}/otel` requests against `create_app()` — verify bounded memory (`256` run/job log cap), clean disconnect shielding, zero unhandled exceptions, and crisp p50/p95 API latency!
   - Add optional tenant filter on `GET /api/runs?tenant=...` (or via `X-Uthereal-Tenant` header when `?scoped=true`) cleanly without breaking existing Studio callers.

### 2. Live Studio Benchmarks & Vision Gates Verification on REAL Wave 3 Results (`apps/dashboard/`)
Trunk now contains `orch-optim`'s **REAL Wave 3 live results** (`benchmarks/foundry_workflows/results/w3_*.json`: `t2` `100.0%` v2 seed at `-55%` cost, `t2` Gate 5 `98.5%` holdout at `-79.7%` cost + `66/66` cross-`PYTHONHASHSEED` replay parity, `enterpriserag` Gate 4 `+6.4 pp` GREEN val, `Gate 3` `96.3%` P / `89.7%` R on 59 traces)!
1. Verify `apps/dashboard/operad_dashboard/scorecards.py` parses ALL Wave 3 `w3_*.json` result files cleanly (`w3_holdout_gate5.*.json`, `w3_fit_quality.*.json`, `w3_gate3_report.after_fix.json`, `w3_replay_parity.*.json`, `b2_seed.*.json`) with 0 parse errors and accurate **Vision Gates 1–5** status cards!
2. Run a **headless Chrome DOM verification** of the built Studio SPA pointed directly at the REAL `benchmarks/foundry_workflows/` directory:
   - Confirm `/benchmarks` renders both `t2-ragbench` and `enterpriserag` leaderboards, `verified_acc` dual metrics, interactive Pareto SVG frontiers (with Wave 3 `-79.7%` / `98.5%` holdout point!), and accurate Vision Gates 1–5 badges with **0 console errors**!

### 3. Real Visual Table / Chart Document Workflow Proof (`ImagePart` + `NumericCalcTool`)
1. Prove a realistic **multi-modal visual document workflow** live against `:18443`:
   - Render a clean synthetic financial income-statement table PNG (pure stdlib or simple bitmap/PNG generator — zero new deps!) containing real numbers (`2023` & `2024` revenue/EBITDA in `$ millions`), pass it via `ImagePart(data_base64=...)` into a declarative `VisualTableWorkflow` (`VisualExtractor(ImagePart) >> NumericCalcTool`), verify exact live numerical extraction + YoY calculation on `gpt-6-luna`, verify SHA-256 base64 redaction in trace + cassette (`<3 KB`), AND verify **100% byte-identical `$0` cassette replay**!
   - Delete any throwaway PNG/script by literal path afterwards.
2. Add a concise 15-line multi-modal `ImagePart` snippet to `operad/README.md` (ASD-STE100) and verify all code snippets run offline!

---

## Strict File Ownership Boundaries (Wave 10)
- **YOU OWN:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`, `scripts/verify.sh`, `Makefile`.
- **DO NOT TOUCH:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/`.

---

## Exit Gate & Report
1. Run `uv run --no-sync pytest tests/ apps/dashboard/tests -q`, `pnpm typecheck && pnpm lint && pnpm build`, `uv run --no-sync python -c "import operad"`, `ruff check --select F`, and headless Chrome verification on REAL `benchmarks/foundry_workflows/`.
2. Delete all throwaway stress/PNG scripts by literal path; commit cleanly on `feature/workflows-engine`.
3. Write `.conductor/foundry-workflows/reports/orch-engine-wave10.md` with full stress-test numbers (100-way throughput, peak RSS, 50-node graph & 2,000-citation sidecar timings, 50-way ASGI load, bottlenecks fixed), real Studio `/benchmarks` headless Chrome check, and live `VisualTableWorkflow` + cassette replay result.
