# orch-optim — Wave 1 Report

**Branch:** `feature/workflows-optim`, base `d20636a`. **Status:** `WAVE_1_DONE` (legalbench-rag Baseline A deferred to Wave 2).

| Commit | Content |
| --- | --- |
| `629fc81` | Deleted the legacy optim/benchmark/train stack; added `operad/eval/seam.py` (C1–C4 Protocols) |
| `6e2ce5b` | Added `Sample` to the seam |
| `cec7167` | Losses, `evaluate` → `Scorecard`, `Blamer`, `pullback`, guarded rewrite, example miner, live pricing |
| `eba3b84` | `apps/uthereal` `apply_fix` moved onto `propose` + `apply_rewrite` |
| `ab0ec3d` | 11 fixes from the independent review of eval/optim |
| `ee1da84` | `operad/train`: `repair`, TBR-GEPA `fit(quality)`, `fit(pareto)` |
| `3195188` | 6 fixes from the independent review of train |
| `25af9bb` | `benchmarks/foundry_workflows`: loaders, scorers, live Day-0 Baseline A |

## 1. LOC and files

- **Owned packages** (`metrics + data + benchmark + optim + train`, plus the new `eval`): 9,926 → 4,040 LOC (−59%).
  - `optim`: 5,361 → 1,499. That includes `parameter.py` (358) and `gradmode.py` (80), which `orch-engine` still imports.
  - `train`: 1,756 → 511.
  - `benchmark`: 1,649 → 617.
  - `data`: 692 → 570.
  - `metrics`: 468 → 435.
  - `eval`: new, 408.
- **Whole `operad/`:** 28,965 → 23,079.
- **Branch diff vs `d20636a`:** 117 files; +2,836 / −17,705. 73 files deleted, 21 added, 23 modified.
- **The new spine is 1,980 LOC.** That covers eval, losses, blamer, pullback, rewrite, bootstrap and train, not counting `parameter.py`/`gradmode.py`.
- **Deleted:**
  - Everything on the deletion ledger.
  - What that left orphaned: `train/{trainer,report,callbacks/*}`, `optim/optimizers/{optimizer,tgd}`, `optim/backprop/rewrite`, the old `optim/losses/*`, and `metrics/judge.py` (a duplicate LLMAAJ).
  - The tests for all of the above.
  - `examples/{03_training,04_evolutionary,06_training_dashboard}.py`. These are in engine's area, but they were broken by these deletions and were already on engine's ledger.
- **Created:**
  - `operad/eval/{seam,evaluate,stats,grounding}.py`
  - `operad/optim/losses/{criterion,grounding,judge,human}.py`
  - `operad/optim/{blamer,pullback,rewrite,bootstrap}.py`
  - `operad/train/{repair,fit,pareto}.py`
  - `benchmarks/foundry_workflows/{datasets,scorers,bridge,baseline_a}.py`, plus `splits/*.json` and `baselines/*`
  - `tests/optim/{fakes,test_eval,test_losses,test_blamer,test_rewrite,test_bootstrap,test_train,test_benchmark_harness}.py` (809 LOC)

## 2. Public API

All of it is written against Protocols in `operad/eval/seam.py`, so it runs offline today with no engine code.

- **Criteria (`operad/optim/losses/`):**
  - `Criterion`, and `CompositeCriterion`, which applies vetoes lexicographically.
  - `CitationGroundingLoss(veto=True)`. A marker is fabricated if it is unknown, lowercase, unresolvable or a range. Quotes may be attributed to adjacent marker groups (`[C1][C2]`, `[C1, C2]`).
  - `matches_quote` lives in `operad/eval/grounding.py` and is pure stdlib. Numeric boundaries are enforced (`$10`≠`$100`, `10%`≠`100%`, `1,000`=`1000`), and it handles ellipses and Unicode minus.
  - `RubricJudgeLoss` and `draft_rubric_loss`. The judge sees the input, prediction, expected answer, cited evidence and a trace summary.
  - `HumanFeedbackLoss`, keyed by `(sample_id, trace_id)` with a fallback to `sample_id` alone. This fixes the `hash(predicted)` miss on epoch 2. Unrated samples get NaN plus the tag `unrated` and are excluded from all means.
- **`evaluate(wf, samples, criterion, baseline=…)` → `Scorecard`:**
  - Reports per-stratum means, veto rate, `citation_grounding_rate`, cost in microusd (mean and total), and p50/p95 latency.
  - Compares against the baseline with a B=2000 `paired_bootstrap` and gives a Green/Yellow/Red verdict.
  - Errors never poison a run: an exception becomes score 0 with the tag `error`, and its cost and latency are kept.
  - `assert_disjoint(**splits)` is the SplitIntegrityGuard.
- **`Blamer(llm=None).blame(ctx, outcome)`** decides in two steps:
  - **Structural screen first:**
    - `external_service`: a 503/429/timeout/connection error.
    - `control_flow`: a loop with `converged=false` or a guard/budget stop.
    - `data_gap`: the gold's numbers (compared via `Decimal`) or salient words are absent from every platform output, and the LLM agrees if one is given.
    - `no_fault`: the sample passed, was unrated, or the LLM judged the critique stylistic.
  - **Then the earliest causal node:** the LLM's choice is checked against the trace, with a heuristic fallback. Blame is then re-credited:
    - a router or its unfired branch → `router.selector`;
    - a transform → its upstream producer;
    - a platform node → its upstream cognitive producer, unless the tag is `hyperparameter`.
- **`pullback(verdict, trace, params)`:**
  - Credits only the blamed nodes' `requires_grad` params; abstaining verdicts give `{}`.
  - Map and Loop frames are merged into one gradient per node.
  - `.config` is credited only for `capacity` and `reasoning_depth` tags.
- **`apply_rewrite` (`operad/optim/rewrite.py`), the only write path:**
  - **`LeakageGuard`** checks every string leaf, including dict criteria. It blocks:
    - train entity sub-spans (≥2 words, with `of`/`de`/`&` connectors);
    - hex/UUID IDs, and other ID-like tokens seen in train;
    - gold numbers;
    - 5-grams from train questions.
    It allows generic rules such as "Report COVID-19 figures as stated."
  - A SHA-256 `PinnedLock` protects `pinned_rules`.
  - Rules are capped at 8 × 160 characters, and over-cap rules are rejected, not truncated.
  - Any rejection triggers a deepcopy rollback.
- **Rewriting and mining:**
  - `propose()` does contrastive reflection: the failure cluster plus passing anchors.
  - `BootstrapExampleMiner` takes train ids only (it raises otherwise), keeps examples ≤350 tokens, picks greedily for tag diversity, and is deterministic.
- **`repair(wf, sample, …)` → `RepairReport`:**
  - On a structural fault it abstains with 0 writes and 0 rewriter calls.
  - Otherwise it edits only the blamed node's params and re-runs. Callers should wrap this in `cassette_context("record_missing")` so upstream calls replay at $0.
  - Canary gate: the failing sample must improve, the canary mean must not drop and grounding vetoes must not rise. A NaN or empty canary is rejected.
  - Rollback is exception-safe. Anchors are empty, so no val data reaches the rewriter.
- **`fit(mode="quality")`, TBR-GEPA:**
  - Each step takes a stratified minibatch and blames the failures. `data_gap` cases are recorded and never edited for.
  - The bottleneck node v* is the target with the highest summed severity. Its merged gradients feed `propose` with up to 3 passing same-stratum anchors, and examples are mined for it.
  - Crossover merges two archive members node by node (A.planner + B.extractor).
  - Promotion on val needs a Green bootstrap (mean_delta > 0 and p_ge_zero ≥ 0.85, ties counted half) and no rise in grounding vetoes.
  - The archive keeps ≤6 per-stratum non-dominated members and always keeps the best.
  - The budget fails closed; overshoot is bounded by one evaluation.
- **`fit(mode="pareto")`:**
  - Profiles each node's share of cost, then downshifts one step along `sol → terra → luna → s1-decision`. Only `*.selector` nodes may go to s1-decision.
  - Accepts a candidate when mean_delta ≥ −0.010 vs the teacher and cost_cut ≥ 15%.
  - On a dip of −1.0 to −4 pp it runs teacher-trace distillation and re-gates.
  - Returns the 3D (quality, cost, p95) non-dominated front, capped at 6.

## 3. Verification

- **Lean invariant tests:** `tests/optim` has 97 passing in about 1 s, from 809 LOC. They cover the invariants the brief lists in §4.1:
  - the grounding veto, including `$10` vs `$100`;
  - leakage blocking plus allowing generic rules;
  - pinned-rule immutability and rollback;
  - split disjointness on all 3 suites;
  - Blamer abstention (`data_gap`/`no_fault`/`external_service`) and router and planner credit;
  - pullback sparsity;
  - `repair` abstention, fix and canary rollback;
  - TBR-GEPA promotion, leak rejection and crossover;
  - the Pareto gate, distillation and frontier;
  - scorer wrappers on golden fixtures.
- **Full suite:** `uv run pytest tests/` gives 903 passed, 16 skipped, 1 failed. The failure is `tests/runtime/test_dashboard_transport.py::test_parent_run_id_set_inside_algorithm_scope`, in engine's area, and it already failed at `d20636a`. `import operad` works.
- **apps/uthereal:** 247 passed, 1 skipped, 1 failed. The failure is `test_cli_run_missing_entry_returns_2`, and I confirmed it also fails at `d20636a`.
- **Two independent opus reviews:**
  - eval/optim: 12 findings, 11 confirmed. All 11 were fixed in `ab0ec3d`. The plausible one was also addressed: tuple rules are normalised and the rollback uses deepcopy.
  - train: 6 findings, 5 confirmed. All were fixed in `3195188`.

## 4. Splits

The manifests store IDs only and are regenerated deterministically; the loader asserts they match the regeneration. Gold answers are read at runtime from the read-only sources.

| Suite | train | val | holdout | Pairwise overlap |
| --- | --- | --- | --- | --- |
| legalbench-rag | 64 (16 × cuad/maud/contractnli/privacy_qa, from mini776 − export96 − dev24) | 24 (dev24) | 72 (export96 − dev24) | 0 / 0 / 0 |
| t2-ragbench | 60 (20 × FinQA/TAT-DQA/ConvFinQA, from questions_23088 − dev24 − export90 − full300) | 24 (dev24) | 66 (export90 − dev24) | 0 / 0 / 0 |
| enterpriserag | 70 (dev100, stratified by question_type) | 30 (dev100) | 60 (stratified from full − dev100) | 0 / 0 / 0 |

## 5. Live Day-0 Monolithic Baseline A (val, real runs on 2026-12-22)

Setup: one `gpt-6-luna` agent, no `temperature`, `max_tool_rounds=8`. Its tools are `knowledge_search`, `knowledge_read` and `knowledge_tabular`, called through `127.0.0.1:18443` and `:18500`. Knowledge calls are limited to `Semaphore(4)` with 503 backoff. Cost is the live `uth.cost_microusd.total`. The prompt is generic and was not tuned on val. Results are in `benchmarks/foundry_workflows/baselines/day0_monolithic.json`, with per-sample records in `day0_monolithic.<suite>.val.jsonl`.

| Suite | n | Primary | Secondary | Grounding | Mean cost (µ$) | Total (µ$) | p50 / p95 latency | Cached-in ratio | Errors |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2-ragbench | 24 | **0.7083** `numerical_accuracy_tol` | alt_gold 0.750, retrieval_r10 0.958, cited_recall 0.958; FinQA 0.889 / TAT-DQA 0.875 / **ConvFinQA 0.286** | 1.00 | 653 | 15,665 | 30.3 s / 43.8 s | 36% | 0 |
| enterpriserag | 30 | **0.6976** fact_score | all_facts 0.448, cited_recall 0.915, zero_extra 0.70, false_abstention 0.20; constrained 0.42 / project_related 0.42 / semantic 0.55 | 1.00 (1 sample without citations) | 1,690 (+5,493 judge total) | 50,711 | 63.2 s / 157.5 s | 71% | 1 |
| legalbench-rag | — | **not measured** | — | — | — | — | — | — | — |

**legalbench-rag is deferred to Wave 2.** From about 20:50 CET, `POST :18500/knowledge/search` hung on every corpus while `/head` and `:18443` stayed healthy. The Coordinator confirmed upstream `/compass/search` 503 contention. Both `--limit 2` smoke samples ended in `ConnectError` after about 448 s and scored 0, so they are discarded and not reported as a score. Wave 2 will capture this suite under `record_missing` cassette caching. Total live spend: about 72k µ$ (~$0.07) across agent and judge.

**Deterministic vs LLM scoring:** legalbench (`union_char_f1`) and t2 (`numerical_accuracy_tol`) use the bench-hub scorers and are fully deterministic. For enterpriserag, abstention and `cited_recall` are deterministic, while fact coverage uses a `gpt-6-luna` judge with a fixed generic prompt; its cost is recorded separately.

**Early signals for Gate 1 and Wave 2:**
- ConvFinQA (0.29) is the clear t2 bottleneck.
- On enterpriserag, false abstention (0.20) and the constrained and project strata are weak.
- Monolithic p95 is 44–158 s, which leaves a lot of room for `Map` concurrency and s1-decision tiering.

## 6. Seam reconciliation for the Coordinator (merge items)

I read `operad-engine` without editing it. The differences:

1. **Graph edges:** the engine keeps them on `WorkflowSpec.edges` (`EdgeSpec`), not on the trace. Router frames carry `fired_branches` and `unfired_branches` as names, with paths built as `join(router_path, name)`. The seam's `WorkflowTrace.edges` / `.unfired` need a 10-line adapter built from `wf.to_spec()` plus the frames, or the engine adds `edges` to the trace. **Proposal:** the Blamer receives the spec edges.
2. **`Workflow.pinned_rules()`:** the engine has no such method; the value is an attribute on `Agent`. **Proposal:** a `Module.pinned_rules()` that walks the tree.
3. **Parameter shape:** the engine's `Parameter` uses `.set`/`.name`, while the seam uses `.write`/`.path`. The engine's kind is `"config"`, while `pullback` credits `"configuration"`. **Proposal:** settle on one naming.
4. **`Example`:** the engine's `Example` has no `sample_id`. `apply_rewrite` requires a train `sample_id` on every example to block val/holdout demos. **Proposal:** add an optional `Example.sample_id`.
5. **Proposed `TraceFrame` fields:**
   - Loop and Guard frames: `converged`, `iterations`, `max_iter`, `stopped_by`.
   - `error` is already present in the engine.
6. **Proposed fields on `Citation` (VerifiedCitationBinding):** `marker` and `text`.
7. **`matches_quote`:** it is in `operad/eval/grounding.py` so the sidecar can import it. If `operad/core` importing `operad.eval` creates a cycle, move it to `operad/utils/`.
8. **Still pointing at `operad.benchmark`:** engine-owned `operad/__init__.py` and `runtime/replay.py` import it, so I kept `benchmark/{dataset,entry,evaluate,aggregated,sensitivity}`. At merge, switch those imports to `operad.eval` and delete `operad/benchmark/`. `core/agent.py` still lazily imports `optim.parameter`/`gradmode` and the deleted `MetricLoss` and auto_tune optimizers. These are dead once engine's rewrite lands. `apps/studio/operad_studio/training.py` imports the deleted Trainer and TGD; it is engine's Phase IV rewire.

## 7. Deviations and open issues

- **Bootstrap ties:** `p_ge_zero` counts ties as half. A literal `P(Δ≥0)` would Green-promote a single improved sample when the other 99 are ties.
- **Distillation window:** it runs from −1.0 to −4 pp, not −1.5. Dips the −1.0 pp gate would reject still get a distillation retry.
- **Pass threshold:** "passing" for Blamer and miner is still a hard-coded score of 1.0 with no veto; it should come from the criterion in Wave 2.
- **Budget:** LLM spend by the blamer and rewriter isn't counted in `spent_microusd` yet.
- **Pareto downshift:** only the model is downshifted. `reasoning_effort`/`top_k` need an injected `downshift`, and model aliases such as `luna` are not resolved.
- **`operad/optim/__init__` loads lazily:** `core.agent` imports `optim.gradmode` at load time. Make it eager once engine's core drops that import.
- **apps/uthereal:** it runs on the new optim write path through a local `_TargetWorkflow` adapter with an empty `LeakageGuard`, because the app has no train set. Moving it onto declarative `Module`, `GatewaysAI` and `Knowledge` needs engine's core, so it is a Wave 2 item.
- **Not yet built: `Artemis` refactor and Baseline B/C.**

## 8. Wave 2 plan (orch-optim)

1. Run legalbench-rag Baseline A on dev24 under `record_missing` cassettes.
2. Merge the seam adapters from §6 against engine's `WorkflowTrace` and `Parameter`.
3. Build seed workflows for Baseline B (04 §3) and the Baseline C blind rewriter.
4. Assemble the 36-trace Blamer/repair suite on enterpriserag for Gate 3.
5. Run the first `fit(quality)` train → dev24 → holdout run (Gate 4), then `fit(pareto)` from all-luna (Gate 5).
