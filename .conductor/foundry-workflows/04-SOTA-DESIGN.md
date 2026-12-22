# SOTA Breakthrough Design Brief — `Foundry Workflows` (`04-SOTA-DESIGN.md`)

> Coordinator SOTA Research Synthesis for **`orch-engine`** and **`orch-optim`** (grounded in `bench-research/FINAL_REPORT.md`, `bench-hub/LEDGER.md`, `bench-hub/reports/{legalbench-rag,t2-ragbench}.md`, and `live_bridge.py`).

---

## 1. Cognitive + `Knowledge` Breakthroughs (`orch-engine`)

### 1.1 `s1-decision` (`decision-1-1-prod` `/v1/decisions`) as a First-Class Cognitive Leaf
- **Unfair Economic & Latency Advantage:** `$0.042 / 1M` input tokens, `$0.00 / 1M` output tokens, **15,000 RPM / 15M TPM** (`GlobalStandard`), **64 questions packed per single HTTP call** over one shared `state` payload, returning exact calibrated probabilities (`answer.probabilities: dict[str, float]`) with zero JSON parse errors.
- **`DecisionAgent[In, DecisionOut]`:** Cognitive leaf (`node_kind="cognitive"`) with trainable `criteria: dict[str, str]`, `task`, immutable `pinned_rules`, and trainable `confidence_threshold: FloatParameter` (default `0.70`). Emits `DecisionOut(choice, confidence, probabilities, entropy, needs_escalation)`. Pair with a deterministic `Guard` so only the uncertain ~10–15% escalate to `gpt-6-luna`/`terra`!
- **`DecisionBatchScorer[BatchIn, ScoredBatchOut]`:** Replaces 16 slow generative `FactFilter` calls in `Map` with **1 single `/v1/decisions` call** packing up to 64 `(item × orthogonal_axis)` questions (`relevance`, `authority_status`, `proviso_or_exception`, `scale_or_vintage_trap`) in ~250–350 ms for ~$0.0003!

### 1.2 Empirical Laws from `bench-research` (157 Arms) Baked Into `ArtifactSidecar`
1. **Two-Tier `16:1` Evidence Receipts (`+4.92 pp` vs. Context Flooding):**
   - `ArtifactSidecar` holds full verbatim `Knowledge` objects once (`knowledge-cite-<24hex>`) and exposes:
     - **Tier 1 (`CompactReceipt`, ~120–250 chars/item):** `[C#] | doc_title | section_path | authority/date | exact_quote_window (≤220 chars) | table_ref? | conflict_flag?` for `QueryPlanner`, `DecisionBatchScorer`, `EvidencePlanner`, and `Router`.
     - **Tier 2 (`FocusedVerbatimWindow`):** Hydrated ONLY for `s1-decision`-approved `[C#]` items right before `Extractor` / `Synthesizer` (never unconstrained paraphrased claims).
2. **`VerifiedDraftLoop` + Fast-Finalize (`FINALIZE_ON_CLEAN_AUDIT=True`, `-2.53s p50`, `-15.8%` calls; ZERO Blind Post-Hoc Rewriters):**
   - Never append a fresh-context post-hoc LLM rewriter (proven `-2.88 pp` regression 6/6 times).
   - Pair `Synthesizer` with a **$0 Deterministic `DraftAuditor` (`node_kind="transform"`)** verifying `[C#]` existence, `matches_quote()`, retraction/supersession status, and `decimal.Decimal` scale/unit math. On clean audit, `Loop(until=...)` terminates IMMEDIATELY (`0` extra calls); on blocking error, the *same* evidence-holding synthesizer applies ≤1 surgical patch!
3. **Strict Conflict-Alert Hygiene:** Only surface typed causal authority edges (`supersedes`, `replaces`, `amends`, `is_retracted=true`, or same-period same-entity restatements)—never bare `linked` / sibling noise.

### 1.3 Speed, Concurrency & KV-Cache Engineering (`+18 pp` Cache Hit, `-40%` Cost)
1. **Static $\to$ Mutable Prompt Ordering (`render.py`):** `<role>` $\to$ `<pinned_rules>` $\to$ `<output_schema>` $\to$ `<style>` $\to$ `<task>` $\to$ `<rules>` $\to$ `<examples>` $\to$ `<context>/<system_input>`.
2. **Content-Addressed `prompt_cache_key`:** `f"operad:{node_class}:{sha256(static_prefix)[:16]}"` passed on every `/v1/responses` & `/v1/chat/completions` call (never keyed by `run_id`!).
3. **1-Leader `PromptCachePrimer`:** When `Map` or `evaluate()` hits a cold `(model, prompt_cache_key)`, dispatch item `0` with a brief head-start (~400ms) so items `1..N-1` burst onto a warm KV cache at 10–20× cached discount!
4. **Model-Lane-Scoped `SlotRegistry`:** Key by `(backend, host, model_lane)` instead of `(backend, host)`: `s1-decision: 32`, `luna/mini/nano: 16`, `terra/sol: 8`, `knowledge_query: 4` (releasing semaphore *before* `503` backoff sleep!).
5. **Pooled HTTP/2 + In-Run `KnowledgeRead` `Future` Coalescer:** One pooled `httpx.AsyncClient(http2=True)` per `ExecutionContext`, plus in-run deduplication of concurrent `KnowledgeRead(object_id)` calls.
6. **Live Cost Truth:** Always trust live `x-uth-cost-microusd` / `uth.cost_microusd` from `127.0.0.1:18443` (`live_bridge.py`: `s1-decision` `$0.042/$0`, `gpt-6-luna` `$0.10/$0.50` [`$0.01` cached], `gpt-5.4-nano` `$0.20/$1.25`, `gpt-5.4-mini` `$0.75/$4.50`, `gpt-6.1-terra` `$1.00/$5.00`, `gpt-6.1-sol` `$2.00/$10.00`).

### 1.4 Catalog-Grounded `Workflow.from_intent` (1–2 Fast Calls)
- Stage 0 (`$0`, `<200ms`): Inspect `/knowledge/databases` + `/knowledge/tabular/{overview,schema}` $\to$ compact `CatalogDigest` (~400 tokens).
- Stage 1 (1 structured `json_schema` call): `IntentArchitectAgent` composes a `WorkflowPlanSpec` from our typed archetypes (`DecisionBatchScorer`, `Knowledge*`, `LLMAgent`, `Select`, `Map`, `Parallel`, `Router`, `Loop(max_iter<=3)`).
- Stage 2 (`$0` compiler + $\le 1$ repair): Compile to `WorkflowSpec` and run `wf.build()`; if `BuildError`, feed exact port error back for at most 1 repair pass.

---

## 2. SOTA Self-Improvement Breakthroughs (`orch-optim`)

### 2.1 Topological Causal `Blamer` + `$0` Upstream Cassette Replay `wf.repair()`
- **2-Step Causal Decision:**
  1. Screen structural faults FIRST: `data_gap` (corpus lacks answer $\to$ 0 prompt edits!), `control_flow` (loop/guard cap), `external_service` (503/timeout), `no_fault` (subjective style).
  2. Walk executed `TraceFrame`s + unfired `Router` branch contracts forward from ingress to isolate the **earliest defective node $v^*$** (including `Router` selectors and upstream `QueryPlanner`s via diagnostic pullback through `KnowledgeQuery`!).
- **Surgical `wf.repair()`:** Replays everything upstream of $v^*$ from the run's cassette at `$0` / `<5ms`, re-executes only from $v^*$ onward, and gates promotion on a canary slice + `CitationGroundingLoss(veto=True)`.

### 2.2 `TBR-GEPA` (`wf.fit(mode="quality")`) — Out-of-Sample Generalization Without Overfitting
1. **Single-Bottleneck Contrastive Reflection:** Run stratified minibatch ($B = 8\text{–}12$), blame failing traces, pick the single highest-impact bottleneck node $v^*$, and feed `RewriteAgent` **both** the failing cluster AND 2–3 contrastive PASSING anchor traces at $v^*$ from the same stratum (*"fix the failure cluster without altering behavior on passing anchors"*).
2. **Trace-Bootstrapped Contrastive Few-Shot `Example` Mining:** Harvest real verified `(node_in, node_out)` pairs from passing or `wf.repair`-recovered `train_ds` traces (selecting `k = 2–3` hard, tag-diverse examples $\le 350$ tokens each)—zero LLM-hallucinated synthetic examples.
3. **Per-Stratum Pareto Archive + Module-Level Crossover:** Keep up to 6 non-dominated `WorkflowSpec` checkpoints across strata and compose winning upstream/downstream modules directly (`A.planner + B.extractor`).

### 2.3 Sensitivity-Guided Compression + Teacher-Trace Distillation (`wf.fit(mode="pareto")`)
1. Profile per-node `cost_microusd` & `latency_ms` share on `val_ds`.
2. Downshift lowest-sensitivity / highest-cost leaves along the tier lattice (`Classifier`/`FactFilter`/`Router` $\to$ `s1-decision` [+ confidence cascade]; extraction/planning $\to$ `gpt-6-luna` / `gpt-5.4-nano`; `reasoning_effort` `medium` $\to$ `low`/`none`; `top_k` `16` $\to$ `8`; `FINALIZE_ON_CLEAN_AUDIT=True`).
3. **Teacher-Trace Distillation:** Whenever a tier downshift dips `-1.5 to -4 pp`, harvest `2–3` verified `(v_in, v_out_teacher)` pairs from the original frontier teacher run on `train_ds` into $v$'s `examples` + run 1 blame-routed recovery step to recover frontier quality at 50–80% lower cost!

### 2.4 Five Hard Anti-Overfitting Guardrails
1. **`LeakageGuard` in `apply_rewrite()`:** Hard-rejects any candidate `task`/`rules`/`criteria` containing `train_ds`-specific proper-noun entities, doc/ticket IDs, exact numeric gold answers, or $\ge 5$-word question n-grams.
2. **`pinned_rules` SHA-256 Lock + Rule-Bloat Cap:** `ListConstraint(max_count=8, item=TextConstraint(max_length=160))` on `rules`; `pinned_rules` verified byte-identical before/after every step.
3. **Lexicographic `CitationGroundingLoss(veto=True)` Gate:** Any increase in grounding vetoes unconditionally rejects the candidate.
4. **Paired Bootstrap Promotion Gate (`B = 2,000`):** Require `mean_delta > 0` & `P(delta >= 0) >= 0.85` for `"quality"`, and `mean_delta >= -0.010` + `cost_cut >= 15%` for `"pareto"`.
5. **`SplitIntegrityGuard`:** Asserts strict disjointness of `train_ids`, `val_ids`, and `holdout_ids` on entry.

---

## 3. Concrete Flagship Workflow Architectures (Proving Ground on `"Benchmark"`)
1. **`legalbench-rag` (Exact Char-Span & Proviso Closure):** `LegalQueryDecomposer` $\to$ `Parallel(KnowledgeSearch × 3)` $\to$ `DecisionBatchScorer (s1-decision: clause_role + doc_match; drops 69% preamble noise!)` $\to$ `Loop(max_iter=2: CrossRefParser regex -> Map(KnowledgeRead) -> s1-decision proviso screen)` $\to$ `VerbatimSpanExtractor` $\to$ `$0` `SpanAligner & MinimalSpanAuditor` (fast-finalize).
2. **`t2-ragbench` (Vintage/Restatement + Decimal Scale Verification):** `FinancialQueryPlanner` $\to$ `Parallel(KnowledgeSearch, KnowledgeTabular)` $\to$ `DecisionBatchScorer (s1-decision: entity_period + vintage_status + scope_qualifier; Guard clean abstention on _abs!)` $\to$ `Focused KnowledgeRead` $\to$ `OperandAndFormulaExtractor` $\to$ `$0` `Decimal FinancialCalcAuditor` (unit-scale + `matches_quote` + exact Decimal math, fast-finalize or $\le 1$ surgical re-extract).
3. **`enterpriserag` (Multi-Tool Authority/Retraction + `_abs` Abstention):** `IntentAndSubQueryRouter` $\to$ `Parallel(Map(KnowledgeSearch), KnowledgeTabular)` $\to$ `DecisionBatchScorer (s1-decision: relevance + authority + coverage_gap)` $\to$ `Router (clean abstention | 1-hop supersession / KnowledgeAsk(quick) fallback | focused KnowledgeRead)` $\to$ `AuthorityLedgerBuilder` $\to$ `GroundedSynthesizer` $\to$ `$0` `CitationAndAuthorityAuditor`.
