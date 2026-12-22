# Foundry Workflows — Cross-Orchestrator Interface Contracts (`01-CONTRACTS.md`)

> **Purpose:** The shared architectural seam between **Orchestrator 1 (`orch-engine`: Core / IR / Runtime / Platform / Studio)** and **Orchestrator 2 (`orch-optim`: Eval / Blamer / Pullback / Repair / Fit / Live Benchmarks)**.
> Both orchestrators have full latitude to innovate and simplify inside their domains as long as these cross-domain contracts hold (or are updated via Coordinator sign-off).

---

## C1. Node Taxonomy, `Module[In, Out]` & Parametrization Seam

```python
NodeKind = Literal["cognitive", "platform", "transform", "composite"]
CompositeKind = Literal["sequential", "parallel", "router", "map", "loop", "pattern"]
```

1. **`Module[In: BaseModel, Out: BaseModel]`:**
   - Universal base for cognitive leaves (`Agent` / `LLMAgent`, `DecisionAgent`), platform/tool nodes (`ToolNode`, `KnowledgeSearch`, `KnowledgeRead`, `KnowledgeRetrieve`, `KnowledgeTabular`, `KnowledgeAsk`), zero-LLM data nodes (`Select`, `Fn`), structural operators (`Sequential`, `Parallel`, `Router`, `Guard`, `Map`, `Loop`), and lifted cognitive composites (`SelfRefine`, `BestOfN`, `Debate`, `Verifier`, `ReAct`).
   - Lifecycle & SDK surface on every `Module`:
     - `build()` / `await abuild()` $\to$ symbolic port & horizon check + runner setup;
     - `await wf(x: In) -> WorkflowOutput[Out]`;
     - `wf.to_spec() -> WorkflowSpec` & `Workflow.from_spec(spec) -> Module`;
     - `await Workflow.from_intent(goal: str, *, knowledge: list[str] = ..., config: Configuration = ...) -> Module` (synthesizes a `build()`-verified `WorkflowSpec` from natural-language intent + `Knowledge` catalog inspection);
     - `await wf.evaluate(...)`, `await wf.repair(...)`, `await wf.fit(...)` *(delegated cleanly to `operad.eval` / `operad.train` hooks registered by `orch-optim`)*.

2. **`Agent[In, Out]` (`node_kind = "cognitive"`) & Persistent `ParameterStore`:**
   - Structured prompt fields:
     - `role: str`, `task: str`, `style: str`, `context: str` *(deployment-static)*
     - `pinned_rules: tuple[str, ...] = ()` *(rendered as non-negotiable rules in the static system-prompt prefix; **immutable and never exposed as a trainable `Parameter`**)*
     - `rules: list[str]` *(trainable `RuleListParameter`)*
     - `examples: list[Example[In, Out]]` *(trainable `ExampleListParameter[In, Out]`)*
     - `config: Configuration` *(trainable `ConfigurationParameter` when `config=True`)*
     - `tools: Sequence[Tool[Any, Any]] = ()`, `max_tool_rounds: int = 4`
   - **Parameter Store Guarantees (Relied on by `orch-optim`):**
     - `named_parameters()` / `parameters()` return **persistent** `Parameter` objects (preserving `.grad` and `.momentum_state` identity).
     - **Default `requires_grad = False`** everywhere until unlocked via `wf.mark_trainable(...)` / `wf.freeze_parameters(...)`.
     - Writing to any `Configuration` parameter invalidates/rebinds the underlying model runner automatically.
     - Non-cognitive nodes (`transform`, `composite`, `platform`) expose **0 phantom prompt parameters** (`platform` nodes expose only explicitly declared `HyperParameter`s such as `top_k`, `mode`, `tier`; lifted `pattern` composites expose child parameters plus optional discrete knobs like `n` or `stop_score`).

---

## C2. Symbolic `PortProxy` & Zero-Pickle `WorkflowSpec` IR

1. **Declarative Wiring & Control AST (`operad/ir/`):**
   - `RefExpr` (references root `input`, upstream `step` outputs, `item` in `Map`, or `state` in `Loop` by field path), `FieldMap` (declarative multi-ancestor Pydantic port construction), and `PredicateExpr` (declarative boolean/comparison predicates for `Guard` and `Loop(until=...)`).
   - During `build()`, symbolic `PortProxy` objects allow natural Python field projection (`FilterIn(query=x.question, facts=retrieved.items)`) and comparison (`critic.score >= 0.85`)—statically verifying field types and recording multi-parent `FieldMap` edges—while raising `BuildError("payload_branch")` on imperative Python `if`/`for`/`while`.
2. **`WorkflowSpec` & `WorkflowBundle`:**
   - Pure JSON/YAML representation (`types` JSON Schema 2020-12 table, `nodes`, `edges` with `FieldMap`s, `parameters` + `pinned_rules` + `ParameterConstraint`s, `spec_digest` SHA-256).
   - **Zero `pickle` anywhere in `operad/`.** `Map` and `Loop` execute `self.body` directly without `.clone()` so `Parameter` and `Tape` references never orphan.

---

## C3. Scoped `ExecutionContext`, `GatewaysAI`, `Knowledge` + `ArtifactSidecar` & Multi-Modal Cassettes

1. **Task-Scoped `ExecutionContext` (`ContextVar`):**
   - Isolates `run_id` (aligned 1:1 with 32-hex OTel `trace_id`), `ObserverBus`, `Tape`, `CassetteSession`, `ArtifactSidecar`, `BudgetMeter` (`max_cost_microusd` / `spent_microusd`), and `SlotRegistry` across concurrent `asyncio` runs and parallel evaluations.
2. **Unified `EffectHandler` & Multi-Modal Cassettes (`record | replay | record_missing`):**
   - Intercepts `"llm"`, `"decision"`, `"knowledge_query"`, `"knowledge_ask"`, and `"tool"` effects under one content-addressed JSONL cassette store keyed by `(effect_kind, target_or_model, snapshot_or_config_hash, prompt_hash, input_hash)`.
3. **`GatewaysAI` Model & Decision Adapter (`backend="gateways_ai"`):**
   - Connects to `GATEWAYS_AI_URL` (default `http://127.0.0.1:18443` via `bridgectl.sh`):
     - Generative `/v1/responses` & `/v1/chat/completions` with strict `json_schema` output, KV-cache-friendly static system prompt prefixes, and tier aliases (`nano` $\to$ `gpt-5.4-nano`, `fast` $\to$ `gpt-5.4-mini`, `balanced`/`thinking_low` $\to$ `gpt-6-luna`, `thinking_high` $\to$ `gpt-6.1-terra`, `frontier` $\to$ `gpt-6.1-sol`).
     - High-TPM `/v1/decisions` (`s1-decision` `GlobalStandard`) support for fast rubric/filtering/classification cognitive leaves.
     - Extracts `cost_microusd`, `input_tokens`, `cached_input_tokens`, `output_tokens` and enforces fail-closed `max_cost_microusd` budgets.
4. **`ArtifactSidecar` & `Knowledge` Platform Nodes (`127.0.0.1:18500`):**
   - Pins `(database_id, publication_id, revision, source_snapshot_sha256)` from `pubs.json` or live head once per run (with `503` warm-up backoff and `Semaphore(4)` tenant concurrency cap).
   - Mints `VerifiedCitationBinding`s (`knowledge-cite-<24hex>`) on exact reads / resolved Harness citations, exposes compact `[C1]..[Cn]` markers + compact receipts to cognitive leaves, and provides `matches_quote(quote, source_text)` numeric-boundary & span verification.
   - `WorkflowOutput[Out]` (`OperadOutput[Out]` alias) carries `response` (`.output`), `run_id`, `spec_digest`, `hash_content`, `latency_ms`, token counts (incl. `cached_input_tokens`), `cost_microusd`, `citations: list[VerifiedCitationBinding]`, `artifacts`, and `trace: WorkflowTrace`.

---

## C4. Evaluation, `Blamer`, Reverse-DAG `Pullback`, `repair()` & `fit()` Seam

1. **Full-Context `EvalContext` & `Criterion` (`Loss`):**
   - `EvalContext(sample_id, input, predicted, expected, trace, citations, cost_microusd, latency_ms)` $\to$ `EvalOutcome(score: float, gradient: TextualGradient, veto: bool = False, tags: list[str] = [])`.
   - `CitationGroundingLoss(veto=True)` enforces `0` fabricated `[C#]` markers and `0` numeric/quote-boundary drift as a hard lexicographic veto across `evaluate`, `repair`, and `fit`.
2. **`WorkflowTrace` Contract (Produced by `orch-engine`, Consumed by `orch-optim`):**
   - Ordered `TraceFrame`s per node execution recording: `node_path`, `node_kind`, `composite_kind`, `iteration_or_item_index`, `input_dump`, `output_dump`, `rendered_prompt`, `tool_calls`, `minted_citations`, `cost_microusd`, `latency_ms`, plus graph structure (including unfired `Router` branches and `FieldMap` upstream dependencies).
3. **`BlameVerdict`, Reverse-DAG `Pullback` & Self-Improvement Reports:**
   - `BlameVerdict(kind: Literal["node", "data_gap", "control_flow", "external_service", "no_fault"], target_paths, targeted_critiques, failure_tag, rationale, severity)`.
   - `wf.evaluate(...) -> Scorecard` (metrics, citation grounding rate, cost/latency distributions, paired bootstrap CI vs. `baseline`, Green/Yellow/Red verdict).
   - `wf.repair(...) -> RepairReport` (`patched_workflow`, `blame`, `diff`, `before_out`, `after_out`, `canary_scorecard`, `abstained: bool`).
   - `wf.fit(..., mode="quality" | "pareto") -> FitReport` (`best_workflow`, `pareto_front: list[ParetoCandidate]`, `val_history`, `diffs`, `bootstrapped_examples_count`, `data_gaps`, `spent_microusd`).
