# orch-optim — Wave 9 report

Branch `feature/workflows-optim`, base trunk `caa1f8e` (Optim W8 + Engine W27). The commits are `8ea440c`, `d677a03`,
`a21f825` and `91519aa`, plus this report. Live spend was about **$0.5**:
- graphrag pareto: $0.44
- enterprise Gate 2 judge: $0.03
- t2 rescore: $0

## Headline

Studio `scorecards.benchmarks(...)`: **`errors == []`; Gate 2 pass (11/11), Gate 3 pass, Gate 4 pass, Gate 5 pass.** That is
**4 of 5 Vision Gates PASS**. Gate 1 fails on quality only: Yellow in all 4 suites and in the pooled n=183 meta-bootstrap
(+1.2 pp). Cost and latency beat Baseline A.

| Track | Result |
|---|---|
| **A** | **HIGH metric bug fixed:** `CompositeCriterion` gave scorer-excluded (unrated) items the grounding check's 1.0. t2 Gate 4 was rescored offline at $0 on the true **n=63**: fit vs seed **+50.8 pp [+36.5, +65.1]**, fit vs Baseline C **+69.8 pp [+55.6, +82.5]**, both Green. Studio Gate 4 **pass**. |
| **B** | Engine W27 bound-range expansion: enterprise generic val100 grounding **1.000**, 0 vetoes (`qst_0275`, `qst_0351` fixed). Studio Gate 2 **pass, 11/11**. |
| **C** | Three `pareto.py` fixes, and a fresh disjoint graphrag `holdout_fresh` (60) pinned. The pareto fit **ended on the teacher**: the only cheap move was 1.9% slower than the teacher at p95 over train ∪ val. That fails the pre-registered rule, so **`holdout_fresh` is untouched**. No second Gate 5 corpus. |
| **D** | `FramesWorkflow(straggler_grace_s=...)` so `fit_runs --grace` reaches frames; `gates.py` docstrings fixed; the unused `MessageTurn` deleted (`schemas_check`: no drift). |

## Track A

- **Bug** (`operad/optim/losses/criterion.py`). The pool used `rated(non_veto) or rated(all)`. When the only non-veto
  criterion (`SuiteCriterion`) was NaN ("unrated", for example a t2 manifest-excluded item), the pool fell back to
  `CitationGroundingLoss`'s 1.0.
- **Fix.** The pool is `rated(non_veto if non_veto else all)`: an unrated primary now stays NaN. I rewrote the old test,
  which asserted the buggy fallback, to assert NaN, plus veto-only and normal cases. The README row is updated.
- **Offline rescore.** Strict replay of the W7 and W8 cassettes, with 0 new cassette lines, unchanged SHA-256 and a client
  that refused HTTP:

  | t2 holdout | W7/W8 (n=66) | **W9 (n=63 rated)** |
  |---|---|---|
  | generic seed | 0.3788 | **0.3492** |
  | W7 fit (2 mined demos) | 0.8636 | **0.8571** |
  | W8 Baseline C (blind rewrite) | 0.197 | **0.1587** |

  - The unrated items are `t2rag_007`, `017` and `049`; each had scored a free 1.0 in all three arms. All other scores and
    every trace digest are identical.
  - Val24 (n=23 rated; `t2rag_009` is unrated): fit 0.913 vs seed 0.435, +47.8 pp [+26.1, +69.6], Green.
  - The `w9_fit_quality.t2-ragbench.json` file keeps W7's diffs, values and `leak_check` byte-identical. It also has
    `val_unrated` and a `rescore` block holding the old numbers.
  - Studio pairs `w9_holdout_gate4` with `w9_fit_quality` by prefix. t2 rows: vs seed Green, vs blind Green, 0 vetoes,
    0 leaks.
- **Gate 5 t2 at n=63 (report only; W4 files untouched).** Teacher 0.9683 vs candidate 0.9841: +1.6 pp [+0.0, +4.8].
  CI low ≥ −1 pp still holds. These are the recorded scores minus the 3 unrated items. The W4 specs no longer rebuild with
  the same digests, so an end-to-end replay would miss the cassette.

## Track B

- **Prompt fix.** In the `_SYNTH_STYLE` example, `[C1]-[C4]` becomes `[C1], [C2], [C3], [C4]`. Only `v2` uses it: the v2
  digest changes from d54b818a to 4ca7e6da. `minimal` and `generic` keep `style=""`, so their digests are unchanged and
  this run measures the engine fix alone.
- **Run** (`w9_seed_generic.enterpriserag.val100`). The W8 recordings held every synthesis effect, so there were 0 live
  workflow calls. 11 answers changed (the first draft is accepted, with fewer repair turns) and were judged again (k=3,
  $0.03). One judge ReadTimeout was retried once.
  - n=100, grounding **1.000**, 0 vetoes, 0 errors, mean 0.6894 (W8 0.6595), 777 µ$ per sample (W8 958).
- **The two named items:**
  - `qst_0275`: `[C33–C36, C27]` becomes `[C33] [C34] [C35] [C36] [C27]`. Not vetoed; it scores 0.0 on content.
  - `qst_0351`: `[C51, C56–C58]` and five more are split. Not vetoed; it scores 0.364.
- **Studio.** The W27/W28 reader takes the latest wave per (suite, split) and then the min, so the W9 arm replaces the W7
  (0.97) and W8 (0.98) arms. Grounding is 1.0 over 31 arms, and vetoes are 0 over 15 holdout gate runs.

## Track C

**Fixes** (each test fails on HEAD):
- **a. Front ranking.** `_objectives` ranks the Pareto front by each candidate's val model-latency p95, which does not
  change under replay, instead of wall p95.
- **b. Latency acceptance.** A move passes if its model p95 is below the current candidate's **or** the teacher's. The
  teacher comparison is p95 over train ∪ val on the same samples: twice the tail samples, so one outlier counts for less.
- **c. Budget projection.** `projected_cost` prices a downshift at the current candidate's mean cost, with the moved node's
  share scaled by the `LIVE_PRICE` ratio. `Budget.affords(unit=...)` and `judge_unit` support this.

`operad/train/README.md` is updated.

**`holdout_fresh` (graphrag-medical, 60).**
- 15 questions per type, drawn last from the pool, so the existing splits are unchanged. It also excludes 147 ids from
  older retrieval-audit panels.
- `datasets.py` asserts, and a new test checks, that it shares no id, `original_id` or normalized question text with train,
  val, holdout or any prior panel. The manifest is pinned and the counts test includes it.

**Pre-registered** (written before any val result): go to `holdout_fresh` only if the val cost cut is ≥ 45%, val Δ is
≥ −1.0 pp, and val model p95 is below the teacher's.

| move (teacher terra(low): 0.5136, 5,118 µ$, model p95 4,424 ms) | Δ val | cost cut | p95 vs teacher (train ∪ val) | outcome |
|---|---|---|---|---|
| writer → luna(none) + 3 demos | +0.9 pp | −80.2% | +1.9% (slower) | rejected |
| writer → nano(none) + demos | −4.5 pp | −68.5% | +128% (slower) | rejected |

- **Stop.** The budget stopped the run after 87k µ$. The next move, writer → luna(low), has **no `LIVE_PRICE` entry**, so
  it was projected at the teacher's cost: fix c only covers priced tiers.
- **Chosen candidate:** the teacher (`diffs=[]`), so the cost cut is 0% and the rule failed. **`holdout_fresh` was never
  evaluated.** Studio's graphrag Gate 5 rows stay W8's: cost −87.0% ✓, quality +3.5 pp [−0.9, +8.0] ✓,
  model p95 +0.4% ✗. Gate 5 passes through t2.
- **Finding: recorded latency is not stable across waves for the same answers.**
  - The teacher's val sample `med_all_1377` replays at 3,817 ms and 4,725 µ$ in W9 (the same in 3 runs). In W8 it was
    5,531 ms with about 1,556 µ$ more, which looks like about 3 extra planner calls in the W8 recording. The answer is
    identical.
  - This single tail sample moved the teacher p95 enough to turn W8's −5.9% model-p95 cut into +1.9%.
  - The statistic (p95 over train ∪ val) was fixed before the run, and I did not change it afterwards.

## Disk and hygiene

- **Cassettes:** 209 MB (< 350). All new W9 cassettes and judge memos are gzipped; only small pre-W8 judge memos are
  plain.
- **Exit checks:**
  - The imports check passes (`callable(operad.optim.pullback)`).
  - `tests/` + `apps/dashboard/tests`: **594 passed**. `apps/uthereal/tests`: **13 passed**.
  - `ruff --select F` on the owned paths: 0 findings.
  - Studio `errors == []`.
  - The secret scan over `caa1f8e..HEAD` is clean, and the tree is clean. Scratch files stay in the session scratchpad.

## Findings and next steps (by expected value)

1. **Gate 5, second corpus.**
   - Add `luna(low)` (and every tier `default_downshift` can propose) to `LIVE_PRICE`, measured live on `:18443`, so the
     budget projection covers every move.
   - Then re-run the graphrag pareto. `holdout_fresh` is still clean.
   - The open question is the teacher's tail: a recorded teacher run with extra planner calls sets the bar. Consider
     recording the teacher twice and taking the median per sample.
2. **Gate 1** is the only failing gate. Quality is +1.2 pp pooled (Yellow). An honest Green needs either about 10× the
   paired samples or a real quality edge. The fitted generic t2 workflow (0.857 at n=63) is below Baseline A (about 0.95),
   so fitting alone will not close Gate 1 on t2.
3. **Determinism audit:** why the W8 teacher recording of `med_all_1377` has about 3 more planner calls than its W9 replay
   (engine runtime; outside optim scope).
