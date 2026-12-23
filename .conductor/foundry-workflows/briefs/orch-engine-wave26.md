# orch-engine — Wave 26 Brief (Studio Alignment with Wave 7 + Latest-Wave Gate Honesty + Final Engine Polish)

**Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-engine` (`feature/workflows-engine`, fast-forwarded to merged Optim Wave 7 trunk).
**Owned paths:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`, `.conductor/foundry-workflows/11-UTHEREAL-SRC-INTEGRATION-SPEC.md`.
**Hard limits:** Engine LOC **`<= 8,150`** (`8,138` now), `import operad <= 5 ms` cumulative, `0` new deps, `0` backwards-compat shims.

---

## Why Wave 26 Exists

Optim Wave 7 just merged with a **major Gate 4 breakthrough**: `t2-ragbench` generic zero-shot jumped **`0.379 → 0.864` (`+48.5 pp [+34.8, +62.1]`, `p = 1.0`, Green)** on locked `holdout66` with `0` leaks, `0` vetoes, and `66/66 × 2` `$0` replay parity — while BOTH negative controls (`graphrag-medical` and `enterpriserag` generic) cleanly stayed on the seed (`diffs=[]`, `0` false promotions, `0` RED regressions).

Running `scorecards.benchmarks(Path("benchmarks/foundry_workflows"))` on the merged trunk surfaced **3 exact Studio reader fixes** so `/benchmarks` reflects Wave 7 honestly with **0 parse errors**:

---

## Track A — Parse Real `w7_gate1_meta_bootstrap.json` Natively (`0` Parse Errors)

Right now `benchmarks/foundry_workflows/evidence/w7_gate1_meta_bootstrap.json` produces `errors: [{'file': 'evidence/w7_gate1_meta_bootstrap.json', 'error': "KeyError: 'bootstrap'"}]` because `gates.py meta` writes:
```json
{
  "pooled": { "n_weighted": { "mean_delta": ..., "ci_low": ..., "ci_high": ..., "p_ge_zero": ..., "n": 183, "verdict": "Yellow" } },
  "pooled_cuts": {
    "cost": 0.6541,
    "wall_p50_n_weighted_mean_of_suite_cuts": 0.3864,
    "wall_p95_n_weighted_mean_of_suite_cuts": 0.4417,
    "model_p50": 0.5591,
    "model_p95": 0.7355
  },
  "suites": [ { "suite": ..., "split": ..., "n_paired": ... } ]
}
```
- Update `operad_dashboard/scorecards.py` so `gate1_meta_bootstrap` parses the **exact real `gates.py meta` schema** (no dual-schema bloat — just the real format emitted by `gates.py`, and update `test_studio.py` + `apps/dashboard/README.md` to match).
- Render it as a clean Gate 1 pooled summary row (showing `n=183`, pooled delta/CI/verdict, `-65.4%` cost, `-38.6%` wall p50, `-44.2%` wall p95, `-73.6%` model p95; never overrides per-suite rows).
- Verify `errors == []` on the real `benchmarks/foundry_workflows/` directory!

## Track B — Latest-Wave-Per-Suite Honesty for Gate 2 Grounding & Gate 4 Fits + `abstained` Display

1. **Gate 4 latest-wave-per-suite supersession (`scorecards.py`):**
   - Just like Gate 1 keeps the latest wave per suite, Gate 4 must keep the latest wave per suite!
   - If a suite's newest `fit_quality.<suite>.json` is from a **newer wave** than its newest `holdout_gate4.<suite>.json` AND ended cleanly on the seed (`diffs == []` or `abstained == True`, so no holdout was spent by policy), supersede the stale older-optimizer `holdout_gate4` row for that suite and emit one clean neutral (`ok: None`) Gate 4 row: e.g. `<suite> fit (w7)`: `"no change shipped (0 promotions; holdout preserved)"` (or `abstained: <abstain_reason>` when `abstained` is true).
   - Keep `abstained` and `abstain_reason` visible on optimizer fit rows in `/api/benchmarks` (and Studio Benchmarks table if shown).
   - Keep Gate 4 status honest: passes ONLY when at least one suite has a passing locked-holdout row (`ok: True` with `0` leaks & `0` vetoes) AND **no latest-wave suite** has a failing (`ok: False`) holdout row! (Notice `frames` still has `w5_holdout_gate4.frames.json` Red because `frames` hasn't been re-run on the W7 optimizer yet — so Gate 4 will honestly remain `fail` until Optim Wave 8 supersedes `frames`, while `graphrag-medical` W7 and `enterpriserag` W7 cleanly show `"no change shipped"`!)
2. **Gate 2 grounding latest-wave-per-`(suite, split)` (`scorecards.py`):**
   - Today Gate 2 takes `min(citation_grounding_rate)` over ALL historical arms across W1–W7 — meaning even after Optim Wave 8 re-verifies `enterpriserag holdout_fresh` and `val100` on Engine W25's range-marker fix (`1.000`), an old W6/W7 arm would keep Gate 2 red forever!
   - Scope Gate 2's `citation grounding rate` check to the **latest wave per `(suite, split)`** across val/holdout arms (still showing exact worst rate & source file — today that is still `0.97` on `w7_fit_quality_best.enterpriserag.val100.json` and `0.9875` on `w6_seed_v2.enterpriserag.holdout_fresh.json`, so Gate 2 stays honestly `fail` today and will flip to `pass` ONLY when Optim Wave 8 produces newer `1.000` arms!).

## Track C — Real Merged Wave 7 Studio Verification + Docs

- Run headless Chrome against live `operad studio` on the REAL merged Wave 7 `benchmarks/foundry_workflows/` directory across all 5 rails (`Benchmarks`, `Runs`, `Workflows`, `Inspect`, `Intent`):
  - **0 parse errors** (`res["errors"] == []`)
  - **0 console errors, 0 page errors**
  - Expand all 5 Vision Gate cards and verify every row matches `/api/benchmarks` (including the new `w7_gate1_meta_bootstrap` pooled row, `t2-ragbench` Gate 4 GREEN `+48.5 pp`, and `graphrag-medical` / `enterpriserag` W7 `"no change shipped"` rows!).
- Update `apps/dashboard/README.md` (ASD-STE100) to document the exact `gate1_meta_bootstrap` shape, Gate 4 latest-wave supersession + `abstained` display, and Gate 2 latest-wave grounding scope.

## Exit Gate

1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` + `import operad` cumulative **`<= 5 ms`**.
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` AND `uv run --no-sync pytest apps/uthereal/tests -q` — 100% green.
3. `ruff check --select F` = `0` findings on owned paths.
4. `pnpm typecheck && pnpm lint && pnpm build` clean (if frontend touched).
5. Headless Chrome 5-rail check on real merged Wave 7 trunk (`0` parse errors, `0` console/page errors).
6. Engine LOC **`<= 8,150`**, clean `git status`, throwaway `/tmp` files removed by literal path.
7. Write report to `.conductor/foundry-workflows/reports/orch-engine-wave26.md` and commit all changes on `feature/workflows-engine`.
