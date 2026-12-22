# orch-engine — Wave 1 Completion Report

Branch `feature/workflows-engine` (worktree `operad-engine`). Commits: `41d5380` (raze legacy), `9156a81` (engine), plus this report.
Authoritative kernel spec: [`design/engine-wave1-spec.md`](../design/engine-wave1-spec.md).

## 1. Verdict
Wave 1 engine scope is DONE and was checked live. One part is weak: Knowledge bridge latency under load (lexical search 27–60 s; one search hung for more than 120 s).

| Gate item | Result |
| --- | --- |
| Zero `pickle` | 0 imports or uses in engine packages; an automated test greps for this |
| `strands-agents` / `openai` / `boto3` | removed from `pyproject.toml`; `uv.lock` −1,766 lines; runtime deps are now `pydantic` and `httpx` only |
| Zero `.clone()` in operators | Map, Loop and BestOfN run `self.body` / the generator directly; a test asserts parameter identity |
| Offline invariant tests | `tests/engine`: **111 passed**, 1.9–4.6 s on a busy box (load avg 20–66); 0 network |
| Live smoke (both bridges) | **4/4 pass** (§5) |

## 2. LOC before / after

| Area | Before (`d20636a`) | After |
| --- | --- | --- |
| Engine-owned `operad/` (`core`, `runtime`, `agents`, `algorithms`, `utils`, `cli`/`dashboard`/`tracing`) | ~18,990 | **5,050** (−73%) |
| — `core` / `ir` / `runtime` / `platform` / `tools` / `agents` / `utils` / `__init__` | — | 1,590 / 689 / 422 / 1,326 / 123 / 698 / 124 / 78 |
| Whole `operad/` (orch-optim dirs untouched) | 28,965 | 14,976 |
| Tests (whole `tests/`) | 23,771 | 10,811 (engine-owned share: **1,603** in `tests/engine`) |
| Deleted non-library | `examples/` 3,945, `apps_uthereal/` 839, `apps/demos/` 869, `demo.py`, `INVENTORY` / `ISSUES` / `TRAINING` / `VISION.md`, `operad/README.md` | — |

- **Deleted (270 files):** `operad/{algorithms, core, runtime, agents, utils}` (legacy), `operad/{cli, dashboard, tracing}.py`, `tests/{_helpers, agents, algorithms, apps, cassettes_feat, cli, core, examples, integration, models, runtime, utils}`, `tests/{conftest.py, test_config_nested.py, test_removed_api.py, fixtures/}`.
- **Edited:** demo/example/otel targets removed from `Makefile` and `scripts/verify.sh`; demos entry removed from `apps/README.md`; root `README.md` rewritten.
- **Created** (top-level `operad/` dirs: core, ir, runtime, platform, tools, agents, utils):
  - `core/`: `module`, `parameters`, `config`, `llm`, `agent`, `render`, `build`, `operators`
  - `ir/`: `expr`, `spec`, `views`, `intent`
  - `runtime/`: `context`, `trace`, `effects`, `slots`, `fanout`
  - `platform/`: `gateways`, `knowledge`, `sidecar`, `registry`, `_http`
  - `tools/__init__`
  - `agents/`: `leaves`, `patterns`
  - `utils/`: `errors`, `hashing`, `cassette`

## 3. What was built (mission items 1–5)
- **Kernel.**
  - `Module[In, Out]` uses the 4-kind taxonomy, plus composite kind `"graph"`. That is a **contract addendum** for user-traced `Workflow`s, alongside `sequential` / `parallel` / `router` / `map` / `loop` / `pattern`.
  - **Parameters:** a persistent `ParameterStore` (`module._params`, identity-stable). `requires_grad=False` by default. `mark_trainable` / `freeze_parameters` match parameter paths with fnmatch.
  - **Agent behavior:** `pinned_rules` are an immutable tuple and never a `Parameter`. Non-cognitive nodes expose 0 prompt params. Writing a config resets the client so it is lazily rebound.
- **Tracing.**
  - `Workflow.forward` (sync) is traced once at `build()`. Field access builds a `RefExpr`; calling a child with kwargs builds a `FieldMap` across multiple ancestors; comparisons build `PredicateExpr`s.
  - `if` / `for` / `while` / `len` on a port raise `BuildError("payload_branch")`.
  - Static port checks raise `port_mismatch`; they handle unions, `int→float`, `Sequence`, tuple indexing, and checked constants.
  - Execution interprets the recorded graph, so it runs with maximal automatic parallelism.
- **Operators.**
  - `Select`, `Fn`, `Sequential` / `>>`, `Parallel(merge=)`, multi-label `Router` (exhaustive over `Literal` labels; frames record fired and unfired branches), `Guard`, `Map` (with a 1-leader `PromptCachePrimer`, `OPERAD_PRIMER_MS=400`), and do-while `Loop(until=, max_iter=)` with `is_back_edge`.
  - Fan-out uses a `TaskGroup` (`runtime/fanout.gather`): when a branch fails, its siblings are cancelled and awaited.
- **IR.**
  - `WorkflowSpec`: `types` table (JSON Schema 2020-12), `nodes`, `edges` with `FieldMap`s, params, `pinned_rules`, predicates, and a SHA-256 `spec_digest` that excludes `requires_grad`.
  - `WorkflowBundle`; `to_spec` / `from_spec` (rebuilt from edges; checks for `schema_drift`; class paths must be `Module` subclasses); `to_mermaid` / `to_io_graph`.
- **Agents.**
  - Leaves: `Reasoner`, `Extractor`, `Classifier`, `RouteClassifier`, `FactFilter`, `EvidencePlanner`, `Critic`, `Safeguard`, `DecisionAgent`, `DecisionBatchScorer`.
  - `DecisionBatchScorer` packs up to 64 item×axis questions per call and runs chunks concurrently.
  - Patterns, all `composite_kind="pattern"` and built only from operators: `SelfRefine` (fast-finalize), `BestOfN` (same generator, no clone), `Verifier` (VerifiedDraftLoop with a $0 `Fn` auditor), `Debate`, `ReAct` (`Loop` + `Router` + `ToolNode`).
- **Runtime.**
  - `ExecutionContext` is a ContextVar: `run_id` is 32-hex, matching an OTel `trace_id`.
  - **Traces:** `TraceFrame`s are appended parents-first; Map/Loop descendants inherit the item index. Each invoke gets its own `WorkflowTrace`. The `ObserverBus` builds no event dicts when it has no subscribers (the Day-1 O(N²) fix).
  - **Budget:** `BudgetMeter` is fail-closed and reserving.
  - **Effects:** one `effect()` path covers `llm`, `decision`, `knowledge_query`, `knowledge_ask` and `tool`. Cassette modes are `record`, `replay` and `record_missing`; keys are content-addressed and include a per-run occurrence counter.
  - **Slots:** `SlotRegistry` is keyed by (backend, host, model lane).
- **Platform.**
  - **GatewaysAI:** `/v1/responses`, `/v1/chat/completions` and `/v1/decisions`. Strict `json_schema`; temperature is omitted on `gpt-6-luna*`; content-addressed `prompt_cache_key`; cost from `uth.cost_microusd.total` and cache hits from `uth.usage.cache_read`; HTTP/1.1 keep-alive pool.
  - **Knowledge client:** `Semaphore(4)`; the slot is released *before* each 503 backoff (2 → 5 → 10 s, max 60 s).
  - **Knowledge nodes:** `Search` / `Retrieve` / `Read` / `Tabular` / `Ask`.
  - **Two-tier `ArtifactSidecar`:** compact receipts (≤250 chars) versus `FocusedVerbatimWindow`s. `[C#]` ↔ `knowledge-cite-<24hex>` is a bijection, and aliases are deterministic in call-start order. Also: `matches_quote` with numeric-boundary guards, `KnowledgeTableRef` (`T#`), an in-run `Future` coalescer, and typed-conflict hygiene. `WorkflowRegistry` keeps `@draft` / `@stable` versions.
  - **`Workflow.from_intent`:** $0 catalog digest → 1 structured terra call (`IntentArchitect`) → `PlannedWorkflow` → `build()`, with at most one compiler-guided repair.
- **Tools.** `Tool[Args, Out]`, `@tool` (schema built from the signature and docstring), `ToolNode`, and a bounded native tool loop on `Agent` (`tools=`, `max_tool_rounds`). Tool errors are returned to the model as `{"error": ...}`.

## 4. Review & speed work (applied)
- **Review:** an adversarial opus review raised 15 findings; 7 were reproduced. All are fixed:
  - Concurrent budget overspend: the first call per kind is now a probe, then reservation applies.
  - BestOfN cassette key collision: keys now carry an occurrence counter.
  - `[C#]` alias order differing between record and replay: fixed with call-start tickets.
  - Traces leaking between invokes that share a context: fixed with per-invoke sinks.
  - Mutation of the cached `TypeSpec`.
  - Strict schema silently accepting open `dict` / `Any` outputs: `Agent.build()` now rejects them, and `ReAct` uses `args_json`.
  - Fan-out leaving orphaned tasks.
  - Tool errors aborting the whole run.
  - Reserved route names.
  - `compatible()` being too strict.
  - In-place rule mutation going stale: values are now tuples.
  - Bearer tokens visible in tracebacks: now wrapped in `Secret`.
  - Missing reported cost under a budget now fails closed.
- **Profiling (sonnet):** no O(N²) and KV prefix stability verified.
  - The static prefix and `prompt_cache_key` are byte-identical across 100 inputs, across processes and across `PYTHONHASHSEED` values; they change only on a parameter write.
  - `GatewaysAI.generate` framework overhead dropped from 125–245 µs to ~44 µs per call (memoized `strict_schema` and prompt hash; `LLMRequest.model_construct`).
  - Framework cost: Sequential 18 µs/node; traced graph 80 µs/step (mostly `create_task`); Map ~100 µs/item, linear up to 5,000 items; `build()` of 20 nodes in 0.4–0.9 ms; cold `to_spec` ~40 µs/node; cached 0.4 µs.
  - HTTP/2: `h2` isn't installed, and the aiohttp bridge doesn't negotiate h2c over plaintext, so pooled HTTP/1.1 keep-alive is used (one `AsyncClient` per loop and URL). `http2=True` would be a no-op on loopback.

## 5. Live smoke (`127.0.0.1:18443` + `127.0.0.1:18500`; throwaway scripts deleted)

| Check | Latency | cost_microusd | Tokens / notes |
| --- | --- | --- | --- |
| (a) `gpt-6-luna` structured `Agent`, call 1 (prefix warm from an earlier run) | 2,985 ms | 130 | in 1,896 / **cached 1,893** / out 221 |
| (a) same agent, new question | 2,637 ms | 60 | in 1,894 / **cached 1,891 (99.8%)** / out 80 |
| (a′) cold-prefix pair (runtime agent) | 2,680 → 2,679 ms | 379 → 134 | cached 0 → 2,411 of 2,430 |
| (b) `s1-decision` 4-question pack (2 items × 2 axes) | 409 ms | 12 | **1 HTTP call**; correctly scored the proviso as `yes@0.991` and the governing-law clause as `irrelevant@0.994` |
| (b′) `DecisionBatchScorer` 8×2 = 16 questions | 827 ms | 45 | 1 call |
| (c) `KnowledgeRetrieve("legalbench-rag", lexical, top_k=4)` | 27,017 ms | 0 | C1–C4 minted, handles match `citation_handle()` (e.g. C1 = `knowledge-cite-045dad557114072d921f5939`); windows 281 / 276 / 194 / 188 chars |
| (d) `Workflow.from_intent(..., knowledge=["legalbench-rag"])` | 5,910 ms | 4,733 (1 terra call, 0 repairs) | 3 nodes / 3 edges; `from_spec` round-trip has an identical digest |

## 6. Integration surface for orch-optim (exact)

**`operad.core.parameters`**
- `Parameter[T](name, value, *, constraint=None, owner=None)`
  - Slots: `.name`, `.value`, `.requires_grad` (property, default False), `.grad`, `.momentum_state: dict`, `.constraint`.
  - Methods: `.set(v)` (validates, bumps the epoch, notifies the owner), `.coerce(v)`, `.to_json()`, `.spec()`.
- Kinds:

| Class | `kind` | Value type |
| --- | --- | --- |
| `TextParameter` | `text` | `str` |
| `RuleListParameter` | `rules` | `tuple[str, ...]` (lists accepted and coerced; JSON emits lists) |
| `ExampleListParameter` | `examples` | `tuple[Example, ...]` |
| `ConfigurationParameter` | `config` | frozen `Configuration` |
| `FloatParameter` | `float` | `float` |
| `HyperParameter` | `hyper` | any |
| `CriteriaParameter` | `criteria` | `dict[str, str]` |

- `DecisionBatchScorer.axes` is an `AxesParameter`: a `CriteriaParameter` subclass whose value is `{axis: {"instructions", "criteria": {label: desc}}}`.
- Constraints, each with `.check(v)`: `TextConstraint(max_length)`, `ListConstraint(max_count, item)`, `NumericConstraint(min, max)`, `ChoiceConstraint(choices)`.
- Other names: `Example[In, Out]{input, output}`, `param_epoch()`, `ParamField`, and the field helpers `text` / `rules` / `examples` / `config` / `floating` / `hyper` / `criteria`.
- Parameter paths are dotted module paths, e.g. `answer.task`, `refine.body.refiner.rules`. Identity persists across writes and calls.

**`operad.core.module.Module`**
- Structure: `named_children()`, `named_modules(prefix="")`, `named_parameters(prefix="")`, `parameters()`.
- Training flags: `mark_trainable(*pats) -> Self`, `freeze_parameters(*pats) -> Self`.
- Lifecycle: `build()` / `await abuild()`, `await m(x)` or `await m.invoke(x) -> WorkflowOutput`.
- Spec: `to_spec() -> WorkflowSpec`, `.spec_digest`, `to_mermaid()`, `to_io_graph()`.
- Lazy dispatch: `await m.evaluate(*a, **kw)` → `operad.eval.evaluate(m, ...)`; `await m.repair(...)` → `operad.train.repair(m, ...)`; `await m.fit(...)` → `operad.train.fit(m, ...)`. orch-optim must expose exactly these three function names.
- Class attributes: `node_kind`, `composite_kind`, `input`, `output`.
- `WorkflowOutput{response (.output), run_id, spec_digest, hash_content (sha256 of the response JSON), latency_ms, input_tokens, cached_input_tokens, output_tokens, cost_microusd, citations: list[VerifiedCitationBinding] (typed Any), artifacts, trace}`. `OperadOutput` is an alias.

**`operad.runtime.trace`**
- `TraceFrame` fields:
  - Identity: `node_path`, `node_kind`, `composite_kind`, `node_class`, `iteration_or_item_index`.
  - Payload: `input_dump`, `output_dump`, `rendered_prompt`, `prompt_cache_key`, `model`, `tool_calls`, `minted_citations` (handles), `effect_keys` (cassette keys, so frames can be replayed for $0).
  - Usage and status: `cost_microusd`, `input_tokens`, `cached_input_tokens`, `output_tokens`, `latency_ms`, `started_at`, `status`, `error`.
  - Routing: `fired_branches`, `unfired_branches` (Router/Guard frames).
- `WorkflowTrace{run_id, spec_digest, frames}` with `.by_path(p)` and leaf-summed `.cost_microusd` / `.input_tokens` / `.cached_input_tokens` / `.output_tokens`.
- Frames are in **parent-first start order**, so `frames[0]` is the root.
- Graph structure (edges, `FieldMap` `depends_on`, `is_back_edge`, predicates) lives in `m.to_spec()`, keyed by the same `node_path`.

**`operad.runtime.context`**
- `async with run_context(*, run_id=None, max_cost_microusd=None, observers=(), cassette=None) as ctx`.
- `ExecutionContext{run_id, budget, bus, slots, cassette, trace, sidecar (lazy)}`.
- `BudgetMeter{max_cost_microusd, spent_microusd, reserved_microusd; check(), async reserve(kind), settle(token, actual|None)}`. Only `llm` and `decision` are priced.
- Also: `current_context()`, `current_frame()`, `trace_sink()`.
- Open **one `run_context` per sample** for isolated budgets and sidecars. Separate invokes already get separate traces.

**Cassettes**
- `operad.cassette_context(path, mode)`.
- Key = `sha256(sha256({kind, **key_material}) + ":" + n)`, where `n` counts identical effects earlier in the run. Replay is byte-identical when a run issues the same effects in the same start order.

**Behavioral notes**
- `Agent.build()` rejects LLM output models with open `dict` or `Any` fields; strict structured output can't express them.
- `ReAct` reasoners output `{label: Literal[tools…, "finish"], args_json: str, ...}`.
- In a graph, `ToolNode` failures raise `RuntimeError("tool 'x' failed: ...")`.

## 7. Contract addenda & deviations (for Coordinator sign-off)
1. **`CompositeKind += "graph"`** for user-traced `Workflow` composites. Wiring syntax is `child(field=port, ...)` (kwargs `FieldMap`), not `FilterIn(field=port)`: pydantic validation can't accept proxies without monkeypatching.
2. **`ExecutionContext` connection pool:** pooled per (event loop, base URL) process-wide rather than per context. A per-context pool would discard keep-alive connections for every sample in `evaluate()`. `ctx.slots` points at the process `SLOTS`.
3. **`KnowledgeRetrieve`:** a single platform leaf that returns Tier-2 windows from one search call. Live, search `content` was byte-identical to `read-objects` content (16/16), so hydration would add a round trip for nothing. `KnowledgeSearch` returns Tier-1 receipts only (`EvidenceSet{items, receipts}`), and `DecisionBatchScorer(items=hits.receipts)` wires directly.
4. **Budgets:** the first priced call of each kind runs alone, as a probe, when a max is set; this is needed for a real reservation estimate. Knowledge and tool effects are not budget-charged, since the bridge reports no cost.
5. **Trace memory:** `TraceFrame.rendered_prompt` stores the full prompt per frame, ~125 MB at 5,000 Map items with a 20 KB prefix. Option for Wave 2: store the prefix once per `prompt_cache_key`.
6. **Global epoch:** `param_epoch` is global, so any write invalidates every prefix and spec cache (~23 µs per agent). A per-tree epoch is a possible Wave 2 optimization; no thrash was observed.

## 8. Known issues / next wave
- **Branch-level test breakage:** `uv run pytest tests/` gives **34 collection errors, all in orch-optim-owned legacy tests** (`tests/{benchmark,data,metrics,optim,train}`, `tests/test_benchmark_*.py`). They import the deleted legacy core and resolve when orch-optim's Wave 1 lands at merge. Engine-owned `tests/engine` is 111/111 green.
- **Bridge issues:**
  - `/knowledge/read-source` returns 502 for every body tried (the bridge's request is invalid upstream); nothing depends on it.
  - Under load, hybrid search takes 10–60 s and once hung for more than 120 s. The Knowledge client timeout is now 120 s by default (`KNOWLEDGE_TIMEOUT_S`). Hits are cassette-cached with `record_missing`.
  - Chat-API tools on luna need `reasoning_effort="none"`; the default `responses` API is unaffected.
- **`from_intent` plans vary between calls:** live runs chose Retrieve→Agent once and Agent→KnowledgeAsk once. Wave 2: plan-quality scoring and archetype guidance on `"Benchmark"` intents.
- **Later-wave follow-ups:**
  - Studio / dashboard / frontend rewiring to `WorkflowSpec` / `to_io_graph`; `operad.dashboard` was deleted.
  - An optional `{"$import": path}` codec to remove about 25 LOC of repeated spec encoding.
  - `ruff format`: style only (some lines over 120 columns); no pyflakes errors.
