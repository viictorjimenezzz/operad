# Wave 4 Brief — `orch-engine` (`feature/workflows-engine`)

> **Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-engine` (synced to trunk `feature/foundry-workflows-trunk` including merged Wave 3 + `09-WAVE3-FORENSICS.md` — **250/250 repo tests green in 3.47s**).
> **Model discipline:** Delegate implementation, profiling, and adversarial review to `opus-5.5` and `sonnet-5.5 (medium)` sub-agents.
> **Mandates:** Zero backwards compatibility; delete all superseded code & leftovers; keep tests lean (invariants only); **never** rebuild unnecessary deps/Rust/Docker/`node_modules`; keep disk clean (`uv run --no-sync`). **NEVER** restart the shared `live_bridge`.

---

## Wave 3 Feedback (Outstanding Engineering!)
Wave 3 merged cleanly onto trunk (**250/250 tests in 3.47s**): `NumericCalcTool`, `KnowledgeExpand`, `OPERAD_KNOWLEDGE_CACHE_DIR`, `-31%` import time, `-28%` traced-graph overhead, `-66%` `KnowledgeRead`, and all 5 Studio rails verified in headless Chrome with 0 console errors!

Now Wave 4 closes the remaining **Gate 1 out-of-the-box win** for `Workflow.from_intent()`, adds PyTorch-grade SDK ergonomics (`save`/`load`/`summary`), expands live proving coverage to `graphrag-medical` & `frames`, and elevates the Studio UI with live `fit()`/`repair()` diff & Gate 1–5 views!

---

## Wave 4 Mission (Disjoint Engine + Studio Scope)

### 1. `Workflow.from_intent()` v4 — Beating Monolithic Out-of-the-Box (Gate 1 Closure!)
Read `.conductor/foundry-workflows/09-WAVE3-FORENSICS.md` and fix the 4 exact engine-pattern bottlenecks identified in Wave 3 (`orch-engine-wave3.md` §2 & `09-WAVE3-FORENSICS.md` F1–F5):
1. **Adaptive `KnowledgeExpand` & Single-Chunk Source Fix (`operad/platform/knowledge.py`, `operad/agents/patterns.py`):**
   - Fix single-element email/record sources not expanding cleanly in `KnowledgeExpand` (ensure full source text is returned up to `window_chars=2400` when a source has 1 chunk!).
   - Make `SearchScreenRead(deep=True)` scale `max_docs` **adaptively** (`min_docs=2, max_docs=6`) based on how many distinct documents pass the `s1-decision` relevance threshold (`>= 0.50`) — slashing latency on focused 1–2 doc questions while fixing multi-doc recall (`0186`, `0189`, `completeness`, `project_related`)!
   - When `HybridTabularRetrieve` is used alongside `SearchScreenRead`, default `SearchScreenRead` to **1-axis `relevance`** (`-60%` screen cost, always 1 fast `0.40s` `s1-decision` call) since tabular metadata already carries authoritative status/policy flags, and broaden `SQLPlanner`'s default guidance so it never emits zero-hit overly-specific `line_item ILIKE` filters (use `company` + `fiscal_year` or enum `item_kind`/`tool`/`status` filters with `LIMIT 25..40`!).
2. **Non-Hedging Complete Synthesis & Sign Invariant (`operad/ir/intent.py`, `operad/agents/patterns.py`):**
   - Add concise general synthesis rules in `compile_plan()` so synthesized writers:
     - Answer every supported part directly instead of hedging *"does not identify..."* (fixes false-abstention hits `0405`, `0311`, `0189`),
     - For quantitative intents, preserve negative signs on stated decreases/declines/losses unless magnitude is requested, and emit final answers clearly via `NumericCalcTool`.
3. **Live Multi-Corpus Proof of `Workflow.from_intent()` v4 (4 Live Corpora!):**
   - Using `OPERAD_KNOWLEDGE_CACHE_DIR` + `record_missing` cassettes, run paired live comparisons of `Workflow.from_intent()` v4 vs Day-0 Monolithic Baseline A on:
     - **`t2-ragbench`** (fresh 12-sample slice from `val`, reporting BOTH official `verified_acc` and raw `numerical_accuracy_tol`, cost µ$, p50/p95!),
     - **`enterpriserag`** (fresh 12-sample slice from `val`, beating Baseline A on accuracy, cost, AND p50/p95!),
     - **2 new `"Benchmark"` corpora (`graphrag-medical` & `frames`, 6 samples each)** verifying `from_intent()` synthesizes valid `HybridTabularRetrieve` / `SearchScreenRead` + `VerifiedSynthesizer` graphs using `graphrag_medical_regimens` and `frames_multihop_entities` and runs cleanly live with `100%` citation grounding!

### 2. SDK Ergonomics & Bundle Persistence (`operad/core/module.py`, `operad/ir/spec.py`, `operad/__init__.py`)
1. **Zero-Pickle Bundle I/O (`Module.save(path)` & `Workflow.load(path)`):**
   - Save/load a `WorkflowBundle` JSON file cleanly with automatic `spec_digest` verification on load (raises `BuildError("schema_drift")` on tampered or mismatched digests!).
   - Supports saving trained/compressed workflows after `wf.fit()` and reloading them in 1 line (`wf = Workflow.load("t2_pareto.json")`).
2. **PyTorch-Style Introspection (`Module.summary() -> str`):**
   - Compact, information-dense ASCII/Markdown table showing every node path, `node_kind`/`composite_kind`, model/tier, trainable parameter count (`requires_grad=True / total`), `pinned_rules` count, and `spec_digest` — super useful for SDK users, debugging, and docs!
3. **Lean Cassette & Engine Speed Polish (`operad/utils/cassette.py`, `operad/platform/gateways.py`):**
   - Benchmark `CassetteSession` load/put latency on 5,000-line JSONL cassettes (fast-path parsing without unnecessary intermediate allocations; add `orjson`-free stdlib fast path) and verify zero regressions across all Wave 3 microbenchmarks.

### 3. Production Studio UX Wave 4 (`apps/dashboard/`)
1. **Live Optimizer Diff & Progress Drawer (`apps/dashboard/frontend/src/repair.tsx` & `pages/workflows.tsx`):**
   - Display real-time SSE job status / parameter diffs (`old -> new`, `🔒 pinned_rules` SHA-256 intact badge, canary delta, grounding vetoes) when `/repair` or `/fit` runs!
2. **Vision Gate 1–5 & Dual-Metric Benchmarks View (`apps/dashboard/operad_dashboard/scorecards.py`, `frontend/src/pages/other.tsx`):**
   - Surface `secondary.verified_acc` alongside `primary_mean` for `t2-ragbench` in `/api/benchmarks`, plus cleanly parse any new Wave 2 result files (`b_seed.*.json`, `baseline_c.*.json`, `pareto_fit.*.json`, `gate3_report.json`) so the Benchmarks rail displays a rich live leaderboard + Pareto scatter!
   - Keep backend + frontend lean, zero new npm dependencies, verify `pnpm typecheck && pnpm lint && pnpm build` + headless Chrome DOM verification with 0 console errors.

---

## Strict File Ownership Boundaries (Wave 4)
- **YOU OWN:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `apps/dashboard/`, `tests/engine/`, `scripts/verify.sh`, `Makefile`.
- **DO NOT TOUCH:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/`.

---

## Exit Gate & Report
1. Run `uv run --no-sync pytest tests/ apps/dashboard/tests -q`, `pnpm typecheck && pnpm lint && pnpm build`, and headless Chrome DOM check.
2. Delete any throwaway scripts before committing cleanly on `feature/workflows-engine`.
3. Write `.conductor/foundry-workflows/reports/orch-engine-wave4.md` with exact live `from_intent()` v4 paired tables across all 4 corpora (`t2-ragbench`, `enterpriserag`, `graphrag-medical`, `frames`), bundle round-trip + microbenchmark numbers, and Studio verification.
