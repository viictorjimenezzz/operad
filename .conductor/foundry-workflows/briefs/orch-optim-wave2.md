# Wave 2 Brief — `orch-optim` (`feature/workflows-optim`)

> **Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-optim` (synced to unified trunk `feature/foundry-workflows-trunk` containing BOTH `orch-engine` Wave 1+2 and reconciled `orch-optim` Wave 1 — **202/202 repo tests green in 3.78s**, `operad/` down to 7,875 LOC!).
> **Model discipline:** Delegate coding, benchmarking, and adversarial review to `opus-5.5` and `sonnet-5.5 (medium)` sub-agents.
> **Mandates:** Zero backwards compatibility; delete superseded code & leftovers; keep tests lean (invariants only); **never** rebuild unnecessary deps/Rust/Docker; keep disk clean (`uv run --no-sync`). **NEVER** restart the shared `live_bridge`.

---

## What Just Landed on Your Trunk (Ready to Use Immediately!)
- Reconciled C1–C4 seam across `operad/{core,ir,runtime,platform,agents,eval,optim,train}` (`Parameter.read/write`, `Example.sample_id`, `Module.all_pinned_rules()`, true dataflow `WorkflowTrace.edges` + full-path `unfired`, `Loop` `converged=False`, per-sample isolated `run_context(budget=...)` inside `evaluate()`, unified `matches_quote()`, `FieldCritique` strict-safe `RubricJudge`, `WorkflowTrace.prompt_registry` + `trace.full_prompt(frame)`).
- Ready-to-compose Wave-8 SOTA building blocks from `operad.agents`:
  - `DraftAuditor()` (`$0` deterministic `[C#]`/`[T#]` + `matches_quote()` + typed conflict checker)
  - `VerifiedSynthesizer(draft_agent, patch_agent=None, max_iter=2)` (fast-finalize in 1 LLM call when clean; surgical `PatchIn` only on audit errors!)
  - `SearchScreenRead(database, top_k=16)` (`KnowledgeSearch -> DecisionBatchScorer(s1-decision) -> KnowledgeRead`)
  - `HybridTabularRetrieve(database, catalog=...)` (`Parallel(KnowledgeSearch, SQLPlanner -> KnowledgeTabular)`)
  - `KnowledgeClient` with per-route timeouts, `hybrid -> lexical` fallback, separate lanes, and 256-entry pinned LRU!

---

## Wave 2 Mission — Breakthroughs B1–B4 & Live Gates 1–5 Proving Runs

### 1. Implement Breakthroughs B1–B4 + Studio Hooks (`operad/{optim,train}/`)
See `.conductor/foundry-workflows/08-WAVE2-BREAKTHROUGHS.md` (§3):
1. **B1 — Multi-Fidelity `canary8 -> val_rest` + Upstream-Cassette Suffix Replay (`operad/train/fit.py`):**
   - Partition `val` deterministically into a stratified `canary8` (up to 8 samples, balanced across strata) + `val_rest`.
   - Fast-reject candidates on `canary8` if grounding vetoes increase OR `canary_delta <= -0.02`; only survivors evaluate `val_rest` for the full `B=2,000` paired bootstrap gate!
   - Support an optional `cassette_path` in `fit()`/`repair()` (wrapped in `cassette_context(path, "record_missing")`) so nodes upstream of bottleneck $v^*$ replay at `$0 / <5ms`!
2. **B2 — Closed 6-Tag `Blamer` Taxonomy + Joint Prompt/`criteria`/`axes`/`hyper` Co-Opt (`operad/optim/{blamer,pullback,rewrite}.py`):**
   - Restrict `BlameDecision.failure_tag` to `Literal["retrieval_miss", "precision_spill", "authority_or_vintage", "schema_or_math", "decision_boundary", "capacity", "no_fault"]`.
   - Use `trace.full_prompt(frame)` when available (Wave 2 `prompt_registry` dedup!).
   - Extend `rewrite.propose()` to handle `DecisionAgent.criteria`, `DecisionBatchScorer.axes`, and platform `HyperParameter`s (`top_k`, `mode`) with `LeakageGuard` check on every string leaf!
   - Dispatch `pullback()` so `retrieval_miss` credits platform `hyper` knobs (or upstream `QueryPlanner`), `decision_boundary` credits `criteria`/`axes`/`confidence_threshold`, and `capacity` credits `.config`.
3. **B3 — `$0` `s1-decision` Calibration + Blame-Weighted Pareto Distillation (`operad/train/pareto.py`):**
   - Before live LLM calls in `compress()`, sweep `confidence_threshold ∈ {0.55, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90}` at **`$0 / <5ms`** over logged `TraceFrame` decision outputs to pick the lowest-escalation threshold retaining `>=98%` gold recall.
   - Rank downshift candidates by `cost_share / (1 + blame_count_on_train)` so expensive, rarely-blamed nodes compress first.
   - Add `reasoning_effort` (`medium -> low`) and `top_k` (`16 -> 8`) downshift moves alongside model tier (`sol -> terra -> luna`) + immediate Teacher-Trace `Demo` distillation into down-stepped students!
4. **B4 — Hard-Boundary Contrastive Anchors & Rule Compression (`operad/optim/{rewrite,bootstrap}.py`):**
   - Pair each failing cluster at $v^*$ with the `2–3` **hardest passing anchors** in the same stratum (lowest passing score / highest `DecisionOut.entropy` / highest lexical Jaccard overlap with failures).
   - Add a rule-compression instruction to `RewriteAgent` ("prefer refining/merging an existing rule over appending; remove redundant rules").
5. **Studio Integration Hooks (`operad/train/__init__.py`):**
   - Export `blame(wf, output, **kw)` (returns `BlameVerdict` dict via `Blamer`) and accept optional `on_event: Callable[[dict], None] | None = None` on `repair()` and `fit()` so Studio's `/api/runs/{id}/blame`, `/repair`, and `/fit` endpoints work end-to-end!
   - Also make `Blamer`/`BootstrapExampleMiner` accept a configurable `pass_threshold` (instead of hardcoded `1.0`), and count `blamer`/`rewriter` LLM spend in `Budget` when using `Agent` leaves (via `out.cost_microusd`).

### 2. Flagship Live `"Benchmark"` Workflows & Proving Runs (`benchmarks/foundry_workflows/`)
**CRITICAL BRIDGE HYGIENE:** Cloud Compass `/compass/search` has intermittent upstream 503 contention from sibling Foundry panes (while `:18443` Gateway and `:18500/knowledge/tabular/*` are `<20ms` & 100% healthy). Therefore:
- Always run live workflows inside `cassette_context("benchmarks/foundry_workflows/cassettes/<suite>.jsonl", "record_missing")` with `concurrency=2` on initial cache-warming passes! Once retrieval is recorded in the cassette, ALL subsequent `fit()` / `repair()` / `pareto()` runs replay retrieval in **`<1ms` at `$0`** and hit `:18443` at full speed (`concurrency=8`)!
- Delete any hardcoded user home paths (`datasets.py`: read `UTHEREAL_ROOT` env var with fallback) and add `"store": False` + `"prompt_cache_key"` to `scorers.py:judge_enterprise`.

Deliverables (real live results committed to `benchmarks/foundry_workflows/results/`):
1. **Complete Day-0 Baseline A on `legalbench-rag` (`val`, n=24)** under `record_missing` cassette caching (so all 3 corpora have Baseline A locked).
2. **Build & Run the 3 Seed Cognitive Workflows (`benchmarks/foundry_workflows/workflows.py`, declarative `Module[In, Out]` with ZERO val/holdout-specific rules):**
   - **`T2FinancialWorkflow` (`t2-ragbench`):** `Parallel(SQLPlanner -> KnowledgeTabular(t2_ragbench_financials), SearchScreenRead)` + `@tool` deterministic calculator + `VerifiedSynthesizer` (`DraftAuditor`). Notice `t2_ragbench_financials.statement_type` is `other_schedule` on all rows (inspect `value_raw` & `unit_scale` & `filing_year`, combine with retrieved table text!). **Goal: beat Baseline A `0.7083` decisively (`>= 0.85+`, crush `ConvFinQA 0.286`!) at lower p50!**
   - **`EnterprisePolicyWorkflow` (`enterpriserag`):** `EvidencePlanner` -> `Parallel(Map(KnowledgeSearch), SQLPlanner -> KnowledgeTabular(enterpriserag_operations))` -> `DecisionBatchScorer(s1-decision, axes={relevance, authority_active, has_policy_gate})` -> `KnowledgeRead` -> `VerifiedSynthesizer` (`DraftAuditor`). **Goal: beat Baseline A `0.6976` & `63.2s p50` (`>= 0.82+`, `<25s` p50, cut `20%` false abstention to `<5%`!)**
   - **`LegalSpanWorkflow` (`legalbench-rag`):** `SearchScreenRead` (`s1-decision` axes: `clause_relevance`, `exact_answer_span`, `exception_carveout`) -> `SpanExtractor` -> `$0` deterministic `SpanAligner` (`matches_quote()` exact substring boundary verifier). **Goal: beat Baseline A char-F1 at lower latency & cost!**
3. **Baseline C Ablation (Gate 2):** Run a blind post-hoc fresh-context LLM rewriter ablation on `enterpriserag` `val` vs our `$0` `DraftAuditor` + `VerifiedSynthesizer` fast-finalize, verifying `0%` epistemic decay and verifying our auditor beats blind post-hoc rewriting!
4. **Live Gate 3 — 36–40 Trace Perturbation Suite (`benchmarks/foundry_workflows/gate3_blamer.py`):**
   - Construct 36–40 controlled live/cassette traces across `enterpriserag` + `t2-ragbench` spanning: bad planner query, wrong router branch, bad extractor/synthesizer rule, fabricated `[C9]` citation, `DATA_GAP` (gold doc withheld), and `external_service` (503).
   - Measure real `Blamer(llm=BlamerAgent(...))` top-1 localization accuracy (target **`>=85%`**), `DATA_GAP` abstention rate (target **`>=90%`**), and live `wf.repair()` single-trace surgery (`0` edits on non-blamed nodes, `0` canary regressions).
5. **Live Gate 4 (`wf.fit(mode="quality")`) & Gate 5 (`wf.fit(mode="pareto")`) on `t2-ragbench` & `enterpriserag`:**
   - Run live `wf.fit(mode="quality")` on `train -> val`, then evaluate **ONCE** on **locked `holdout`** (`B=2,000` paired bootstrap, `0` leaked literals verified by `LeakageGuard`, `0` grounding vetoes).
   - Run live `wf.fit(mode="pareto")` starting from a `gpt-6.1-terra` teacher workflow down to compressed `gpt-6-luna` + `s1-decision` + Teacher-Trace Distillation, proving **`>=45%` microdollar cost cut** + p95 latency reduction at **`>= -1.0 pp` holdout parity**, PLUS verify **100% byte-identical cassette replay**!
6. **Refactor `apps/uthereal` (`Artemis`)** onto declarative `Module[In, Out]` + `GatewaysAI` + `Knowledge`, deleting legacy `_TRACER` / old runner hacks and verifying `apps/uthereal` tests pass!

---

## Strict File Ownership Boundaries (Wave 2)
- **YOU OWN:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/`.
- **DO NOT TOUCH:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `apps/dashboard/`, `tests/engine/`. (If you hit an engine bug or need a new engine hook, report it cleanly in your report — do NOT edit engine files!)

---

## Exit Gate & Report
1. Run `uv run --no-sync pytest tests/optim -q` (plus `apps/uthereal` tests) and delete any throwaway scripts.
2. Commit cleanly on `feature/workflows-optim`.
3. Write `.conductor/foundry-workflows/reports/orch-optim-wave2.md` with exact live tables for **all 5 Vision Gates** (Baseline A vs B vs C vs `fit(quality)` vs `fit(pareto)` on `val` and locked `holdout`, Gate 3 Blamer/repair percentages, cassette replay byte-parity check, and top failure forensics to guide Wave 3 hill-climbing!).
