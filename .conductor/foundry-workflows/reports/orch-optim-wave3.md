# orch-optim — Wave 3 Report

**Branch:** `feature/workflows-optim`, base `2140515`. **Status:** `WAVE_3_DONE`.

Every number below is from a live run, or from a $0 cassette replay of one. Seeds were developed on **train only**, and val and holdout were each run once per frozen design. Failed infrastructure runs are kept as `*_infrafail*` records.

## 0. Gate verdicts at a glance

| Gate | Verdict | Headline |
| --- | --- | --- |
| 1. Seed workflows vs monolithic A | **Partial** | t2 v2: verified_acc **1.000** vs A 0.957 at **−55% µ$** (Yellow, ceiling-bound). enterprise v2: quality tie (0.692 vs 0.698) at **−60% µ$** and **−57% p50**. legalbench-rag: still **blocked** (Compass 503s, third wave running). |
| 2. Epistemic integrity | **PASS** | 0 grounding vetoes and 0 fabricated `[C#]` in every Wave 3 run. Fail-soft nodes now stamp upstream 503s on frames. |
| 3. Blamer and repair | **Partial** | Pooled abstention P/R **96.3 / 89.7** (target ≥90/90); top-1 **86.7%** (target ≥95%); repair **10** fixed, 0 collateral, 0 promoted canary regressions. |
| 4. `fit(quality)` holdout lift | **Partial** | enterprise: **3 promotions**, **3 mined demos**, val Green (+6.4 pp, p≥0 = 0.99). Locked holdout +1.0 pp, CI [−4.2, +5.8] (Yellow, not Green). |
| 5. `fit(pareto)` + replay | **t2 cost/quality PASS; enterprise FAIL; p95 FAIL** | t2: **−79.7% µ$** at **+1.5 pp** holdout. enterprise: **0% cut** (every downshift −7 to −13 pp on val; fit kept calibration only). Model p95 rose on t2 (+32.9%). Replay **byte-identical across PYTHONHASHSEED 1 → 4242 / 7**. |

## 1. Commits

| Commit | Content |
| --- | --- |
| `d7e38e2`, `bb54e05` | `.kcache` gitignored. Harness: items with no score are treated as unrated, and `baseline_a_scores` follows the current primary metric. |
| `0f7fe83` | **Library fixes 1–4**: cited-evidence demo projection; worst-strata canary with a noise-aware floor; lenient in-loop champion plus strict `val_verdict`; 280-char rules and `rejected:rewrite` events; live-only `Budget` (E3); Blamer abstention fixes; Pareto effort lattice, no `top_k` moves, bounded blame penalty. |
| `de137ba` | **t2 v2 seed** and the verified_acc protocol (fix 5). |
| `dcf0db2` | t2 Gate 5 and cross-seed replay parity. |
| `32e3102` | **enterprise v2 seed** (F3–F5 and 503 stamping). |
| `5a5dc17` | legalbench-rag Baseline A infra-fail record. |
| `865f76b`, `d873da6` | Gate 3 on the v2 seeds; numeric `data_gap` screen fix; re-measured on the same cases. |
| _this commit_ | enterprise Gate 4/5 and this report. |

**Tests:** `uv run --no-sync pytest tests -q` gives **285 passed**, of which `tests/optim` is 79. `apps/uthereal` has 13 passed.

## 2. Gate 1: seed workflows (B v2) vs Baseline A (val)

| Suite | Metric | A | B v1 (Wave 2) | **B v2** | B v2 − A (paired) | µ$/q A → v2 | p50 / p95 A → v2 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| t2-ragbench (n=24, 23 rated) | **verified_acc** (raw tol) | 0.957 (0.708) | 0.955 (0.667) | **1.000** (0.750); all 3 strata 1.0 | +0.043, CI [0, 0.130], p≥0 = 0.82 (Yellow: 1 win, 22 ties) | 653 → **291 (−55%)** | 30.3 / 43.8 s → 2.4 / 3.4 s* |
| enterpriserag (n=30) | fact_score | 0.698 | 0.730 | **0.692** | −0.005, CI [−0.19, +0.17], p≥0 = 0.47 | 1,690 → **683 (−60%)** | 63.2 / 157.5 s → **27.3 / 40.6 s** |
| legalbench-rag (n=24) | union_char_f1 | **5/24 clean** (`*_infrafail`) | — | not run live | — | — | — |

\* t2 val search was answered from cache (these questions were searched in earlier waves). Cold live search on train ran at p50 21.0 s / p95 33.2 s, almost all of it upstream search; writer p50 was 2.5 s.

- **t2 v2 graph:** `HybridTabularRetrieve(routed)` → $0 evidence renderer → luna-low `FormulaWriter` + audit → Guard(`KnowledgeExpand` deepen on missing operands) → `NumericCalcTool` → compose.
- **t2 prompt caching:** the writer's static prefix crossed 1,024 tokens, so 49/51 train calls hit the cache. That is the cost win; the prefix is just over the threshold, so shortening it would lose the cache.
- **enterprise v2 graph:** a merged luna-low planner (lexical + conceptual queries + schema-aware SQL, `LIMIT 25`) → `Map(SafeSearch)` ‖ `SafeTabular` → 1-axis relevance screen (1 call) → adaptive `DocumentRead` (2–8 docs, 2,400-char windows) → low-effort writer + $0 `DraftAuditor`.
- **enterprise prompt caching:** v1's 0-cached-token synthesizer was explained by a ~370-token static prefix; a corpus-neutral worked example takes it to ~1,100 tokens. Cached-input ratio is now 0.27.
- **Protocol change (fix 5):** t2 primary metric is `verified_acc`, with raw `numerical_accuracy_tol` as secondary. t2 train dropped 2 unscaled-decimal ConvFinQA golds and 7 golds the official scorer cannot parse (60 → 51). Val and holdout ids are unchanged.
- **legalbench-rag:**
  - From about 00:58 to 02:21 CET, Compass answered realistic legal queries with 503 "warming or throttled", which is its 30 s upstream deadline. Enterprise and t2 searches were succeeding at the same time.
  - Only 5 short privacy_qa questions completed.
  - Probes with nonsense or short queries pass and hide this. **Health probes must be question-shaped and fresh.**

## 3. Gate 2: epistemic integrity

- **Grounding:** 1.00 with 0 `CitationGroundingLoss` vetoes in every Wave 3 run: both v2 seeds, both Gate 5 teachers and candidates, all Gate 3 traces, and the Gate 4 runs.
- **Outage visibility (fix 3):** enterpriserag `SafeSearch`, `SafeTabular` and `DocumentRead` now stamp swallowed 503s, 429s and timeouts on `frame.error`. Gate 3 external_service went from 2/4 to **7/7**.
- **Yellow paths:** enterprise `info_not_found` is 1.0. False abstention is 16.7%, unchanged from v1.

## 4. Gate 3: Blamer and repair (v2 seeds, 59 live failing train traces, Blamer on gpt-6.1-terra)

**Construction:** 140 cases were generated in two pre-declared rounds and all were kept. 59 failed and were blamed: 30 planted node defects and 29 structural cases. 70 planted defects never made a run fail, so the seeds are robust.

| Metric | Target | W2 (v1 seeds) | W3 first run | **W3 after the `data_gap` fix (same 59)** |
| --- | --- | --- | --- | --- |
| Top-1 / cone (30 actionable) | ≥95% | 91.7 / 91.7 | 83.3 / 86.7 (no-LLM 86.7) | **86.7 / 90.0** |
| data_gap P / R | ≥90 / 90 | 0/5 recall | 66.7 / 25.0 | **100 / 62.5** |
| control_flow P / R | ≥90 / 90 | 4/4 | 100 / 100 | **100 / 100** |
| external_service P / R | ≥90 / 90 | 2/4 | 100 / 100 | **100 / 100** |
| no_fault P / R | ≥90 / 90 | 4/4 | 88.9 / 100 | **88.9 / 100** |
| **Pooled over the 4 structural kinds, P / R** | **≥90 / 90** | 80.0 / 61.5 | 92.0 / 79.3 | **96.3 / 89.7** |
| `repair()`: fixed / rolled back / collateral / promoted canary regressions | ≥10/12, 0, 0 | 10 / 2 / 0 / 0 | 9 / 4 / 0 / 0 | **10 / 4 / 0 / 0**; 13/16 correctly blamed; pinned rules intact 16/16 |

- **The fix (`d873da6`):** the numeric `data_gap` screen now suppresses the gap only when the gold value can be rebuilt from evidence operands in one arithmetic or percent-change step, scale-insensitively (−25% ≡ −0.25).
- **Disclosure:** this re-measures the same suite after fixing a bug that the suite exposed. Both runs are reported.
- **Remaining misses:**
  - 1 t2 data_gap where 516 − 165 happens to equal the gold.
  - 2 enterprise data_gaps where non-gold documents cover ≥50% of the gold words.
  - 4 enterprise localization misses: an inverted screen blamed as "capacity", a vague-rule defect blamed on the screen, and an answer the LLM judged equivalent although the judge scored it 0.5.
  - The no-LLM heuristic matches the LLM Blamer on top-1 (86.7 vs 86.7). The LLM step adds abstention quality but no localization gain on these seeds.

## 5. Gate 4: `fit(mode="quality")` (enterpriserag v2; train → val gate → holdout once)

| | seed (v2) | fit best |
| --- | --- | --- |
| val fact_score (n=30) | 0.6923 | **0.7562** (`val_verdict` **Green**: Δ +6.4 pp, CI [+0.3, +14.4], p≥0 = 0.99; vs A +5.9 pp, Yellow) |
| **holdout fact_score (n=60, once each)** | 0.7435 | **0.7532** (Δ +1.0 pp, CI [−4.2, +5.8], p≥0 = 0.67, **Yellow**) |
| vetoes / errors | 0 / 0 | 0 / 0 |

- **val_history:** 0.6923 → 0.7124 → 0.7393 → 0.6698 → 0.7562 → 0.7209 → 0.7267 (10 steps).
- **Step outcomes:** **3 promotions**, 3 canary rejections, 1 rewrite rejected at the 280-char cap, 1 data gap (`qst_0397`).
- **Final edits:**
  - The writer `task` was rewritten.
  - Writer `examples` became **3 mined train demos** (`bootstrapped_examples_count` = 3). This was impossible in Wave 2, where 0 demos fit the 350-token budget; fix 1 made it work.
  - No rules edit survived.
- **Leaks:** 0 on the edited values. The v2 **seed** carries pre-existing flags the optimizer didn't cause:
  - `plan.rules` contains the number `25`.
  - One rule each in plan and writer exceeds 280 chars.
  - The hand-written seed examples have `sample_id=None`.
- **Verdict:** Gate 4's machinery now works (Wave 2 had 0 promotions on both suites). The holdout lift is positive but not significant at n=60, so **Gate 4 is not passed**.

legalbench-rag Gate 4 was not possible, because its seed was never measured live. t2 Gate 4 was not attempted: val is already at verified_acc 1.000 with no headroom, and the protocol forbids optimizing toward the corrupted raw ConvFinQA labels.

## 6. Gate 5: `fit(mode="pareto")` and replay determinism

| Suite | Teacher → candidate (fit's own choice) | val | Holdout quality | Holdout µ$/q | Cost cut | Model-latency p50 / p95, holdout | Verdict |
| --- | --- | --- | --- | --- | --- | --- | --- |
| t2-ragbench (verified_acc) | terra → writer on luna(low) + 3 distilled teacher demos | 1.000 → 0.958 | 0.970 → **0.985** (+1.5 pp, CI [0, +4.5], p≥0 = 0.82) | 2,782 → **564** | **−79.7%** | 1.9 / 4.6 s → 2.5 / 6.1 s (+32% / +33%) | Cost and quality **PASS**; p95 **FAIL** |
| enterpriserag (fact_score) | terra → **teacher + calibration only** (threshold 0.70 → 0.80) | 0.805 → 0.805 | 0.7699 → 0.7699 (Δ 0) | 5,775 → 5,775 | **0%** | 4.6 / 7.0 s → same | **FAIL**: every downshift rejected (writer→luna(medium)+demos −7.7 pp at 73% cut; writer effort low −7.4 pp; plan→luna −7.1 pp at 15%; plan effort none −12.9 pp) |

- **Replay parity (t2, `w3_holdout_pareto_candidate`):**
  - Recorded under `PYTHONHASHSEED=1`, then replayed in `mode="replay"` under **4242** and under **7**.
  - Both replays: scorecard identical (wall-clock fields excluded); 66/66 traces match on `spec_digest` and `hash_content`; 0 misses; $0.
  - This holds across different hash seeds, so **E1 is verified**.
  - **enterprise** (`holdout_fit_quality`, `holdout_pareto_teacher`; recorded under seed 1, replayed under 4242 and 7): **59/60 traces identical**, identical across seeds, $0.
  - The one miss (`qst_0195`) is engine issue **E2**, still open: a 503 inside `read`'s in-document search during recording was stamped and swallowed, and failed effects are never recorded.
  - The fix is to record failures in `effects.py`, or to have fail-soft nodes raise during recording.
- **enterprise judge noise:** on judged fact_score with n=30, downshift deltas of −7 to −13 pp, including moves that change effort only, look comparable to re-run noise. Wave 2 accepted writer→luna on the v1 seed at −0.6 pp holdout. Small judged val sets can't separate a real −1 pp regression from noise; pareto on enterprise needs a larger val, or judge-score averaging over repeats.
- **Why p95 doesn't drop:** on these writers, gpt-6-luna is cheaper than gpt-6.1-terra but slower in model time. No move on the current lattice (tier, effort, distillation) can cut p95. The latency target needs a faster tier (nano / s1-decision extraction) or a structural change: parallel synthesis, or a shorter output schema.
- **Leaks and vetoes:**
  - 0 grounding vetoes.
  - `LeakageGuard` flags the literal `2019` in the **t2 v2 seed's own** writer rule ("e.g. 2019"). Pareto never edited it, and it is a generic example that happens to match a train gold. The seed rule should drop the literal year (Wave 4).

## 7. Library and engine findings (for Wave 4)

| # | Where | Finding |
| --- | --- | --- |
| L1 | `operad/train/pareto.py` `default_downshift` | `EFFORT_STEP[None]→low` is applied to s1-decision configs, which wastes a val evaluation. Skip decision leaves. |
| L2 | `pareto.py` move ranking | Ranks from val traces only, so leaves that never fire on val (the routed SQL planner, the deepen writer) are never compressed. Rank from train ∪ val traces. |
| L3 | `fit(quality)` / pareto gating on judged metrics | Lenient in-loop promotion now finds real val gains (+6.4 pp Green), but they shrink on holdout (+1.0 pp). Pareto rejects moves inside the noise band. Both need larger, or repeated-judge, val sets; e.g. use the 400-Q enterprise pool minus holdout as an extended val. |
| L4 | Gate 3 budget-cap cases | A call can overshoot the cap before the check fires ("spent 145 ≥ max 100"); the bound is one call. |
| E-a | Compass / bridge | The 30 s upstream deadline surfaces as 503 "warming", so a slow legal index looks like an outage. Short probes pass and hide it. |
| E-b | `runtime/effects.py` (E2, still open) | Failed tool results are not recorded, so `--retry-errors` re-sends the same slow queries. |
| E-c | `KnowledgeExpand` / `KnowledgeSearch` | `max_docs`/`top_k` accept only fixed values (no 1, no 6; `top_k` ∈ {4, 8, 16, 32}). |
| E-d | `ToolNode` | Raises when an expression is rejected (t2 wraps it in `SafeCalc`). |
| E-e | s1-decision screening | Cost grows by ~140 tokens per item with no caching (~119 µ$/q on enterprise even with 1 axis). Receipts for element hits often have empty titles. |

## 8. Wave 4 opportunities

1. **legalbench-rag:** schedule the Baseline A + `LegalSpanWorkflow` run when Compass's legal index is not throttled. Gate the run on a **fresh, question-shaped** probe returning 200 in under 25 s. Once recorded, everything replays for $0.
2. **Gate 5 latency:**
   - Add a faster extraction tier for writers (nano, or s1-decision for structured operand selection).
   - Rank moves on train ∪ val (L2).
   - Measure p95 cold-vs-cold rather than replay-vs-live.
3. **Gate 3 top-1 to ≥95%:**
   - Expose the screen's decision boundary more directly (relevant vs irrelevant with criteria), so an inverted screen isn't blamed as capacity.
   - Give the BlamerAgent the judge's per-fact verdicts, so "equivalent" answers aren't marked no_fault.
4. **enterprise quality:**
   - semantic (0.54) and project_related (0.19, with 10–26 facts each) dominate the loss.
   - Next steps: entity disambiguation for paraphrased questions; multi-document fact-coverage planning, e.g. checking each sub-question against the reading list before synthesis.
5. **Seed hygiene:**
   - Remove the literal-year example from the t2 writer rule, and the `25` from the enterprise plan rules.
   - Give hand-written seed examples train `sample_id`s.
   - Keep each static prefix ≥1,024 tokens.
6. **Statistical power on judged metrics:** use an extended enterprise val (400-Q pool minus holdout), or repeated-judge averaging, so `fit(quality)` lifts are significant on holdout and Pareto can tell −1 pp from noise.
7. **Engine E2:** record failed effects, so replay parity reaches 60/60 on enterprise and `--retry-errors` can make progress.

## 9. Spend and hygiene

- **Spend:** about $4.2 of live spend this wave (t2 v2 dev+val ~$0.10, enterprise v2 ~$0.19, legal ~$0.02, Gate 3 ~$0.68, t2 Gate 5 ~$0.53, enterprise Gate 4/5 $2.16 incl. $0.11 judge).
- **Secrets:** zero on disk. Cassettes and `.kcache` are gitignored. The bridge was never restarted by us.
- **Workspace:** no throwaway scripts in the repo. Diagnostic scripts live only in the session scratchpad.
