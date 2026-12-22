# Orchestrator 2 (`orch-optim`) — Wave 1 Brief: SOTA Self-Improvement Engine (`Eval`, `Blamer`, `Repair`, `TBR-GEPA Fit`, `Pareto`) & Live `"Benchmark"` Day-0 Suite

> **Your Identity:** You are **Orchestrator 2 (`orch-optim`, Herdr pane `w4:p4Q`)**.
> **Exclusive Git Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-optim` (branch `feature/workflows-optim`).
> **CRITICAL:** Operate **exclusively** inside `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-optim`. Never edit files in `/Users/viictorjimenezzz/Documents/uthereal/operad` or `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-engine`.
> **Sub-Agent Hierarchy:** Heavily delegate optimizer R&D, benchmark harness & scorer engineering, live `"Benchmark"` Day-0 baseline execution, and statistical audits across parallel **`opus`** and **`sonnet` (medium)** sub-agents (`Agent` tool). Require concise, information-dense reports.

---

## 1. Mandatory Reading (Inside Your Worktree `.conductor/foundry-workflows/`)
1. `00-VISION.md` — North Star Vision & 5 Live `"Benchmark"` Gates.
2. `01-CONTRACTS.md` — Frozen cross-orchestrator seam with `orch-engine` (C1–C4).
3. `02-PROGRAM-CHARTER.md` — Program mandates (zero backwards compat, DRY minimal LOC, lean tests, anti-overfitting rigor).
4. `03-BENCHMARK-PROTOCOL.md` — Live `"Benchmark"` splits, anti-gaming rules, and Baselines A–C.
5. `04-SOTA-DESIGN.md` — Breakthrough `TBR-GEPA`, trace-bootstrapped few-shot `Example` mining, Teacher-Trace Distillation for `mode="pareto"`, and the 5 deterministic anti-overfitting guardrails (`LeakageGuard`, `pinned_rules` lock, lexicographic `CitationGroundingLoss` veto, `B=2,000` paired bootstrap, `SplitIntegrityGuard`).
6. `05-AUDIT-AND-DELETION-LEDGER.md` — Exact deletion ledger & disjoint file partition.
7. `06-WIRE-AND-SCORERS.md` — Exact live wire contracts for `:18443`/`:18500`, doc-ID alignment gotchas (`legalbench-rag`, `t2-ragbench`, `enterpriserag`), and `bench-hub/scorers/*.py` signatures!

---

## 2. Strict Disjoint File Ownership (Never Touch `orch-engine`'s Directories!)
- **YOU OWN:** `operad/metrics/`, `operad/data/`, `operad/eval/` *(replaces `operad/benchmark/`)*, `operad/optim/`, `operad/train/`, `apps/uthereal/`, `benchmarks/foundry_workflows/` *(new)*, `tests/optim/`, plus deletion of legacy optimization/benchmark files listed in `05-AUDIT-AND-DELETION-LEDGER.md` (`operad/optim/schedulers/lr.py`, `operad/optim/optimizers/{evo,opro,ape,momentum}.py`, `operad/optim/backprop/{backward,grad,traceback,tape}.py`, `operad/benchmark/{experiment,regression,suite}.py`, `operad/data/active.py`, `operad/train/callbacks/{curriculum,gradclip,logging,promptdrift}.py`, `operad/train/progress.py`, and legacy tests for those deleted files).
- **DO NOT TOUCH:** `pyproject.toml`, `operad/__init__.py`, `operad/ir/`, `operad/core/`, `operad/runtime/`, `operad/tools/`, `operad/platform/`, `operad/agents/`, `operad/utils/`, `apps/{dashboard,studio,frontend}/` (owned exclusively by `orch-engine`).
- **Wave 1 Seam Strategy:** Because `orch-engine` is building the new `operad/core/` + `operad/runtime/trace.py` + `operad/platform/` in parallel on its own worktree during Wave 1, program your `operad/{eval,optim,train}/` modules against **clean `Protocol` / structural interfaces matching `01-CONTRACTS.md` (C1–C4)** so your code and lean offline unit tests are 100% self-contained and immediately runnable today—and merge seamlessly onto trunk at Wave 1 end with zero friction!

---

## 3. Wave 1 Mission — Build the SOTA Self-Improvement Engine & Live `"Benchmark"` Day-0 Baseline

1. **Raze Legacy Optimization Bloat (`05-AUDIT-AND-DELETION-LEDGER.md`):**
   - Delete the legacy PyTorch float LR scheduler zoo, trace-blind `evo`/`opro`/`ape`/`momentum` wrappers, uniform-broadcast `backward.py` / `grad.py` / `traceback.py` / buggy global `tape.py`, fragmented `operad/benchmark/{experiment,regression,suite}.py`, `operad/data/active.py`, and Lightning callback boilerplate.
2. **Full-Context Evaluation & Epistemic Veto Losses (`operad/eval/`, `operad/optim/losses/`, `operad/metrics/`):**
   - Implement `EvalContext`, `EvalOutcome`, `Criterion` (`Loss`), `CompositeCriterion` (supporting `veto=True` lexicographic gating), and **`CitationGroundingLoss(veto=True)`** (0 fabricated `[C#]` markers + numeric-boundary `matches_quote()` check).
   - Implement context- & evidence-aware **`RubricJudgeLoss` / `LLMAAJ`** + `draft_rubric_loss(...)`, and `(sample_id, trace_id)`-keyed **`HumanFeedbackLoss`** (fixing the `hash(predicted)` epoch-2 miss bug!).
   - Implement **`evaluate()` $\to$ `Scorecard`** with `B = 2,000` **paired bootstrap significance testing**, `SplitIntegrityGuard`, per-stratum breakdown, citation grounding rate, `cost_microusd`, and `p50/p95` latency (and update `operad/metrics/cost.py` with live `127.0.0.1:18443` `GlobalStandard` fallback pricing + `cached_input_tokens` tracking).
3. **Topological `Blamer`, Sparse Reverse-DAG `Pullback` & Anti-Overfitting `apply_rewrite` (`operad/optim/`):**
   - Build generic **Topological Causal `Blamer`** (`operad/optim/blamer.py`) over `WorkflowTrace` + `WorkflowSpec` implementing the 2-step causal decision (`04-SOTA-DESIGN.md §2.1`):
     1. Structural-fault screen first (`data_gap`, `control_flow`, `external_service`, `no_fault` $\to$ `0` prompt edits!);
     2. Earliest-causal-defect isolation across executed `TraceFrame`s + unfired `Router` branches (natively crediting `RouteClassifier` mistakes and pulling diagnostics back through `Knowledge*`/`ToolNode` to `QueryPlanner`!).
   - Build **`Pullback`** (`operad/optim/pullback.py`) with sparse causal-cone traversal, `0`-LLM `Select` field remapping, `Router` selector credit, `Map`/`Loop` aggregation, and `ConfigurationParameter` credit.
   - Build **`apply_rewrite()` + `LeakageGuard` + `pinned_rules` SHA-256 Lock** (`operad/optim/rewrite.py`): enforces `ListConstraint(max_count=8, item_max_len=160)` on `rules`, hard-rejects any `train_ds` entity/ID/numeric-answer/5-gram leakage into prompts, and guarantees `pinned_rules` immutability.
   - Build **`BootstrapExampleMiner`** (`operad/optim/bootstrap.py`): harvests verified `(node_in, node_out)` demonstrations from passing/`repair`-recovered `train_ds` traces with max-diversity tag coverage and `<= 350` token/example budget.
4. **SOTA `wf.repair()` & `wf.fit(mode="quality" | "pareto")` (`operad/train/`):**
   - **`repair()` (`operad/train/repair.py`):** 1-call `Blame -> Freeze non-targets -> Rewrite -> Cassette record_missing verify + Canary Gate -> RepairReport` (returning `abstained=True` cleanly on `data_gap` / `control_flow` / `no_fault`).
   - **`fit(mode="quality")` (`operad/train/fit.py`):** Full **`TBR-GEPA`** loop (`04-SOTA-DESIGN.md §2.2`): stratified minibatch $\to$ blame-aggregated single-bottleneck selection $\to$ contrastive success-vs-failure reflection + trace-bootstrapped few-shot mining $\to$ per-stratum Pareto archive with module-level crossover $\to$ `B=2,000` paired bootstrap & `CitationGroundingLoss` veto promotion on `val_ds`.
   - **`fit(mode="pareto")` (`operad/train/pareto.py`):** Per-node live `cost_microusd × sensitivity` profiling $\to$ greedy tier/effort/`top_k` compression (`gpt-6.1-terra -> gpt-6-luna -> s1-decision` + `reasoning_effort` + `FINALIZE_ON_CLEAN_AUDIT`) $\to$ **Teacher-Trace Few-Shot Distillation** to recover quality dips $\to$ 3D non-dominated `pareto_front`.
5. **Live `"Benchmark"` Account Dataset Loaders, Deterministic Scorers & Day-0 Baseline A (`benchmarks/foundry_workflows/`):**
   - Build leakage-free dataset loaders (`benchmarks/foundry_workflows/datasets.py`) with verified disjoint `train / val (dev24/dev30) / holdout` splits and `id_datasource -> doc_id` mappers (`06-WIRE-AND-SCORERS.md §3`) for all 3 flagship domains:
     1. **`legalbench-rag`** (`train` from `mini776 - exp96`, `val = dev24`, `holdout = export96 - dev24` [72 Qs]) wired directly to `bench-hub/scorers/legalbench-rag_scorer.py` (**deterministic `union_char_f1`**)!
     2. **`t2-ragbench`** (`train` from `questions_23088.jsonl` disjoint of `dev24`/`exp90`, `val = dev24`, `holdout = export90 - dev24` [66 Qs] + `full300` live-doc-ID panel + Yellow missing-year `_abs` overlays) wired directly to `bench-hub/scorers/t2-ragbench_scorer.py` (**deterministic `numerical_accuracy_tol`**)!
     3. **`enterpriserag`** (`train = 70` + `val = 30` from `dev100`, `holdout = 60` stratified slice of untouched `holdout400`, including `info_not_found` & `conflicting_info` Yellow strata) wired to Enterprise fact-coverage + abstention + `cited_recall` scoring!
   - **RUN LIVE DAY-0 BASELINE A (Monolithic `gpt-6-luna` Tool-Loop Agent against `127.0.0.1:18443` + `127.0.0.1:18500`)** on `val` (`dev24` for `legalbench-rag` & `t2-ragbench`, `dev30` for `enterpriserag`) — recording real Day-0 accuracy/F1, citation grounding rate, mean `cost_microusd`, and `p50/p95` latency into `benchmarks/foundry_workflows/baselines/day0_monolithic.json`! *(Remember: omit `temperature` for `gpt-6-luna`, cap Knowledge concurrency at `Semaphore(4)` with `503` backoff, and zero secrets on disk!)*

---

## 4. Verification & Reporting Gate
1. Write **lean, high-signal invariant tests** under `tests/optim/` covering: `CitationGroundingLoss(veto=True)` (catching fabricated `[C#]` & `$10` vs `$100` boundary mismatches); `LeakageGuard` (blocking `train_ds` entity/ID/5-gram leaks while allowing generic rules) + `pinned_rules` immutability; `SplitIntegrityGuard` (asserting 0 overlap across all 3 `"Benchmark"` splits); `Blamer` structural-fault abstention (`data_gap`/`no_fault`) + `Router` credit; `wf.repair()` canary rollback; `TBR-GEPA` crossover & `Pareto` frontier extraction; and deterministic scorer wrappers on golden fixtures.
2. Commit clean milestone(s) on `feature/workflows-optim` and write a dense Wave 1 completion report to `.conductor/foundry-workflows/reports/orch-optim-wave1.md` (LOC before/after, files deleted/created, invariant test results, exact split counts verified disjoint, and **real live Day-0 Monolithic Baseline A scores, cost, and latency across `legalbench-rag`, `t2-ragbench`, and `enterpriserag`**!).
