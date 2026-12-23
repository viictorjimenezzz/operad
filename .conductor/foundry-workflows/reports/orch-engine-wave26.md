# orch-engine — Wave 26 Completion Report

Branch `feature/workflows-engine`, base `30e5313` (Engine Wave 25 + Optim Wave 7).

| Commit | Content |
| --- | --- |
| `ad5cfe2` | Tracks A + B + Studio docs: the real `gate1_meta_bootstrap` schema, latest-wave Gate 2 grounding, Gate 4 supersession, `abstained` on fits |
| (this report) | — |

There are no engine changes: every fix is in Studio's reader.

## 1. Exit gate

| Check | Result |
| --- | --- |
| `python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` | ok; `fastapi` and `httpx` not loaded by `import operad` |
| `import operad` cumulative | median **1.6 ms** over 11 samples (≤ 5 ms) |
| `pytest tests/ apps/dashboard/tests` / `apps/uthereal/tests` / `tests/optim` | **570** / **13** / **121** passed |
| `ruff check --select F` (engine packages, cli, `apps/dashboard`, `tests/engine`; via `uvx`) | **0 findings** |
| `pnpm typecheck && pnpm lint && pnpm build` | clean, 0 new npm deps |
| `/api/benchmarks` on the real merged Wave 7 dir (473 JSON files) | **`errors == []`** |
| Headless Chrome, every Studio route | **0 console, log or page errors** on `/`, `/workflows`, `/runs`, `/fit`, `/benchmarks`, `/cassettes`; all 5 gate cards expanded, every row's count, status and text = the API (0 mismatches) |
| `operad openapi` | OpenAPI 3.1.0, byte-identical over 2 runs |
| **Engine LOC** | **8,138 ≤ 8,150** (unchanged) |
| Throwaway files | removed (`/private/tmp/claude-501/{s26,v26,o26}`); `git status` clean |

**Rail names.** The brief names "Benchmarks, Runs, Workflows, Inspect, Intent". The Studio router has no Inspect or Intent route. V26 loaded every real route except `/workflows/:digest`, which needs a digest.

## 2. One latest-wave rule

One helper, `_top(items, key, wave)`, ranks waves by the file-name prefix as before. The three gates key it differently:

| Gate | Key |
| --- | --- |
| 1 | suite |
| 2 | suite + split (arms) |
| 4 | suite (fit runs) |

## 3. Track A — `gate1_meta_bootstrap`

**Schema.** Checked against `gates.py meta` and the real file. It replaces the Wave 25 guess, with no dual schema:
- `pooled.n_weighted{mean_delta, ci_low, ci_high, p_ge_zero, n, verdict}`
- `pooled_cuts{cost, wall_p50_n_weighted_mean_of_suite_cuts, wall_p95_n_weighted_mean_of_suite_cuts, model_p50, model_p95}`
- `suites[{suite, split, n_paired}]`

**Row on the real file:** `pooled meta-bootstrap (3 suites, n-weighted) vs A: +1.2 pp [-2.4, +4.8] Yellow, n 183; cost -65.4%, wall p50 / p95 -38.6% / -44.2% (model -55.9% / -73.6%)` → **fail**.

**Pass rule.** A Green verdict and positive cost, wall p50 and wall p95 cuts: the same rule as the per-suite rows, so Yellow fails. The model cuts are shown but not checked. The row never overrides the per-suite rows.

## 4. Track B — latest-wave honesty

**Gate 4 supersession.**
- **Rule:** if a suite's latest-wave quality fits are newer than its newest `holdout_gate4` and all ended on the seed (`diffs == []` or `abstained`), each fit gives one neutral row (`ok: None`): `no change shipped (0 promotions; holdout preserved)` or `abstained: <reason>`. Otherwise the suite keeps its latest-wave holdout rows.
- **Status:** fail if any row fails; pass if one suite has a Green locked holdout with 0 vetoes and 0 leaks; else pending.

| Suite | Real outcome |
| --- | --- |
| t2-ragbench | W7 holdout **+48.5 pp [+34.8, +62.1] Green**, 0 vetoes, 0 leaks → pass row |
| enterpriserag | `enterpriserag fit (w7)`: no change shipped (supersedes W5 −0.3 pp Yellow) |
| graphrag-medical | `graphrag-medical fit (w7)`: no change shipped (supersedes W6 Red) |
| frames | W5 holdout **−12.5 pp [−22.5, −2.5] Red** stays: its fit is from the same wave → **Gate 4 fail** until Optim Wave 8 re-runs frames |

`abstained` and `abstain_reason` are now on quality fit rows in `/api/benchmarks` and in the shared `BenchFit` type. The Benchmarks table shows an `abstained` pill and the reason; all three W7 fits are `abstained: false`.

**Gate 2 grounding.** The check is now the minimum over the 30 latest-wave val / holdout arms per (suite, split), not all 118 arms.
- **Worst:** 0.97 in `results/w7_fit_quality_best.enterpriserag.val100.json` (two more W7 val100 arms are also 0.97) → **fail**.
- **Also in scope:** `w6_seed_v2.enterpriserag.holdout_fresh` at 0.9875, because no newer arm exists for that split.
- **Unchanged and passing:** build rejection 21/21, vetoes 0, abstention 22/22 (controls 8/8), termination 10/10, Baseline C 4/4.

## 5. `/api/benchmarks` on real merged Wave 7 (= DOM)

| Gate | Status | Rows | Basis |
| --- | --- | --- | --- |
| 1 | fail | 14 | 3 W6 suites Yellow (beat A on cost, p50, p95); frames W5 pending; pooled row Yellow |
| 2 | fail | 11 | grounding 0.97 (W7 enterpriserag val100) |
| 3 | pass | 6 | `w5_gate3_report`, n=76, 18/18 pinned rules |
| 4 | fail | 12 | t2 W7 Green; enterpriserag / graphrag-medical W7 no change shipped; frames W5 Red |
| 5 | pass | 8 | t2 W4: cost −77.1% (2,843 → 651 µUSD), model p95 −16.1%, replay 66/66 × 2 |

## 6. Notes and mismatches vs the brief

| # | Note |
| --- | --- |
| 1 | Under the brief's Gate 4 rule, the always-pending "vs blind rewrite (baseline_c)" and canary rows no longer stop a pass, although the Gate 4 target text names blind rewriting |
| 2 | Gate 2's grounding-vetoes row still counts the latest holdout run of suites whose holdout Gate 4 superseded |
| 3 | The Gate 2 row names only the worst file; two more W7 val100 arms and the W6 holdout_fresh arm are also below 1.0 |
| 4 | Brief rail names (Inspect, Intent) do not exist in Studio (§1) |
| 5 | V26 removed its Chrome profile with `find <literal path> -delete`, not `rm`, because the profile held many files |

## 7. Docs

`apps/dashboard/README.md` (ASD-STE100) documents:
- the exact meta shape and its pass rule;
- Gate 4 supersession and the `abstained` display;
- the Gate 2 latest-wave grounding scope;
- the shared latest-wave rule.

## 8. Open items

| # | Item | Owner |
| --- | --- | --- |
| 1 | Gate 2 flips only when newer arms ground 1.0 on enterpriserag val100 **and** holdout_fresh (the W25 range-marker fix) | orch-optim Wave 8 |
| 2 | Gate 4 flips only when frames is re-run on the W7 optimizer (Green, or a seed-ending fit) | orch-optim Wave 8 |
| 3 | Gate 1 stays fail while every suite and the pooled row are Yellow | orch-optim |
| 4 | Carried forward: `gates.py:182` `_TRIM` and `blamer.py:91` `_TRIMMED` → `degraded:` (Wave 25 §3); `ConfidenceCascade` on comma lists (product decision); erasure fence; Entra / Admission middleware and shared stores | as before |
