# orch-optim — Wave 6 report

Branch `feature/workflows-optim`, base trunk `b903040` (Optim W5 + Engine W16–19). There are 10 commits, `c1f8506` through
`2ac00f1`. Live spend was about **$5.2**:
- graphrag-medical Gate 4: $2.17
- enterprise Gate 4: $1.65
- Gate 3 clip A/B: $0.76
- Gate 1: $0.61
- library smoke tests: under $0.01

Compass was degraded for most of the window:
- 15:09–15:46 CET: every search returned 503.
- About 15:50: connections were refused.
- 16:00 to about 22:00: ReadTimeouts and 503s on source-filtered in-document searches.

Every live result below was measured under strict outage hygiene (see "Method").

## Headline

| Gate | Studio | Wave 6 evidence |
|---|---|---|
| 1 | fail | **Fair, interleaved, same window: the seed beats Baseline A on cost, p50 and p95 in 3/3 suites.** Quality is Yellow in all 3 (CI includes 0). The W5 rows for t2 val, enterprise val/holdout and frames val are still listed. |
| 2 | **fail (10/11)** | Build rejection is **21/21 with 0 provider calls** on W19 trunk. Abstention, termination and Baseline C still pass. New failure: the enterprise v2 seed on the never-evaluated `holdout_fresh` wrote a range marker `[C38-C40]` (1/80), so citation grounding is 0.9875 < 1.0. This is a real failure, not changed after the fact (see below). |
| 3 | pass (W5 n=76) | Fresh disjoint n=41 paired clip A/B: **220+220 beats 600+600** (95.8 vs 87.5% top-1). The 600+600 clip was reverted. The new unit-scale fix gives 100% top-1 and 100% DG/CF/NF precision on the same 41 cases (post-hoc, disclosed). |
| 4 | fail | graphrag-medical untouched holdout60: **−3.6 pp Red** (precision loss). enterprise fresh val100: **+1.3 pp Yellow**, so `holdout_fresh` was not run (pre-registered Green-val rule) and remains **never evaluated**. |
| 5 | pass (t2, W4) | Not attempted: it needs a Gate 4 Green first, and Compass was unhealthy. |

No gate decision used holdout data. The only holdout spent was graphrag-medical's holdout60, once per arm.

## Method: what makes these numbers trustworthy

- **Frozen retrieval** (Finding #1). Only writer task, rules and examples are trainable, so every Knowledge, screen and planner
  call of the fit arm replays the seed arm's recordings. Proven by counts:
  - graphrag holdout fit run: 0 Knowledge, 0 decision and 0 planner effects; only 60 writer calls.
  - enterprise run 2: 0 Knowledge and 0 screening calls; 637/637 identical keys on val100.
- **Capture first, then strip and re-run.**
  - First, a judge-free seed capture. Then error-envelope lines are stripped and only the failed keys run live, up to 5–6
    passes. Only after that do the fit and the judge run.
  - A fixed residual is frozen as fail-soft evidence; it is never dropped (dropping it would be post-hoc selection).
  - enterprise residual: val100 has 41 keys in 11 samples; train has 33 keys in 5 samples. All are 503s on in-document
    searches, none is scored as `error`, and the seed and fit score the same on all of them.
- **Gate 1 interleaving.** For each sample, the seed and Baseline A start at the same moment. There are 2 samples in
  flight, with 2 Knowledge lanes per arm. Samples with outage errors were re-run for both arms together after a fresh 200
  probe (enterprise: 31, then 11; graphrag: 1). That leaves 8 seed samples with fail-soft notes (seed.errors = 0) and
  4 A rows with errors.
- **Pre-registered holdout rule** (set before any enterprise val result existed): a fit goes to `holdout_fresh` only if its
  val verdict is Green.
- **k=3 judges.** Verdicts are memoised per vote (vote 0 is the old key, so earlier memos replay). The aggregate is the
  majority for binary verdicts and the mean otherwise.
- **The Mac slept 17:13–18:19** mid-run. `caffeinate` was then used for all long runs. No errors were recorded during the
  pause.

## Track A — library (commits `d1bb4c9`, `71a5c7e`, `9e8e878`)

- **Gate 2 build rejection.** `gates.py` now runs as wave 6. On W19 trunk, `w6_gate2_build_rejection.json` shows 21/21
  rejected with 0 provider calls. The `Loop(max_iter=0)` construction-time `ValueError` counts as rejected before any
  provider call, which matches Studio's raw-field rule.
- **TP/FP/FN + length gradient.**
  - `scorers._Counting` wraps the official GraphRAG-Bench classifier. Verdicts store `statements_tp/fp/fn`, and the score
    dict gets `length_ratio`.
  - `harness.message` builds a gradient from whatever diagnostic fields a scorer returns, e.g.
    `answer_correctness=0.500; statements TP=1 FP=3 FN=1 (precision 0.25, recall 0.50); answer 2.0x reference length`.
  - The message holds zero gold text.
- **`judge_votes`** is threaded through `harness.run`, `harness.criterion` (now also takes `judge_cassette`) and
  `fit_runs --judge-votes`. One helper does the voting: `scorers.vote`.
- **Train canary: `fit(train_canary=k)`**, opt-in.
  - `k` held-out train samples outside the minibatch, round-robin over strata, with the blamed cluster's strata last.
  - The slice must span ≥ 2 strata, not all of them in the cluster; otherwise the canary is skipped.
  - Same rule as the val canary, against `best` on the same ids, with the train outcomes of `best` cached.
  - `fit_runs --train-canary 8`.
- **Blamer clip: 600+600 reverted to 220+220** (`71a5c7e`), on the evidence of a fresh paired A/B over 41 cases:

  | | 600+600 | 220+220 | 220+220 + unit fix |
  |---|---|---|---|
  | top-1 % | 87.5 | 95.8 | **100** |
  | DG/CF/NF precision % | 88.9 | 88.9 | **100** |
  | pooled P / R | 91.7 / 64.7 | 91.7 / 64.7 | 100 / 64.7 |
  | writer defects blamed on retrieval | 3 | 1 | 0 |
  | helper cost per call | 11.1k µ$ | 8.7k µ$ | 8.7k µ$ |

  The longer excerpts showed the LLM more upstream distractors. The 3rd column is post-hoc: it is the same 41 cases that
  exposed the unit bug. It is reported, not claimed as a new Gate 3. Data-gap recall is still 0/6, the W5 coverage
  problem. The A/B is written as `results/w6_gate3_clip_ab.json`, so W5's full n=76 report (with repair) stays the
  Studio Gate 3.
- **Unit-scale fix** (`71a5c7e`). The data-gap screen's `_derivable` now also matches a gold number with an evidence
  number across thousand, million or billion units, within 0.1%, for direct matches only. Before, `100100000` vs
  "$100.1 million" was a false data_gap.
- **Straggler-trim fix** (`9e8e878`). With `straggler_grace_s=5.0`, `fanout.note_trimmed` stamps
  `external_service: trimmed stragglers: N` on ok frames. That applied to 99% of enterprise samples, and the blamer
  treated each one as an outage and abstained. As a result, enterprise fit run 1 could not learn: 1 blame event in 8 steps.
  Trim notes are now partial results, not outages; real fail-soft outages still abstain. A regression test was added.
- **Flaky priming test** now asserts the in-flight concurrency profile (cold [1,1,2], warm [1,2,3]) instead of wall time.
  It passed 8/8 under CPU load.
- **`fit_runs`** gains `--holdout` (for example `holdout_fresh`, with the run-once guard per split) and `--grace` (the
  seed's `straggler_grace_s`).

## Track B — Gate 4

**graphrag-medical** (writer-only, k=3, train canary 8; untouched holdout60 run once per arm; replay 60/60 at
PYTHONHASHSEED 4242 and 7, $0; 0 leaks, 0 vetoes, 0 errors):

| | Seed | Fit | Δ [CI] | p | Verdict |
|---|---|---|---|---|---|
| val40 | 0.4955 | 0.5023 | +0.68 [−2.66, +4.36] | 0.64 | Yellow |
| holdout60 | 0.5859 | 0.5502 | **−3.57 [−6.82, −0.19]** | 0.02 | **Red** |

- **Why it lost.** The rewriter still pushed "cover every part / all relevant factors". On the holdout, FP rose from 4.84
  to 6.21 per answer, TP stayed at 2.96, and length went from 2.08× to 2.69× the reference.
- **The gradient did not help.** The TP/FP/FN gradient was visible to the rewriter and did not stop the length push.
- **Train canary.** It was skipped both times it ran, because the failures covered every stratum.
- **Promotion rule.** A Yellow val promotion (the in-loop lenient rule: `mean_delta ≥ 0.5 pp`) still went to holdout. This
  is why the Green-val rule was pre-registered for enterprise.

**enterpriserag** (fresh `val100` and `holdout_fresh` from the 280-id untouched pool; minimal seed; grace 5.0;
writer-only; k=3; train canary 8):
- **Result:** val100 seed 0.6688, fit 0.6822, **+1.3 pp [−3.4, +6.1], p 0.72, Yellow**. 1 promotion (writer
  task/rules + 3 demos).
- **Rejections:** 1 by the train canary, which was never skipped, and 1 at val for a grounding veto.
- **Holdout:** under the pre-registered rule, **`holdout_fresh` was not evaluated, so it is still a clean locked holdout
  for Wave 7.**
- **Disclosures:** fit run 1 was blocked by the trim bug. Run 2 is the second fit on the same val100.
- **Rules learned:** general in form ("Answer every part… enumerate… categories, checks and report fields", "Preserve
  distinctions between reported facts, hypotheses…"), but some follow the incident-style themes of the train questions.

## Track C — fair Gate 1 (`gates.py gate1-live`; evidence `w6_gate1_seed_vs_a.*`)

Latency is wall time / model time.

| suite / split | seed vs A | Δ [CI] | µ$ seed vs A | p50 s | p95 s |
|---|---|---|---|---|---|
| t2 holdout (63/66 paired) | 0.970 vs 0.952 | +1.6 [−3.2, +7.9] | 303 vs 720 | 20.0/2.5 vs 27.7/5.8 | 47.6/6.6 vs 77.0/13.8 |
| enterprise holdout_fresh (v2) | 0.718 vs 0.696 | +2.2 [−4.8, +8.6] | 612 vs 1,684 | 63.0/4.9 vs 97.3/15.3 | 175/8.0 vs 271/34.5 |
| graphrag val40 | 0.538 vs 0.551 | −1.4 [−7.7, +5.1] | 625 vs 2,181 | 7.1/4.7 vs 18.8/14.7 | 10.9/8.1 vs 37.9/29.7 |

- **W5's p50 losses were a measurement artefact.** With the same live window and straggler grace (106 trims on enterprise),
  the seed is faster at p50 and p95 and costs 58–71% less on every suite.
- **Quality is not decisive.** It needs larger n or a larger effect.
- **Holdout use:** the enterprise v2 seed run on `holdout_fresh` is an evaluation-only arm (no selection); the Gate 4
  minimal-seed arms never touched that split.
- **legalbench-rag:** one fresh probe returned 503 after 30.1 s. That makes six waves.

## Gate 2 grounding failure (for orch-engine)

On `holdout_fresh`, sample `qst_0376`, the v2 seed's `VerifiedSynthesizer` emitted the range marker `[C38-C40]`.
`CitationGroundingLoss` parses it as an unknown alias, so it is vetoed as `fabricated_citation`. I did **not** change the
parser to expand ranges: doing so after seeing a holdout veto would be gaming. The engine's `DraftAuditor` repair loop
should have caught the marker before it was output. Request: `DraftAuditor` and `VerifiedSynthesizer` should reject or
normalise range and list markers (`[C38-C40]`, `[C1,C2]`) inside the audit loop.

## Disk and hygiene

- **Cassettes: 312 → 154 MB** (< 350 MB). The W4/W5 cassettes no longer replay LLM calls after the engine's
  message-boundary KV change, so they were gzipped by literal path. All W6 cassettes are gzipped after use.
- **Exit checks:**
  - All imports pass, including `callable(operad.optim.pullback)`.
  - `pytest tests/ apps/dashboard/tests`: **496 passed**. `apps/uthereal/tests`: **13 passed**.
  - `ruff --select F` on the owned paths: 0 findings (`uvx --offline ruff`).
  - READMEs updated (optim: node views, the evidence units row, the trim note in the abstention row; train:
    `train_canary`).
  - The secret scan over `b903040..HEAD` is clean, and the tree is clean.

## Findings and Wave 7 opportunities (by expected value)

1. **The rewriter's "cover more" bias is the main blocker for Gate 4.** It appeared on frames (W5), graphrag (W5 and W6)
   and enterprise (W6), and a visible FP/length gradient does not stop it. Next levers:
   - A length- and precision-aware rewrite constraint: reject a candidate whose mean answer length on the minibatch grows
     by more than X% unless TP rises.
   - Make the val promotion rule strict: promote only when `ci_low > 0` on val, so Yellow candidates never become `best`.
2. **The train canary skips when failures span every stratum.** Make it fall back to "a held-out slice outside the
   minibatch" without the strata condition.
3. **`holdout_fresh` (enterprise, 80) is still clean.** Spend it only on a val100-Green candidate.
4. **Gate 1 quality needs power.** At +1.6 to +2.2 pp, n≈66–80 cannot reach Green. Pool the paired bootstraps across
   suites (a stratified meta-bootstrap) or use larger fresh splits, and remove the obsolete W5 Gate 1 rows (the Studio
   policy decision is orch-engine's).
5. **Engine requests (orch-engine):**
   - Range-marker audit (above).
   - Structured trim and outage classification on frames: `degraded: trimmed` vs `external_service`, so consumers don't
     parse strings.
   - The W5 requests still pending: the public priming helper, the `Loop(max_iter=0)` `BuildError`, structured external
     errors.
6. **Compass reliability:** in-document searches on about 10% of enterprise samples time out at 90 s under load, every
   time. Escalate to the Compass owners together with legalbench-rag (503 for 6 waves).
7. **Metering:** the graphrag official judge's cost is not metered by `harness` (no `uth` block). The Gate 4 agent metered
   it through a wrapper ($1.24 of graphrag's $2.17).
