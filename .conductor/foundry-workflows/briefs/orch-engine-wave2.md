# Wave 2 Brief — `orch-engine` (`feature/workflows-engine`)

> **Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-engine` (synced to Wave 1 trunk `feature/foundry-workflows-trunk` including Coordinator seam+speed commit `cd3efe3`).
> **Model discipline:** Delegate coding/reviews/profiling to `opus-5.5` and `sonnet-5.5 (medium)` sub-agents.
> **Mandates:** Zero backwards compatibility; delete all superseded code & leftovers; keep tests lean (invariants only); **never** rebuild unnecessary deps/Rust/Docker/`node_modules`; keep disk clean (`uv run --no-sync`).

---

## Wave 1 Feedback (Excellent Foundation!)
Wave 1 landed cleanly onto trunk (**-73% LOC**, 111/111 tests in `1.66s`, 99.8% live KV-cache hits, 1-call `s1-decision` batching, 0 `pickle`, 0 `strands-agents`). Coordinator already merged `feature/workflows-engine` and landed `cd3efe3` (`Parameter.read/write`, `Example.sample_id`, `Module.all_pinned_rules()`, `WorkflowTrace.edges`/`unfired`, `Loop` `converged=False`, `DecisionAgent` live wire parsing, `agent.context` in `static_prefix`, `"store": False`, persistent cassette fd, token-density `sidecar.window()`).

---

## Wave 2 Mission (Disjoint Engine + Studio/Dashboard Scope)

### 1. Breakthrough B5 — SOTA `Workflow.from_intent()` v2 (`operad/ir/intent.py`, `operad/platform/knowledge.py`, `operad/agents/patterns.py`)
Read `.conductor/foundry-workflows/08-WAVE2-BREAKTHROUGHS.md` (§2–§3, B5):
1. **Enum-grounded Stage-0 `catalog_digest()` (`$0`, `<250ms`):**
   - Add `KnowledgeClient.tabular_values(database_id, table, column, limit=10)` calling `POST /knowledge/tabular/values` on `:18500`.
   - In `catalog_digest()`, fetch top enum values for up to 4 low-cardinality `VARCHAR` columns per DuckDB table (e.g. `statement_type`, `tool`, `status`, `organ_site`, `ko_family`) concurrently so SQL-generating workflows never hallucinate filter literals.
2. **Reusable `$0` deterministic `DraftAuditor` & `VerifiedSynthesizer` pattern (`operad/agents/patterns.py`):**
   - Expose a clean, reusable deterministic `DraftAuditor` (`Fn` or `Module` with `node_kind="transform"`) that checks the active `ctx.sidecar` for:
     - Fabricated markers (`sidecar.unknown_markers(draft)`),
     - Missing required `[C#]`/`[T#]` citations when evidence exists,
     - Retracted/superseded conflict warnings on cited bindings (`b.conflict`),
     - Optional verbatim quote check (`matches_quote()`).
   - Expose `VerifiedSynthesizer(draft_agent, patch_agent=None, max_iter=2)` built purely from `Loop` + `$0` `DraftAuditor` with **fast-finalize on clean audit** (1 LLM call when clean; targeted surgical patch only on hard audit errors — NEVER a blind fresh-context rewriter!).
3. **Lift 3 Composable Macro-Archetypes into `IntentArchitect` (`operad/ir/intent.py`):**
   - `SearchScreenRead`: `KnowledgeSearch(top_k=16)` → `DecisionBatchScorer(s1-decision)` → `KnowledgeRead` (`16:1` receipt-to-verbatim screening).
   - `HybridTabularRetrieve`: `Parallel(KnowledgeSearch, SQLPlanner → KnowledgeTabular)` auto-selected whenever `catalog_digest` exposes relevant DuckDB tables.
   - `VerifiedSynthesizer`: wraps final synthesis in `Loop(max_iter=2)` + `$0` `DraftAuditor` whenever citations/grounding matter.
   - Replace the Plain-RAG bias in `IntentArchitect.pinned_rules` with the Wave-8 topology laws (`08-WAVE2-BREAKTHROUGHS.md` §2.1) and compact goal charters (`<=300` chars per leaf `task`).
   - Verify live against `127.0.0.1:18443` + `127.0.0.1:18500` on 3 real `"Benchmark"` intents (`legalbench-rag` clause extraction, `t2-ragbench` financial calculation with DuckDB table awareness, `enterpriserag` policy/conflict lookup): every synthesized workflow must `build()`, round-trip `to_spec()`/`from_spec()` with identical `spec_digest`, and run live cleanly!

### 2. Engine Speed, Memory & Live Bridge Resilience (`operad/{core,runtime,platform}/`)
1. **Diagnose & crush Knowledge search latency:** In Wave 1, lexical search took 27–60s under load. Profile live `:18500` (`/knowledge/search` with `mode="hybrid"` vs `"lexical"`, `limit`, `per_source`, `/knowledge/tabular/query`) and tune `KnowledgeClient` / `KnowledgeSearch` / `KnowledgeRetrieve` defaults, timeouts, and in-run coalescing (also add a compact LRU/cassette-friendly read path and fast-fail/fallback cleanly on slow upstream endpoints without blocking unrelated lanes).
2. **Trace prompt memory deduplication:** In `WorkflowTrace`, add `prompt_registry: dict[str, str] = Field(default_factory=dict)` keyed by `prompt_cache_key` (or store only the dynamic user suffix on `TraceFrame` when prefix is registered in `prompt_registry`, while keeping a convenience helper `trace.full_prompt(frame)` so `Blamer` and Studio never break and 5,000-item `Map`s drop ~125 MB → <2 MB!).
3. **Per-module cache epoch:** Replace process-global `_epoch` invalidation in `operad/core/parameters.py` + `render.py` + `module.py` with per-module monotonic `_version` (propagating only to registered parent modules, or tracking `(self._version, ...)` cleanly) so mutating candidate B during `wf.fit()` never invalidates cached prefixes/specs on candidate A or judge agents!
4. **Runtime hygiene:** Add optional `slots: SlotRegistry | None = None` override to `run_context()` (`01-CONTRACTS.md` C3.1) and ensure `_CLIENTS` in `gateways.py`/`knowledge.py` keys on `(host, tenant, ...)` so env changes don't return stale clients.

### 3. Unified Studio + Dashboard Consolidation (`07-STUDIO-DASHBOARD-DESIGN.md`)
Execute the cleanup and backend/frontend unification of `apps/dashboard` + `apps/studio` into **one unified app under `apps/dashboard`** (and **delete `apps/studio`** completely when migrated, zero leftovers!):
1. **Backend (`apps/dashboard/backend/`):**
   - Replace all deleted legacy `operad.dashboard` / `operad.runtime.events` / `Trace` imports with the new clean `WorkflowSpec`, `to_io_graph()`, `ObserverBus` dict events, `WorkflowRegistry`, `WorkflowOutput`, and `ArtifactSidecar` citations.
   - Expose crisp REST + SSE endpoints for the 5 unified rails (`Build` / `from_intent`, `Graph` / `to_io_graph` with `s1-decision` + `🔒 pinned_rules` metadata, `Run & Evidence` with `[C#]` citations, `Repair` / `Blamer` stub/hook to `operad.train.repair`, `Fit & Pareto` hook to `operad.train.fit`).
   - Keep backend ultra-DRY and small (target `<=600` LOC total, -75% from legacy combined `dashboard + studio`!).
2. **Frontend (`apps/dashboard/frontend/`):**
   - Reuse existing `node_modules` where present (do NOT needlessly nuke/reinstall unless a package is strictly missing).
   - Unify the 5-rail layout per `07-STUDIO-DASHBOARD-DESIGN.md` (`<CitationText>`, `<EvidenceDrawer>`, `s1-decision` & `🔒 pinned_rules` graph badges, Blame→Fix→Verify drawer, Pareto frontier view).
   - Verify `pnpm typecheck` and `pnpm build` pass cleanly, AND delete `apps/studio` once every retained capability is in `apps/dashboard`.
   - Fix `apps/dashboard/tests/` so `scripts/verify.sh` / lean dashboard tests pass with 0 legacy import errors.

---

## Strict File Ownership Boundaries (Wave 2)
- **YOU OWN:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `apps/dashboard/`, `apps/studio/` (for deletion), `tests/engine/`, `scripts/verify.sh`, `Makefile`.
- **DO NOT TOUCH:** `operad/{eval,optim,train,metrics}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/`.

---

## Exit Gate & Report
Before finishing Wave 2:
1. Run `uv run --no-sync pytest tests/engine -q` + lean dashboard backend tests + frontend `typecheck && build`.
2. Run a quick live smoke verification of **B5 (`Workflow.from_intent()` v2)** on `:18443` + `:18500` across `legalbench-rag`, `t2-ragbench`, and `enterpriserag` (delete throwaway scripts afterwards).
3. Commit cleanly on `feature/workflows-engine` and write `.conductor/foundry-workflows/reports/orch-engine-wave2.md` with:
   - Before/after LOC (engine + `apps/dashboard` + deleted `apps/studio`),
   - Live `from_intent()` v2 topology/cost/latency table across the 3 corpora,
   - Bridge latency profiling findings & fixes,
   - Exact new symbols exposed for `orch-optim` (`DraftAuditor`, `VerifiedSynthesizer`, `tabular_values`, `prompt_registry`, `run_context(slots=...)`).
