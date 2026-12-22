# Wave 3 Brief — `orch-engine` (`feature/workflows-engine`)

> **Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-engine` (synced to unified trunk `feature/foundry-workflows-trunk` containing Wave 1+2 Engine, unified Studio, AND reconciled `operad/{eval,optim,train}` — **202/202 repo tests green in 3.78s**, `operad/` down to 7,875 LOC!).
> **Model discipline:** Delegate coding, profiling, and adversarial review to `opus-5.5` and `sonnet-5.5 (medium)` sub-agents.
> **Mandates:** Zero backwards compatibility; delete superseded code & leftovers; keep tests lean (invariants only); **never** rebuild unnecessary deps/Rust/Docker/`node_modules`; keep disk clean (`uv run --no-sync`). **NEVER** restart the shared `live_bridge`.

---

## Wave 2 Feedback (Phenomenal Delivery!)
Your Wave 2 landed cleanly onto trunk: Studio+Dashboard backend dropped **-93%** (`7,711 → 556 LOC`), `apps/studio` deleted, frontend dropped **-96%** (`53,921 → 2,149 LOC`), 5k-item `Map` trace memory dropped **-91%**, `Map` overhead got **5× faster**, and live `from_intent()` v2 solved `t2-ragbench` YoY revenue (`+33.09%`) in 1 LLM call!

Now that `operad/{eval,optim,train}` and `benchmarks/foundry_workflows/` are merged onto trunk, Wave 3 pushes **Platform/Engine speed, `Workflow.from_intent()` v3 out-of-the-box quality, and live Studio UX** to production perfection!

---

## Wave 3 Mission (Disjoint Engine + Studio Scope)

### 1. `Workflow.from_intent()` v3 — Beating Monolithic Out-of-the-Box (`operad/ir/intent.py`, `operad/agents/patterns.py`, `operad/tools/`)
Your Wave 2 report noted two exact gaps in `from_intent()` v2: (a) legal clause recall under single-mode lexical search, and (b) plan variance + lack of deterministic arithmetic for financial/quantitative intents. Let's crush both:
1. **Reusable `$0` `NumericCalcTool` (`operad/tools/calc.py` or `operad/tools/__init__.py`):**
   - Safe AST-only arithmetic evaluator (`+`, `-`, `*`, `/`, `**`, `abs`, `round`, `min`, `max`, `sum`, percentage change / CAGR helpers — zero `eval()`!).
   - Auto-attached by `IntentArchitect` / `compile_plan()` to the synthesizer leaf whenever the intent involves financial calculations, percentages, ratios, aggregations, or comparisons (eliminating LLM arithmetic slips on `t2-ragbench` / `ConvFinQA`!).
2. **Smarter `SearchScreenRead` & Hybrid/Lexical Recall (`operad/agents/patterns.py`, `operad/ir/intent.py`):**
   - Upgrade `SearchScreenRead` so its `DecisionBatchScorer` uses domain-appropriate multi-axis screening (e.g. `relevance` + `authority_or_exception` when policy/legal/conflict keywords appear, not just generic 1-axis relevance) and returns top-k focused windows using our token-density `sidecar.window()` (plus optional `top_k` & `keep_k` `HyperParameter`s exposed for `wf.fit()`!).
   - Ensure `SearchScreenRead` preserves `KnowledgeSearch` mode (`hybrid` with automatic `lexical` fallback on upstream timeout/503) instead of hard-locking to `lexical`.
3. **Deterministic Zero-Token Plan Lint + 1-Shot Refinement (`operad/ir/intent.py`):**
   - Before returning from `from_intent()`, run a zero-token plan lint verifying:
     - Every leaf `task` is compact (`<=300` chars) and goal-oriented,
     - Any knowledge-backed plan routes through `VerifiedSynthesizer` (`DraftAuditor`),
     - Any intent over a corpus with DuckDB tables in `catalog_digest` considers `HybridTabularRetrieve`,
     - No degenerated Plain-RAG single-step chain on multi-document/conflict/extraction intents.
   - If lint fails, pass the exact lint errors into the existing 1-shot compiler-guided repair loop.
4. **Live Validation of `from_intent()` v3 vs Day-0 Baseline A:**
   - Run a small live `val` slice (e.g. 6–8 samples each on `t2-ragbench` and `enterpriserag`, using `record_missing` cassettes!) comparing `Workflow.from_intent()` v3 directly against Day-0 Monolithic Baseline A (`t2-ragbench` 0.7083 / 30.3s p50; `enterpriserag` 0.6976 / 63.2s p50) to prove intent-synthesized workflows beat monolithic out-of-the-box!

### 2. Engine Hot-Path Speed & Pinned-Search Disk Cache (`operad/{core,platform,runtime}/`)
1. **Eliminate remaining micro-allocations in hot paths:**
   - `operad/core/module.py:191`: stop calling `y.model_dump(mode="json")` twice (reuse the root frame's `output_dump` for `hash_content`!).
   - `operad/platform/sidecar.py:180`: unpack `pin.database_id`, `pin.publication_id`, `pin.revision`, `pin.source_snapshot_sha256` directly instead of `**pin.model_dump()` on every `sc.bind()`.
   - `operad/platform/knowledge.py`: replace linear `{b.alias for b in sc.citations() ...}` in `KnowledgeRead.forward` with `O(1)` lookup on `sc._citations` + `database_id` check.
2. **Optional Cross-Process Pinned-Search Cache (`OPERAD_KNOWLEDGE_CACHE_DIR`):**
   - Because upstream Cloud Compass `/compass/search` rejects ~77% of requests under shared Foundry load, add a tiny (~35 LOC), opt-in disk cache keyed by `(revision, source_snapshot_sha256, route, canonical_query)` inside `KnowledgeClient` (enabled when `OPERAD_KNOWLEDGE_CACHE_DIR` is set, bypassed during `cassette.mode == "replay"` so cassette replay semantics remain 100% pure!). That turns repeated pinned benchmark searches across processes from `40–100s` into `<1ms`!
3. **Profile & publish exact microbenchmark table** (import time `python -c "import operad"`, `Sequential`, traced `Workflow`, `Map(5000)`, `DecisionBatchScorer` packing, `ArtifactSidecar.bind/window/receipt`, `to_spec`/`from_spec`).

### 3. Production-Grade Unified Studio UX (`apps/dashboard/`)
Close the exact Wave 2 open items in `apps/dashboard/`:
1. **Live Knowledge Database Discovery (`GET /api/knowledge/databases`):**
   - Query `:18500/healthz` (with fast 2s timeout + graceful empty fallback if offline) and return available Foundry databases + their DuckDB tabular tables, rendered as selectable pills/chips in the **Build** rail (`from_intent`) instead of free-text input!
2. **Richer Evidence, Trace & Decision Inspection (`apps/dashboard/backend` + `frontend`):**
   - Serve `full_prompt` on `/api/runs/{id}/trace` frames using `out.trace.full_prompt(frame)` (resolving `prompt_registry` cleanly!).
   - Expose per-item `Map`/`Loop` frame grouping & iteration selector in the Run inspector.
   - Render calibrated `DecisionOut` probability & entropy bars on `DecisionAgent` / `DecisionBatchScorer` nodes in the Graph & Run inspector!
3. **Real Benchmarks & Pareto Frontier Rail:**
   - Parse `benchmarks/foundry_workflows/{baselines,results}/*.json` (and `Scorecard` JSONs) cleanly in `GET /api/benchmarks` and render:
     - Suite comparison table (Baseline A vs Seed DAG vs `fit(quality)` vs `fit(pareto)` with primary metric, per-stratum deltas, grounding rate, cost µUSD, p50/p95 ms),
     - Interactive SVG **Pareto Frontier scatter plot** (mean cost µUSD on X-axis, primary score on Y-axis, p95 latency encoded by marker size/tooltip) — zero new npm dependencies!
4. **Live `operad.train` Studio Integration Check:**
   - Verify `/api/workflows/{digest}/fit`, `/api/runs/{id}/repair`, and `/api/runs/{id}/blame` cleanly adapt `WorkflowOutput` / `Store` records to `operad.train` (handling both `operad.train.fit`/`repair` and `Blamer` cleanly, with offline API tests + `pnpm typecheck && pnpm build` + headless Chrome DOM verification of all 5 rails!).

---

## Strict File Ownership Boundaries (Wave 3)
- **YOU OWN:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `apps/dashboard/`, `tests/engine/`, `scripts/verify.sh`, `Makefile`.
- **DO NOT TOUCH:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/`.

---

## Exit Gate & Report
1. Run `uv run --no-sync pytest tests/engine apps/dashboard/tests -q`, `pnpm typecheck && pnpm build`, and headless Chrome verification of the built SPA.
2. Run live `Workflow.from_intent()` v3 verification on `t2-ragbench` and `enterpriserag` (delete throwaway scripts afterwards).
3. Commit cleanly on `feature/workflows-engine` and write `.conductor/foundry-workflows/reports/orch-engine-wave3.md` with microbenchmark numbers, `from_intent()` v3 live results vs Baseline A, and Studio UX verification.
