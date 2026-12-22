# Foundry Workflows — Live `"Benchmark"` Account Protocol (`03-BENCHMARK-PROTOCOL.md`)

> **Mandatory Anti-Gaming & Zero-Secret Rules (All Wave 3 Agents Must Obey):**
> 1. **Zero Secrets on Disk or Logs:** Never write bearer tokens, API keys, or credentials to files, cassettes, or stdout. `live_bridge.py` (`bridgectl.sh`) mints Azure Cognitive Services (`az`) and Cloud External ID (`uthereal` CLI) tokens strictly in memory.
> 2. **Strict Train / Val / Holdout Isolation (`bench-hub/PROTOCOL.md`):**
>    - `train_ds` (seen by `wf.fit` forward/backward passes): drawn **exclusively** from Wave 11–12 expanded pools after **removing every question ID** present in `*_dev24.json`, `15Q` panels, and Phase-1 `90–96 Q` / `full300` / `enterpriserag` 400Q holdout files.
>    - `val_ds` (used for `BestCheckpoint`, `EarlyStopping`, `wf.repair` canary gate, and Pareto frontier selection): pinned `bench-hub/splits/*_dev24.json` (or `enterpriserag` 30Q stratified slice of `dev100`).
>    - `holdout_ds` (evaluated **under `no_grad()` only** for milestone gate reporting): Phase-1 `90–96 Q` sets (`bench-hub/exports/*/raw/questions.jsonl`) and locked `enterpriserag` holdout slice.
> 3. **Zero Corpus Memorization:** Never hardcode company names, contract filenames, entity IDs, or benchmark question substrings in node prompts (`role`, `task`, `rules`, `pinned_rules`) or code. `apply_rewrite()` enforces an automatic entity/literal leakage check against `train_ds`.

---

## 1. Turnkey Live Infrastructure on This Mac (`bridgectl.sh`)

Do **not** reinvent auth or Cloud proxy scripts. Reuse the verified Foundry Loopback Bridge at `/Users/viictorjimenezzz/Documents/uthereal/plans/foundry/benchmarks/harness/`:

```bash
# Start or verify the shared loopback bridge (127.0.0.1:18443 Gateway + 127.0.0.1:18500 Knowledge/Storage)
/Users/viictorjimenezzz/Documents/uthereal/plans/foundry/benchmarks/harness/bridgectl.sh start
/Users/viictorjimenezzz/Documents/uthereal/plans/foundry/benchmarks/harness/bridgectl.sh status
```

### Standard Environment Variables for Live `operad` Benchmark Runs
- `GATEWAYS_AI_URL=http://127.0.0.1:18443`
- `KNOWLEDGE_QUERY_URL=http://127.0.0.1:18500`
- `KNOWLEDGE_HARNESS_URL=http://127.0.0.1:18500`
- `STORAGE_URL=http://127.0.0.1:18500`
- Default tenant header: `X-Uthereal-Tenant: 722917c9-4a07-8cea-8136-a856c1e7254c` (`"Benchmark"` account `acct_ad9de7fe1caa3db378f4101b0038fe866a4ab72625675618e2d421fbc1c9465f` on `uthereal` stamp).

### Pinned Live `"Benchmark"` Publications (`/Users/viictorjimenezzz/Documents/uthereal/plans/foundry/benchmarks/research/pubs.json`)

| Slug | Domain | Native `database_id` | `publication_id` | `revision` | `source_snapshot_sha256` | DuckDB Tabular Panel (on `:18500`) |
| --- | --- | --- | --- | --- | --- | --- |
| `legalbench-rag` | `legal` | `a3bc989b-916c-4b57-a937-d505ce4e36f8` | `1d0dad3d-95f3-43f4-8cee-ec00bdc6a6eb` | `efd15cadbc735fee8a6b734b753eb98a` | `914128906da349eede67fddfb065fa0fde41ab136ca4940b20ce67f35095fb04` | — (714 contracts, `1.79M` KOs) |
| `t2-ragbench` | `financial_filings` | `125ad4d1-55dd-4aeb-8ce4-6b13f5658f48` | `9db8d74f-b6ce-47d3-89b2-ee0ad1c1e077` | `9f718082b9a35b3e86fd470344fb71dc` | `79a0b32d3a68b893dc2932a22a08b573133410835c783bc69b92dec47525ece6` | `t2_ragbench_financials` (7,293 rows) |
| `enterpriserag` | `enterprise` | `7868ee91-a2dc-421b-88f7-3831e64ec626` | `7f18a54f-44b9-442d-b248-35fe0468c2ce` | `0867cf339c2f5caab8f242a7af202aee` | `e5d3707a32b70fdb50316334e6793a25de1042d0285e0fd3481237d392f0aa26` | `enterpriserag_operations` (2,254 rows) |
| `graphrag-medical` | `clinical` | `06d11175-3335-458c-b996-1cb202b21916` | `d5528ff7-7f29-4d9f-b61f-1e9eebbf1232` | `bc678ce900855fdfb9bdec3fff7ee699` | `a295f298ed9fa9e08d5859cb54daec5b6a5e0eba347237f058a93d9a4ea57edd` | `graphrag_medical_regimens` (3,749 rows) |
| `bright` | `technical_reasoning` | `f4a86cef-6f12-4db6-8515-08f6e2009b8d` | `220a8ab6-cd62-4e07-818f-8f98c1cb820d` | `a2e16cb748675d31baf63aa635750b46` | `a726eec94cadf0171397778de64465c804687a8eac887d0b482bce8306b4b9c5` | — (2,750 docs, 12 domains) |
| `frames` | `encyclopedic` | `2d02eb51-7304-42be-bf15-2314309679cf` | `cd1e4220-3e8f-4a92-a5e2-5c96dcba3ce1` | `79d85774e38354ab89ea18f64119d597` | `b1eca457f2210f2241f0a02f97a6bf151c081c76c6d10ff8f95d5a0cfa6e4a80` | `frames_multihop_entities` (5,400 rows) |

> **Cold-Start Note:** First query against a cold 12–38 GB publication on `knowledge-query-uth` may return `503` while hydrating; `Knowledge*` nodes must retry `503` with `2s -> 5s -> 10s` backoff (up to 60s) and bound per-tenant concurrency to `Semaphore(4)`.

---

## 2. Canonical Model Tiers & Live Loopback Pricing (`127.0.0.1:18443` `GlobalStandard`)

> Always record and optimize against the **live `x-uth-cost-microusd` / `uth.cost_microusd.total`** returned by `127.0.0.1:18443` (see `06-WIRE-AND-SCORERS.md`). Note that on `:18443`, `s1-decision` (`$0.042/$0`, 15M TPM, 64 Qs/call) is the cheapest cognitive primitive and `gpt-6-luna` (`$0.10/$0.50`, `$0.01` cached) is cheaper than `gpt-5.4-nano`/`mini` — so Pareto compression follows the true live cost/latency lattice (`gpt-6.1-sol` $\to$ `gpt-6.1-terra` $\to$ `gpt-6-luna [medium/low/none]` $\to$ `s1-decision`)!

| Tier Alias in `operad` | `gateways-ai` Model ID | `uthereal-foundry` Deployment | Live Bridge Pricing (`in / cached / out` USD per 1M tok) | Typical Workflow Role |
| --- | --- | --- | --- | --- |
| `decision` | `s1-decision` | `decision-1-1-prod` | `$0.042` / — / `$0.00` (64 Qs/call, 15M TPM) | `DecisionAgent` & `DecisionBatchScorer` (chunk screening, routing, authority/proviso gating) |
| `balanced` / `luna` | `gpt-6-luna` | `gpt-6-luna-prod` | `$0.10` / `$0.01` / `$0.50` *(omit `temperature`!)* | Default high-speed cognitive leaf (`QueryPlanner`, `Extractor`, `Synthesizer`, `RewriteAgent`) |
| `nano` | `gpt-5.4-nano` | `gpt-5.4-nano-prod` | `$0.20` / `$0.02` / `$1.25` | Fast low-latency alternative leaf |
| `fast` / `mini` | `gpt-5.4-mini` | `gpt-5.4-mini-prod` | `$0.75` / `$0.075` / `$4.50` | Structured extraction / judge alternative |
| `thinking_high` / `terra` | `gpt-6.1-terra` | `gpt-6.1-terra-prod` | `$1.00` / `$0.10` / `$5.00` | `Blamer`, `RubricJudgeLoss`, `IntentArchitectAgent`, hard multi-hop synthesis |
| `frontier` / `sol` | `gpt-6.1-sol` | `gpt-6.1-sol-prod` | `$2.00` / `$0.20` / `$10.00` | Ceiling reference / deep diagnostic teacher |

---

## 3. Datasets, Splits & Official Scorers for Wave 3 Flagship Suites

| Suite | `train_ds` Source (Disjoint IDs Verified!) | `val_ds` (`dev`) | `holdout_ds` (Locked Test) | Primary Scorer & Diagnostic Tags |
| --- | --- | --- | --- | --- |
| **W3-A: Legal Clause & Proviso Audit (`legalbench-rag`)** | 64 stratified Qs (`16 × {cuad, maud, contractnli, privacy_qa}`) from `/Users/viictorjimenezzz/Documents/uthereal/bench-import/analysis/legalbench-rag/wave11-full6889q/official_legalbench_rag_mini_776.json` excluding all `dev24` & `96 Q` IDs | `/Users/viictorjimenezzz/Documents/uthereal/bench-hub/splits/legalbench-rag_dev24.json` (**24 Q**) | `/Users/viictorjimenezzz/Documents/uthereal/bench-hub/exports/legalbench-rag/raw/questions.jsonl` (**96 Q** minus `dev24` = **72 Q** pure holdout, or full `96 Q` tagged) | `/Users/viictorjimenezzz/Documents/uthereal/bench-hub/scorers/legalbench-rag_scorer.py` (**Deterministic Char-Span Precision / Recall / F1**) + `CitationGroundingLoss` (`span_missing_proviso`, `span_overbroad`, `wrong_contract_doc`) |
| **W3-B: Financial Vintage & Scale Derivation (`t2-ragbench`)** | 60 stratified Qs (`20 × {finqa_multistep, tatdqa_hybrid, convfinqa_derived}`) from `/Users/viictorjimenezzz/Documents/uthereal/bench-import/evals/t2-ragbench/full300/questions.jsonl` excluding all `dev24` & `90 Q` IDs (+ 8 Yellow missing-year `_abs` overlays) | `/Users/viictorjimenezzz/Documents/uthereal/bench-hub/splits/t2-ragbench_dev24.json` (**24 Q** + 6 Yellow overlays) | `/Users/viictorjimenezzz/Documents/uthereal/bench-hub/exports/t2-ragbench/raw/questions.jsonl` (**66 Q** pure holdout outside `dev24` + 10 Yellow overlays) | `/Users/viictorjimenezzz/Documents/uthereal/bench-hub/scorers/t2-ragbench_scorer.py` (**Deterministic Numeric EM `±0.5%` / Scale- & Sign-Aware**) + `CitationGroundingLoss` (`unit_scale_mismatch`, `wrong_vintage_restatement`, `sign_flip`, `false_positive_on_abstention`) |
| **W3-C: Enterprise Policy, Retraction & Surgical Repair (`enterpriserag`)** | 60 stratified Qs from `dev100` (`/Users/viictorjimenezzz/Documents/uthereal/uthereal-src` / `bench-import/evals/enterpriserag/`) | 30 stratified Qs from `dev100` (+ **36-trace `Blamer` & `wf.repair` perturbation suite**: 24 planted/real node faults across 6 leaves + 12 `DATA_GAP` / `CONTROL_FLOW` / `NO_FAULT` cases) | 60 stratified Qs from the untouched `400 Q` pool in `/Users/viictorjimenezzz/Documents/uthereal/bench-import/evals/enterpriserag/full/questions.jsonl` | Enterprise Evidence/Authority Rubric (`gpt-6-luna` / `terra` checking `is_retracted` & `authority_status` supersession + abstention) + `CitationGroundingLoss` + Top-1 `Blamer` Node & Abstention Precision |

---

## 4. Two-Phase Cassette Discipline & Required Baselines

1. **Cassette Workflow (`benchmarks/foundry_workflows/.cassettes/<suite>/`):**
   - Run live forward passes with `cassette_context(..., mode="record_missing")`. Because `"Benchmark"` `source_snapshot_sha256` hashes are immutable, identical `KnowledgeSearch` / `KnowledgeRead` / `KnowledgeTabular` requests reuse cached responses without hitting cold-start `503`s, while any modified query formulated by an updated `QueryPlanner` hits live `"Benchmark"` Knowledge and records cleanly!
   - Gate 5 verifies that switching to `mode="replay"` reproduces the exact `Scorecard` and trace hashes with `0` network sockets opened.
2. **Mandatory Baselines in `benchmarks/foundry_workflows/REPORT.md`:**
   - **Baseline A (Monolithic Single-Agent Tool Loop):** Single `gpt-6-luna` agent equipped with the same `KnowledgeSearch` + `KnowledgeRead` (+ `KnowledgeTabular`) tools and `max_tool_rounds=8` on the exact same `holdout_ds`.
   - **Baseline B (Day-0 Seed Workflow, Pre-`fit`):** Un-trained multi-node `Module[In, Out]` workflow with clean hand-authored seed prompts (`gpt-6-luna` on all leaves).
   - **Baseline C (Blind Whole-Workflow Prompt Rewrite, Equal Budget):** Meta-prompt optimizer rewriting leaf prompts globally from `(input, predicted, critique)` without `WorkflowTrace` `Blamer` isolation or reverse-DAG pullback.
   - **`Foundry Workflows` After `wf.fit(mode="quality")`:** Blame-routed `fit` checkpointed on `val_ds` and scored once on `holdout_ds`.
   - **`Foundry Workflows` After `wf.fit(mode="pareto")`:** Multi-tier (`gpt-6-luna` / `gpt-5.4-mini` / `gpt-5.4-nano`) + prompt-tuned Pareto candidate scored once on `holdout_ds` (reporting accuracy, citation grounding `%`, mean `cost_microusd`/run, and `p50/p95` latency).
