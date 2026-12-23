# Wave 8 Brief — `orch-engine` (`feature/workflows-engine`)

> **Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-engine` (synced to trunk `feature/foundry-workflows-trunk` including merged Wave 7 — **330/330 repo tests passing in 5.3s**, `BRIGHT` `ndcg10 0.685` (-34% cost), `frames` `-51%` cost, E2/E6/E7/E9/E10 closed, ASD-STE100 docs live!).
> **Model discipline:** Delegate coding, profiling, live verification, and adversarial review to `opus-5.5` and `sonnet-5.5 (medium)` sub-agents.
> **Mandates:** Zero backwards compatibility; delete all superseded code & leftovers; keep tests lean (invariants only); **never** rebuild unnecessary deps/Rust/Docker/`node_modules`; keep disk clean (`uv run --no-sync`). **NEVER** restart the shared `live_bridge`.

---

## Wave 7 Feedback (SOTA-LEVEL DELIVERY!)
`bright` hit **`ndcg10 = 0.685` (`recall10 = 0.887`, `100%` grounding)** at **`-33.6%` cost** (`QueryPlanner -81%`) — right at the all-time Wave-8 `bench-hub` SOTA frontier — with pure `Workflow.from_intent()`! `frames` cost dropped `-51% to -59%`, all 5 seam items (E2/E6/E7/E9/E10) landed cleanly, and `README.md` / `operad/README.md` / `apps/dashboard/README.md` passed full ASD-STE100 + live code-block verification!

Now Wave 8 introduces **3 production-grade Foundry cloud & SOTA composition capabilities** while pushing `bright` past `0.70+` at `<650 µ$/q`:

---

## Wave 8 Mission (Disjoint Engine + Studio Scope)

### 1. First-Class SDK Streaming (`Module.stream()`) & Zero-Dep OTLP Span Export (`WorkflowTrace.to_otel_spans()`)
Make `foundry/workflows` cloud-service and `Cortex`-ready with zero new dependencies:
1. **`Module.stream(x, **ctx_kw) -> AsyncIterator[dict[str, Any]]` (`operad/core/module.py`, `operad/runtime/context.py`):**
   - Native async generator yielding structured real-time events as the workflow runs: `node_start`, `node_end` (with `latency_ms`, `cost_microusd`, `model`, `status`), and terminal `run_end` carrying the `WorkflowOutput`!
   - Clean cancellation semantics: breaking out of `async for ev in wf.stream(x):` cancels and awaits the underlying task cleanly (no orphaned background tasks!).
   - Zero overhead when using `await wf(x)` (`ObserverBus` stays inactive when unobserved).
   - Reuse `Module.stream()` inside `apps/dashboard/operad_dashboard/store.py` if it simplifies Studio's run loop (DRY!).
2. **`WorkflowTrace.to_otel_spans() -> list[dict[str, Any]]` (`operad/runtime/trace.py`):**
   - Zero-dependency OTLP/JSON span projection: deterministic 16-hex `spanId` + `parentSpanId` tree derived from `node_path` + `iteration_or_item_index`, `traceId = trace.run_id` (32-hex), `startTimeUnixNano`, `endTimeUnixNano`, `status`, and clean `attributes` (`operad.node_kind`, `operad.composite_kind`, `operad.model`, `operad.cost_microusd`, `operad.replayed_cost_microusd`, `operad.input_tokens`, `operad.cached_input_tokens`, `operad.output_tokens`, `operad.spec_digest`, `operad.minted_citations_count`)!
   - Also expose `GET /api/runs/{run_id}/otel` in Studio (`apps/dashboard/operad_dashboard/app.py`) returning the OTLP JSON spans cleanly (verified with offline test!).

### 2. `$0` Reciprocal Rank Fusion (`rrf_fuse`) & `bright` Cost/Quality Push (`>= 0.70` at `< 650 µ$/q`)
1. **`rrf_fuse` & Multi-Query / Multi-View Fusion (`operad/agents/patterns.py`):**
   - Add a clean, reusable `$0` deterministic **Reciprocal Rank Fusion** helper (`rrf_fuse(ranked_lists, k=60)`) that fuses ranked search hits across `QueryPlanner` fan-out queries (or multi-angle `Parallel` branches) BEFORE `DecisionBatchScorer` screening!
   - Why this is huge: in Wave 7 `bright`, `DecisionBatchScorer` burned `380 µ$/q` screening 3–4 queries × `top_k` raw union hits (many noisy rank-8..16 hits from single queries). Fusing via `$0` RRF and capping the `s1-decision` screen input to the **top-16 RRF-fused unique candidates** cuts `s1-decision` cost **`-45%` to `-55%`** while **improving** top-10 ranking precision (`ndcg10`)!
   - Also cap `VerifiedSynthesizer` `max_output_tokens` sensibly on concise retrieval/QA intents (`SYNTHESIS_CONFIG` / `max_output_tokens=1024`) to eliminate the `1,085 µ$` outlier writer tail!
2. **Live Verification on `bright` (8 IDs + 4 fresh IDs = 12 IDs):**
   - Measure live `bright` with RRF-capped `s1-decision` screening + `luna/low` `QueryPlanner`: target **`ndcg10 >= 0.68–0.72`** while slashing total cost from **`901 -> <= 650 µ$/q`** (`-52%+` vs Wave 6's `1,357 µ$/q`!) and keeping `100%` marker grounding!

### 3. Update ASD-STE100 Docs & CLI (`README.md`, `operad/README.md`, `apps/dashboard/README.md`)
- Document `wf.stream()`, `trace.to_otel_spans()`, `GET /api/runs/{id}/otel`, and `rrf_fuse` in crisp ASD-STE100 tables across `operad/README.md` and `apps/dashboard/README.md` (verify all code blocks run offline!).
- Keep `ruff check --select F` = 0 findings, `pnpm typecheck && pnpm lint && pnpm build` clean, and headless Chrome 5-rail check passing with 0 console errors.

---

## Strict File Ownership Boundaries (Wave 8)
- **YOU OWN:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`, `scripts/verify.sh`, `Makefile`.
- **DO NOT TOUCH:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/`.

---

## Exit Gate & Report
1. Run `uv run --no-sync pytest tests/ apps/dashboard/tests -q`, `pnpm typecheck && pnpm lint && pnpm build`, `uv run --no-sync python -c "import operad"`, and `ruff check --select F`.
2. Delete any throwaway scripts by literal path; commit cleanly on `feature/workflows-engine`.
3. Write `.conductor/foundry-workflows/reports/orch-engine-wave8.md` with live `bright` RRF cost/quality table, `stream()`/`to_otel_spans()` verification, and microbenchmark parity check.
