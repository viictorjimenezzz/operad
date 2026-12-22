# Foundry Workflows — North Star Vision & Live `"Benchmark"` Validation Standard

> **Authoritative Vision Constitution for `foundry/workflows` (Refactored in `operad`).**
> Built to stand shoulder-to-shoulder with [`../../plans/foundry/vision/00-overview.md`](file:///Users/viictorjimenezzz/Documents/uthereal/plans/foundry/vision/00-overview.md) and sibling Foundry pillars (`cortex`, `office`, `predict`, `solve`, `research`). Defines *what* `Foundry Workflows` must achieve at world-class quality and *how* Green + Yellow paths are proven live against the Uthereal `"Benchmark"` account—without locking low-level internal implementation recipes.

---

## 1. Why Workflows Exists

Uthereal **`Knowledge`** has proven a foundational capability on hard benchmarks: it ingests massive, heterogeneous corpora and navigates them with structural fidelity and verifiable provenance. Above `Knowledge`, **`Foundry Cortex`** powers reactive human-speed turns (`seconds–minutes`), **`Foundry Research`** runs multi-hour hypothesis-discovery swarms (`minutes–hours`), and **`Predict`**, **`Solve`**, and **`Office`** execute specialized quantitative and deliverable tasks.

Yet **80% of recurring enterprise cognitive work is neither an ad-hoc chat turn nor an hours-long research expedition.** Multi-stage contract & proviso auditing, vintage-aware financial analysis, retraction- & authority-aware policy triage, multi-persona evidence synthesis, and rubric-verified pedagogical generation (`seconds` to `~15 minutes`) are today trapped between two broken extremes:
1. **Brittle, Untrainable Application Glue:** 700–1,200 line imperative Python/TypeScript scripts hardcoded inside product backends—full of fragile regex retries, opaque state dicts, and frozen hand-written prompts that silently rot and cannot be systematically debugged or improved.
2. **Unreliable Freehand Chat Loops:** Asking a single monolithic LLM to re-improvise a 7-step operational procedure on every turn—suffering routing drift, prose-telephone decay, high latency/token burn, and zero repeatability across cohorts.

**`Foundry Workflows` (powered by `operad`) is Uthereal's Compositional Cognitive Compiler & Self-Improving Workflow Engine: it turns structured multi-step reasoning over `Knowledge` into statically verified, blazing-fast, continuously self-optimizing `Module[In, Out]` programs.**

---

## 2. The Ambitious Vision

### 2.1 "PyTorch for Active Epistemic Intelligence" — Compositional Power + 1:1 Declarative Isomorphism
- **Hierarchical `Module[In, Out]` Composition:** Complex 10-stage cognitive architectures compose with the clarity of `torch.nn`—combining a rich standard library of **Cognitive Leaves** (`Reasoner`, `Extractor`, `Classifier`, `RouteClassifier`, `FactFilter`, `EvidencePlanner`, `Critic`, `Safeguard`, plus high-throughput `s1-decision` rubric/filtering leaves), **Higher-Order Cognitive Composites** (`SelfRefine`, `BestOfN`, `Debate`, `Verifier`, `ReAct` as first-class nestable `Module[In, Out]` blocks), **Epistemic & Tool Nodes** (`KnowledgeSearch`, `KnowledgeRead`, `KnowledgeRetrieve`, `KnowledgeTabular`, `KnowledgeAsk`, typed `@tool`s, zero-LLM `Select` projections), and **five closed structural operators**: `Sequential` (`>>`), `Parallel`, `Router` / `Guard`, `Map` (massive parallel collection fan-out), and bounded `Loop(body, until=..., max_iter=K)`.
- **Zero-Token Compile-Time Verification (`wf.build()`):** Symbolic multi-ancestor port tracing verifies every schema wire, branch exhaustiveness, and termination horizon in milliseconds—compiling any Python `Module` tree into a **100% pure-JSON, zero-`pickle`, content-addressed `WorkflowSpec`**.
- **SDK-First Authoring + Intent Synthesis (`Workflow.from_intent`) & Visual Isomorphism:** Developers author workflows ergonomically in the Python SDK *or* synthesize a complete, statically verified, editable `WorkflowSpec` directly from natural-language task intent + live `Knowledge` catalog inspection (`from_intent`, ready for `Cortex` delegation), while Studio UX inspects and debugs the exact same hierarchical compound graph.

### 2.2 Zero Epistemic Decay, Compact Evidence Receipts & Speed by Design
- **Snapshot Pinning & Lossless `ArtifactSidecar`:** Every run pins bound `Knowledge` publications once at ingress (`publication_id`, `revision`, `source_snapshot_sha256`). A run-scoped **`ArtifactSidecar`** holds cryptographic `VerifiedCitationBinding`s (`knowledge-cite-<24hex>`), `KnowledgeTableRef`s, and `StorageFileVersionRef`s while cognitive leaves operate over compact `[C1]..[Cn]` / `T1` / `F1` aliases and `16:1` high-signal evidence receipts—re-hydrating and deterministically verifying numeric & span quotes at every exit boundary (`0%` hex corruption, `0%` float transcription drift).
- **Right-Sized Cognitive & Retrieval Execution:** Pairs white-box, parallelizable, end-to-end trainable `KnowledgeQuery` pipelines (and ultra-fast `s1-decision` / `gpt-5.4-nano`/`mini` leaves) with bounded `KnowledgeAsk` (`knowledge/harness` `quick`/`standard`) for deep cross-reference navigation—maximizing KV-cache prefix stability (`cached_input_tokens`), enforcing fail-closed microdollar budgets (`max_cost_microusd`), and recording unified multi-modal effect cassettes (`record | replay | record_missing`).

### 2.3 Principled Parametrization & Inviolable Safety Invariants
- **Hard Separation of `pinned_rules` vs. Trainable `Parameter`s:** Non-cognitive nodes expose zero phantom prompt parameters. Cognitive leaves separate **`pinned_rules`** (immutable safety, rights, abstention, and citation invariants that *no* optimizer can weaken) from opt-in trainable **`Parameter`s**: `task`, `rules` (`RuleListParameter`), typed few-shot `examples` (`ExampleListParameter[In, Out]`), model/reasoning tier `config` (`ConfigurationParameter` over `gpt-6.1-sol/terra`, `gpt-6-luna`, `gpt-5.4-mini/nano`, `s1-decision`), and discrete retrieval/pattern hyperparameters (`top_k`, search `mode`, `BestOfN.n`, `SelfRefine` threshold).

### 2.4 World-Class Self-Improvement (`evaluate`, `repair`, `fit`) That Beats Hand-Tuning Without Overfitting
- **Full-Context Epistemic & Domain Losses (`wf.evaluate`):** Losses see the complete `EvalContext(input, predicted, expected?, trace, sidecar_citations)`. Built-in **`CitationGroundingLoss`** acts as an un-bypassable lexicographic veto alongside deterministic domain verifiers, transparent rubric judges (`draft_loss`), and human trace ratings.
- **1-Call Surgical Trace Repair (`wf.repair`):** Given one failing run and a critique, topological **`Blamer`** inspects all executed and unexecuted DAG paths to pinpoint the earliest causally responsible node (routing, query formulation, filtering, extraction, or synthesis)—**or honestly abstains with `DATA_GAP` / `CONTROL_FLOW` / `NO_FAULT`** when the `Knowledge` corpus lacks the answer rather than hallucinating facts into prompts. Upstream steps replay from cassette at `$0`, only the blamed node is patched, and canary verification blocks any collateral regression.
- **SOTA Multi-Surface Dataset & Pareto Optimization (`wf.fit`):**
  - **Quality Mode (`mode="quality"`):** Combines **blame-routed reverse-DAG pullback** (minibatch failure-pattern synthesis + anti-memorization guards) with **trace-bootstrapped few-shot `Example` mining** (harvesting verified passing/repaired `(node_in, node_out)` demonstrations directly from execution traces) to deliver genuine out-of-sample accuracy breakthroughs on locked holdout sets.
  - **Pareto Mode (`mode="pareto"`):** Uses sensitivity profiling + joint model-tier downshifting & few-shot/prompt recovery to trace the **Accuracy vs. Microdollar Cost vs. p95 Latency Pareto Frontier**—letting teams prototype at frontier reasoning tiers and compress production cost/latency by 40–70% without sacrificing quality.

### 2.5 Explicit Non-Goals (What Workflows Refuses to Be)
- **Not an arbitrary cyclic `goto` graph:** Refuses unstructured cycles that break static port verification, bounded termination, visual inspectability, and causal backward credit assignment. All iteration lives inside bounded `Loop(max_iter, until)` containers.
- **Not a weight-finetuning cluster or blind prompt mutator:** Never trains model weights, never touches `pinned_rules` or silently rewrites DAG topology during `fit`, and never promotes single-trace overfits that regress validation canaries or epistemic grounding.
- **Not a prose-telephone chain or redundant conversational harness:** Never duplicates `Cortex` or multi-hour `Research` swarms, and never passes raw tables or unverified hex handles through LLM tokens.
- **Not an iPaaS cron / webhook / trigger sprawl (right now):** Focused ruthlessly on SDK-first authoring, intent compilation, fast execution, trace repair, and dataset/Pareto optimization.

---

## 3. Live `"Benchmark"` Account Validation & Continuous Hill-Climbing Standard

Mock unit tests prove plumbing; they **never** prove workflow intelligence or optimizer generalization. `Foundry Workflows` must be driven by a **continuous live benchmarking and hill-climbing flywheel** across the ingested multi-domain databases in the Uthereal **`"Benchmark"` account** (`legalbench-rag`, `t2-ragbench`, `enterpriserag`, `graphrag-medical`, `bright`, `frames`), evaluated with paired bootstrap confidence intervals across **both Green and Yellow Paths**:

### Five Continuous Validation Gates

1. **Gate 1: Live `"Benchmark"` Multi-Architecture Cognitive Suite (Decisive Win Over Monolithic Frontier Agent)**
   - Build and benchmark flagship multi-node Pure-Cognitive + `Knowledge` workflows across diverse `"Benchmark"` domains (including multi-clause legal proviso audit on `legalbench-rag`, vintage- & scale-aware financial derivation on `t2-ragbench`, retraction-aware enterprise policy triage on `enterpriserag`, and multi-hop clinical/technical synthesis on `graphrag-medical` / `bright` / `frames`), testing both Python SDK composition and `Workflow.from_intent` synthesis.
   - **Pass Criteria:** Decisively beats a monolithic single-agent `gpt-6-luna` tool-loop baseline on official deterministic/rubric metrics while achieving lower USD cost and p50/p95 latency via `Map` concurrency and heterogeneous node tiering, with `100%` pure-JSON `WorkflowSpec` fidelity (`0` `pickle`).

2. **Gate 2: Zero Epistemic Decay, Compile-Time Safety & Yellow-Path Resilience Gate**
   - Subject workflows to schema/port mismatches, illegal cycles, `$K` vs. `$M` & prior-year restatement traps (`t2-ragbench`), `is_retracted` / superseded records & `_abs` missing-fact abstention traps (`enterpriserag`), `Loop(max_iter)` non-convergence, cold-start `503` retries, and hard `max_cost_microusd` ceilings.
   - **Pass Criteria:** `100%` zero-token `build()` rejection of invalid graphs; `0%` fabricated `[C#]` citations or numeric quote-boundary violations; `100%` clean abstention on unrecorded policies/facts; deterministic bounded termination under `max_iter` and budget caps.

3. **Gate 3: Topological `Blamer` Precision & Structural-Fault (`DATA_GAP`) Abstention Gate**
   - Evaluate `Blamer` + `wf.repair()` across **40+ failing multi-node traces** on `"Benchmark"` corpora combining real & controlled leaf defects (routing, query formulation, retrieval `top_k`, fact filtering, extraction, synthesis) with non-prompt faults (`DATA_GAP` missing corpus facts, `CONTROL_FLOW` horizon limits, and `NO_FAULT` subjective preferences).
   - **Pass Criteria:** **$\ge 85\%$ top-1 causal node localization** on actionable faults, **`0` collateral edits outside blamed nodes** (`100%` `pinned_rules` integrity), and **$\ge 90\%$ abstention precision** on `DATA_GAP` / `CONTROL_FLOW` / `NO_FAULT` traces.

4. **Gate 4: Out-of-Sample `wf.fit(mode="quality")` Generalization Gate (`Disjoint Train -> dev24 Val -> Locked Holdout`)**
   - Train multi-node workflows on strictly disjoint Wave 11–12 `"Benchmark"` training splits, selecting checkpoints on `*_dev24` validation splits and scoring once under `no_grad()` on locked holdouts—head-to-head against **Day-0 Seed Workflows**, **Blind Whole-Workflow Meta-Prompting** (equal USD budget, no `Blamer`/pullback), and **Unregularized Single-Split Tuning**.
   - **Pass Criteria:** Statistically significant locked-holdout improvement (paired bootstrap) over Day-0 and blind whole-workflow rewriting, `0` leaked training entity names/IDs in optimized prompts, `0` `CitationGroundingLoss` regressions, and `100%` automatic rejection of canary-regressing candidates.

5. **Gate 5: Cost–Quality–Latency Pareto Frontier (`wf.fit(mode="pareto")`) & Multi-Modal Cassette Determinism Gate**
   - Starting from all-`gpt-6-luna` workflows on `"Benchmark"` tasks, run `wf.fit(mode="pareto")` optimizing model tiers (`gpt-6-luna`, `gpt-5.4-mini`, `gpt-5.4-nano`, `s1-decision`), retrieval knobs, and trace-bootstrapped few-shot examples/rules under exact `gateways-ai` microdollar pricing.
   - **Pass Criteria:** Discovers Pareto-optimal workflow revisions achieving **$\ge 45\%$ microdollar cost reduction** and measurable p95 latency reduction at **non-inferior ($\ge -1.0\text{ pp}$) locked-holdout quality**, with **100% byte-identical trace & scorecard replay** under `cassette_context(mode="replay")`.
