# Operad Repository Audit, Deletion Ledger & Performance Bottlenecks (`05-AUDIT-AND-DELETION-LEDGER.md`)

> Baseline Audit on `d9d05c0` (`feature/foundry-workflows-trunk`). Target: cut `operad/` library from **30,442 LOC $\to$ ~9,000–12,000 LOC (-60% to -70%)** and delete bloated legacy test/demo/provider debt while shipping a dramatically faster, zero-`pickle`, zero-`strands-agents` engine.

---

## 1. Hard Deletion Ledger (Zero Backwards Compatibility)

| Owner | Delete Completely | Why |
| --- | --- | --- |
| **`orch-engine`** | `operad/core/freeze.py` (589L), `operad/core/runner.py` (95L), `strands-agents` dependency in `pyproject.toml` | Zero-`pickle` mandate; replace `StrandsRunner` + 8 vendor adapters (`llamacpp`, `lmstudio`, `ollama`, `bedrock`, `anthropic`, `gemini`, `huggingface`) with pooled HTTP/2 `GatewaysAI` (`/v1/responses`, `/v1/chat/completions`, `/v1/decisions`) + clean `ModelClient` protocol. |
| **`orch-engine`** | `operad/agents/reasoning/{react,debate,verifier}.py`, `operad/agents/{coding,conversational,memory}/`, `operad/agents/safeguard/{legacy,pipeline}.py`, `operad/agents/reasoning/components/{bm25_retriever,fake_retriever,retriever,tool_user,chat_reasoner,decontextualizer,reformulator,summarizer,actor,evaluator,planner,reflector}.py`, `operad/algorithms/` (1,919L), `operad/runtime/launchers/` (460L), `operad/utils/ops.py` (487L) | Eliminates `_ReActState` 6-wrapper hack + hardcoded `_leaf_flow` filter in `agent.py`, phantom prompt params on tools/retrievers, unused domains, `.clone()`-heavy imperative loops, and unused subprocess sandbox. Replace with slim `operad/agents/leaves.py` + lifted `Module[In, Out]` patterns in `operad/agents/patterns.py` (`SelfRefine`, `BestOfN`, `Debate`, `Verifier`, `ReAct`). |
| **`orch-engine`** | `apps_uthereal/` (root duplicate 841L!), `apps/demos/` (1,034L, broken `triage_reply`), legacy `examples/` (4,122L), root `demo.py`, `INVENTORY.md`, `ISSUES.md`, `TRAINING.md`, `VISION.md` | Orphaned duplicate shadowing `apps/uthereal/apps_uthereal/`; broken demos & stale docs superseded by `.conductor/foundry-workflows/` + clean final ASD-STE100 docs. |
| **`orch-optim`** | `operad/optim/schedulers/lr.py` (385L), `operad/optim/optimizers/{evo,opro,ape,momentum}.py` (1,347L), `operad/optim/backprop/{backward,grad,traceback,tape}.py` (1,245L+tape), `operad/benchmark/{experiment,regression,suite}.py` (1,001L), `operad/data/active.py` (120L), `operad/train/callbacks/{curriculum,gradclip,logging,promptdrift}.py` + `progress.py` (625L) | Replaces uniform broadcast `backward()`, broken `_router_split`, global `_ACTIVE_TAPE` (which forced 100% sequential batches and had an indented `_dump` bug writing `null`!), PyTorch float LR zoo, and fragmented benchmark wrappers with `EvalContext`, `Blamer`, reverse-DAG `Pullback`, `wf.evaluate()`, `wf.repair()`, and `TBR-GEPA` + Pareto `wf.fit()`. |
| **Both** | Bloated legacy `tests/` (~14,500+ LOC testing deleted backends/Strands/`pickle`/`ops`/`lr`/`sandbox`/`auto_tune`) | Replace with lean, sub-second structural invariant tests (`tests/engine/`, `tests/optim/`, <3,000–4,000 LOC total) + ruthless live `"Benchmark"` account 5-gate validation. |

---

## 2. Strict Disjoint File Partition (`orch-engine` vs. `orch-optim`)

| Orchestrator | Exclusive Directories / Files |
| --- | --- |
| **`orch-engine`** (`operad-engine` worktree, `feature/workflows-engine`) | `pyproject.toml`, `operad/__init__.py`, `operad/ir/`, `operad/core/` (incl. `parameters.py` & `module.py` hooks), `operad/runtime/` (incl. canonical `trace.py`, `context.py`, `effects.py`, `slots.py`), `operad/tools/`, `operad/platform/` (`gateways.py`, `sidecar.py`, `knowledge.py`, `registry.py`), `operad/agents/` (`leaves.py`, `patterns.py`), `operad/utils/` (`cassette.py`, `errors.py`, `hashing.py`), `operad/{dashboard,tracing,cli}.py`, `apps/{dashboard,studio,frontend}/`, `tests/engine/`, plus deletion of root `apps_uthereal/`, `apps/demos/`, legacy `examples/`, stale root `.md`/`demo.py`. |
| **`orch-optim`** (`operad-optim` worktree, `feature/workflows-optim`) | `operad/metrics/`, `operad/data/`, `operad/eval/` (replaces `operad/benchmark/`), `operad/optim/` (`losses/`, `blamer.py`, `pullback.py`, `rewrite.py`, `bootstrap.py`), `operad/train/` (`repair.py`, `fit.py`, `pareto.py`), `apps/uthereal/` (refactored onto declarative `Module` + `GatewaysAI`/`Knowledge`), `benchmarks/foundry_workflows/`, `tests/optim/`. |

> **One-Way Dependency Rule (Zero Circular Imports):** `operad/core/parameters.py` and `operad/runtime/trace.py` live in `orch-engine` (`01-CONTRACTS.md` C1 & C4.2). `operad/core/module.py` lazily dispatches `wf.evaluate()` / `wf.repair()` / `wf.fit()` to `operad.eval` / `operad.train`. Thus `orch-optim` imports `core/ir/runtime/platform` one-way cleanly!

---

## 3. Day-1 Speed & Architecture Fixes

1. **Kill $O(N^2)$ `_dashboard_end_metadata()` overhead:** Never dump `state()`, walk `named_parameters()`, or render prompts 3× on every invoke. Cache static prompt prefix by `param_version` and only serialize heavy dashboard payloads when a dashboard observer is attached.
2. **Eliminate Global `_ACTIVE_TAPE` & Monkeypatch Cassettes:** `ContextVar`-scoped `ExecutionContext` enables full parallel `asyncio.gather` across `Map` items and `evaluate()`/`fit()` batches.
3. **Pooled HTTP/2 `GatewaysAI` + `s1-decision` + `PromptCachePrimer` + Model-Lane `SlotRegistry`:** Drop `strands-agents` per-call allocation; key `SlotRegistry` by `(backend, host, model_lane)` and release Knowledge `Semaphore(4)` *before* `503` backoff sleeps.
4. **Watchlist for Phase IV (`apps/dashboard` & `apps/studio`):** Rewire `apps/studio/operad_studio/training.py` (which imported deleted `Trainer.load`/`freeze_agent`) to pure-JSON `WorkflowBundle` + `wf.repair()`/`wf.fit()`, and keep `to_agent_graph`/`to_io_graph` projections from `WorkflowSpec` clean for `apps/dashboard/operad_dashboard/{agent_routes,runs}.py`.
