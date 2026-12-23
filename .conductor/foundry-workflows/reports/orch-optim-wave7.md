# orch-optim — Wave 7 report

Branch `feature/workflows-optim`, base trunk `4acd964` (Optim W6, Engine W20–24, `12-GATE4-FORENSICS.md`). The commits run
from `ed4f5ab` to `e9f0994`. Live spend was about **$2.3**:
- t2: $0.64
- enterpriserag: $0.64
- graphrag-medical: about $0.5 + judge
- everything else offline

Compass was healthy. No outage envelopes were recorded in W7.

## Headline

**Gate 4 is GREEN on a locked holdout, for the first time.** The bare generic `t2-ragbench` workflow (1-line writer task,
`rules=()`, `examples=()`) went through `fit(mode="quality")` on train, then the strict val gate, then **locked holdout66,
evaluated once**:
**0.379 → 0.864, +48.5 pp [+34.8, +62.1], p = 1.0, Green.** The result has 0 leaks, 0 vetoes and 0 errors, and replays
66/66 identically at PYTHONHASHSEED 4242 and 7 for $0. The holdout gain is per stratum:

| stratum | seed | fit |
|---|---|---|
| ConvFinQA | 0.526 | 0.790 |
| FinQA | 0.348 | 0.913 |
| TAT-DQA | 0.292 | 0.875 |

**The optimizer no longer ships noise.** It was rerun with the W7 `fit()` on the two suites where W5/W6 promoted noise or
had ~0 headroom. Both ended on the seed (`diffs=[]`): every candidate was rejected on train before any val sample was spent,
and `holdout60` and `holdout_fresh` stayed locked. W6's graphrag −3.6 pp Red promotion (and W5's frames/enterprise ones)
cannot happen under the new rules.

| Gate | Studio | W7 |
|---|---|---|
| 1 | fail | Pooled stratified meta-bootstrap, n = 183: quality **+1.19 pp [−2.44, +4.80], Yellow**. Cost −65%, wall p50 −39%, wall p95 −44%, model p95 −74%. Not decisive; it is a consistency check across different metrics. |
| 2 | fail (10/11) | No change: the W6 `[C38-C40]` range-marker veto on `holdout_fresh` (Engine W25 is fixing `DraftAuditor`). The enterprise generic seed shows the same failure mode on val100 (3 range-marker vetoes). |
| 3 | pass | Unchanged (W5 n=76; the W6 fresh A/B is in `w6_gate3_clip_ab.json`). |
| 4 | fail (t2 row **pass**) | t2 Green. Studio still lists the W5/W6 holdout rows for enterprise (Yellow), frames (Red) and graphrag (Red), because a W7 fit that ends on the seed writes no holdout file (see "Studio"). |
| 5 | pass | Unchanged (t2, W4). |

**Honest framing.**
- **What the fit learned.** It learned **two demos mined from train**: a percentage-of-total and a two-quarter sum, with
  structured operand reasoning. It learned no text rules: all 8 rules rewrites were rejected by the growth cap, and the one
  rules candidate that reached val was correctly not promoted (+8.3 pp over its parent, `ci_low` not > 0).
- **Where it ends.** The fitted generic workflow is still below the hand-tuned v2 seed (v2 val 1.000, W6 holdout 0.970). So
  the fit recovers most of the human tuning automatically: it closes 82% of the gap to v2's W6 holdout 0.970.
- **Prompt and answer size.** The writer prompt grew from 1,645 to 4,254 characters through the demos; the growth cap
  applies to text only. Answers got shorter: ×0.90 on holdout.
- **Holdout use.** t2 holdout66 was evaluated in earlier waves for other workflows (the v2 seed, the Pareto arms), never for
  this candidate and never for selection.

## Track A — the 12-GATE4-FORENSICS fixes (`ed4f5ab`, `e7d2a81`, `83195fb`)

**Fix 1: promotion, abstention, outages, parsimony** (`operad/train/fit.py`)
- **Promotion.** `supported()` means `p_ge_zero >= 0.90 and ci_low > 0` at every n. The `mean_delta >= PROMOTE_DELTA`
  bypass and the lax n < 40 branch are deleted. The adversarial review simulated null candidates: under the brief's n < 40
  rule, t2 val24 promoted noise in 74% of runs and graphrag val40 in 38%.
- **Split val.** At `len(val) >= 50`, val is split per stratum into `val_dev` (60%, selection) and `val_confirm` (40%,
  untouched until the end). The split is seeded.
- **Mandatory abstention.** The final best must pass `supported()` against the seed on `val_confirm` (or on the full val
  below 50); otherwise the workflow reverts to the seed. `FitReport.abstained` and `abstain_reason` record this, with an
  `abstained` event. The confirm runs and the metered judge spend are reserved in every in-loop budget check, so a
  budget-bound fit is never forced to abstain.
- **Outages.** Outage outcomes are dropped from both sides of each pairing, so there is no ghost 503 lift.
- **Parsimony (hard rejects).**
  - Prompt growth: more than +20% **and** more than +280 characters per text edit. It is measured on the item text and
    enforced in `propose`, which states the limit in its hint, so `repair` has the same limit.
  - Answer inflation: mean answer length more than +20% with no gain, on the train canary or the val canary.

**Fix 2: one axis per candidate, two failures per edit, anchors**
- **One axis.** Each candidate changes one param, in the order `rules` > `criteria` > text > knobs. Demos are always a
  separate candidate. `.task` is capped at `max(2·len, 400)` characters (`RewriteRejected`).
- **Two failures per edit.** An edit needs at least `min(2, len(train))` distinct train failures on the same
  (node, failure_tag), banked across steps. A later pass removes a failure from the bank. A cluster is cleared only by an
  applied text edit.
- **Anchors.** Contrastive anchors and demos come from the cumulative wins bank, **minus that step's held-out canary ids**.

**Fix 3: precision-aware reflection, train pre-screen**
- **Rewriter input.** `RewriteInput.contrasts` carries (critique, failure output length, anchor output length). A new
  rewriter rule says: "Prefer tightening, replacing or pruning existing rules over appending directives; when failures show
  false positives, verbosity or over-looping, shorten." The general-rules rule (F5) stays.
- **Train canary.** It is **on by default (k = 12)**, held out of the minibatch and the cluster, and it no longer skips when
  failures span every stratum (W6 #2).
  - **Floor:** `-1/len(held)`, which tolerates one net loss. The brief's −0.01 cannot be resolved at n = 12.
  - **Fix rate:** `cluster_fix_rate >= 0.5`, checked before any val sample is spent.

**Review hardening (`e7d2a81`).** The adversarial review found three HIGH issues; all are fixed:
1. Noise promotion on val < 50.
2. The promotion rule was picked from `b.n`, which counts samples after outages are dropped.
3. The confirm runs were never reserved in the budget.

The MEDIUM fixes:
- Prompt growth is measured on item text, not JSON.
- The train-canary floor.
- A rewriter `GatewayError` no longer crashes the fit; the proposal is dropped.
- Demos and anchors exclude held-out ids.

Each fix has a test that fails on the old code (121 tests in `tests/optim`).

**Seams and metering**
- `evaluate.run_samples` primes through the public `operad.runtime.prime_once`, replacing the private `_WARM` copy.
- The blamer classifies outages through `operad.utils.is_external_error`; free text such as "HTTP 503" is no longer an
  outage. The engine still writes `external_service: trimmed stragglers: n`, so the W6 trim rule stays.
- The graphrag `fail_soft` monkey-patch is removed; it is built into `SearchScreenRead` now.
- The graphrag official-judge spend is metered in `harness.SuiteCriterion.judge_cost_microusd`, and `fit_runs` and
  `gates.py` read it.
- `fit_runs.holdout-quality` **refuses** unless `fit_quality.<suite>.json` has non-empty diffs and `val_verdict == "Green"`.
- `fit_vs_seed` is computed on the full val.
- `fit` emits `skipped` events for duplicate and budget-skipped candidates.

## Track B — Gate 4

| run | seed (val) | outcome | key events |
|---|---|---|---|
| **t2 generic** (train 51 / val 24, writer-only, deterministic `verified_acc`) | 0.458 | **promoted 1** (2 demos). val +45.8 [+25.0, +66.7] Green. **Holdout66 +48.5 [+34.8, +62.1] Green** | 8 rules rejected by growth cap; 6 rejected by `cluster_fix_rate`; 1 rules candidate on val not promoted (+8.3 pp, not supported). Train +27.5 [+11.8, +43.1]. |
| **enterpriserag generic** (train 70 / val100 split 59 / 41, k=3 judge, W6 frozen retrieval, grace 5) | 0.662 | **seed kept**, 0 candidates on val; `holdout_fresh` **still locked** | 8 rejected on train (6 `cluster_fix_rate` 0–0.25, 2 below the floor); 3 rules rejected by growth cap (281–291 characters); 4 `min_blamed` skips; $1.58M of $2M unspent. |
| **graphrag-medical** negative control (train 40 / val 40, k=3) | 0.4955 | **seed kept**, 0 candidates on val; holdout60 untouched | 3 answer-length rejections, 3 `cluster_fix_rate`, 3 prompt-growth rejections (751–774 vs a 715 cap); 0 promotions. |

- **Frozen retrieval.**
  - The t2 holdout fit arm recorded 1 Knowledge call (a `Deepen` expansion caused by the writer's `found_all`) against 86
    for the seed.
  - The enterprise fit recorded 0 Knowledge, screen or planner calls.
  - The graphrag train-canary samples recorded 40 Knowledge calls for train ids not in W6.
- **Enterprise generic headroom was about zero by construction.** The planner was kept identical to `minimal` so the W6
  retrieval recordings could be reused exactly; only the writer is generic. The generic writer scored −0.7 pp vs minimal
  (+0.65 pp before the 3 range-marker vetoes). The fit's rewriter never proposed a citation-format rule.
- **The rewriter's "cover more" bias persists.**
  - graphrag: 3 length rejections, and every rules proposal tried to grow the prompt.
  - enterprise: proposals such as "Enumerate relevant supported categories…".

  The W7 pre-screens now catch these on train, at almost no val cost, instead of shipping them.

## Track C — Gate 1 meta-bootstrap (`gates.py meta`, `evidence/w7_gate1_meta_bootstrap.json`)

- **Method.** The bootstrap is stratified by suite: resampling is within each suite, and suites are weighted by n. Each
  suite's recomputed Δ, CI, p and n match the W6 evidence to 1e-12.
- **Pooled, n-weighted:** +1.19 pp [−2.44, +4.80], p = 0.746, Yellow.
- **Pooled, equal-weighted:** +0.79 pp [−2.60, +4.27], Yellow.
- **Caveat:** the three metrics differ (`verified_acc`, `fact_score`, `answer_correctness`, all in [0, 1]).
- **Pooled cuts:**

  | metric | cut |
  |---|---|
  | cost | 65.4% |
  | wall p50 | 38.6% |
  | wall p95 | 44.2% |
  | model p50 | 55.9% |
  | model p95 | 73.6% |

  The pooled wall cuts are n-weighted means of the per-suite cuts.

## Studio reader requests (orch-engine)

1. **The meta-bootstrap file goes to Studio's `errors`.** Fix: add `"gate1_meta_*"` to `SKIP` in
   `operad_dashboard/scorecards.py`, or render it as a Gate 1 info row.
2. **Gate 4 latest-fit semantics.** A newer wave's `fit_quality.<suite>.json` that ended on the seed (`diffs=[]`) should
   supersede that suite's older `holdout_gate4` row and show as "no change shipped" (pending, not fail). Today, W7's clean
   negative controls leave W5/W6 Red and Yellow rows from the **old optimizer** in place.
3. Show `abstained` and `abstain_reason` in the fit row.

## Disk and hygiene

- **Cassettes:** 170 MB (< 350). All W7 cassettes are gzipped by literal path.
- **Exit checks:**
  - The imports check passes.
  - `tests/` + `apps/dashboard/tests`: **555 passed**. `apps/uthereal/tests`: **13 passed**.
  - `ruff --select F` on the owned paths: 0 findings.
  - READMEs updated (ASD-STE100): train covers promotion, split, abstention, outages, parsimony, axes, the two-failure
    rule, the canary and contrasts; optim covers the growth cap, the rewriter rule and the external-outage row.
  - The secret scan over `4acd964..HEAD` is clean, and the tree is clean.

## Findings and Wave 8 opportunities (by expected value)

1. **The growth cap is too tight for rules on empty-rules seeds.** The cap rejected 14 rules proposals across the three
   fits, at 281–774 characters against 280–715 caps (only one t2 rules candidate passed and reached val). Some of those were "cover more" bloat that was correctly blocked;
   others were one or two compact rules just over the cap.
   - Fix: allow `+max(20%, 2 rules × 280)` per edit, and keep the length/inflation and cluster-fix-rate checks as the real
     guards.
   - Validate on t2 generic val only, then the next fresh holdout.
2. **Fix the rewriter's recall bias at the source.** Give the rewriter the per-sample TP/FP/FN contrasts (graphrag) and an
   explicit "a rule must reduce FP or raise TP" acceptance check on the cluster.
3. **`holdout_fresh` (enterprise, 80) is still never-evaluated.** Spend it on a val_confirm-Green candidate only.
   - Lever: a trainable planner with fresh retrieval capture.
   - Or: a citation-format rule (`[C#]` one per bracket) as a user-supplied pinned rule.
4. **Gate 2 grounding.** Re-verify `holdout_fresh` grounding once Engine W25's `DraftAuditor` range-marker fix lands. That
   needs a new seed arm, so it is a Gate 2 evidence run, not a Gate 4 holdout spend.
5. **Gate 1 power.** +1.2 pp pooled needs about 10× n to be Green. Either accept Gate 1 as a cost and latency win at quality
   parity, or measure a fitted generic t2 arm against Baseline A on fresh data.
6. **Demos and prompt size.** Demos added 2.6k characters to t2's writer prompt. A demo-compression pass (keep the operand
   structure, drop the evidence tables) would cut prefill cost; the engine's message-boundary KV cache already absorbs most
   of it.
