# Foundry Workflows — Two-Orchestrator Program Charter (`02-PROGRAM-CHARTER.md`)

> **Program Operating Model:** Modeled after Uthereal's multi-orchestrator programs (`plans/foundry/00-program-ledger.md` and `plans/subq-long-context/`).
> Rather than following a rigid, one-pass micro-script, **the Coordinator** directs **two peer, deeply autonomous Orchestrators (`orch-1` & `orch-2`)** through iterative research-and-engineering waves—auditing, building, profiling, measuring live on the `"Benchmark"` account, diagnosing failure modes, and iterating relentlessly until all five Vision Gates in [`00-VISION.md`](file:///Users/viictorjimenezzz/Documents/uthereal/operad/.conductor/foundry-workflows/00-VISION.md) are achieved at world-class quality and speed.

---

## 1. Agent Hierarchy & Domain Ownership

| Role | Scope & Core Mandate | Workspace & Coordination Rules |
| --- | --- | --- |
| **Coordinator** *(This Agent)* | **Vision Keeper, Contract Homogenizer, SOTA Critic & Quality Gatekeeper.**<br>Owns [`00-VISION.md`](file:///Users/viictorjimenezzz/Documents/uthereal/operad/.conductor/foundry-workflows/00-VISION.md), [`01-CONTRACTS.md`](file:///Users/viictorjimenezzz/Documents/uthereal/operad/.conductor/foundry-workflows/01-CONTRACTS.md), [`03-BENCHMARK-PROTOCOL.md`](file:///Users/viictorjimenezzz/Documents/uthereal/operad/.conductor/foundry-workflows/03-BENCHMARK-PROTOCOL.md), and [`STATUS.md`](file:///Users/viictorjimenezzz/Documents/uthereal/operad/.conductor/foundry-workflows/STATUS.md). Dispatches wave briefs to `orch-1` and `orch-2`, audits code/speed/KV-cache efficiency, enforces anti-gaming & zero-secret rules on live `"Benchmark"` runs, resolves seam changes, and integrates clean milestones. | Spawns `Model: "inherit"` orchestrators and targeted SOTA/audit/profiling helpers; never accepts mocked "green" claims in place of live `"Benchmark"` reality. |
| **Orchestrator 1 (`orch-engine`)** | **Compositional Compiler, Declarative IR, High-Speed Runtime, `GatewaysAI` & `Knowledge` Platform.**<br>Transforms `operad`'s core, structural operators, lifted cognitive patterns (`SelfRefine`, `BestOfN`, `Debate`, `Verifier`, `ReAct`), tool system, `Workflow.from_intent` compiler, `ExecutionContext`, multi-modal `EffectHandler` cassettes, `GatewaysAI` (`gpt-6-luna/terra/sol`, `gpt-5.4-mini/nano`, `s1-decision` + microdollar escrow + KV-cache prefix layout), `ArtifactSidecar` (`[C#]` bijection + deterministic quote verification), `Knowledge` modules (`Search`, `Read`, `Retrieve`, `Tabular`, `Ask`), SDK revision/alias lifecycle, and Studio/Dashboard visual graph & trace UX. | Operates in dedicated worktree/branch or Coordinator-partitioned directories (`operad/{ir,core,runtime,tools,platform,agents}/`, `operad/utils/cassette.py`, `apps/{dashboard,studio,frontend}/`); spawns parallel sub-agents for deep design, implementation, and latency/memory profiling. |
| **Orchestrator 2 (`orch-optim`)** | **Self-Improvement Engine (`evaluate`, `Blamer`, `Pullback`, `repair`, `fit`) & Live `"Benchmark"` Account Proving Ground.**<br>Transforms `operad`'s evaluation and optimization stack into a genuinely SOTA multi-node credit-assignment & optimization engine: full-context `EvalContext` criteria, hard-veto `CitationGroundingLoss`, transparent rubric judges (`draft_loss`), deterministic `"Benchmark"` scorers, topological `Blamer` (with `DATA_GAP` abstention), sparse reverse-DAG `Pullback`, 1-call `wf.repair()`, multi-surface `wf.fit(mode="quality" \| "pareto")` (combining minibatch failure-pattern rule/task tuning, **trace-bootstrapped few-shot `Example` mining**, and joint model-tier/retrieval Pareto search), declarative `Artemis` refactor, and multi-domain live `"Benchmark"` workflows + paired-bootstrap evaluation suites. | Operates in dedicated worktree/branch or Coordinator-partitioned directories (`operad/{metrics,benchmark,optim,train,data}/`, `apps/uthereal/`, `benchmarks/foundry_workflows/`); spawns parallel sub-agents for optimizer R&D, live `"Benchmark"` runs, and statistical ablation analysis. |

---

## 2. Iterative Multi-Wave Philosophy (Outcome-Driven, Not Mechanical)

Each wave follows a closed scientific and engineering loop—**Design $\to$ Build $\to$ Measure Live $\to$ Diagnose $\to$ Breakthrough Iterate**:

1. **Phase I — Clean-Slate Foundation & Seam Lockstep:**
   - Purge legacy structural debt (`pickle` freeze blobs, global singletons, `Agent.forward` monkeypatches, `_ReActState` hacks, phantom tool prompt parameters, context-starved losses, uniform backward broadcast).
   - Stand up the unified `Module[In, Out]` $\leftrightarrow$ `WorkflowSpec` compiler, scoped runtime + multi-modal effect cassettes, `GatewaysAI` (`127.0.0.1:18443`) + `Knowledge` (`127.0.0.1:18500`) + `ArtifactSidecar` integration, and the v1 `evaluate` / `Blamer` / `Pullback` / `repair` / `fit` spine, verified end-to-end offline.
2. **Phase II — Day-0 Live `"Benchmark"` Baselines & Real Cognitive Architectures:**
   - Bring up the shared loopback bridge (`bridgectl.sh`) against the live `"Benchmark"` account (`legalbench-rag`, `t2-ragbench`, `enterpriserag`, `graphrag-medical`, `bright`, `frames`).
   - Author expressive multi-node Pure-Cognitive + `Knowledge` workflows (plus `Workflow.from_intent` synthesis and refactored declarative `Artemis`) and measure **honest Day-0 live numbers** against monolithic `gpt-6-luna` tool-loop and blind meta-prompting baselines.
3. **Phase III — Deep R&D & Breakthrough Hill-Climbing on `fit()`, `repair()`, and Speed:**
   - Driven by real `"Benchmark"` traces and failure forensics—not guesses—both orchestrators iterate aggressively across waves:
     - `orch-engine` profiles and optimizes latency, concurrency slot utilization, `16:1` compact evidence receipts, `s1-decision` high-TPM filtering/routing leaves, KV-cache prefix hit rates (`cached_input_tokens`), and `from_intent` compilation reliability.
     - `orch-optim` stress-tests and sharpens `Blamer` causal attribution (`>= 85%` top-1 + `>= 90%` `DATA_GAP` abstention), trace-bootstrapped few-shot `Example` selection, anti-memorization regularization, and `mode="pareto"` tier downshifting until locked-holdout gains and cost/latency reductions decisively clear all 5 Vision Gates.
4. **Phase IV — Studio Visual Polish, Trunk Convergence & Documentation:**
   - Align Studio/Dashboard visual inspection (`WorkflowSpec` compound DAGs, `[C#]` provenance drawer, `Blame -> Fix -> Verify` & Pareto views), prune any temporary scripts/dead code, update concise nearby documentation, and run full verification sweeps so `operad` is ready to drop cleanly into `uthereal-src/services/foundry/workflows`.

---

## 3. Five Non-Negotiable Program Mandates (Enforced Every Wave)

1. **First-Principles Simplicity & Zero Backwards-Compatibility Bloat:**
   - Obey `AGENTS.md`: minimum code that solves the problem with maximum conceptual clarity. Delete superseded abstractions cleanly rather than wrapping legacy hacks.
2. **Strict Seam Discipline via `01-CONTRACTS.md`:**
   - `orch-1` and `orch-2` integrate through the Coordinator-governed interfaces in [`01-CONTRACTS.md`](file:///Users/viictorjimenezzz/Documents/uthereal/operad/.conductor/foundry-workflows/01-CONTRACTS.md). Any proposed contract improvement is surfaced explicitly to the Coordinator and synchronized across both orchestrators cleanly.
3. **Lean Unit Invariants + Ruthless Live `"Benchmark"` Account Proof:**
   - Keep offline unit tests fast, sharp, and focused on real structural invariants (`FakeLeaf` + multi-modal cassettes). Prove product intelligence, epistemic honesty, and optimizer generalization on **live `"Benchmark"` corpora** under strict `train / dev24 / locked holdout` separation.
4. **Speed, Cost & KV-Cache Discipline:**
   - Track p50/p95 wall-clock latency, exact `cost_microusd`, and `cached_input_tokens` ratio on every benchmark run. System prompts (`role`, `task`, `pinned_rules`, `rules`, `examples`) must stay prefix-stable per invocation so multi-sample runs hit provider KV caches heavily.
5. **Zero Secrets & Anti-Gaming Integrity:**
   - Zero tokens, keys, or credentials ever touch disk, logs, or cassettes. Zero benchmark entity names, doc IDs, or gold answers ever enter workflow prompts or code.
6. **Strict Disk & Compute Resource Hygiene:**
   - Never rebuild dependencies, virtualenvs, Rust toolchains, Docker images, or `node_modules` unnecessarily. Prefer `uv run --no-sync` once `.venv` is synced (and keep `pyproject.toml` lean — dropping `strands-agents`/`boto3` shrinks `.venv` by ~85 MB per worktree). Keep cassettes and traces compact, and delete temporary scratch files promptly.
