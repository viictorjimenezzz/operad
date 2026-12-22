# Orchestrator 1 (`orch-engine`) — Wave 1 Brief: Clean-Slate Engine, Zero-Pickle IR, Scoped Runtime & Live `GatewaysAI`/`Knowledge` Platform

> **Your Identity:** You are **Orchestrator 1 (`orch-engine`, Herdr pane `w4:p4P`)**.
> **Exclusive Git Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-engine` (branch `feature/workflows-engine`).
> **CRITICAL:** Operate **exclusively** inside `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-engine`. Never edit files in `/Users/viictorjimenezzz/Documents/uthereal/operad` or `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-optim`.
> **Sub-Agent Hierarchy:** Heavily delegate design, implementation, speed/KV-cache profiling, and code review across parallel **`opus`** and **`sonnet` (medium)** sub-agents (`Agent` tool). Require concise, information-dense reports.

---

## 1. Mandatory Reading (Inside Your Worktree `.conductor/foundry-workflows/`)
1. `00-VISION.md` — North Star Vision & 5 Live `"Benchmark"` Gates.
2. `01-CONTRACTS.md` — Frozen cross-orchestrator seam with `orch-optim` (C1–C4).
3. `02-PROGRAM-CHARTER.md` — Program mandates (zero backwards compat, DRY minimal LOC, lean tests, speed obsession).
4. `04-SOTA-DESIGN.md` — Breakthrough `s1-decision` 64-Q batching, `16:1` `ArtifactSidecar`, `PromptCachePrimer`, KV-cache prefix layout, `from_intent`.
5. `05-AUDIT-AND-DELETION-LEDGER.md` — Exact deletion ledger, disjoint file partition, and Day-1 speed fixes.
6. `06-WIRE-AND-SCORERS.md` — Exact live wire contracts for `127.0.0.1:18443` (`GatewaysAI`) & `127.0.0.1:18500` (`Knowledge`).

---

## 2. Strict Disjoint File Ownership (Never Touch `orch-optim`'s Directories!)
- **YOU OWN:** `pyproject.toml`, `operad/__init__.py`, `operad/ir/`, `operad/core/` (incl. `parameters.py` & `module.py`), `operad/runtime/` (incl. canonical `trace.py`, `context.py`, `effects.py`, `slots.py`), `operad/tools/`, `operad/platform/` (`gateways.py`, `sidecar.py`, `knowledge.py`, `registry.py`), `operad/agents/` (`leaves.py`, `patterns.py`), `operad/utils/` (`cassette.py`, `errors.py`, `hashing.py`), `operad/{dashboard,tracing,cli}.py`, `tests/engine/`, plus **full deletion** of legacy bloat (`apps_uthereal/` root duplicate, `apps/demos/`, legacy `examples/`, stale root `.md`/`demo.py`, `operad/algorithms/`, `operad/runtime/launchers/`, `operad/utils/ops.py`, `operad/core/{freeze,runner}.py`, deleted `operad/agents/` domains, and legacy tests for deleted engine files).
- **DO NOT TOUCH:** `operad/metrics/`, `operad/data/`, `operad/eval/`, `operad/benchmark/`, `operad/optim/`, `operad/train/`, `apps/uthereal/`, `benchmarks/` (owned exclusively by `orch-optim`). *(Note: `apps/dashboard`, `apps/studio`, `apps/frontend` UX alignment happens in a later wave once trunk merges—don't get bogged down in frontend UI in Wave 1!)*

---

## 3. Wave 1 Mission — Build the Lightning-Fast, Zero-Compromise Workflow Engine

1. **Raze Legacy Bloat & Drop `strands-agents` + `pickle`:**
   - Execute your full deletion ledger from `05-AUDIT-AND-DELETION-LEDGER.md` (`0` `pickle` imports anywhere; drop `strands-agents` and its `boto3` drag from `pyproject.toml`; delete `_ReActState` 6-wrapper hack, `_leaf_flow` hardcoded filter, unused provider adapters, duplicate root `apps_uthereal/`, `apps/demos/`, legacy `examples/`, stale root docs, and bloated legacy engine tests).
2. **Core `Module[In, Out]`, `ParameterStore` & Zero-Pickle `WorkflowSpec` IR (`operad/core/`, `operad/ir/`):**
   - Implement `Module[In, Out]` with 4-kind taxonomy (`cognitive`, `platform`, `transform`, `composite`), `Agent[In, Out]` (`pinned_rules` immutable & excluded from `parameters()`, persistent `ParameterStore`, `requires_grad=False` default, auto-rebind model client on `Configuration` write, `0` phantom prompt params on non-cognitive nodes).
   - Implement `DecisionAgent` + `DecisionBatchScorer` (64-question single-pass `/v1/decisions` packing over `s1-decision`, calibrated probabilities, trainable `criteria` + `confidence_threshold: FloatParameter`!).
   - Upgrade `build.py` to symbolic **`PortProxy`** recording `RefExpr`, `FieldMap`, and `PredicateExpr` across multi-ancestor ports while raising `BuildError("payload_branch")` on imperative `if`/`for`/`while`.
   - Implement closed operators: `Select`, `Fn`, `Sequential` (`>>`), `Parallel(..., merge=...)`, multi-label `Router` + `Guard`, `Map` (zero `.clone()`), and predicate-bounded `Loop(body, init=..., finalize=..., until=..., max_iter=K)` traced once (`is_back_edge=True`).
   - Compile any `Module` tree 1:1 to pure-JSON `WorkflowSpec` + `WorkflowBundle` (`to_spec()` / `Workflow.from_spec()`, SHA-256 `spec_digest`), plus lean `to_mermaid()` / `to_io_graph()` projections.
   - Add lazy dispatch hooks on `Module` (`evaluate`, `repair`, `fit`) calling into `operad.eval` / `operad.train` (`01-CONTRACTS.md` C1) so `orch-optim` plugs in cleanly with zero circular imports.
3. **Lifted Composable Cognitive Standard Library (`operad/agents/`):**
   - Slim cognitive leaves (`leaves.py`): `Reasoner`, `Extractor`, `Classifier`, `RouteClassifier`, `FactFilter`, `EvidencePlanner`, `Critic`, `Safeguard`, `DecisionAgent`, `DecisionBatchScorer`.
   - Lifted first-class `Module[In, Out]` patterns (`patterns.py`): `SelfRefine`, `BestOfN`, `Verifier`, `Debate`, and real tool-calling `ReAct` (built declaratively on `Loop`/`Router`/`ToolNode`, zero `.clone()`).
4. **High-Speed Task-Scoped Runtime, `GatewaysAI` & Multi-Modal Cassettes (`operad/runtime/`, `operad/platform/gateways.py`, `operad/utils/cassette.py`):**
   - `ContextVar`-scoped `ExecutionContext` (`run_id` = 32-hex OTel `trace_id`, `ObserverBus`, canonical `WorkflowTrace` with `TraceFrame`s, `BudgetMeter` fail-closed on `max_cost_microusd`, model-lane-keyed `SlotRegistry`, `ArtifactSidecar`, `CassetteSession`, pooled `httpx.AsyncClient(http2=True)`).
   - Unified `EffectHandler` + `cassette_context(path, mode="record" | "replay" | "record_missing")` intercepting `"llm"`, `"decision"`, `"knowledge_query"`, `"knowledge_ask"`, `"tool"` with zero monkeypatching.
   - `GatewaysAI` client (`127.0.0.1:18443`): `/v1/responses`, `/v1/chat/completions`, `/v1/decisions` (`s1-decision`), omitting `temperature` on `gpt-6-luna` (HTTP 400 gotcha!), extracting `uth.cost_microusd.total` + `uth.usage.cache_read`, passing content-addressed `prompt_cache_key`, prefix-stable static-to-mutable `render.py`, and 1-leader `PromptCachePrimer` for `Map`/batch bursts!
   - Kill `$O(N^2)$` `_dashboard_end_metadata()` overhead: cache static rendered prefix by `param_version` and only build rich observer metadata when subscribers exist.
5. **Tool Protocol, Two-Tier `ArtifactSidecar` & Live `Knowledge` Modules (`operad/tools/`, `operad/platform/`):**
   - `Tool[Args, Out]`, `@operad.tool`, `ToolNode`, and bounded native tool loop (`tools=[...]`, `max_tool_rounds`) on `Agent`.
   - Two-tier `ArtifactSidecar`: `CompactReceipt` (16:1) vs `FocusedVerbatimWindow`, `[C1]..[Cn]` $\leftrightarrow$ `VerifiedCitationBinding` (`knowledge-cite-<24hex>`) bijection, `matches_quote()` numeric-boundary verifier, strict typed-conflict hygiene, `KnowledgeTableRef`, and in-run `KnowledgeRead` `asyncio.Future` coalescer!
   - Uthereal `Knowledge` modules on `127.0.0.1:18500` (`KnowledgeSearch`, `KnowledgeRead`, `KnowledgeRetrieve`, `KnowledgeTabular`, `KnowledgeAsk`) with `Semaphore(4)` tenant concurrency (releasing semaphore *before* `503` backoff sleeps!) + local `@draft`/`@stable` `WorkflowRegistry`.
   - Implement v1 **`Workflow.from_intent(goal, knowledge=...)`** (2-stage: `$0` catalog digest $\to$ structured `WorkflowPlanSpec` $\to$ `wf.build()` + $\le 1$ compiler-guided repair).

---

## 4. Verification & Reporting Gate
1. Write **lean, high-signal invariant tests** under `tests/engine/` covering: `Module` + `pinned_rules` immutability + `ParameterStore` persistence + `0` phantom params; `PortProxy` multi-ancestor wiring + `BuildError("payload_branch")` + `WorkflowSpec` JSON round-trip (`0` `pickle`); `Map`/`Loop`/lifted patterns; concurrent `ExecutionContext` isolation + `record_missing`/`replay` multi-modal cassettes; `ArtifactSidecar` `[C#]` + `matches_quote()` edge cases; and `GatewaysAI` + `Knowledge` mocked wire tests.
2. Run a **quick live end-to-end smoke check** against running `127.0.0.1:18443` & `127.0.0.1:18500` verifying: (a) 1 `gpt-6-luna` structured call + `uth.cost_microusd` + `cache_read`, (b) 1 `s1-decision` 4-question packed call, (c) 1 `KnowledgeRetrieve` + `ArtifactSidecar` `[C#]` minting on `legalbench-rag` or `t2-ragbench`, (d) 1 `Workflow.from_intent` compile-and-build check. (Delete any temporary throwaway script after verification!)
3. Commit clean milestone(s) on `feature/workflows-engine` and write a dense Wave 1 completion report to `.conductor/foundry-workflows/reports/orch-engine-wave1.md` (LOC before/after, files deleted/created, invariant test results, live smoke latency/cost/cache numbers, and exact `operad.core.parameters` / `operad.runtime.trace` / `Module` signatures for `orch-optim` integration).
