# orch-optim — Wave 5 report

Branch `feature/workflows-optim`, base trunk `2ab6c64`. Commits: `2f84005` (Track A + Track C library + graphrag-medical),
`dffe516` (adversarial-review fixes), `2fdd9ea` (Gate 3 / frames + graphrag Gate 4 / enterprise Gate 5),
`c2c46f0` (Gate 1 + Gate 2 evidence), `27b28cc` (enterprise Gate 4). Live spend about **$5.2** in total:
- Gate 3: $0.89
- Gate 1/2: $0.36
- graphrag build: $0.07
- frames and graphrag Gate 4: $1.15
- enterprise Gates 4/5: $2.72

## Headline

| Gate | Studio status | Wave 5 evidence |
|---|---|---|
| 1 | pending; cannot pass in Studio | Seed beats Baseline A on mean quality in 4/4 t2 and enterprise rows, at 55–60% lower cost. Every bootstrap is **Yellow** (ci_low ≤ 0). The seed loses p50 on 3/4 rows because Knowledge was slow on 23 Dec. frames is **Red** (−20 pp; −5.9 pp without the 3 Knowledge-503 samples). Not decisive: **FAIL vs the brief**. |
| 2 | pending; cannot pass in Studio | Abstention 22/22, 0 fabricated `[C#]`. Bounded termination 10/10. Baseline C ablation PASS. Build rejection is **20/21**: an engine bug lets a cyclic `WorkflowSpec` pass `build()`, and it then deadlocks. |
| 3 | **pass** (`w5_gate3_report`) | n=76 (t2 33 / enterprise 24 / frames 19), top-1 86.1%, pooled abstention P/R 94.7/90.0, 0 collateral edits, 18/18 pinned rules intact. Misses the brief's stretch targets (90/95/92, and 0 canary regressions). |
| 4 | **fail** | enterprise holdout60 −0.3 pp (Yellow). frames holdout40 −12.5 pp (**Red**). graphrag-medical had 0 val promotions, so its holdout was not used. |
| 5 | **pass** (via t2, W4) | enterprise val60: every downshift was rejected, so the cost cut is 0%. **FAIL** on enterprise. W5 replay parity is 60/60 × 2 seeds. |

The library work (Track A) is complete. The live gates did not close. The main reasons are the n=20–60 splits under judge
noise, a day-to-day swing of ±9 pp in the seeds, and degraded Knowledge on 23 Dec. These numbers are not tuned: every gate
decision was made on train or val, and every holdout was run once.

## Track A — seams and speedups (all done)

- **`pullback` shadowing.** The module is renamed `operad/optim/backward.py`. `tests/optim/test_exports.py` checks in a
  fresh interpreter that no name in `__all__` of eval, optim or train is a module. Exit check 1 passes.
- **`WorkflowPaused`.** It is caught in `run_samples` and the sample scores as `workflow paused at <node_path>` (shared
  `seam.PAUSED`). The blamer abstains on it as `control_flow`, so the rewriter never edits prompts because of a human
  approval pause. This was a review finding.
- **`replay_errors=True`** is now on every effects cassette: `repair.cassette()` (used by `fit`), `harness.run` and
  `fit_runs`. Cross-seed replay is now 60/60 on enterprise val60 and holdout60, at both PYTHONHASHSEED 4242 and 7 (W4: 56/60).
- **ImagePart.**
  - `seam.as_text` and `seam.all_text` redact image data for the judge, blamer, rewriter and `LeakageGuard`.
  - `bootstrap` skips image frames.
  - `repair` re-invokes from `Sample.input`.
- **Budget and rewrite.**
  - `Budget.meter` subtracts `replayed_cost_microusd`.
  - `Budget.metered()` meters judge leaves.
  - `apply_rewrite` rolls back and raises `RewriteRejected` on a `ValueError` or `ValidationError`.
  - `PinnedLock` uses `pinned_rules_digest()`.
- **Blamer.**
  - `external_service:`/`ReadError` match.
  - `Guard` credit paths: `ConfidenceCascade` credits `verify`, else `fast`.
  - `PredictNode`/`SolveNode` outputs are not counted as evidence.
  - Dead checks removed: `stopped_by`, `trace.contracts`, `written`.
- **`pareto.calibrate`** skips decisions with empty `probabilities`.
- **Speed.**
  - 1-leader prompt priming in `run_samples` (Map's `OPERAD_PRIMER_MS`).
  - Parallel `propose` and `blame`, through one shared `repair.blames()`. It is bounded by `concurrency`, and a blamer error
    on one sample is an abstention, not a crash. A crash had been permanent under `replay_errors`; this was a review finding.
  - Lazy canary baseline in `repair()`.
- **DRY.**
  - One `[C#]`/`[T#]` parser in `eval/grounding.py`.
  - `EvalContext.tables` is `None` when the output has no artifacts; `()` means no tables were bound.
  - `seam` docstrings and `Param.name` cleaned.
  - `apps/uthereal` uses `extract_strings`, `dump_json`, `error_text`, `atomic_write`, and the engine `_http` pool.
- **Adversarial review of `2f84005`.** It found 4 real bugs:
  - The F1 baseline was stale after a calibration was promoted.
  - The `blame` fan-out was unbounded and could crash permanently.
  - Paused samples were blamed on nodes.
  - `tables=None` could never occur.

  All four are fixed in `dffe516`, with a test that fails on HEAD for each.

## Track C library — F1, F2, F3, F5, minibatch

- **F2.** An explicit `LIVE_PRICE` table orders `FAST_TIERS` and the model ranking, using live `:18443` prices:
  luna(none) 20, nano(none) 66, terra(low) 189 and sol(low) 398 µ$. A fast move never goes to a pricier model.
  The teacher is now really `gpt-6.1-terra(low)`.
- **F1.** A move that can pass the quality gate also runs on train. Its cost and p95 cut are measured over train ∪ val of the
  current champion; a promoted calibration also runs on train.
- **F3.** `fit(mode="pareto", parity="strict"|"noisy")`.
  - `strict` (the default): at n ≥ 50, accept when `ci_low ≥ −1 pp`, the same bar as Studio's Gate 5 holdout check.
  - `noisy`: accept when `ci_low ≥ −3 pp` AND (`P(Δ ≥ −1 pp) ≥ 0.5` OR (`mean ≥ −2.5 pp` AND `ci_high ≥ 0`)). `P` is computed
    directly from `stats.bootstrap_means`.
  - Below n = 50, both use the mean delta.
- **F5.** The rewriter rule and `_RULES_HINT` require general procedural or structural rules, with no case facts, names,
  IDs or numbers.
- **Minibatch.** It uses `Random(f"{seed}:{step}")`, and strata are visited in random order. Before, only the first strata
  by name could be sampled.
- **Splits.** I checked stratum balance and the splits were already matched: enterprise val60 and holdout60 differ by at
  most 1 per stratum; frames 20/40 are proportional. I did not re-split, because that would be holdout shopping.

## Track B — Gate evidence (`benchmarks/foundry_workflows/gates.py`)

The evidence files are `benchmarks/foundry_workflows/evidence/w5_gate<g>_<check>[.<suite>.<split>].json`. Each one has
`{gate, wave, check, suite?, split?, pass, summary, …}`. They are kept out of `results/` because Studio puts unknown kinds
in `errors`.

**Gate 1** (seed − Baseline A `gpt-6-luna`, `max_tool_rounds=8`, B=2000; the v2 seed was selected on val over minimal,
0.730 vs 0.696):

| suite / split | Δ [CI] | verdict | µ$ seed vs A | p50 s | p95 s |
|---|---|---|---|---|---|
| t2 val (A from Day 0) | +4.3 [+0.0, +13.0] | Yellow | 306 vs 653 | 19.3 vs 31.1 | 39.3 vs 43.0 |
| t2 holdout | +3.2 [−4.8, +11.1] | Yellow | 316 vs 765 | 32.5 vs 26.3 | 47.6 vs 94.8 |
| enterprise val (A from Day 0) | +3.2 [−14.8, +21.1] | Yellow | 655 vs 1,663 | 97.7 vs 63.1 | 160.9 vs 112.1 |
| enterprise holdout | +3.9 [−5.4, +13.1] | Yellow | 694 vs 1,637 | 80.5 vs 58.5 | 144.1 vs 151.3 |
| frames val | −20.0 [−45, +5] | Red | 1,148 vs 1,854 | 87.6 vs 72.4 | 170.3 vs 96.8 |

On 23 Dec, Knowledge searches took 10–18 s, with some 503s and 40–60% lexical fallback. The seeds make more searches than A,
so they lose wall p50; their model latency is lower. legalbench-rag: one fresh question-shaped probe returned 503 after 30.2 s
(`w5_gate1_probe.legalbench-rag.json`), so its Compass index is still broken (5th wave).

**Gate 2.**
- **Abstention: PASS.** 22/22 clean on unrecorded facts, 0 fabricated `[C#]`, 8/8 answerable controls answered.
- **Termination: PASS.** 10/10: `Loop`, `VerifiedSynthesizer` and `IterativeRetrieve` stop exactly at their caps, and
  `BudgetExceeded` caps hold.
- **Baseline C ablation (enterprise val30, paired): PASS.** Retrieval replayed identically in both arms.

  | | Verified arm | Blind rewriter |
  |---|---|---|
  | µ$ | 655 | 770 |
  | Model p50 / p95 | 4.9 / 9.0 s | 7.7 / 13.2 s |
  | Grounding vetoes | 0% | 0% |

  Quality: blind − verified = −1.7 pp [−6.7, +2.7], Yellow.
- **Build rejection: 20/21.** The miss is an engine bug for orch-engine. A `WorkflowSpec` in which two steps depend on each
  other loads through `from_spec`, passes `build()`, calls the provider for a third step, then deadlocks. Fix it in
  `Workflow._load_edges`/`_set_graph`: reject a step that depends on itself or on a later step, with
  `BuildError("invalid_spec")`. Smaller issues: the two-step cycle raises a plain `KeyError`, and `Loop(max_iter=0)` raises
  `ValueError` instead of `BuildError`.

**Studio reader spec (for Studio's owner, orch-engine).**
1. Also scan `evidence/*.json`, keyed by (gate, check, suite, split). The highest `wave` wins. A file without `gate`, `wave`,
   `check`, `pass` or `summary` goes to `errors`.
2. Gate 1: each `seed_vs_a` file is one row (value = `summary`, ok = `pass`). It replaces the "(no paired bootstrap vs A)"
   row and the arm-derived cost/p50/p95 rows for that suite and split. Those rows now come from stale `b2_seed` W2 arms,
   with warm-cache p50 values of 2.4 s and 27 s.
3. Gate 1 passes only when every `seed_vs_a` row passes and they cover ≥ 3 suites. `probe` rows have ok = None.
4. Gate 2: the `build_rejection`, `abstention` and `bounded_termination` files replace the three "not measured" rows. Add
   one row per `baseline_c` file.
5. Three W4 files still show as Studio `errors`: `w4_fit_quality.frames.blocked.json`, `w4_legal_probe.json`, and
   `w4b_axes_holdout_gate4.frames.json`. The `w4b_` prefix does not match `w\d+_`.

**Gate 3** (`gate3_blamer.py` on the clean seeds: t2 `T2FinancialWorkflow()`, which is already the v2 seed; enterprise
v2; a new frames suite with 9 generic templates fixed before any case ran; train split only; no tuning):

| metric | W3 after-fix (n=59) | **W5 (n=76)** |
|---|---|---|
| top-1 | 86.7 | **86.1** (t2 90.0, enterprise 100, frames 66.7) |
| DG/CF/NF precision (Studio) | — | 92.9 |
| pooled P / R | 96.3 / 89.7 | **94.7 / 90.0** |
| data_gap P / R | 100 / 62.5 | 66.7 / 50.0 |
| repair fixed | 10/16 | 12/18 (0 collateral, 18/18 pinned intact) |

- **Canary drops.** Two promoted enterprise repairs each dropped one canary sample while the canary mean rose. `repair`
  checks the mean, so this is "0 regressions" by the mean rule and 2 by the per-sample rule.
- **Failure modes.**
  1. Enterprise data_gap is missed when other documents still cover ≥ 50% of the gold words (same as W3).
  2. The LLM blames retrieval for writer defects, because node outputs are clipped to 220 + 220 characters and hide the
     gold figure.
  3. Label noise: `frames_full_475` is answered from the model's own knowledge. Without it, top-1 would be 91.2%; I do not
     count that.
- **Unchanged.** I did not change the Blamer after measuring. Any fix needs fresh cases.

## Track C — Gates 4 and 5 (live)

**enterprise Gate 5** (`pareto --val val60 --parity noisy`, on `dffe516`). The teacher `terra(low)` scored 0.639 at
4,936 µ$, model p95 7.70 s. Calibration (`screen.confidence_threshold` 0.75, Δ 0) was promoted. Every writer downshift was
rejected:

| writer move | Δ [CI] | cost | model p95 |
|---|---|---|---|
| luna(low) + 3 demos | −1.4 [−5.6, +2.7], P(≥ −1 pp) 0.44 | −70.7% | slower |
| luna(none) + 3 demos | −3.2 [−8.1, +1.8] | −70.9% | −9.1% |
| nano(none) | −1.6 | −62.5% | slower |
| terra(none) | +1.6 | +1.3% | −9.2% |

- **Budget stop.** The fit stopped at its budget cap after 4 of 6 steps.
- **Holdout.** The chosen candidate has a 0% cut, so holdout-pareto was not run; that would have spent a 4th look at the
  holdout to measure 0%.
- **Replay.** The val60 teacher replays 60/60 × 2 seeds at $0.
- **Why `ConfidenceCascade` was not tried.** An escalated sample runs fast → verify → terra in series, about 17 s against
  7.7 s. With an escalation rate above ~5%, model p95 goes up, so Gate 5's p95 criterion fails by construction.

**enterprise Gate 4** (minimal seed; trainable = planner, screen axes and writer, as in W4; val60 → holdout60 once; replay
60/60 × 2 seeds; 0 leaks, 0 vetoes, 0 errors):

| | Seed | Fit | Δ [CI] |
|---|---|---|---|
| val60 | 0.647 | 0.674 | +2.7 [−4.6, +9.8], Yellow |
| holdout60 | 0.725 | 0.723 | −0.3 [−5.7, +4.2], Yellow |

- **Promotion.** One: a writer task/rules/examples edit (3 demos).
- **Rules learned.** Some are general, e.g. "Keep distinct metrics, percentiles, workloads, and conditions separate…" and
  "Compare authority, recency, and scope…". Others are themed on train topics, e.g. "Include the mechanism and key for
  deterministic sampling…". `LeakageGuard` passes them all, because they contain no entities. **F5 is not enough:** topic
  themes still overfit without naming entities.
- **Seed drift.** The same seed on the same split scored 0.557 in W4 and 0.647 in W5.

**frames Gate 4** (trainable = `screen.axes`, auditor and writer; the fit started on `2f84005`, the holdout ran on `dffe516`):

| | Seed | Fit | Δ [CI] |
|---|---|---|---|
| val20 | 0.65 | 0.80 | +15 [−5, +35], Green-by-p |
| holdout40 | 0.775 | 0.650 | **−12.5 [−22.5, −2.5], Red** |

- **Promotion.** One: the HopAuditor task and rules. They are procedural, e.g. "When a clue depends on a date, retrieve
  that date first…".
- **Errors.** 0 HopAuditor invalid-JSON errors, so the engine's `raw_decode` fix holds. What remains is infrastructure: a
  Knowledge 503 and one content-policy 400.
- **Confound.** The fit arm had 40/153 lexical fallbacks against 16/103 for the seed. I made no change after the holdout run.
- **Holdout reuse.** This is the 2nd use of this holdout (W4 used it once).

**graphrag-medical** (new 5th suite):
- **Data.** The official GraphRAG-Bench Medical file, 2,062 Q. The metric is `answer_correctness`: 0.75 × statement F1 +
  0.25 × embedding similarity, using the upstream prompts word for word. The judge is luna with `text-embedding-3-large`
  on the local gateway.
- **Split.** Stratified 40/40/60 (10/10/15 per type), excluding 397 earlier ids.
- **Seed.** `SearchScreenRead` + `VerifiedSynthesizer`: val40 0.521 (fact 0.70, complex 0.51, summary 0.48, creative 0.40).
- **Fits.** Two arms, 0 promotions. Writer rewrites push toward "cover more", and the F1 metric penalises length. The
  holdout60 is still untouched.

## Disk and hygiene

- **Cassettes: 822 → 324 MB** (exit check: < 350 MB).
  - Deleted by literal path: the W1/W2 files, `w3*`, `w4.enterpriserag`, `w4.frames`, `w4b.frames`/`judge`, and the plain
    harness defaults (W1–W4).
  - Kept: `w4.t2-ragbench` (it backs t2 Gate 5 PASS replay parity) and every active W5 cassette.
  - Gzipped (gitignored, recoverable with `gunzip`): `w5_gate3.*`, `w5_baseline_a.*`, `w5.enterpriserag.{minimal,v2}`,
    `w5.frames.stock`.
- **Exit checks.**
  - All imports pass; `assert callable(o.pullback)` passes.
  - `pytest tests/ apps/dashboard/tests`: **443 passed**. `apps/uthereal/tests`: **13 passed**.
  - `ruff --select F` on the owned paths: 0 findings. Ruff is not installed in the venv, so I ran
    `uvx --offline ruff`.
  - READMEs updated in ASD-STE100 style.
  - The secret scan over `2ab6c64..HEAD` is clean.
  - The tree is clean, with no throwaway scripts.
- **Harness.** `harness.run(cassette=…)` was added, so a suite with its own cassette no longer copies `run()`.
  `fit_runs --pass-threshold` and `--parity` were added.

## Findings and Wave 6 opportunities (by expected value)

1. **The variance of a single live eval is larger than the effects we gate on.** Evidence:
   - The seed moves ±9 pp from wave to wave.
   - Judge CIs at n=60 are about ±5 pp.
   - A frames val20 Green became a holdout Red.

   Remedies:
   - Bigger val splits: enterprise val60 → 120; frames 20 → 60, taken from the untouched pool.
   - Replay-frozen retrieval for both arms of every gate comparison, so arms differ only in the edited leaves.
   - k=3 judge votes.

   Without these, Gate 4 cannot reach `ci_low > 0` honestly.
2. **The rewriter overfits by topic theme, not by entity.** Remedies:
   - A held-out-train canary: score promotions on train samples outside the minibatch.
   - A "rule must apply to ≥ k distinct train strata" check before promotion.
3. **The suite gradient is recall-only.** graphrag's F1 penalises length. Exposing the scorer's per-statement TP/FP/FN
   counts in `TextualGradient.message` would let the rewriter trade length for precision, with no gold text involved.
4. **Gate 5 on enterprise.** The writer is the only leaf with large cost, and luna loses 1.4–3.2 pp under judge noise.
   Options:
   - Distill on a k=3-vote judge at val120.
   - Try the planner/screen moves the budget cap skipped (W4: planner luna(none) −13.6 pp).
   - Accept that t2 alone carries Gate 5.
5. **Gate 3.** Raise the blamer's 220 + 220-character output clip around cited spans (mode 2), then re-measure on fresh
   cases.
6. **Engine requests (orch-engine).**
   - Cyclic spec: `build()` must reject it.
   - A public priming helper: `run_samples` imports Map's private `_WARM`.
   - Errors for `max_iter=0` and the two-step cycle must be `BuildError`.
   - The Studio reader spec above.
   - Classify external errors by exception type or status, not by free-text `_EXTERNAL` (existed before this wave).
7. **Escalate legalbench-rag to the Compass owners:** 503 for five waves.
8. **Disclosure.** The enterprise holdout60 has been used in W3, W4 and W5, and the frames holdout40 in W4 and W5. A fresh
   locked holdout from the untouched pool is needed before Gate 4 or 5 can be claimed on these suites.
