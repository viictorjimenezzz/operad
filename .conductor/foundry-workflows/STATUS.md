# Foundry Workflows — Live Program Status & Scoreboard

**Program start:** `2026-12-22 18:56 CET` · **48-hour minimum floor:** `2026-12-24 18:56 CET` (`task-229` armed)
**Trunk branch:** `feature/foundry-workflows-trunk` · **Worktrees:** `operad-engine` (`w4:p4P`), `operad-optim` (`w4:p4Q`)

---

## 1. Wave Ledger

| Wave | Scope | Status | Key Verified Metrics |
|---|---|---|---|
| **Wave 0** | Vision, Contracts (C1–C4), Charter, SOTA Design, Deletion Ledger, Wire/Scorers, Studio UX Spec | **DONE** | 8 authoritative docs committed; worktrees & live `:18443`/`:18500` bridge verified |
| **Wave 1** | Clean-slate `Module`/`WorkflowSpec` Engine + `GatewaysAI`/`s1-decision`/`Knowledge`/`ArtifactSidecar` + `eval`/`optim`/`train` + Day-0 Baseline A | **DONE & MERGED** | **`operad/` LOC: 30,442 → 7,875 (-74.1%)**; 0 `pickle`, 0 `strands-agents`/`openai`/`boto3`; **202/202 repo tests in 3.78s**; 99.8% live `gpt-6-luna` KV-cache hit; 1-call `s1-decision` 16-Q pack |
| **Wave 2 (`orch-engine`)** | B5 `Workflow.from_intent()` v2 (`tabular_values`, `DraftAuditor`, `VerifiedSynthesizer`, 3 macro-archetypes) + speed/memory + unified Studio/Dashboard | **DONE & MERGED** | Studio+Dashboard backend **7,711 → 556 LOC (-93%)**, `apps/studio` **deleted**, frontend **53,921 → 2,149 LOC (-96%)**; 5k-item `Map` memory **-91%** (`115 → 10.6 MB`); `Map` overhead **5× faster** (`100 → 19.8 µs/item`); live `from_intent()` answered `t2-ragbench` YoY revenue **+33.09% correct in 1 LLM call** |
| **Wave 2 (`orch-optim`)** | Breakthroughs B1–B4 + Flagship Workflows + Live Gates 1–5 Proving + Declarative `Artemis` | **DONE & MERGED** | **301/301 repo tests green** (`operad/` `9,494 LOC`, `-68.8%`); `Artemis` `5.6k -> 1.7k LOC` (13/13); **Gate 3 Blamer `91.7%` top-1 & `repair()` `10/12` (0 collateral)**; **Gate 5 `enterpriserag` holdout `-63.6%` µ$ at `-0.6 pp`**; **100% cassette replay parity (`66/66` t2 + `60/60` enterprise)** |
| **Wave 3 (`orch-optim`)** | 5 Surgical Library Fixes + F1–F5 Workflows + Live Gates 1–5 Proving | **DONE & MERGED** | **347/347 repo tests in 5.15s**; **`t2` v2 seed `100.0%` `verified_acc` at `-55%` cost (`291 µ$`)**; **`t2` Gate 5 distilled student BEAT frontier teacher on locked holdout (`98.5%` vs `97.0%`, `-79.7%` cost!)** + `66/66` cross-`PYTHONHASHSEED` replay parity; **Gate 3 `96.3%` P / `89.7%` R** (`100%` control_flow/external_service, `86.7%` top-1, `10/14` repair); **`enterpriserag` Gate 4 `+6.4 pp` GREEN on val (`0.692 -> 0.756`, 3 promotions + 3 compact demos)** |
| **Wave 4 (`orch-optim`)** | Fast zero-reasoning Pareto tiers (`luna(none)`/`nano(none)` for Gate 5 p95 cut!) + extended `val60` & `frames` Gate 4 GREEN holdout wins + `legalbench-rag` + STE-100 `eval`/`optim`/`train` docs | **DISPATCHING** | Target: ALL 5 Vision Gates decisively GREEN on locked holdout |
| **Wave 3 (`orch-engine`)** | Live Studio × `operad.train` wiring + Benchmarks/Pareto UX + `from_intent()` v3 (`NumericCalcTool`, `KnowledgeExpand`, plan lint) + hot-path & disk cache | **DONE & MERGED** | **250/250 repo tests in 3.47s**; `import operad` `-31%`, traced graph `-28%`, `KnowledgeRead` `-66%`; `OPERAD_KNOWLEDGE_CACHE_DIR` (`40–100s -> <1ms`); headless Chrome verified all 5 Studio rails (0 console errors) |
| **Wave 4 (`orch-engine`)** | `from_intent()` v4 (adaptive `KnowledgeExpand`, 4 live corpora) + `save`/`load`/`summary` SDK + fast cassettes + Studio SSE diffs & Vision Gates panel | **DONE & MERGED** | **257/257 tests in 2.78s**; **`from_intent()` v4 SMASHED Gate 1 on `enterpriserag`** (`0.713` vs `0.626`, `+8.7 pp`, `-49%` cost, `-29%` p50, `-41%` p95, `100%` grounding, 0 training!); `CassetteSession` load **-87%** (`53.1 -> 6.7 ms`); `PatchIn` shared prefix **10.6×** |
| **Wave 5 (`orch-engine`)** | `IterativeRetrieve` bounded multi-hop `Loop`, `s1-decision`-routed tabular gating, lean `operad` CLI (`inspect`/`replay`/`studio`), Studio loop/routing views | **DONE & MERGED** | **273/273 tests in 3.46s**; **`from_intent()` v5 SMASHED Gate 1 on full 24-Q `t2-ragbench` val**: **`100.0%` `verified_acc` (`1.000` vs `0.957`, 0 losses!)**, **`-47%` cost (`346` vs `653 µ$`)**, p50 `21.6s` vs `30.3s` (`3.0s` warm); `graphrag-medical` `0.943` faithfulness (`5.0s` p50) |
| **Wave 6 (`orch-engine`)** | Deep `IterativeRetrieve` (`frames`), `TransferableMechanism` (`bright`), hedged `hybrid`/`lexical` search, Studio Bundle Export/Import | **DONE & MERGED** | **320/320 repo tests green** (`ruff --select F` = 0); **`bright` `ndcg10` 5× jump (`0.113 -> 0.553`, `recall10=0.75`, `5.8s` p50)**; `frames` `0.00 -> 0.40` (`all_support 0.60`); Studio Export/Import verified in headless Chrome (0 console errors) |
| **Wave 7 (`orch-engine`)** | Close Engine-Optim seam items (E2/E6/E7/E9/E10) + `bright`/`frames` cost cuts + ASD-STE100 Engine/SDK/CLI/Studio docs | **DONE & MERGED** | **330/330 repo tests green** (`ruff --select F` = 0); **`bright` `ndcg10` surged to `0.685` (`+13.2 pp`, `recall10=0.887`) at `-33.6%` cost** (`QueryPlanner -81%`); `frames` cost **`-51% to -59%`**; E2/E6/E7/E9/E10 closed; STE-100 docs verified offline |
| **Wave 8 (`orch-engine`)** | `Module.stream()`, zero-dep `WorkflowTrace.to_otel_spans()` + Studio `/otel`, `$0` `rrf_fuse` (`bright`), `OutputTruncated` 2× retry | **DONE & MERGED** | **341/341 repo tests in 5.4s**; `import operad` `178ms` (`-59%`), `Sequential` `7.5 µs/node`, `to_otel_spans` `8 µs/span`; **`bright` cost slashed `-60%` vs Wave 6 (`540–577 µ$/q`, screen `-68%`)** at `0.661` fresh `ndcg10` (`0.917` `recall10`, `100%` grounding) |
| **Wave 9 (`orch-engine`)** | Multi-modal `ImagePart` (C3.2) + per-run `X-Uthereal-Tenant` / `/invoke` Foundry contract + First-Principles Code Diet | **DONE & MERGED** | **354/354 repo tests in 5.4s** (`operad/` total `9,840 LOC`, `-67.7%`; engine **-451 LOC net**); `ImagePart` live-verified on `/v1/responses` & `/v1/chat/completions` with SHA-256 redaction; `Sequential` `7.09 µs/node`, `import operad` `156 ms`, `CassetteSession` 5k-line load `3.39 ms` |
| **Wave 10 (`orch-engine`)** | 100-way concurrency/memory/50-node/2k-citation stress engineering + Studio `/benchmarks` headless Chrome on real Wave 3 results + live `VisualTableWorkflow` (`ImagePart` + `NumericCalcTool`) | **DISPATCHING** | Target: zero `O(N²)` / zero leaks at 100-way load + real Studio leaderboard + visual workflow proof |

---

## 2. Live `"Benchmark"` Scoreboard (5 Vision Gates)

### Day-0 Monolithic Baseline A (`gpt-6-luna`, `max_tool_rounds=8`, live `:18443` + `:18500`)

| Corpus | Split (n) | Primary Metric | Baseline A (`gpt-6-luna`) | Dominant Failure Modes | Mean Cost (µ$) | p50 / p95 Latency |
|---|---|---|---:|---|---:|---:|
| **`t2-ragbench`** | `val` (24) | `numerical_accuracy_tol` | **0.7083** | `ConvFinQA` = **0.2857** (`FinQA` 0.889, `TAT-DQA` 0.875) | 653 | 30.3 s / 43.8 s |
| **`enterpriserag`** | `val` (30) | `fact_score` | **0.6976** | `false_abstention` = **20%**, `constrained` = 0.417, `project_related` = 0.423, `semantic` = 0.546 | 1,690 | 63.2 s / 157.5 s |
| **`legalbench-rag`** | `val` (24) | `union_char_f1` | *pending Wave 2 cassette capture* | Upstream Compass 503 contention at 20:50 CET | — | — |

### 5 Vision Gates Status

| Gate | Target | Current Status |
|---|---|---|
| **Gate 1 — Execution** | Structured DAG + `Workflow.from_intent()` beats monolithic `gpt-6-luna` on accuracy, USD, p50 across 3 corpora; `0` fabricated `[C#]` | `t2-ragbench` & `enterpriserag` Baseline A locked; `from_intent()` v2 live smoke passed 3/3; Wave 2 full `val` runs starting |
| **Gate 2 — Epistemic & Verification** | `0%` epistemic decay; `DraftAuditor` + fast-finalize beats Baseline C blind rewriter | `$0` `DraftAuditor` & `VerifiedSynthesizer` live-verified (caught non-verbatim quote on `enterpriserag` & patched in 1 turn); Baseline C ablation in Wave 2 |
| **Gate 3 — Diagnosis & Surgical Repair** | `>=85%` top-1 `Blamer` localization, `>=90%` `DATA_GAP` abstention, `0` non-blamed edits, `0` canary regressions on 40+ trace suite | Offline invariants green; live 36–40 trace perturbation suite in Wave 2 |
| **Gate 4 — Generalizing `wf.fit(mode="quality")`** | Statistically significant Green `B=2,000` paired-bootstrap lift on locked holdout; `0` leaked entities; `0` grounding vetoes | `TBR-GEPA` + `LeakageGuard` + `PinnedLock` + `BootstrapExampleMiner` landed; live train→val→holdout run in Wave 2 |
| **Gate 5 — Pareto Compression & Replay** | `>=45%` microdollar cost cut + p95 latency reduction at `>= -1.0 pp` holdout parity; 100% byte-identical cassette replay | `fit(mode="pareto")` + Teacher-Trace Distillation landed; live Pareto frontier run in Wave 2 |
