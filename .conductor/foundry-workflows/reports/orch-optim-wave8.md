# orch-optim — Wave 8 report

Branch `feature/workflows-optim`, base trunk `30e5313` (Optim W7 + Engine W25). The commits run from `92428a7` to
`c4f1f68`. Live spend was about **$2.7**:
- Gate 5 graphrag-medical: $2.23
- frames: $0.25
- vision E2E: $0.11
- Gate 2 reruns: $0.05
- Baseline C: $0.04

No Compass outage blocked a run. The frames samples hit by outages were re-run for both arms.

## Headline

| Track | Result |
|---|---|
| **A** | Engine W25 `degraded:` seam aligned. The rules growth cap is `+max(20%, 560)`. **Baseline C (blind prompt rewrite) on t2 generic holdout66: 0.197, −18.2 pp vs the seed (Red). The frozen W7 fit beats it by +66.7 pp [+53.0, +78.8], Green.** |
| **B** | Engine W25's range-marker fix works on `qst_0376`: enterprise v2 `holdout_fresh` grounding is **1.000**. The generic seed on val100 is **0.98**: 2 range markers survive because the `DraftAuditor` repair budget runs out (engine gap). Gate 2 stays 10/11 in Studio. |
| **C** | Fair frames Gate 1 with 0 seed errors: −10 pp [−35, +15], **Yellow**, cost −47%. This replaces W5's Red/errored row. The strict frames fit **ended on the seed** (8/8 steps `min_blamed`), and holdout40 was not touched. |
| **D** | **Gate 5 on graphrag-medical holdout60:** cost **−87.0%**, quality **+3.5 pp [−0.92, +8.0] Green** (CI low ≥ −1 pp passes), replay **60/60 × 2, $0**. Model p95 **+0.4% (19 ms)**, so the latency check fails and there is no second Gate 5 PASS. |
| **E** | **The full vision journey runs live, end to end, with exit 0 at every step**, for $0.11: `from_intent`, evaluate, fit, save, `operad check`, `--service-only`, `WorkflowClient`, OTLP, and a $0 byte-identical replay. |

Studio gates: **1 fail · 2 fail (10/11) · 3 pass · 4 fail (t2 row Green) · 5 pass (t2)**. The failures that remain are
reader policy or real quality gaps (see "Studio").

## Track A (`6389aa9`, `c4f1f68`)

- **Seam.** `blamer._TRIMMED = "degraded:"`, checked inside `_external`. A `degraded:` note on an ok frame is never an
  outage, so it is also not dropped from the paired comparisons in `fit.paired`. The old `external_service: trimmed` branch
  is deleted. `gates._TRIM = "degraded: trimmed stragglers: "`. Tests and the README row are updated.
- **Growth cap.** A `rules` edit may grow by `max(20%, +560)` characters (2 rules × 280). The `.task` cap is unchanged. The
  answer-inflation, `cluster_fix_rate` and strict `supported()` checks are untouched. A focused test was added (560 passes,
  561 rejects).
- **Baseline C** (`baseline_c.blind_rewrite`).
  - It is one `RewriteAgent` call (terra medium, the fit's helper). It rewrites both t2 generic writers' `task` and `rules`
    from the seed's 51 train runs (33 failures with question, answer, gold and critique, and 18 passes). It has no blame,
    no val gate, no demos and no growth cap. It is written through `apply_rewrite`, with 0 leaks. The result is 7 rules,
    1,481 characters.
  - It was evaluated once on holdout66 with the W7 retrieval cassette. The W7 seed and fit holdout runs replayed
    per-sample identical at $0.
  - **Results:**

    | arm | holdout66 |
    |---|---|
    | blind | 0.197 |
    | seed | 0.379 |
    | fit | 0.864 |

  - **Comparisons:**
    - fit − blind: +66.7 pp [+53.0, +78.8], Green.
    - blind − seed: −18.2 pp [−31.8, −4.5], Red.

    A blind LLM rewrite of a working prompt *hurts*: it rewrites from summaries of failures and does not localise the
    fault. Blame plus gated candidates is the difference.
  - **Where the results are.** They are in `results/w8_baseline_c_blind.t2-ragbench.holdout.json` and in its
    `.traces.json` sidecar (`vs_w7_fit`). I did **not** keep a `w8_holdout_gate4.t2-ragbench.json`: Studio would take it as
    the newest t2 Gate 4 file, then look for a `w8_fit_quality` that does not exist. That would downgrade the t2 leaks row
    from pass to pending.

## Track B (`92428a7`)

| arm (same spec digests as W6/W7, Knowledge replayed, 0 live searches) | n | grounding | vetoes | mean |
|---|---|---|---|---|
| `w8_seed_v2.enterpriserag.holdout_fresh` (Gate 2 evidence only; no selection, no Gate 4 use) | 80 | **1.000** | 0 | 0.7215 (W6 0.718) |
| `w8_seed_generic.enterpriserag.val100` (k=3) | 100 | **0.98** | 2 | 0.6595 (W7 0.6617) |

- **Fixed samples.** `qst_0376` (`[C38-C40]`) and `qst_0483` are fixed.
- **Still vetoed.**
  - The samples: `qst_0275` (`[C33–C36, C27]`) and `qst_0351` (`[C51, C56–C58]`).
  - Why: the first draft has no citations, the single repair writes range markers, the auditor flags them, and with
    `max_iter=2` used up, `VerifiedSynthesizer` returns the flagged draft.
  - **Engine request:** split a range into single tags when every alias in it is bound, or give the auditor one more
    repair turn for format-only flags.

## Track C (`c4f1f68`)

- **Gate 1 setup.** `gates.py gate1-live`, frames val n=20, same window. The seed has `straggler_grace_s=5.0` on its
  reads; Baseline A is `gpt-6-luna` with `max_tool_rounds=8`.

  | | seed | A |
  |---|---|---|
  | mean | 0.750 | 0.850 |
  | cost per sample | 1,044 µ$ | 1,989 µ$ |
  | wall p50 / p95 | 92.8 / 160.4 s | 78.6 / 190.0 s |
  | model p50 / p95 | 10.6 / 22.6 s | 12.3 / 21.8 s |
  | errors | 0 | 0 |

  - Δ = −10.0 pp [−35, +15], Yellow.
  - `frames_full_280` (gateway ReadTimeout) and `frames_full_478` (Knowledge 503) were re-run for both arms after a 200
    probe.
  - The first window was aborted by a `gates.py` crash (`summary` read the old judge field). It was re-run in full; its
    cassettes are kept gzipped.
- **gates.py fixes.** A frames grace branch, a separate frames judge memo, `PREFIX` read when called (it was fixed at
  `w6_` when the module loaded), and `judge_cost_microusd`.
- **Fit.** It ran the strict W7/W8 optimizer: 8 of 8 steps were `skipped: min_blamed` (only 1–2 failures per minibatch,
  never 2 on the same node and tag). So: 0 diffs, holdout40 untouched (it was used in W4/W5), $0.12. The fit's own seed
  runs without grace and scored 0.65 against Gate 1's 0.75. `fit_runs --grace` does not reach the frames factory; this is
  a follow-up.

## Track D (`439f573`)

- **Corpus choice.** Enterprise was rejected: its writer is already luna and lost 1.4–3.2 pp to terra in W5. graphrag was
  chosen: terra costs about 10× luna, the F1 metric does not reward length, and its paired CI is narrower.
- **Setup.** Teacher `gpt-6.1-terra(low)`; val40, k=3, `--parity noisy`.

  | move | Δ val | cut vs current | model p95 | outcome |
  |---|---|---|---|---|
  | writer → luna(none) + 3 teacher demos | +0.9 | −80.3% | −5.9% | promoted |
  | planner → luna(none) + demos | +4.0 | −44.6% | +3.8% (slower) | rejected (latency vs current) |
  | planner → nano(none) + demos | +0.8 | −35.9% | −14.9% | promoted |

- **Chosen candidate on val:** +0.8 pp [−3.9, +6.0], cost −87.0%, model p95 −15.1%.
- **Pre-registered holdout rule:** promoted, cut ≥ 45%, and val Δ ≥ −1 pp. All were met, so holdout60 ran once (it was
  used once in W6 for Gate 4).
- **Holdout60.** Teacher 0.568 → candidate 0.603.

  | check | result |
  |---|---|
  | quality | +3.5 pp [−0.92, +8.0], Green |
  | cost | 5,093 → 664 µ$ (−87.0%) |
  | model p50 | −14.4% |
  | model p95 | 5,075 → 5,094 ms (+0.4%; one 11.8 s tail sample, `med_all_2045`) |
  | wall p95 | −43.5% |
  | replay | 60/60 × 2 (4242, 7), identical scorecard, 0 misses, $0 |

- **Outcome.** No re-run after the holdout. **Gate 5 on this corpus fails on 19 ms of model p95.**
- **Library follow-ups.**
  - Judge latency moves against the teacher as well as the current candidate. The rejected planner luna(none) move was
    +4.0 pp and still faster than the teacher.
  - `Budget.affords` should project downshift moves at the candidate's cost, not the teacher's. The first attempt stopped
    before any move.

## Track E: vision journey (temporary files in scratch only, none in the repo)

| step | result |
|---|---|
| `Workflow.from_intent(goal, knowledge=["t2-ragbench"])` and `build()` | 16 nodes (HybridTabularRetrieve → VerifiedSynthesizer); digest `17bf7b98…`; $0.005 |
| evaluate on t2 val24 (cassette `record_missing`, `replay_errors`) | **verified_acc 1.000**, grounding 1.0, 0 vetoes, 0 errors; $0.011 |
| `fit(mode="quality", steps=2)` | ended on the seed (no headroom at 1.000); candidates rejected on train (`cluster_fix_rate` 0); $0.093 |
| `wf.save` → `python -m operad.cli check bundle.json` | exit 0, `ok:true`, same digest |
| `operad.cli studio --service-only --port 18777` + `WorkflowClient` | `import_bundle` → digest; `invoke` returns ok with a `[C1]` answer; `get_otel` gives 13 spans; `export_otlp` posts the same 13 spans |
| evaluate in `replay` mode, and `operad.cli replay` | byte-identical scorecard and outputs; $0; 0 misses; 0 vetoes; 0 new cassette lines |

**Engine findings:**
1. `from_intent(knowledge="t2-ragbench")` (a `str`) is split into characters and gives 11 fake databases. It should
   reject or wrap a bare string.
2. `.venv/bin` has no `operad` console script (only `python -m operad.cli` works).
3. `/workflows/v1/{digest}/invoke` has no cassette field, so `WorkflowClient.invoke` always runs live.

## Studio reader requests (orch-engine)

1. **Gate 2 grounding:** take the min over each (suite, split)'s **latest-wave** non-baseline arms. Today the min is over
   all 131 arms of every wave. The 0.97 comes from `w7_fit_quality_best.enterpriserag.val100`, so a fixed W8 arm can never
   supersede it.
2. **Gate 4 baseline_c row:** read `fit_vs_blind` from `holdout_gate4.<suite>`, and resolve that wave's fit through a
   `fit_quality_source` field (Baseline C was measured; the row is hard-coded "no holdout run").
3. **Gate 4 supersession:** a newer `fit_quality.<suite>` that ended on the seed should replace that suite's older
   holdout row as "no change shipped". The enterprise, frames and graphrag Gate 4 rows are W5/W6 results from the
   **pre-W7 optimizer**.
4. **`SKIP`:** add `gate1_meta_*` (`w7_gate1_meta_bootstrap.json` is listed in `errors`).

## Disk and hygiene

- **Cassettes:** 190 MB (< 350). All new W8 cassettes and judge memos are gzipped by literal path.
- **Exit checks:**
  - The imports check passes.
  - `tests/` + dashboard: **569 passed**. `apps/uthereal/tests`: **13 passed**.
  - `ruff --select F`: 0 findings.
  - The secret scan over `30e5313..HEAD` is clean, and the tree is clean.
  - There are no temporary scripts in the repo (E2E scratch is in the session scratchpad).
  - READMEs updated (optim: `degraded:` row and the rules growth cap; train: the cap).

## Findings and Wave 9 opportunities (by expected value)

1. **Gate 5 second corpus is one latency tail away.** Re-run graphrag pareto with two changes:
   - judge model p95 against the teacher, with a tail-robust statistic (for example p90, or p95 over train ∪ val);
   - budget projection at the candidate's cost.

   This needs a **fresh** graphrag holdout, from the untouched pool (about 1,500 medical questions); do not re-use holdout60.
2. **Engine Gate 2 gap:** range markers after an exhausted repair budget. Then re-verify enterprise generic val100 at
   grounding 1.000.
3. **Gate 1 quality is not decisive anywhere** (Yellow ×4). Generic t2 fit vs Baseline A on fresh t2 data is the
   honest candidate for a Green Gate 1 row (fit holdout 0.864 vs A ≈ 0.95: probably still not Green).
4. **Grace for the frames fit:** thread `straggler_grace_s` into the frames factory (`fit_runs --grace`), so the fit's
   seed equals the Gate 1 seed.
5. **Blind-rewrite finding:** a naive LLM rewrite is *worse than the bare seed* (−18 pp). This is strong evidence for
   credit-assigned, gated optimization. Report it as a key product claim.
