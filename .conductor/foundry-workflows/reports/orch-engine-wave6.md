# orch-engine — Wave 6 Completion Report

Branch `feature/workflows-engine`, based on `009f5b0`. Commits:

| Commit | Contents |
| --- | --- |
| `effe8d8` | hedged search |
| `17156f2` | Studio bundle export/import |
| `84e7ded` | deep hops, compact HopAuditor, TransferableMechanism |
| `b6ea7b5` | review fixes |
| `f0047c1` | synthesis rules + test de-flake |
| (this report) | — |

## 1. Exit gate

| Check | Result |
| --- | --- |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **292 passed in 3.1 s**, stable over 5 runs |
| `pnpm typecheck && pnpm lint && pnpm build` | clean, 0 new npm deps |
| Headless Chrome, all 5 rails, final code | **pass, 0 console errors**; bundle export 200, re-import same digest, tampered → 422 |
| Cleanliness: `ruff check --select F` (operad engine pkgs, cli, apps/dashboard, tests/engine) | **0 findings**; removed a dead `TYPE_CHECKING` httpx import. `B023` hits in `scorecards.py` are false positives (closures called inside the same iteration) |
| Live: bright | **target met: ndcg10 0.553** (target ≥ 0.25) |
| Live: t2-ragbench | **verified_acc 0.957, equal to A, at −25% cost**. p95 < 40 s **not proven cold**: §2.3 |
| Live: frames | **target missed**: 0.33–0.40 (target ≥ 0.50), cost about 2× target |
| Throwaway files | deleted by literal path; session scratchpad untouched, per your instruction (K6 left one `knowledge.py.bak` there, §6) |

## 2. Live results

**Setup**
- Bridges `:18443` / `:18500`, never restarted. Concurrency ≤ 3, `record_missing` cassettes, generic suite-level goals.
- E6 ran on `84e7ded`. The confirmation run E6b ran on `f0047c1` (final).
- There is no Baseline A for frames or bright.

### 2.1 bright: TransferableMechanism retrieval

Run E6, 8 fresh ids (Wave 5's six excluded), 0 excluded.

| ndcg10 | cited_ndcg10 | recall10 | all_support10 | grounding (markers / auditor) | µ$/q | p50 / p95 s |
| --- | --- | --- | --- | --- | --- | --- |
| **0.553** (Wave 5: 0.113 on other ids) | 0.393 | 0.75 | 0.75 | 1.00 / 8 of 8 | 1,357 | 5.8 / 9.6 |

- **Topology:** `SearchScreenRead(reasoning=True, expand)` → `VerifiedSynthesizer`. Every sample got 3 mechanism queries plus 1 lexical query (e.g. "Rolle's theorem…", "one-sample t test…"), screened on the `transferable_mechanism` axis.
- **Goal:** "Retrieve the passages that help solve reasoning-intensive questions (coding problems, theorems, scientific laws) and answer with citations."
- **Cost driver:** the QueryPlanner (723 µ$/q on gpt-5.4-mini). That is an obvious `wf.fit(mode="pareto")` downshift target.
- **Misses:** 173 (gold at rank 19) and 139 (no gold doc retrieved).

### 2.2 frames: deep hops + compact HopAuditor

The same 8 fresh ids in both runs; 016, 021, 035, 037, 049, 051, 079 and 088 were never used before E6.

| Run | n (excluded, upstream 503) | judge_correct | all_support_r10 | µ$/q | HopAuditor µ$/q | hops / hop-1 sufficient / converged | p50 / p95 s |
| --- | --- | --- | --- | --- | --- | --- | --- |
| E6 (`84e7ded`) | 5 (3) | **0.40** | 0.60 | 1,851 | 645 | 2.8 / 0 of 5 / 1 of 5 | 98.8 / 141.8 |
| E6b (`f0047c1`, re-run) | 6 (2) | **0.33** | 0.33 | 2,205 | 670 | 3.0 / 0 of 6 / 1 of 6 | 102.4 / 137.5 |
| Wave 5 (other ids) | 6 (2) | 0.00 | 0.33 | 1,858 | 703 | 3.0 / – / 0 of 5 | 68.7 / 108.8 |

- **Topology:** `IterativeRetrieve(max_hops=3, KnowledgeExpand hops, routed table)` → `VerifiedSynthesizer(HOP_RULE, calculate)`. Every architect call was lint clean and round-tripped through `save`/`load` with an identical digest.
- **Verdict: frames is improved from 0, but not solved.** 2 correct each run, 1.00 marker grounding, and the target ≥ 0.50 was missed.
- **Digest cost:** the auditor digest shrank by 72%, but auditor cost per question fell only 5–8%. The auditor never declared sufficiency live (0 of 11 at hop 1), so all 3 hops still run.
- **Failure modes (both runs):**
  1. **HopAuditor too strict:** it asks for "explicit" confirmation when the evidence already holds the answer (088, 079).
  2. **Writer still hedges despite `HOP_RULE`:** 016 had every gold doc but called the link "unsupported"; 049 said the dates "cannot be determined".
  3. **Tabular routing wasted on text-shaped multi-hop:** the router sent 5 of 6 frames questions to SQL, making SQLPlanner the top cost (878 µ$/q).
  4. **Retrieval misses** on 037.
- **Next step:** calibrated auditor sufficiency via `wf.fit()` on frames train ids, plus routing frames multi-hop to text-only. These are trainable surfaces (`loop.body.auditor.*`, `table.selector.decide.*`), so they belong to orch-optim's `fit()` rather than more hand-tuning on dev ids.

### 2.3 t2-ragbench: hedged search and synthesis rules

Full paired val set, all 24 ids. This is **not fresh**: every id was used in earlier waves. 009 is excluded from verified_acc by the manifest.

| Run | verified_acc | num_acc_tol | W/T/L vs A | grounding | µ$/q (incl. architect) | p50 / p95 s | hedge fired / won |
| --- | --- | --- | --- | --- | --- | --- | --- |
| E6, `84e7ded`, cold, contended | 0.870 | 0.625 | 0 / 21 / 2 | 1.00 | 453 (535) | 40.3 / 57.9 | 23 / 17 of 24 |
| **E6b, `f0047c1`** | **0.957** | **0.708** | **1 / 21 / 1** | 1.00 | **489** (579) | 3.4 / 13.5 † | 3 / 3 of 24 |
| Baseline A | 0.957 | 0.708 | – | – | 653 | 30.3 / 43.8 | – |

- **Accuracy:** the E6 losses 075 and 084 had correct values but were tagged `hedged_answer` (no "Final answer:" line, and "approximately"). `f0047c1` fixes both. The remaining loss, 052, used the accumulated-depreciation balance instead of the gross balance; it was routed to text.
- **Cost:** −25% vs A (Wave 5: 346 µ$ with zero SQL routes; 7 of 24 now route to SQL).
- **† Latency is not a cold result.** The E6b run was cold on the operad side (no disk cache, empty cassette), but the bridge served 21 of 24 searches from its own cache (≤ 0.1 s). Fresh-query probes still took 7.5–12.1 s hybrid and 17–26 s lexical.
- **The cold measurement (E6) is worse than Wave 5's** (p95 57.9 s vs 85.0 s then; A 43.8 s). Under 3-way load the lexical hedge leg itself took 30 s or more, so the tail is about 10 s plus the lexical latency. The 18 s deadline only bounds the hybrid leg.
- **Verdict:** hedging trims the worst tail but does not reach `p95 < 40 s` on a contended bridge. That needs bridge-side fixes: cancel abandoned requests, cache pinned searches, cap upstream concurrency.

## 3. Engine changes

**Hedged search** (`knowledge.py`)
- **Deadline:** `HYBRID_DEADLINE_S` now defaults to 18 s (`OPERAD_HYBRID_DEADLINE_S`).
- **Hedge leg:** after `OPERAD_HEDGE_AFTER_S` (default 10 s; 0 disables), a lexical leg starts on a dedicated `knowledge-hedge` lane, which inherits the knowledge lane's limit.
- **Race rules:**
  - The first success wins.
  - The loser is cancelled and awaited, so no slot leaks.
  - `fallback_mode="lexical"` is set only if the hedge won.
  - A hybrid 4xx is raised, not masked.
- **Cassette purity:** the race runs inside the effect's `call()`. The effect records one deterministic response and replay never races.
- **Caching:** pinned lexical fallback answers are cached under the **lexical** key, never the hybrid key.
- **Env parsing:** both env vars are validated; non-finite or negative values fall back to the default.

**IterativeRetrieve** (`patterns.py`)
- **Deep reads:** hops read with `KnowledgeExpand(per_doc=6, max_docs=3, window_chars=2400)`.
- **Hop budget:** each hop gets a share of `(i+1)·TOTAL_CHARS/max_hops`. Windows cut by the budget stay re-readable on later hops and are restored when the loop stops.
- **Merging:** windows are taken round-robin across documents.

**HopAuditor**
- **Digest:** one ≤ 300-char excerpt per source, matched to the question, plus `$0` bridge facts (dates, numbers with units, multi-word names).
  - The extractor is linear-time and handles Unicode.
  - It doesn't start names on months or stopwords and doesn't merge across "and".
  - Size: −72% at hop 3; hop-1 sufficiency works on synthetic inputs.
- **Rules:** stricter sufficiency rules. `HOP_RULE` plus `calculate` go on multi-hop writers.

**TransferableMechanism**
- `QueryPlanner` / `SearchScreenRead(reasoning=True)` produce `MechanismQueries` (2–3 mechanism queries plus 1 lexical) and screen on the `transferable_mechanism` axis.
- One `MECHANISM_KINDS` constant holds the mechanism list.
- `from_intent` turns it on only for strong cues: reasoning-intensive, theorems, coding problems, data structures, math/scientific/technical reasoning, scientific laws/principles, solution mechanisms.

**Synthesis rules**
- Single-value answers always end with an unqualified `Final answer: <value>` (no "approximately").
- Multi-hop writers must never call a stated link unresolved.

**Review:** 11 findings (1 high, 5 medium, 5 low), all fixed:
- the hop-budget screened-handle loss;
- reasoning keyword false positives ("TV programming", "algorithmic trading policy" …);
- uncached hedge fallbacks;
- import name hijack, which now returns 409;
- non-Latin-1 export filenames;
- quadratic `bridge_facts`;
- dates swallowed by name extraction;
- import errors returned as 500 (now 422, with a 413 cap);
- unvalidated env parsing;
- a hybrid 4xx masked by the hedge;
- the hedge lane not inheriting a custom knowledge-lane limit.

## 4. Studio: bundle export/import

- `GET /api/workflows/{digest}/bundle` downloads a `Module.save`-compatible `WorkflowBundle` (spec plus `name`/`operad_version`/`created_at`). The filename uses RFC 5987 (`filename*=UTF-8''…`) with an ASCII fallback. It loads with `Workflow.load` / `operad inspect`.
- `POST /api/workflows/import`:
  - **Digest:** verifies `spec_digest`; a mismatch or tamper gives 422 `schema_drift`.
  - **Rebuild:** rebuilds with `from_spec`; untrusted imports give 422 with the `allow_imports` / `OPERAD_TRUSTED_IMPORTS` hint.
  - **Size:** a 5 MB limit returns 413.
  - **Naming:** metadata `name` is only a suggestion, and a collision with a different digest returns 409.
  - The file text is sent verbatim, so float normalization can't break the digest.
- **Workflows rail:** an Export link per row and an Import button that shows errors cleanly.
- **Verification:**
  - Offline tests cover the round trip, tamper, untrusted import and `Module.load`.
  - Headless Chrome shows the Export/Import controls; a downloaded bundle re-imports with the same digest and a tampered one gets 422.
  - All 5 rails show 0 console errors.

## 5. LOC

| Area | Wave 6 start | Now |
| --- | --- | --- |
| Engine (incl. `cli.py`) | 7,028 | 7,267 |
| tests/engine | 2,693 | 2,884 |
| Dashboard backend | 977 | 1,037 |
| Dashboard tests | 341 | 387 |
| Frontend TS/TSX | 3,327 | 3,386 |

## 6. Notes, decisions and leftovers

- **Decisions:**
  - The hedge uses its own lane, which trades up to 4 extra concurrent lexical requests for not being stuck behind stalled hybrid calls.
  - A loop stopped because the auditor repeated a query still reports `converged=True`; the Wave 5 trade-off is unchanged.
  - Fact extraction drops names ending in a month word ("Theresa May"); this is a deliberate trade-off for keeping dates.
- **Leftover outside the repo:** `/private/tmp/claude-501/-Users-viictorjimenezzz-Documents-uthereal-operad/ee50fc91-991a-486e-a52b-ec33736ee538/scratchpad/knowledge.py.bak`. K6 wrote it, which broke the scratchpad rule. I left it, per your instruction to leave scratchpad files alone. It is safe to delete.
- **Wave 7 targets:**
  1. frames: train auditor sufficiency and writer no-hedge rules with `wf.fit()` on frames train ids; route text-shaped multi-hop away from SQL.
  2. Cold p95 under contention needs bridge-side request cancellation and caching.
  3. bright: downshift the QueryPlanner to cut 723 µ$/q.
