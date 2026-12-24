# orch-optim — Wave 9 Brief (Metric Integrity NaN Fix + Gate 2 `100% PASS` + Gate 5 2nd-Corpus Fresh-Holdout PASS + Polish)

**Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-optim` (`feature/workflows-optim`, fast-forwarded to merged Engine Wave 27 trunk).
**Owned paths:** `operad/{eval,optim,train}/`, `benchmarks/`, `tests/optim/`, `apps/uthereal/`.
**Infra rules:** Always use `uv run --no-sync`, wrap long live runs with `caffeinate -i`, keep `benchmarks/foundry_workflows/cassettes/` `< 350 MB` (gzip new cassettes by literal path), NEVER restart shared `live_bridge` (`:18443`/`:18500`), run `tests/` and `apps/uthereal/tests` separately.

---

## Why Wave 9 Exists

Engine Wave 27 just merged with:
- `$0` epistemically sound bound-range expansion (`ArtifactSidecar.expand(draft)`) in `VerifiedSynthesizer` + `DraftAuditor` (spec digests unchanged!).
- Studio Gate 4 now **`PASS`** with BOTH `t2-ragbench` rows Green (`+48.5 pp` vs seed AND `+66.7 pp` vs Baseline C!).

Meanwhile, our independent read-only **Pre-Final Adversarial Audit** caught **1 HIGH metric-integrity bug** (`CompositeCriterion` NaN fallback) and confirmed the **2 highest-leverage remaining breakthroughs** to reach **4/5 Vision Gates `PASS` (Gates 2, 3, 4, 5)** + **2/2 Gate 5 Pareto corpora**:

---

## Track A — HIGH Metric Integrity Fix (`CompositeCriterion` NaN Fallback) + Offline `$0` `t2` Rescore

1. **Bug (`operad/optim/losses/criterion.py:55`):**
   - `pool = rated([(o.score, w) ... if not c.veto]) or rated([(o.score, w) ...])`
   - When `SuiteCriterion` returns `score=nan, tags=["unrated"]` (the 3 manifest-excluded `t2-ragbench` items `t2rag_007/017/049`), `rated(non_veto)` is `[]`, so `or` falls back to `CitationGroundingLoss` (`veto=True, score=1.0`), turning 3 excluded items into free `1.0`s (`n=66` instead of `63`)!
   - **Fix:** Split selection so fallback to veto criteria happens ONLY when there are *no* non-veto criteria at all:
     ```python
     non_veto = [(o.score, w) for c, o, w in rows if not c.veto]
     pool = rated(non_veto) if non_veto else rated([(o.score, w) for _, o, w in rows])
     ```
   - Add a focused regression test in `tests/optim/test_losses.py` (when a non-veto criterion returns `nan` and a veto criterion returns `1.0`, `CompositeCriterion` returns `score=nan`, NOT `1.0`).
2. **Offline `$0` Rescore of `t2-ragbench` Gate 4 (`n=63`, `0` live LLM calls!):**
   - Using the existing W7/W8 cassettes in strict `replay` mode (`$0`, `0` new API calls), rescore the frozen W7 `t2` generic seed, frozen W7 `t2` generic fit, and W8 Baseline C blind rewrite on `holdout66` under the fixed `CompositeCriterion` so all `scores` / `primary_mean` exclude the 3 `unrated` items (`n=63` rated):
     - Emit `w9_holdout_seed.t2-ragbench.holdout.json`, `w9_holdout_fit_quality.t2-ragbench.holdout.json`, `w9_baseline_c_blind.t2-ragbench.holdout.json`, `w9_holdout_gate4.t2-ragbench.json`, AND (so Studio pairs `w9_` cleanly with its `fit_quality` metadata/leaks!) `w9_fit_quality.t2-ragbench.json` (or copy/rescore the W7 val arm offline at `$0` into `w9_fit_quality.t2-ragbench.json` — verify `scorecards.benchmarks(Path("benchmarks/foundry_workflows"))` shows Gate 4 **`PASS`** with `0` leaks, `0` vetoes, and true `n=63` Green lifts on BOTH `fit vs Day-0 seed` (~`+50.8 pp`) and `fit vs blind rewrite` (~`+69.8 pp`)!).
   - Also check Gate 5 `t2` (`w4` holdout66) offline at `$0` and report the true `n=63` parity numbers (`~98.4%` vs `96.8%`) in your Wave 9 report (keep `w4_holdout_gate5.t2-ragbench.json` intact since its replay parity files are `w4_`).

## Track B — Turn Gate 2 Into `100% PASS` (`11/11`) on Engine Wave 27!

1. Fix the latent prompt anti-pattern found by the audit in `benchmarks/foundry_workflows/workflows/enterprise.py:292`: replace `[C1]-[C4]` with `[C1], [C2], [C3], [C4]` in `_SYNTH_STYLE`.
2. Re-run `enterpriserag generic val100` (`w9_seed_generic.enterpriserag.val100.json`, reusing W6/W8 frozen Knowledge cassette so retrieval is `$0`, only synthesis runs on Engine Wave 27 with `ArtifactSidecar.expand(draft)`!).
3. **Success criterion:** `w9_seed_generic.enterpriserag.val100.json` hits **`citation_grounding_rate = 1.000` (`100/100`, `0` vetoes)** — confirming Engine Wave 27 eliminated `qst_0275` (`[C33–C36, C27]`) and `qst_0351` (`[C51, C56–C58]`).
4. Verify locally via `uv run --no-sync python -c "from pathlib import Path; from operad_dashboard import scorecards; ..."` that **Gate 2 flips to `status=pass` (`11/11`)!!**

## Track C — Gate 5 SECOND CORPUS `PASS` (`graphrag-medical` Fresh Untouched `holdout_fresh`!)

Wave 8 Track D hit `-87.0%` cost, `+3.5 pp [-0.92, +8.0]` Green quality, `-43.5%` wall p95, and `60/60 × 2` `$0` replay parity on `graphrag-medical` `holdout60` — missing Gate 5 by only `19 ms` (`+0.4%`) on a single tail sample (`med_all_2045`) and revealing 3 concrete library bugs in `operad/train/pareto.py`!

1. **Fix all 3 `operad/train/pareto.py` bugs (with focused tests in `tests/optim/`):**
   - **`_objectives()` latency metric (`pareto.py:157`):** Use replay-invariant `-model_p95` (stored per candidate) instead of wall-clock `sc.latency_p95_ms` so `non_dominated()` never gets distorted by `0 ms` replayed candidates vs live teachers.
   - **Teacher-relative latency gate:** Judge candidate latency moves against the **teacher** (not only the immediately preceding step — e.g., Wave 8 rejected a `+4.0 pp` `planner → luna(none)` move that was still faster than the teacher!). Use a tail-robust check or teacher-baseline p95 so one outlier doesn't mask a clear speedup.
   - **Candidate-cost budget projection:** Project downshift moves in `Budget.affords` using the **candidate's** projected cost tier (or fraction of teacher cost), not the teacher's full cost, so downshifts aren't falsely blocked by remaining budget.
2. **Create a 100% FRESH, DISJOINT `graphrag-medical` holdout split (`holdout_fresh`, `n=60`):**
   - Draw 60 stratified questions from the ~1,500 untouched `graphrag-medical` pool (strictly disjoint in ID, normalized question text, and `original_id` from `train`, `val`, and `holdout60`!). Save under `holdout_fresh` in `benchmarks/foundry_workflows/splits/graphrag-medical.json` and assert zero overlap!
3. **Run `fit(mode="pareto")` + 1-shot `holdout_fresh` evaluation (`caffeinate -i`):**
   - Fit on `val40` (`terra(low)` teacher → `luna(none)` / `nano(none)` + compact teacher demos, `k=3` judge, `--parity noisy`).
   - If pre-registered val criteria pass (`cost cut >= 45%`, `val Δ >= -1.0 pp`, `model p95 < teacher`), evaluate **ONCE** on untouched `holdout_fresh` (`n=60`) + run `60/60 × 2` cross-`PYTHONHASHSEED` (`4242` & `7`) `$0` replay parity!
   - Emit `w9_holdout_gate5.graphrag-medical.json` + `w9_replay_parity.holdout_pareto_candidate.{h4242,h7}.graphrag-medical.json`.
   - **No cherry-picking:** If `holdout_fresh` passes all 4 checks (`cost <= -45%`, `CI low >= -1.0 pp`, `model p95 < 0%`, `60/60 × 2` replay), we achieve **2/2 Gate 5 PASSING CORPORA**! Whatever the honest outcome, record it once and do not re-run on `holdout_fresh`!

## Track D — Audit Hygiene & Polish

1. Thread `--grace` (`straggler_grace_s`) into the `frames` workflow factory in `benchmarks/foundry_workflows/fit_runs.py`.
2. Update stale docstrings in `benchmarks/foundry_workflows/gates.py:11,168`.
3. Check `apps/uthereal/apps_uthereal/schemas/_common.py:44` (`MessageTurn`): delete it ONLY if `apps/uthereal/scripts/schemas_check.py` (or `pytest apps/uthereal/tests`) passes without it; otherwise keep it and note why.
4. Update `operad/optim/README.md` & `operad/train/README.md` (ASD-STE100) for the `CompositeCriterion` NaN fix and `pareto.py` teacher-relative / replay-invariant latency + candidate budget projection.

---

## Exit Gate

1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` passes.
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` AND `uv run --no-sync pytest apps/uthereal/tests -q` — 100% green.
3. `ruff check --select F` = `0` findings on owned paths.
4. `scorecards.benchmarks(Path("benchmarks/foundry_workflows"))` reports **`errors == []`**, **Gate 2 `pass` (`11/11`)**, **Gate 3 `pass`**, **Gate 4 `pass`** (true `n=63` Green on BOTH Day-0 seed AND Baseline C!), **Gate 5 `pass`**!
5. `benchmarks/foundry_workflows/cassettes/` `< 350 MB` (gzip new cassettes by literal path).
6. Secret scan clean, `git status` clean, zero temporary scripts left behind.
7. Write concise ASD-STE100 report to `.conductor/foundry-workflows/reports/orch-optim-wave9.md` and commit all changes on `feature/workflows-optim`.
