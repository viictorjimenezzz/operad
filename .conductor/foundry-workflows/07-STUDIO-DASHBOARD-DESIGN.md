# Unified Foundry Workflows Studio UX Spec (`07-STUDIO-DASHBOARD-DESIGN.md`)

> Wave 3/4 UX Consolidation Blueprint for `orch-engine`. Unifies `apps/dashboard` + `apps/studio` into **one** backend + **one** React/Vite SPA: Python **7,736 $\to$ ~1,800 LOC (-75%)**, Frontend **55,131 $\to$ ~16,000 LOC (-70%)**.

---

## 1. Hard Deletion & Unification
- **Unify into One App (`operad-studio` / `apps/dashboard`):** Delete `apps/studio/` (665L), `index.studio.html`, `main.studio.tsx`, `src/studio/*`, dual Vite build split, duplicate `Dockerfile`/`uv.lock`.
- **Delete Legacy Backend:** `opro_sessions.py`, 10 legacy route files (`debate`, `drift`, `fitness`, `gradients`, `iterations`, `mutations`, `progress`, `sweep`, `tape`, `traceback`), `agent_invoke` (`.clone()`), `to_io_graph_from_json`, and legacy `runs.py` buckets.
- **Delete Legacy Frontend:** `src/components/algorithms/*` (16,342L), `src/layouts/*` + `@json-render/{core,react}`, `src/lib/invocation-columns/*`, dead charts (~2,800L), `InteractiveGraph` (~930L), dead pages.
- **5 Clean Navigation Rails:** `Workflows` (`/workflows`), `Runs` (`/runs/:runId` — Compound Graph + Trace + `[C#]` Citations + **1-Click Blame → Fix → Verify**), `Optimize` (`/fit/:fitId` — `wf.fit()` Quality/Pareto Frontier), `Benchmarks` (`/benchmarks` — 5-Gate `Scorecard`), `Cassettes` (`/cassettes` — Multi-modal effect replay).

---

## 2. Canonical Graph & Trace API Contract

1. **Single Projection (`workflow_spec_to_graph(spec, trace?)` in `operad/ir/view.py`):**
   - Nodes carry `path`, `parent_path`, `node_kind` (`cognitive | platform | transform | composite`), `composite_kind` (`sequential | parallel | router | map | loop | pattern`), `model_tier`, `is_decision_leaf` (`s1-decision` axes + `confidence_threshold`), `pinned_rules` + `pinned_rules_sha256` (`🔒 N pinned` immutable badge), `trainable_params`, `loop_max_iter` / `loop_until_expr`, `map_concurrency`, `router_branches`, and optional `trace_stats` (`executions`, `status`, `latency_ms`, `cost_microusd`, `cached_input_tokens`, `citations_minted`, `decision_summary`, `blamed`).
   - Edges carry `edge_kind` (`data | field_map | router_branch | guard | loop_back`), `field_mappings[]`, and `fired: bool` (unfired `Router`/`Guard` branches stay visible as dashed 35%-opacity edges so humans & `Blamer` see what didn't fire!).
   - Compound ReactFlow containers (`Map` stacked badge + item selector `0..N-1`; `Loop ≤K` dashed container + iteration selector `0..k-1`; `s1-decision` teal card with probability bar chart & escalation counter; `Transform` `$0` pill).
2. **`WorkflowTrace` + `ArtifactSidecar` (`GET /api/runs/{run_id}/trace`):**
   - Returns `pinned_snapshots`, `totals` (`latency_ms`, `cost_microusd`, `budget_cap_microusd`, `cached_input_tokens`), `grounding_audit` (`veto`, `verified_markers`, `unverified_markers`, `quote_mismatches`), `citations` (`C1..Cn` with Tier-1 `compact_receipt`, Tier-2 `verbatim_window`, `knowledge-cite-<24hex>`, `quote_verified`, `conflict_flag`), and `frames: TraceFrame[]`.
   - Frontend `<CitationText>` renders clickable `[C#]` chips (Green = verified, Amber = typed authority conflict, Red pulsing = `VETO`) opening the `<EvidenceDrawer>` sidecar view.
3. **1-Click Blame → Fix → Verify & Pareto Endpoints (Pure-JSON `WorkflowBundle`, `0` `pickle`):**
   - `POST /api/runs/{run_id}/blame` $\to$ `BlameVerdict` (highlights blamed node on graph OR renders honest `DATA_GAP` / `CONTROL_FLOW` / `NO_FAULT` abstention banner!).
   - `POST /api/runs/{run_id}/repair` $\to$ `202 {job_id}` streaming SSE (`blame_done` $\to$ `patch_proposed` [`pinned_rules_sha256` + `LeakageGuard`] $\to$ `cassette_replay_done` [`$0` upstream] $\to$ `canary_verified` $\to$ `finished` `RepairReport`) + `POST /api/repairs/{id}/promote`.
   - `POST /api/workflows/{spec_digest}/fit` (`SplitIntegrityGuard` sync `400` check $\to$ `202 {job_id, fit_id}`) + `GET /api/fits/{fit_id}` feeding upgraded `CostVsQualityScatter` (`ParetoCandidate`s with bootstrap 95% CIs, cost %, p95 latency bubble size, `0` grounding vetoes) + `POST /api/fits/{fit_id}/candidates/{spec_digest}/promote`.
