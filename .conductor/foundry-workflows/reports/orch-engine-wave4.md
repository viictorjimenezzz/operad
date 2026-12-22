# orch-engine — Wave 4 Completion Report

Branch `feature/workflows-engine`, based on `38b42af`. Commits:
- `2837e1b`: from_intent v4 (F1–F5), save/load/summary, cassette speed.
- `991a02a`: Studio Wave 4.
- `c778b4c`: review fixes.
- `8a88fe1`: auditor table quotes and units.
- This report.

## 1. Exit gate

| Check | Result |
| --- | --- |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **257 passed in 2.6 s** |
| `pnpm typecheck && pnpm lint && pnpm build` | clean (0 new npm deps) |
| Headless Chrome, all 5 rails (real `create_app`, seeded offline, strict import allowlist) | **pass, 0 console errors** (§5) |
| Live `from_intent()` v4 on 4 corpora | **enterpriserag beats Baseline A on accuracy, cost, p50 and p95**; t2 trails A by 1 sample; graphrag-medical clean; frames 0/4 (§2) |
| Throwaway scripts | deleted by literal path (eval harness, cassettes, caches); session scratchpad untouched, per your instruction |

## 2. Live `Workflow.from_intent()` v4 vs Day-0 Baseline A

Setup:
- Bridges `:18443` and `:18500`, never restarted; `record_missing` cassettes and `OPERAD_KNOWLEDGE_CACHE_DIR`.
- Paired on the same sample ids as Baseline A. **All slices are fresh**: disjoint from every id used in Waves 2–3.
- Generic suite-level goals only.
- t2-ragbench gate metric is `verified_acc`, per 09 §1.
- Code: `2837e1b`, which is v4 *before* the review fixes. Frames ran while the tree was moving to `c778b4c`.

| Corpus (n used / excluded) | Primary: v4 vs A | Secondary | W/T/L | Grounding (markers / auditor) | µUSD/sample: workflow / incl. architect / A | p50 / p95 s: v4 vs A |
| --- | --- | --- | --- | --- | --- | --- |
| `enterpriserag` (12 / 0) | **fact_score 0.713 vs 0.626** | all_facts 0.583 vs 0.333; false abstention 0.25 vs 0.17; cited_recall 0.92 vs 1.00 | **5/4/3** | 1.00 / 1.00 | **771** / 968 / 1,521 | **30.4 / 69.5** vs 42.9 / 117.8 |
| `t2-ragbench` (8 / 0) | verified_acc 0.875 vs 1.000 | numerical_accuracy_tol 0.750 vs 0.875 | 0/7/1 | 1.00 / 1.00 | 757 / 1,031 / 645 | **8.9 / 10.8** vs 25.9 / 43.8 |
| `graphrag-medical` (6 / 0) | answer_correctness 0.406, coverage 0.543 | rouge_l 0.124, tiered_accuracy 0.583 | – (no Baseline A) | 1.00 / 0.83 | 1,816 / 2,336 / – | 16.9 / 40.1 |
| `frames` (4 / 2, upstream 503 ×7) | judge_correct 0.00 | gold_recall_retrieved 0.68; all_support_r10 0.00 | – (no Baseline A) | 1.00 / 1.00 | 2,737 / 4,699 / – | 58.8 / 130.5 |

- **t2 sample count:** only 8 fresh val ids remain paired with Baseline A, so n=8 rather than 12.
- **enterpriserag (Gate 1 met, n=12).** Topology: `SearchScreenRead(deep, relevance axis only, min_docs → read.max_docs=6)` → `VerifiedSynthesizer(low effort)`.
  - Accuracy +0.087 and all_facts +0.25.
  - Cost −49%, p50 −29%, p95 −41%.
- **t2-ragbench (Gate 1 not met on accuracy).** It is 2.9× faster at p50 and 4× faster at p95, but +17% cost.
  - The single loss (084) printed the bare `calculate` value "75.03" for a percent answer. That is fixed in `8a88fe1` (final answers keep their unit/%) but not re-measured.
  - SQL still returned 0 rows on 4 of 8 samples; the planner is 42% of cost (F1 is only partly closed).
- **graphrag-medical** synthesized `HybridTabularRetrieve(graphrag_medical_regimens)` → `VerifiedSynthesizer`: 100% marker grounding.
  - The 0.83 auditor rate came from `DraftAuditor` rejecting verbatim `[T#]` cell quotes (074). Fixed in `8a88fe1`: quotes now also verify against cited table rows.
  - The faithfulness and doc-recall scorer fields are 0 only because the harness couldn't map live source ids to `med_*` doc ids.
- **frames** synthesized `HybridTabularRetrieve` → follow-up `Agent` → `HybridTabularRetrieve` → `VerifiedSynthesizer(calculate)`.
  - All 4 abstained, because the fixed two-hop chain never retrieves every supporting article (all_support_r10 = 0).
  - Multi-hop frames needs a bounded iterative `Loop(retrieve → gap check)` archetype. This is the top Wave 5 B5 item.
- **Architect:** 1 `thinking_high` call per corpus (2–8k µ$, 4–13 s), lint clean with no repair, and `save`/`load` round-trip with an identical digest on all 4.

## 3. Engine changes (from_intent v4, F1–F5 + review)

**F1/F3 (screening and SQL)**
- The screen is 1-axis relevance when it sits beside `HybridTabularRetrieve`. The authority axis is kept for policy/conflict goals.
- `SQLPlanner` guidance: no free-text phrase filters, ORDER BY on identifying columns, LIMIT 25–40 (≤200 when filtering only by entity and period).
- `KnowledgeTabular.truncated` is now also true when the SQL's own LIMIT was reached.

**F2/F5 (synthesis)**
- Rules: answer every supported part; a stated decrease in an *amount* is negative (ratios and rates keep their natural sign); "Final answer" only for single values, with unit.
- Synthesizer runs at `reasoning_effort="low"`. Reasoning parameters are sent only to reasoning-capable models (`config.supports_reasoning`).
- KV-cache diagnosis: the synthesizer's static prefix is about 300 tokens, below the 1024-token cache minimum, and stable across samples. Prompts were not padded.
- The real cache bug was field order on patch turns. `PatchIn.render_last` keeps the evidence prefix shared between draft and patch: 1,034 → 10,939 shared chars.

**F4 (reading)**
- `KnowledgeExpand` merges record objects into element hits for few-element sources (`window_chars=2400`) and caps total windows at 18k chars across documents.
- Adaptive document count: approved documents are padded up to `min_docs` (default 1) only when relevance p ≥ 0.30, up to `read.max_docs=6`.
- `QueryPlanner`: the raw question is always searched, plus a lexical and a conceptual query; at most 3, deduplicated ignoring case and whitespace.

**Review (10 findings, all fixed)**
- A partial cassette tail swallowed the next recording.
- Untrusted import execution on `load`. Specs may now import only `operad` plus `allow_imports()` / `OPERAD_TRUSTED_IMPORTS` prefixes, checked before import; the digest is documented as an integrity check.
- Noise-document padding.
- SQL LIMIT silently dropping rows.
- Raw-question recall.
- Expand cost and flooding.
- Sign-rule over-application.
- Reasoning params sent to unsupported models.
- Authority axis dropped beside tabular.
- save/summary edge cases.

## 4. SDK ergonomics & microbenchmarks

**New API**
- `wf.save(path, **metadata) -> Path` writes an atomic `WorkflowBundle` JSON with spec, `operad_version`, `created_at` and user metadata. Reserved keys cannot be overridden.
- `Workflow.load(path)` (`= Module.load = operad.load`) verifies `spec_digest`; tampering or a mismatch raises `BuildError("schema_drift")`. Trained values and `requires_grad` round-trip exactly, with zero pickle.
- `wf.summary()` prints a Markdown table: path, class, kind, model, trainable / total params, pinned rules count, plus a header with node count and digest.
- `operad.utils.files.atomic_write` is now the single implementation (spec, registry, Studio store).

**Benchmarks** (HEAD vs worktree, alternating processes, medians of 5 runs × 9 repeats, machine load 14–20):

| Benchmark | Before | After |
| --- | --- | --- |
| `CassetteSession` load, 5,000 lines / 8.5 MB | 53.1 ms | **6.7 ms (−87%)** |
| `CassetteSession` load + 50 gets | 50.3 ms | **7.1 ms (−86%)** |
| `CassetteSession` put | 20.6 µs | 21.1 µs (noise) |
| `import operad` wall / `-X importtime` | 200 / 143 ms | 194 / 141 ms |
| Sequential(20) | 9.23 µs/node | 9.24 µs/node |
| Traced Workflow(20) | 12.8 µs/step | 12.5 µs/step |
| Map(5000) | 11.28 µs/item | 11.38 µs/item |
| DecisionBatchScorer 64 / 256 questions | 649 / 2,339 µs | 669 / 2,348 µs |
| ArtifactSidecar bind / window / receipt | 7.34 / 123 / 18.1 µs | 7.60 / 120 / 17.9 µs |
| to_spec / from_spec (20 nodes) | 0.420 / 1.033 ms | 0.434 / 0.863 ms |

No regressions: differences of ±3% are noise. The cassette loader now indexes lines lazily and splits on newlines only, which fixes responses containing U+2028/U+0085.

## 5. Studio Wave 4

**Live optimizer drawer**
- `GET /api/jobs/{id}/events` SSE (`node_end` / `optim` / `job_end`) shares one log mechanism with run SSE; the `useJob` hook replaces polling.
- Repair and fit results show a `🔒 pinned_rules` SHA-256 intact badge, canary/val before → after delta, grounding vetoes, spend vs cap, and per-path `old → new` diffs.

**Benchmarks rail**
- `/api/benchmarks` returns `{suites, gates, errors}` and parses harness summaries (`b_seed`, `baseline_c`, `pareto_front*`, …), `fit_quality` / `pareto_fit` reports, `gate3_report.json` and Scorecards.
- t2-ragbench uses `verified_acc` as its gate metric.
- A data-driven **Vision Gates 1–5 panel**:

| Gate | Status | Basis |
| --- | --- | --- |
| 1 | fail | on t2, no arm beats Baseline A on verified_acc + cost |
| 2 | pending | — |
| 3 | fail | abstention precision 80% < 90% |
| 4 | pending | — |
| 5 | pending | — |

  These come from the real optim result files when present. There are no hardcoded results.

**Headless Chrome** (final, at `c778b4c`, with `OPERAD_TRUSTED_IMPORTS=__main__` for the seeded helper):

| Rail | Markers found |
| --- | --- |
| `/workflows` | 8 db chips (4 with table badges), graph 9 nodes |
| `/runs/:id` | 3 decision bars, 2 entropy bars, item selector filters the timeline 15 → 4 with 3 graph focus rings, lazy full prompt, `[C1]` chip opens the evidence drawer, repair drawer with canary picker |
| `/fit/:id` | Pareto SVG (4 points, 2 on the frontier, path) |
| `/benchmarks` | 2 suites + Baseline A rows, 2 Pareto SVGs |
| `/cassettes` | renders |
| All rails | console errors `[]` |

The live repair/fit drawer (SSE events, pinned-intact badge, deltas, diffs) was verified by ST4 with real repair and fit jobs driven by offline fake LLMs.

## 6. LOC

| Area | Wave 4 start | Now |
| --- | --- | --- |
| Engine | 6,393 | 6,568 |
| tests/engine | 2,333 | 2,426 |
| Dashboard backend | 814 | 977 |
| Dashboard tests | 296 | 341 |
| Frontend TS/TSX | 2,942 | 3,200 |

## 7. New symbols for orch-optim / users

**SDK**
- `Module.save(path, **metadata) -> Path`, `Module.load(path) -> Module` (= `Workflow.load`, `operad.load`), `Module.summary() -> str`.
- `operad.ir.spec.allow_imports(*prefixes)` and `OPERAD_TRUSTED_IMPORTS`. **Users must register their own packages** before `load` / `from_spec` / Studio runs of custom classes.

**Config:** `operad.core.config.supports_reasoning(model)`, `REASONING_MODELS`.

**Platform:** `KnowledgeExpand(database, *, per_doc, max_docs=6, window_chars=2400)`, `TOTAL_CHARS = 18000`.

**Patterns**
- Approval: `approve(min_docs=1)`, `PAD_P = 0.3`.
- Queries: `Queries{lexical, conceptual: str}` and `Expansion(Queries)`.
- `PatchIn.render_last`.

**Intent**
- `SYNTHESIS_CONFIG` (`reasoning_effort="low"`, trainable).
- Updated `CALC_RULE` and `ANSWER_RULE`.

**Tables:** `TableOut.truncated` is now also true when the SQL LIMIT is reached.

## 8. Open items (Wave 5)
1. **frames multi-hop:** needs a bounded iterative retrieval archetype (`Loop(retrieve → missing-hop check, max_iter ≤ 3)`), selected by `from_intent` for multi-hop goals.
2. **t2 SQL:** 50% zero-row queries and 42% of cost. Gate the tabular branch as fallback-only, or let s1-decision pick the table route.
3. **t2 confirmation run:** re-run with `8a88fe1`, since the unit fix should flip 084.
4. **enterpriserag:** hedged "does not establish …" caveats (0226, 0093, 0238) and one retrieval miss (0093). These are `wf.fit()` targets on train, as `SYNTHESIS_CONFIG` and the rules are trainable.
5. **Synthesizer KV cache:** prefixes under 1024 tokens never cache. Options are moving stable few-shot examples into the prefix via `wf.fit()` example mining, or accepting the miss.
6. **Bridge contention:** Cloud Compass 503s cost 2 frames samples and many hybrid→lexical fallbacks.
