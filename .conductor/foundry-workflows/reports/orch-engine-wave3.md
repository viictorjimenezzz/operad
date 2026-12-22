# orch-engine — Wave 3 Completion Report

Branch `feature/workflows-engine`, based on `a864c0e`.

| Commit | Contents |
| --- | --- |
| `2f2db35` | from_intent v3, hot-path speed, disk cache, Studio rails |
| `0607abb` | B5 quality pass 1 |
| `75f2a39` | `KnowledgeExpand` document-scoped reading |
| this report | — |

## 1. Exit gate

| Check | Result |
| --- | --- |
| `uv run --no-sync pytest tests apps/dashboard/tests -q` | **250 passed in 4.2 s** (whole repo incl. eval/optim/train + dashboard) |
| `pnpm typecheck && pnpm lint && pnpm build` | clean. App bundle 66.7 KB (20.0 KB gz); flow and react chunks unchanged |
| Headless Chrome, all 5 rails, real backend, seeded offline run | **pass; 0 console errors** (§4) |
| Live `from_intent()` v3 vs Baseline A (paired, same ids) | t2: **tie** on completed ids. enterpriserag: **still trails** A. Details in §2 |

## 2. Live `from_intent()` v3 vs Day-0 Baseline A
Setup:
- Bridges: `:18443` / `:18500`.
- Caching: `record_missing` cassettes plus `OPERAD_KNOWLEDGE_CACHE_DIR`.
- Pairing: same sample ids as Baseline A's per-sample jsonl.
- Goals: generic suite-level text, with no sample content, answers, entities or doc ids.
- Fresh slices: drawn *disjoint* from the diagnosis slices and evaluated once, after all changes, with no tuning on them. They are the honest numbers.
- Upstream Cloud Compass search was heavily contended (~77% 503 on the bridge, frequent hybrid→lexical fallback). Persistent upstream failures were retried once, then excluded (n is stated).

| Iteration | Suite / slice | n | from_intent v3 | Baseline A (same ids) | W/T/L | Grounding | µUSD workflow / incl. architect / A |
| --- | --- | --- | --- | --- | --- | --- | --- |
| v3 initial | t2 diagnosis | 6 | 0.167 | 0.500 | 0/4/2 | 1.0 | 830 / 1,430 / 731 |
| v3 initial | ent diagnosis | 8 | 0.488 | 0.819 | 2/1/5 | 1.0 | 1,447 / 2,039 / 1,558 |
| + verbatim hybrid, expand, rounding | t2 diagnosis | 4 | 0.500 | 0.500 | 0/4/0 | 1.0 | 971 / 2,318 / 641 |
| + verbatim hybrid, expand, rounding | **t2 fresh** | 4 | **0.500** | 0.500 | 0/4/0 | 1.0 | 964 / 2,310 / 706 |
| + `KnowledgeExpand` deep read | ent diagnosis | 8 | 0.777 | 0.819 | 1/6/1 | 1.0 | 1,491 / 1,611 / 1,559 |
| + `KnowledgeExpand` deep read | **ent fresh** | 8 | **0.533** | 0.733 | 1/3/4 | 1.0 | 1,558 / 1,677 / 1,986 |

**Verdict: Gate 1 ("beat monolithic out of the box") is NOT yet met.**
- **t2-ragbench:** ties A on every completed id. 8 of 16 t2 ids were lost to upstream 503s, so n=4 per slice. Answers now end "Final answer: 93.33%" via the exact Decimal calc tool. Remaining losses (ConvFinQA ambiguity) are shared with A.
- **enterpriserag:** improved 0.484 → 0.533 on fresh and 0.467 → 0.777 on diagnosis, but still trails A by 0.20 on fresh.
- **Cost:** per-sample workflow cost is at or below A on enterpriserag and about 1.4× A on t2. The `gpt-6-luna` SQL planner is the most expensive node.
- **Latency:** on the live fresh enterpriserag slice, p50/p95 was 48.1 / 62.2 s versus A's 74.0 / 349.0 s. Under contention, search dominates all latencies.
- **Topologies synthesized:**
  - t2: `HybridTabularRetrieve(verbatim)` → `VerifiedSynthesizer` with `calculate`.
  - enterpriserag: `SearchScreenRead(exceptions, expand, deep)` → `VerifiedSynthesizer`.
  - Architect: 1 `thinking_high` call (1.9–5.4k µ$), lint clean, round-trip digest identical.
- **Remaining enterpriserag failure modes:**
  1. The gold document misses the summed-relevance top 3 (0186, 0189).
  2. Hedged "does not identify…" caveats still read as abstentions (0405, 0311, 0189).
  3. Single-element email/record sources aren't expanded (0311).
  4. The gold doc is read but the answer is incomplete (0041, 0452).

  These are concrete `wf.fit()` targets (`approve.keep_k`, `max_docs`, `per_doc`, synthesizer rules). They are better handled by orch-optim's TBR-GEPA on train splits than by hand-tuning on val.

## 3. Engine speed (B3)
Method: HEAD vs worktree, alternating processes, median of 5 × median-of-9, on a machine at load 18–29.

| Benchmark | Before | After | Change |
| --- | --- | --- | --- |
| `import operad`, wall time (21 runs) | 436 ms | 368 ms | −16% |
| `import operad`, cumulative (`-X importtime`) | 293 ms | 203 ms | −31% |
| Sequential(20) | 15.5 µs/node | 13.2 µs/node | −15% |
| Traced Workflow(20) | 32.8 µs/step | 23.8 µs/step | −28% |
| Map(5000) | 23.0 µs/item | 21.8 µs/item | −5% |
| DecisionBatchScorer, 64 / 256 questions | 1,081 / 3,760 µs | 1,015 / 3,155 µs | −6% / −16% |
| Sidecar bind / window / receipt | 13.9 / 149 / 25.9 µs | 12.7 / 156 / 26.4 µs | −9% / noise / noise |
| KnowledgeRead (5 of 1,000 citations) | 320 µs | 110 µs | −66% |
| to_spec / from_spec (20 nodes) | 0.92 / 1.97 ms | 0.97 / 1.93 ms | noise |

**Changes behind these numbers:**
- **Output hashing:** `hash_content` reuses the root frame's `output_dump`.
- **Sidecar:** `bind()` unpacks the pin fields directly.
- **KnowledgeRead:** O(1) alias lookup.
- **Graph chains:** a step whose only consumer is the next step runs inline in its dependency's task.
- **`node_frame`:** a small class instead of a generator context manager.
- **Edge cache:** root edges are cached per version.
- **Lazy imports:** `httpx` and `operad.eval` load on first use, so `operad.matches_quote` is now a lazy wrapper.

**Opt-in pinned Knowledge disk cache** (`OPERAD_KNOWLEDGE_CACHE_DIR`):
- **Key:** sha256 of (`revision`, `source_snapshot_sha256`, route, canonical request, tenant). No token.
- **Scope:** search with a publication pin, `read-objects`, `tabular/query` and `tabular/values`. Never head, harness, fallback answers or errors.
- **Storage:** atomic, sharded JSON files.
- **Cassettes:** it sits inside the effect `call()`. Record and `record_missing` still record every response, and replay never touches the disk.
- **Effect:** repeated pinned searches across processes drop from 40–100 s to under 1 ms.

## 4. Studio UX (`apps/dashboard`)
**New in this wave:**
- `GET /api/knowledge/databases` (`:18500/healthz`, 2 s timeout, `[]` offline, longest-prefix table mapping), shown as Build-rail chips.
- Lazy `GET /api/runs/{id}/frames/{index}/prompt` → `{full_prompt}` via `trace.full_prompt(frame)`; bulk traces no longer carry prompts.
- Map/Loop per-item selector.
- `trace_stats.decision` probability and entropy bars on `s1-decision` nodes and panels (per axis for the scorer; top-level values come from the relevance axis).
- `GET /api/benchmarks`: a suite table (Baseline A vs whatever arms exist) and an SVG Pareto frontier, shared with the Fit page. No new npm dependencies.
- Blame, repair and fit now call the REAL API: `Blamer.blame`, `operad.train.repair`, `operad.train.fit`.
  - Runs are rebuilt as `Sample`s and `EvalContext`s.
  - The criterion is built per sample: `CitationGroundingLoss` as a veto, plus the critique/expected-answer rubric only where an expected answer exists.
  - Default trainable patterns are `task`, `rules`, `*.task`, `*.rules`.
  - There is a $2 default hard spend cap (`DEFAULT_CAP`), `steps` must be ≤ 20, canary lists hold ≤ 16 runs, and only one job per kind can run at a time (409).

**Headless Chrome DOM check** (real `create_app`, seeded offline Map + DecisionAgent + scorer + citing leaf):

| Rail | Markers found |
| --- | --- |
| `/workflows` | 8 db chips (4 with table badges), chip toggles, 9-node graph |
| `/runs/:id` | 9 graph nodes, 3 decision bars, 2 entropy bars, 2 decision panels, item selector (item 0 filters the timeline 15 → 4 frames and puts focus rings on 3 nodes), lazy full prompt, `[C1]` chip opening the evidence drawer, repair drawer with canary picker |
| `/fit/:id` | Pareto SVG (4 points, 2 on the frontier, path drawn, tooltip); unknown id shows a 404 box |
| `/benchmarks` | 2 suites from `day0_monolithic.json`, `baseline_a` rows, strata columns, 2 Pareto SVGs |
| `/cassettes` | renders |
| All rails | console errors `[]`, no error-boundary text |

**LOC:**

| Area | Before | After |
| --- | --- | --- |
| Backend | 556 | 814 (new `optimize.py`, `scorecards.py`) |
| Dashboard tests | 154 | 296 |
| Frontend TS/TSX | 2,149 | 2,942 |

## 5. Review
An adversarial opus review raised 14 findings; all are fixed, with regression tests. The main ones:
- Lint keyword false positives steering text questions onto SQL, and an unlinted repaired plan.
- Duplicate `top_k` knobs lost on `from_spec`.
- Unbounded spend, plus concurrent optimizer jobs.
- A rubric applied to unlabeled samples (which neutralized the canary gate).
- calc: `0**-1` returned Infinity; `pct_change` gave the wrong sign on a negative base; underflow was unchecked; there was global Decimal context mutation.
- A scorecard file could 500 the endpoint.
- Decision stats were pooled across axes.
- The Knowledge database endpoint wasn't validated.
- Frontend polling never stopped.
- Trace payloads were bloated.

## 6. New symbols for orch-optim

**Tools: `operad.tools.calc`**
- `calculate(expression) -> str` is a `$0` Tool, and `NumericCalcTool` is the same object.
- `evaluate(expression) -> Decimal` (34 digits).
- Helpers: `pct_change(old, new)`, `cagr(begin, end, years)`, `ratio(a, b)`.
- AST-whitelist only, with bounded size/depth/exponent. Non-finite results and underflow raise `ValueError`.

**Patterns: `operad.agents.patterns`**
- `SearchScreenRead(database, *, top_k=16, keep_k=8, exceptions=False, expand=False, deep=False)`.
  - The trainable knobs live on its children: `search.top_k` and `approve.keep_k`.
  - `exceptions` adds the `authority_or_exception` axis.
  - `expand` adds the `QueryPlanner` (up to 3 queries) fan-out.
  - `deep` switches the read step to `KnowledgeExpand` and enables document-level approval.
- `HybridTabularRetrieve` → `HybridEvidence{evidence: VerbatimSet, table}`.

**Platform: `operad.platform.knowledge`**
- `KnowledgeExpand(database, *, per_doc=12, max_docs=3)`, `ReadRequest` → `VerbatimSet`.
- `CACHE_DIR_ENV = "OPERAD_KNOWLEDGE_CACHE_DIR"`.

**Intent: `operad.ir.intent`**
- `lint_plan(plan, tables, goal="") -> list[str]`.
- `needs_calc(plan, goal="") -> bool`.
- `compile_plan(plan, tables, *, goal="")`.
- `WorkflowPlanSpec.needs_calc`.
- `CALC_RULE` and `ANSWER_RULE`.
- Lint errors feed the single repair. A repair is accepted only if it compiles and does not add lint errors.

**Studio**
- Optimizer endpoints follow the contract in `design/studio-api-wave2.md` (Wave 3 additions).
- Hooks used: `Blamer(llm=BlamerAgent).blame(ctx, outcome, critique=)`; `repair(wf, sample, criterion=, blamer=, rewriter=, guard=, canary=)`; `fit(wf, train, val, criterion, mode=, steps=, max_cost_microusd=)`.

## 7. Open items
- **Gate 1 gap on enterpriserag (fresh 0.533 vs 0.733):** the failure modes in §2 are `fit()` targets for orch-optim. The engine already exposes them as hypers and rules.
- **Upstream contention:** Cloud Compass contention still dominates latency and sample loss. The bridge-side fixes (cancel abandoned requests, cache, cap concurrency) are out of scope, and the bridge was not restarted.
- **Prompt-cache misses:** synthesizer prompts below about 1k tokens get no KV-cache hits. Prompts were not padded.
- **Cleanup by literal path only:**
  - The throwaway eval harnesses `w3eval`, `w3eval2` and `w3eval3` were deleted.
  - Scratchpad files were left in place: D3's `d3_serve.py`, `d3_cdp.mjs` and `d3shots/`, and B3's `b3bench/`.
  - `/private/tmp/claude-501/d3data`, recreated by the final headless check, was also left in place.
