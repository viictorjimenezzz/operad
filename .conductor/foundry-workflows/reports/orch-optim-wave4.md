# orch-optim — Wave 4 Report

**Branch:** `feature/workflows-optim`, base `81d2370`. **Status:** `WAVE_4_DONE`.

Every number below is from a live run, or from a $0 cassette replay of one. Seeds were developed on train only. Val (`val`, `val60`) was used for gating and selection only. Holdout was run once per final candidate. Failed infrastructure runs are kept as records, not dropped.

## 0. Gate verdicts at a glance

| Gate | Verdict | Headline |
| --- | --- | --- |
| 1. Workflows vs monolithic A | **Partial** (unchanged) | t2 v2 at −55% µ$ with verified_acc 1.000 (0.957 after the hygiene re-measure; A 0.957). enterprise v2 at −60% µ$ / −57% p50, quality tie. legalbench-rag: **blocked, fourth wave** (26/26 fresh question-shaped probes returned 503 between 04:31 and 05:45 CET, through the hedged client and the raw bridge alike). frames seed: judge_correct 0.55 on val (7/20 errored), no Baseline A run on frames. |
| 2. Epistemic integrity | **PASS** | 0 grounding vetoes in every run. Seeds are leak-clean: `LeakageGuard` and the rules cap report 0 violations on all three raw seeds. |
| 3. Blamer and repair | not re-run | Library polish shipped: E6 `_EXTERNAL` regex, screen criteria plus relevant/irrelevant summary, per-field critique. The Wave 3 numbers stand (pooled abstention P/R 96.3/89.7, top-1 86.7%, repair 10). |
| 4. `fit(quality)` locked-holdout lift | **Partial** | enterprise (minimal seed): val60 **+17.4 pp Green** (0.557 → 0.731; 5 promotions; 6 mined demos). Locked holdout60 **+2.3 pp, Yellow** (0.715 → 0.738, p≥0 = 0.74). frames: blamer unblocked; specified arm 0 proposals; `+screen.axes` arm val +10 pp (Yellow), holdout **0.725 → 0.725 (Δ 0)** |
| 5. `fit(pareto)` cost + p95 + replay | **t2 PASS; enterprise FAIL** | t2: **−77.1% µ$ and −16.1% model p95**, holdout verified_acc 0.985 vs teacher 0.970, replay 66/66 across PYTHONHASHSEED 1 → 4242 / 7. enterprise: all 5 downshifts rejected on val60 (0% cut); teacher replay 56/60 across seeds. |

## 1. Commits

| Commit | Content |
| --- | --- |
| `b8fce3a` | Library: zero-reasoning Pareto tiers `luna(none)` / `nano(none)`; L1 (no effort moves on decision leaves); L2 (ranking over train ∪ val); acceptance needs cost cut ≥15% **and** model-latency p95 cut >0 (`model_latency_ms`); Blamer E6 regex, screen cone summary, per-field critique. |
| `1d208e2` | ASD-STE100 READMEs for `operad/{eval,optim,train}`; stale `DETERMINISM.md` deleted. |
| `06ac6cc` | Seed hygiene: engine `fail_soft=True` replaces `SafeSearch`/`SafeTabular`; seed literals removed; rules ≤280 chars; no `sample_id=None` examples; `make(variant="v2"|"minimal")`. |
| `602adce` | enterpriserag `val60`; frames suite (40/20/40 split, official judge memoised, `IterativeRetrieve` seed with a frozen catalog). |
| `4afb8ea` | Gate 4/5 live runs (t2 Gate 5, enterprise Gate 5 + Gate 4, frames blocked) and the legalbench-rag probe log. |
| _this commit_ | Blamer capped-loop fix, frames Gate 4 re-run (`w4b`), this report. |

**Tests:** `tests/optim` **86 passed**, full `tests` **330 passed**, `apps/uthereal` **13 passed**.

## 2. Gate 1 and hygiene re-measure

| Suite | Arm | val | µ$/q | Note |
| --- | --- | --- | --- | --- |
| t2-ragbench (verified_acc, n=23 rated) | A | 0.957 | 653 | |
| | v2 (W3) | 1.000 | 291 | |
| | v2 after hygiene (W4) | **0.957** (1 table-row miss, unrelated to the edit) | 299 | Literal `2019` removed from the writer rule. |
| enterpriserag (fact_score, val30) | A | 0.698 | 1,690 | |
| | v2 (W3) | 0.692 | 683 | |
| | v2 after hygiene (W4) | **0.633** (Δ −5.9 pp, p≥0 = 0.125) | 687 | Invented `sample_id=None` demos moved into static prose. **Not re-tuned on val**; `fit` mines real train demos instead. |
| | minimal seed (train, limit 20) | 0.743 | — | Gate 4 starting point. |
| frames (judge_correct, n=20) | seed | **0.55** (0.846 excluding errors) | 965 | 7 errors: 5 infrastructure, 2 HopAuditor invalid JSON. |
| legalbench-rag | A / seed | **not measured** | — | Compass's legal index returned 503 on every probe (§5). Baseline A remains at 5/24 clean from Wave 3, kept as `*_val_infrafail`. |

## 3. Gate 5: `fit(mode="pareto")`, zero-reasoning tiers

| Suite | Teacher → fit's candidate | Holdout quality | µ$/q, holdout | Cost cut | Model-latency p50 / p95 | Replay across seeds | Verdict |
| --- | --- | --- | --- | --- | --- | --- | --- |
| t2-ragbench (verified_acc, n=66) | terra → **writer on `luna(reasoning_effort="none")` + 3 distilled teacher demos** | 0.970 → **0.985** (Δ +1.5 pp, CI [0, +4.5], p≥0 = 0.82) | 2,843 → **651** | **−77.1%** | 2.07 / 5.03 s → 2.09 / **4.22 s (−16.1%)** | **66/66** identical (recorded at seed 1, replayed at 4242 and 7), $0 | **PASS**: cost ≥45%, quality ≥ −1 pp, p95 down. The brief's 20% p95 stretch was missed. |
| enterpriserag (fact_score; val60, holdout60) | terra → calibration only (threshold 0.75) | not run (0% cut; it would only measure the teacher) | 5,655 (val60) | **0%** | 4.55 / 7.89 s (teacher) | holdout60 Gate 4 runs: **60/60** across seeds (E2 closed); val60 teacher 56/60 (see finding F4) | **FAIL** |

- **t2 is the program's first combined cost and p95 cut.** The zero-reasoning tier removes reasoning tokens, so the cheap student is no longer slower than terra, as it was in Wave 3.
- **enterprise:** the val60 history was 0.720 → 0.720 → 0.688 → 0.653 → 0.682 → 0.734 → 0.584, and all 5 downshift candidates were rejected:

| Move | Δ | Cost cut | p95 cut | Why rejected |
| --- | --- | --- | --- | --- |
| writer → `luna(none)` | −3.2 pp | 71.6% | 2.9% | quality |
| writer → `nano(none)` | −6.7 pp | 62.1% | 5.9% | quality |
| writer → `luna(low)` | −3.8 pp | 71.7% | 22.7% | quality |
| writer effort step | +1.4 pp | −2.4% | 4.5% | cost |
| planner → `luna(none)` | −13.6 pp | 15.4% | 5.8% | quality |

- **Why the gate is strict here:** with n=60, `distill_floor` no longer applies, so the gate allows only −1.0 pp. The best move cut cost 72% for −3.2 pp, about 2 judged answers in 60.
- **Upstream:** 571 of 1,054 searches fell back to lexical, because hybrid search was slow upstream.

## 4. Gate 4: `fit(mode="quality")`

### enterpriserag: minimal seed, train70 → val60 → holdout60 (once each)

| | seed (`variant="minimal"`) | fit best |
| --- | --- | --- |
| val60 fact_score | 0.5567 | **0.7311** (Δ +17.4 pp, CI [+9.6, +26.5], p≥0 = 1.00, **Green**) |
| **holdout60 fact_score** | 0.715 (1 error) | **0.7377** (Δ +2.3 pp, CI [−4.9, +9.1], p≥0 = 0.74, **Yellow**) |
| µ$/q, holdout | 812 | 716 |
| vetoes / leaks | 0 / 0 | 0 / 0 |

- **Fit:** 8 steps, 5 promotions, 0 canary rejections, 1 rewrite rejected at the 280-char cap.
- **Final edits:** planner and writer task, rules and examples, including **6 mined train demos**.
- **Not GREEN on holdout.** Honest reasons:
  - val60 is much harder than holdout60 for the same seed (0.557 vs 0.715). Its completeness and project_related strata dominate, so gains there transfer only partly.
  - Some learned rules are topic-specific. They pass `LeakageGuard` (no train entities, ids or n-grams) but may still overfit train themes.
  - The two holdout arms saw different retrieval conditions (lexical fallbacks: 103 for best vs 17 for seed).
  - holdout60 has been evaluated in earlier waves (adaptive-reuse caveat).

### frames: stock `IterativeRetrieve` seed, train40 → val20 → holdout40

- **Blamer fix (`w4b`, `operad/optim/blamer.py`):**
  - `_stopped()` is split into `_halted()` (guard/budget stop) and `_capped()` (loop not converged).
  - A capped loop is `control_flow` only when no executed cognitive node consumes its output (`_feeds_cognitive` over `trace.edges`). Otherwise blame proceeds to the LLM with a "hit its iteration cap" hint.
  - On all 40 frames train questions, 12 failures now yield 0 `control_flow` (was 6), 6 `data_gap`, 2 `external_service` and 4 `node`.

| Arm | Trainable | val seed → best (n=20) | holdout seed → best (n=40, once) | Promotions / demos |
| --- | --- | --- | --- | --- |
| As briefed (`w4b_`) | auditor task/rules + writer task/rules/examples | 0.70 → 0.70 (**0 proposals**; both node blames hit `screen`, whose `axes` param wasn't trainable) | not run (kept locked) | 0 / 0 |
| `+screen.axes` (`w4b_axes_`) | above + `retrieve.loop.body.screen.axes` | 0.70 → **0.80** (+10 pp, CI [−0.10, +0.30], p≥0 = 0.84, Yellow) | 0.725 → **0.725** (Δ 0.0, CI [−0.125, +0.125]) | 1 (wider "relevant" criterion) / 0 |

- **Errors:**
  - Seed: 2 HopAuditor-JSON on val; 1 HopAuditor-JSON and 1 Knowledge 503 on holdout.
  - Best: 1 on val and 2 on holdout, all HopAuditor-JSON.
- **Cost:** µ$/q 1,104 → 1,181.
- **Checks:** 0 leaks, 0 vetoes.
- **Cassette edit, disclosed:** 10 recorded infra failures (8 Knowledge 503s, 2 gateway errors) were deleted from the private `w4b.frames.jsonl` copy so they would be re-fetched. None were on val.
- **Verdict:** **frames Gate 4 FAIL.** No holdout lift. Fixed minibatch seeding (seed=0) gave the same blames on reruns. The stock seed's main loss is the HopAuditor's invalid-JSON failures, which no prompt parameter addresses.

## 5. legalbench-rag probe (Gate 1 closure attempt)

| Window | Probes | Result |
| --- | --- | --- |
| 04:31 – 05:45 CET (13 rounds × 2) | Fresh, question-shaped contract queries, through the engine hedged client and the raw bridge | **26/26 returned 503**, median latency 51 s (client 72 s, which includes the hedge; raw 30 s, the upstream deadline) |

- **Not run:** per protocol, no partial Baseline A or seed run.
- **Status:** legalbench-rag remains the one flagship corpus without Gate 1 numbers. This is the fourth consecutive wave with its Compass index throttled while t2, enterprise and frames searches succeed.
- **Recommendation:** escalate to the Compass owners; this needs action on the index, not on the client.

## 6. Findings and Wave 5 opportunities

| # | Where | Finding / opportunity |
| --- | --- | --- |
| F1 | `operad/train/pareto.py` `compress` | Cost and latency cuts are measured on val only. Leaves that never fire on val (t2 deepen writer, routed planner) always show a 0% cut and are rejected, so the L2 ranking surfaces them but they can't be accepted. Measure their cuts on train traces or train ∪ val. |
| F2 | `FAST_TIERS` | Per call, `gpt-5.4-nano(none)` costs 2.3–2.9× more than `luna(none)` (t2 629 vs 274 µ$; enterprise 1,019 vs 355 µ$), and luna(none) latency is about terra's (p50 1.87 vs 1.83 s). Order the fast tiers by live cost (luna first), and stop expecting a 3–4× latency cut from tier moves. |
| F3 | Pareto gating at n ≥ 50 | `distill_floor` turns off, leaving −1.0 pp. On judged metrics that is about 2 answers in 60. Use a confidence-bound gate (e.g. lower CI ≥ −1.0 pp), not a point estimate, or average repeated judges. |
| F4 | Engine `runtime/effects.py:36-52` | `record_missing` retries recorded error envelopes, and the cassette keeps the latest line, so a later pass overwrites an earlier recording. Fix (engine): keep the first envelope in a parity session, or add a `record_errors_once` mode. Workaround: run parity checks before any later recording pass. |
| F5 | Gate 4 transfer | Val gains far exceed holdout gains on enterprise (+17.4 vs +2.3 pp). Make val and holdout stratum-matched, or pool train-held-out evidence with val for selection; review promoted rules for topical specificity. |
| F6 | Blamer `_stopped()` (fixed, `w4b`) | Retrieval loops hitting their hop cap were screened as `control_flow`, which blocked frames `fit`. Fixed this wave (`_halted` / `_capped` / `_feeds_cognitive`). Next: make HopAuditor output schema-robust (engine), and vary `fit` minibatch seeds across reruns. |
| F7 | legalbench-rag | Compass index throttled for four waves. Needs an owner-side fix. |
| F8 | Gate 3 | Not re-run this wave. Re-measure with the W4 cone and critique polish on the v2-clean seeds. |

## 7. Spend and hygiene

**Spend:** about **$3.6** of live spend this wave. Breakdown: Gate 5 t2 $0.53; Gate 5 enterprise $1.80; Gate 4 enterprise $0.82; frames suite and seed ~$0.03; frames Gate 4 ($0.04 + $0.30); seed hygiene $0.05; legal probes ~$0; frames judge calls are reported as $0 by the bridge. Zero secrets on disk; cassettes and `.kcache` are gitignored. We never restarted the bridge. We deleted a stray debug dump (`frames_full_096`) and superseded frames replay files.
