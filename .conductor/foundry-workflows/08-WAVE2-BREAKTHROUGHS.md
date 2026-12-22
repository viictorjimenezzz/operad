# 08 — Wave 1 Seam Reconciliation & Wave 2 Breakthroughs

> Authoritative Coordinator engineering spec compiled from the Wave 1 Seam & Speed Pre-Audit (`operad-engine` × `operad-optim`) and SOTA Benchmark Research across `plans/foundry/benchmarks`, `bench-research`, and `bench-hub`.

---

## 1. Wave 1 Trunk Merge & P0 Seam Reconciliation Checklist

Apply these surgical fixes immediately upon merging `feature/workflows-engine` and `feature/workflows-optim` onto `feature/foundry-workflows-trunk`:

### 1.1 P0 Seam Fixes (~120 LOC total)

| # | Seam | Exact Conflict / Bug | Canonical Fix |
|---|---|---|---|
| **S1** | C1 `Parameter` | `operad/core/parameters.py` uses `.value`/`.set()`, while `operad/optim/rewrite.py` & `seam.py` call `.read()`/`.write()` and `.path`. | Expose `.read()`/`.write()` (or standardize `optim/` on `.value`/`.set()` + explicit `path` from `named_parameters()`). |
| **S2** | C1 `Constraint` & `kind` | `pullback.py:51` checks `p.kind != "configuration"` (engine uses `"config"`). `rewrite.py` calls `c.validate(v)` (engine uses `c.check(v)` raising `ValueError`). | Fix `pullback.py` to `"config"`. Standardize on `operad.core.parameters` constraints (`.check(v)`). |
| **S3** | C1 `Example.sample_id` | `Example(input, output)` drops `sample_id` during `ExampleListParameter.coerce()`, breaking `LeakageGuard` provenance checks. | Add optional `sample_id: str | None = None` (and `tags: tuple[str, ...] = ()`) to `operad.core.parameters.Example`. |
| **S4** | C1 `PinnedLock` | `rewrite.py` calls `wf.pinned_rules()`, which collides with `Agent.pinned_rules` tuple attribute. | Add `Module.all_pinned_rules() -> dict[str, tuple[str, ...]]` (or walk `wf.named_modules()` in `PinnedLock`). |
| **S5** | C1/C4 `pullback` & root `""` | `pullback.py:50` uses `path.startswith(node + ".")` (drops gradients on root `Agent` `node==""` and leaks child params to parent). Same guard needed for root `Router` in `blamer.py:141`. | Use `owner, _, _ = path.rpartition("."); owner == node` and root-safe join helper `f"{p}.{c}" if p else c`. |
| **S6** | C3 Citations & `matches_quote` | Engine uses `VerifiedCitationBinding.alias`; optim reads `.marker`. `matches_quote()` is duplicated & divergent across `sidecar.py` and `eval/grounding.py`. | Standardize on `.alias` (remove `.marker` drift). Keep ONE canonical `matches_quote()` combining NFKC + unicode quotes/dashes + outer punct strip + comma-normalizing numeric edges; import in both `sidecar.py` and `losses/grounding.py`. |
| **S7** | C3 Wire & Strict Schema | (a) `leaves.py:165` reads `answer["confidence"]` — live `:18443/v1/decisions` returns `{"choice", "probabilities"}` (`KeyError`!). (b) `JudgeOutput.by_field: dict[str, str]` fails OpenAI/Foundry `strict_schema` (`additionalProperties: False`). | (a) `float(answer.get("confidence", probs.get(choice, 0.0)))`. (b) Change `JudgeOutput.by_field` to `list[FieldCritique]` (`field: str, critique: str`). |
| **S8** | C4 `WorkflowTrace` & Control Flow | `WorkflowTrace` missing `.edges` and `.unfired` (full paths) expected by `Blamer`. `Loop` exhaustion and `BudgetExceeded` do not set `converged=False` / `stopped_by`. | Populate `edges: list[tuple[str, str]]` + `@property def unfired` (full node paths) on `WorkflowTrace`; emit `converged=False` on `Loop` max-iter exit and recognize `BudgetExceeded` in `Blamer._stopped()`. |

### 1.2 P0 Legacy Cleanup & Merge Resolutions
- Resolve `tests/examples/test_examples_offline.py` as **Delete (`D`)**.
- Extract `TextualGradient` (14 LOC) into `operad/optim/gradient.py`; **delete** legacy `operad/optim/parameter.py`, `operad/optim/gradmode.py`, `operad/benchmark/*`, `tests/optim/test_parameter.py`, `tests/benchmark/*`.
- Modernize `operad/metrics/cost.py` (drop legacy `Trace` import) and `operad/data/loader.py` (drop deleted `runtime.events` / `hash_json` or delete if unused).
- Populate clean public SDK exports in `operad/__init__.py`, `operad/platform/__init__.py`, `operad/utils/__init__.py`.
- Retire protocol shims in `operad/eval/seam.py` (`TraceFrame`, `WorkflowTrace`, `WorkflowOutput`, `Citation`) in favor of direct imports from `operad.runtime.trace`, `operad.core.module`, `operad.platform.sidecar`.

### 1.3 P0 Speed & KV-Cache Hot Fixes (~50 LOC total)
1. **Move `agent.context` into `static_prefix()`** (`render.py`) before mutable `task`/`rules`/`examples`; sort tool schemas by name and include tool schema digest in `prompt_cache_key`; use `sort_keys=True` on JSON dumps inside prompts.
2. **Add `"store": False`** to `/v1/responses` payloads in `gateways.py`; add `prompt_cache_key` to static judge prompts (`scorers.py`).
3. **Cache `strict_schema()`** once per `TypeSpec` / `Tool` and defer request `body` assembly until *after* cassette cache lookup (`gateways.py`).
4. **Cassette I/O & Primer:** Keep append handle open inside `CassetteSession` (eliminate per-call `mkdir`/`open`/`close` under lock); skip `Map` 400ms primer delay in `cassette.mode == "replay"` or mocked/offline runs.
5. **Per-module cache epoch & `ArtifactSidecar.window()`:** Replace process-global `_epoch` invalidation with per-module version bump; upgrade `sidecar.window()` fallback from verbatim full-question regex to highest-density query-token hit; cache `Demo.tokens`.

---

## 2. Live `"Benchmark"` Empirical Laws & DuckDB Tabular Panels

### 2.1 Five Cross-Corpus Empirical Laws (Mandatory for All Workflows)
1. **No blind fresh-context LLM rewriters:** Regressed accuracy in 6/6 `bench-research` arms (`-2.88 pp`) and `-8.54 pp` on EnterpriseRAG. Use `$0` deterministic `DraftAuditor` + `FINALIZE_ON_CLEAN_AUDIT=True`, or non-destructive source-verified selection.
2. **No inline full-document flooding:** Collapsed EnterpriseRAG G3 `-21.5 pp`. Use two-tier `16:1` `CompactReceipt` → `s1-decision` 64-Q batch screen → focused verbatim window hydration only for approved `[C#]`.
3. **No unconstrained LLM-paraphrased claims:** Only verbatim substring-verified extracts (`matches_quote()`) improve grounding.
4. **Compact goal charters (`~1.5–1.9 KB`) beat procedural scripts (`4–9.6 KB`):** `+3.9` to `+7.3 pp` accuracy and `2.7–2.9×` faster/cheaper (exception: `LegalBench-RAG` requires explicit per-stratum span-boundary invariants).
5. **Topology rule:** `Parallel`/`Map` with `gpt-6-luna` wins on multi-doc/multi-shard screening (`LegalBench`, `FRAMES`, `BRIGHT`); single-pass focused verbatim synthesis wins on dense single-doc policy/medical prose (`EnterpriseRAG`, `Medical`).

### 2.2 Live `:18500` DuckDB Tabular Panels (`POST /knowledge/tabular/{catalog,values,query}`)

All 4 pre-extracted panels are mounted tenant-wide in `:18500` DuckDB (with short alias + corpus `panel` view):

| Table (Alias) | Corpus | Shape | Primary Key | Key Columns & Watch-Outs |
|---|---|---|---|---|
| `t2_ragbench_financials` (`financials`) | `t2-ragbench` | `7,293 × 24` | `metric_row_id` | `company`, `line_item`, `statement_type`, `fiscal_year`, `filing_year`, `value_raw`, `value_numeric`, `unit_scale`, `value_normalized`, `yoy_change_pct`, `has_restatement`. **Filter `statement_type != 'other_schedule'` or verify `value_raw`!** |
| `enterpriserag_operations` (`operations`) | `enterpriserag` | `2,254 × 35` | `item_id` | `tool`, `item_kind`, `title`, `status`, `priority`, `customer_company`, `cycle_time_days`, `sla_breached`, `has_policy_gate`, `policy_authority_status`, `is_retracted_or_superseded`, `threshold_metric`, `threshold_value`. |
| `graphrag_medical_regimens` (`regimens`) | `graphrag-medical` | `3,749 × 32` | `regimen_row_id` | `organ_site`, `cancer_type`, `disease_subtype`, `regimen`, `biomarker_gate`, `line_of_therapy`, `is_preferred_regimen`, `has_contraindication`, `contraindications_text`, `exceptions_text`. |
| `frames_multihop_entities` (`entities`) | `frames` | `5,400 × 23` | `entity_row_id` | `article_title`, `ko_family`, `subject_name`, `predicate`, `object_name`, `event_year`, `numeric_value`, `numeric_unit`, `fact_text`. |

---

## 3. Five Wave 2–3 Algorithmic Breakthroughs (<150 LOC Each)

| ID | Breakthrough | Owner & Files | Exact Mechanism | Target Impact |
|---|---|---|---|---|
| **B1** | **Multi-Fidelity `canary8 -> val` + Upstream-Cassette Suffix Replay** | `orch-optim` (`operad/train/fit.py`) | Stratified 8-sample canary filter seeded from champion cassette so nodes upstream of bottleneck $v^*$ replay at `$0 / <5ms`. Reject immediately on any grounding veto increase or `mean_delta <= -0.02`; run 1-leader `PromptCachePrimer`; only survivors run full `val_rest` + `B=2,000` paired bootstrap. | `3–4×` faster/cheaper `wf.fit()` steps with zero loss in statistical rigor. |
| **B2** | **Closed 6-Tag `Blamer` Taxonomy + Head/Tail Clip + Joint Co-Opt** | `orch-optim` (`operad/optim/{blamer,pullback,rewrite}.py`) | Restrict `BlameDecision.failure_tag` to `Literal["retrieval_miss", "precision_spill", "authority_or_vintage", "schema_or_math", "decision_boundary", "capacity", "no_fault"]`. Replace head-only `_CLIP=400` with `head(220) + " ... " + tail(220)` so tail `[EXCEPTION]` clauses stay visible. Dispatch targeted mutations across prompts, `DecisionAgent.criteria`/`DecisionBatchScorer.axes`, and platform `hyper` (`top_k`, `mode`). | Fixes top real failure modes: `precision_spill` (`72%` LegalBench loss), `authority_or_vintage` (EnterpriseRAG/T²-RAG), `decision_boundary`, `retrieval_miss`. |
| **B3** | **`$0` `s1-decision` Calibration + Blame-Weighted Pareto Distillation** | `orch-optim` (`operad/train/pareto.py`) | (1) Sweep `confidence_threshold ∈ {0.55..0.95}` over logged `TraceFrame` probabilities at `$0 / <5ms` to cut escalation at `>=98%` recall. (2) Rank leaves by `cost_share / (1 + blame_count)` to down-step cheap-to-replace leaves first (`s1-decision` 64-Q, `gpt-6-luna`, `reasoning_effort=low`, `FINALIZE_ON_CLEAN_AUDIT=True`). (3) Immediately harvest `k=2–3` tag-diverse `(in, out)` `Demo`s from frontier teacher passing `train` traces into downgraded student `examples`. | `55–80%` microdollar cost cut + p95 latency cut at `<= 1.0 pp` holdout regret (Gate 5). |
| **B4** | **Hard-Boundary Contrastive Anchor Pairing & Rule Compression** | `orch-optim` (`operad/optim/{rewrite,bootstrap}.py`) | Pair each failing cluster at $v^*$ with the `2–3` *hardest passing anchors* in the same stratum (lowest passing score / highest `DecisionOut.entropy` / highest lexical Jaccard overlap). Instruct `RewriteAgent` to refine/merge existing rules before appending. Score `BootstrapExampleMiner` candidates by `new_stratum_tag_coverage + hard_boundary_bonus`. | Eliminates prompt-edit regression cliffs on passing adjacent slices. |
| **B5** | **Macro-Archetype & Enum-Grounded `Workflow.from_intent()`** | `orch-engine` (`operad/ir/intent.py`, `operad/platform/knowledge.py`) | (1) Add `KnowledgeClient.tabular_values()` (`POST /knowledge/tabular/values`) and include top enum values for up to 4 low-cardinality `VARCHAR` columns per table in Stage-0 `catalog_digest()`. (2) Expose 3 macro-archetypes to `IntentArchitect`: `SearchScreenRead` (`KnowledgeSearch -> DecisionBatchScorer -> KnowledgeRead`), `HybridTabularRetrieve` (`Parallel(KnowledgeSearch, SQLPlanner -> KnowledgeTabular)`), `VerifiedSynthesizer` (`Loop(max_iter=2)` with `$0` `DraftAuditor`). (3) Replace Plain-RAG bias in `pinned_rules` with Wave-8 topology priors & compact `<=300`-char goal tasks. | `Workflow.from_intent()` beats monolithic `gpt-6-luna` out-of-the-box on Gate 1 (`accuracy`, `USD`, `p50`). |
