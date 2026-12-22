# Foundry Workflows (`operad`) — Program Ledger & Scoreboard (`STATUS.md`)

**Program State:** `READY_TO_START` (Vision, cross-orchestrator contracts, two-orchestrator program charter, and live `"Benchmark"` protocol locked; awaiting launch signal).

---

## 1. Authoritative Program Documents
- **[`00-VISION.md`](file:///Users/viictorjimenezzz/Documents/uthereal/operad/.conductor/foundry-workflows/00-VISION.md)** — North Star Vision, explicit non-goals, and 5 Live `"Benchmark"` Validation Gates.
- **[`01-CONTRACTS.md`](file:///Users/viictorjimenezzz/Documents/uthereal/operad/.conductor/foundry-workflows/01-CONTRACTS.md)** — Cross-orchestrator architectural seam (`Module[In, Out]`, `PortProxy`/`WorkflowSpec`, `from_intent`, `ExecutionContext`, `GatewaysAI` + `s1-decision`, `Knowledge` + `ArtifactSidecar`, `EvalContext`, `Blamer`/`Pullback`, `repair`, `fit`).
- **[`02-PROGRAM-CHARTER.md`](file:///Users/viictorjimenezzz/Documents/uthereal/operad/.conductor/foundry-workflows/02-PROGRAM-CHARTER.md)** — Coordinator + Two-Orchestrator (`orch-engine` & `orch-optim`) iterative wave operating model and mandates.
- **[`03-BENCHMARK-PROTOCOL.md`](file:///Users/viictorjimenezzz/Documents/uthereal/operad/.conductor/foundry-workflows/03-BENCHMARK-PROTOCOL.md)** — Live `"Benchmark"` account harness (`bridgectl.sh` `:18443` / `:18500`), leakage-free splits, deterministic `bench-hub` scorers, and Baselines A–C.

---

## 2. Two-Orchestrator Stream Status

| Stream | Orchestrator | Core Domain | Current Phase | Latest Milestone / Focus |
| --- | --- | --- | --- | --- |
| **Engine, IR, Platform & Studio** | **`orch-engine`** | `Module[In, Out]`, `PortProxy` $\to$ `WorkflowSpec` JSON, `from_intent`, lifted patterns, scoped runtime & cassettes, `GatewaysAI` (`gpt-*` + `s1-decision`), `Knowledge` + `ArtifactSidecar`, speed/KV-cache, Studio UX | `READY` | Awaiting Wave 1 kickoff |
| **Self-Improvement & Live Benchmarks** | **`orch-optim`** | `EvalContext`, `CitationGroundingLoss` veto, deterministic scorers, topological `Blamer` (`DATA_GAP` abstention), reverse-DAG `Pullback`, `wf.repair()`, SOTA `wf.fit(mode="quality" \| "pareto")` (incl. trace-bootstrapped few-shot mining), live `"Benchmark"` suites | `READY` | Awaiting Wave 1 kickoff |

---

## 3. Live `"Benchmark"` Account 5-Gate Scoreboard

| Gate | Target Pass Standard | Live Measured Result | Verdict |
| --- | --- | --- | --- |
| **Gate 1:** Multi-Architecture Cognitive DAGs (+ `from_intent`) vs. Monolithic `gpt-6-luna` | Decisive win on official metrics + lower USD cost & p50/p95 latency; 100% pure-JSON `WorkflowSpec` (`0` `pickle`) | — | `PENDING` |
| **Gate 2:** Zero Epistemic Decay, `build()` Safety & Yellow-Path Resilience | `100%` invalid-graph catch; `0%` fabricated `[C#]` / quote-boundary drift; `100%` clean `_abs` & `is_retracted` handling | — | `PENDING` |
| **Gate 3:** Topological `Blamer` Precision & `DATA_GAP` Abstention (40+ Traces) | $\ge 85\%$ top-1 causal node localization; `0` off-target edits; $\ge 90\%$ `DATA_GAP`/`CONTROL_FLOW`/`NO_FAULT` abstention | — | `PENDING` |
| **Gate 4:** Out-of-Sample `wf.fit(mode="quality")` Generalization (`Train -> dev24 -> Holdout`) | Paired-bootstrap holdout win over Day-0 & Blind Whole-Workflow Rewrite; `0` leaked train literals; `0` grounding regressions | — | `PENDING` |
| **Gate 5:** Cost–Quality–Latency Pareto (`wf.fit(mode="pareto")`) & Cassette Determinism | $\ge 45\%$ microdollar cost cut + p95 latency cut at $\ge -1.0\text{ pp}$ holdout parity; 100% byte-equal cassette replay | — | `PENDING` |
