# orch-optim — Wave 10 report

Branch `feature/workflows-optim`, base trunk `d31a4a8` (Optim W9 + Engine W28). The commits are `27dded8` and `8dd06a4`,
plus this report. Live spend was about **$1.0**:
- LIVE_PRICE probes: $0.009
- graphrag `holdout_fresh` teacher and candidate: $0.81
- aborted Gate 1 window: about $0.15
- the pareto search: $0 (replayed)

## Headline

| Track | Result |
|---|---|
| **A** | `LIVE_PRICE` measured for every model × effort tier. The **pareto search no longer falls into coordinate descent**: non-dominated step acceptance, up to 2 alternatives per moved param, and the final choice is the lowest-cost joint winner. The 2-node unit test fails on the old code and passes now. |
| **B** | The new search **finds the W8 joint winner by itself**: writer luna(none) + planner nano(none) + teacher demos. On the untouched **`holdout_fresh`, evaluated once**: cost **−87.2%**, model p95 **−12.5%**, wall p95 −20.0%, replay **60/60 × 2, $0**. But quality is **−1.2 pp [−5.2, +2.6]**, so CI low misses −1.0 pp. **No second Gate 5 PASS**, recorded honestly. |
| **C** | **Blocked by host sleep.** The lid closed at 05:26 (`AppleClamshellState = Yes`), and dark-wake cycles made same-window wall latency invalid, so the run was killed at 17/60 pairs. No Gate 1 row was emitted. The harness is ready. |
| **D** | READMEs updated. Cassettes 227 MB, all W10 files gzipped. |

Studio `benchmarks()`: **`errors == []`; Gate 1 fail, Gates 2, 3, 4 and 5 pass** (unchanged from W9; Gate 5 passes through
t2). The new graphrag Gate 5 rows are cost ✓, model p95 ✓, replay ✓, quality ✗.

## Track A (`27dded8`)

- **`LIVE_PRICE`, µ$ per probe call.** One identical 67-token structured-output call per tier. It reads back the existing
  entries within noise (20/54/197/404 vs 20/66/189/398); the originals are kept.

  | model | none | low | medium | high | xhigh | max | default |
  |---|---|---|---|---|---|---|---|
  | sol | n/a | 398 | 414 | 894 | 944 | 2414 | 404 |
  | terra | 192 | 189 | 192 | 197 | 357 | 412 | 197 |
  | luna | 20 | 19 | 20 | 31 | 19 | 34 | 20 |
  | nano | 66 | 50 | 54 | 53 | 50 | n/a | 56 |
  | mini | 168 | 168 | 289 | 186 | 411 | n/a | 186 |

  - An unpriced tier projects at the **current candidate's full cost**. This is conservative: the search can stop early,
    but never overspend. It does not raise, so `s1-decision` selectors and custom downshifts still work.
  - A test checks that the table covers every effort of every model, and that every default move lands on a priced tier.
- **Step acceptance.** A move advances if it passes the quality gate, adds no grounding veto, and cuts cost **or** model p95
  vs the current candidate. A slower move must also have train ∪ val model p95 ≤ `MAX_SLOWDOWN` (1.5) × the teacher's.
  `MAX_SLOWDOWN` replaces `MIN_LATENCY_CUT`.
- **Alternatives.** Up to `ALTERNATIVES = 2` untried moves of the moved param are evaluated from the same current
  candidate. The search continues from the best-ranked advance: a joint winner (cost cut ≥ 15% vs the teacher **and**
  faster than the teacher over train ∪ val) at the lowest cost, else the largest cost cut. Every advance stays a candidate
  for `chosen`. A step now costs up to 2 val + 2 train runs.
- **Chosen:** the lowest-cost joint winner; else the last advance. The front's entry filter is the cost cut vs the teacher.
- **Tests.** Each fails on HEAD:
  - The 2-node trap: the joint winner reaches −82% cost and −17.6% p95, and a 1.6× teacher p95 is rejected.
  - An alternative that is cheaper but slower than the teacher vs a joint winner: the search must continue from the joint
    winner.
  - `LIVE_PRICE` completeness.
- **Why branching instead of a hand-ordered move list.** A benchmark-side "nano before luna" order would tune the search to
  a path we already know from val. Branching over the alternatives is the general fix.

## Track B (`8dd06a4`)

**Pre-registration** (written before any val result): go to `holdout_fresh` only if the chosen val candidate has cost cut
≥ 45%, val Δ ≥ −1.0 pp, val model p95 below the teacher's, and train ∪ val model p95 below the teacher's.
- Disclosed: val40 is on its **3rd** graphrag pareto selection (W8, W9, W10).
- Disclosed: `holdout_fresh` had never been evaluated.

**Val moves** (cassettes seeded from W9, so the search replayed at $0; heuristic blamer as in W8/W9). Teacher terra(low):
5,118 µ$, model p95 4,424 ms.

| move | Δ val | cost cut vs teacher | model p95 vs teacher (train ∪ val) | outcome |
|---|---|---|---|---|
| writer → luna(none) | +0.9 pp | −80.2% | +1.9% | advanced (within 1.5×) |
| writer → nano(none) | −4.5 pp | −68.5% | +128% | rejected |
| planner → luna(none) | +4.0 pp | −89.0% | +5.8% | advanced; not continued (not a joint winner) |
| planner → nano(none) | +0.8 pp | −87.3% | **−13.3%** | joint winner → **chosen** |

- **Chosen candidate.** Spec digest `c96c6aca…`, byte-identical to W8's candidate.
- **On val:** +0.8 pp [−3.9, +6.0], cost −86.9%, model p95 3,985 vs 4,424 ms. All 4 criteria pass, so the holdout ran
  **once**.
- **`holdout_fresh` (60):**

  | | teacher | candidate |
  |---|---|---|
  | mean | 0.522 | 0.510 |
  | cost | 5,722 µ$ | 734 µ$ |

  - Quality: −1.2 pp [−5.2, +2.6], Yellow.
  - Cost −87.2%; model p95 −12.5% (p50 −14.6%); wall p95 −20.0%.
  - Grounding 1.0 for both arms; 0 vetoes, 0 errors, 0 outage envelopes.
  - Replay at PYTHONHASHSEED 4242 and 7: 60/60, identical scorecards, 0 misses, $0.

  **3 of 4 Gate 5 checks pass; quality misses by 0.2 pp of CI low.** This is recorded once and not re-run.

## Track C: not completed

- **Prepared** (`8dd06a4`, `gates.py`):
  - `meta` now takes a `META` list of (suite, split, prefix) instead of hard-coded W6 rows. Re-running it on the W6 rows
    reproduces W7's pooled numbers exactly.
  - A `STUDENT` arm variant: the pareto chosen values, digest-checked, plus grace 5.0.
  - `gates.VOTES` and `baseline_a.JUDGE_VOTES` give both arms the same k.
- **Why no row was emitted.** 17 of 60 interleaved pairs were done when the lid closed. `caffeinate -i` does not stop
  clamshell sleep. In dark-wake cycles (about 1 minute in 16) wall latency was inflated: Baseline A took 64 s on
  `med_all_1681`. A same-window latency comparison was no longer valid, so no Gate 1 row was emitted. The partial
  cassettes are kept as `w10_*.aborted1.jsonl.gz`.
- **Expectation.** The student scored 0.510 on `holdout_fresh`, and Baseline A scored 0.551 on graphrag val in W6. So the
  quality row would most likely be Yellow or Red; cost and latency would likely pass.
- **To finish:** with the lid open (or on AC power with an external display), run the scratch driver `gate1_w10.py live`,
  then `rerun` for any outage samples, then `gates.py meta`. A re-run is an evaluation-only second look at `holdout_fresh`
  for an already-recorded candidate; no selection follows.

## Hygiene and exit gate

- The imports check passes.
- `tests/` + `apps/dashboard/tests`: **608 passed**. `apps/uthereal/tests`: **13 passed**.
- `ruff --select F`: 0 findings.
- Studio `errors == []`; Gates 2, 3, 4 and 5 **pass**.
- Cassettes 227 MB (< 350), all W10 files gzipped.
- The secret scan over `d31a4a8..HEAD` is clean, and the tree is clean.
- The temporary drivers are in the session scratchpad only.

## Findings and next steps

1. **Gate 5 on graphrag is noise-limited.** The quality CI half-width is about ±3.9 pp at n=60 with a k=3 judge. A CI low of
   −1 pp therefore needs the student to be about +3 pp better than the teacher. On val40 the student was +0.8 pp, and on
   `holdout_fresh` it was −1.2 pp.
   - Honest options: a larger fresh holdout (the pool has about 1,400 questions; n=200 halves the half-width), or accept t2
     as the single Gate 5 corpus.
   - Do not re-test the same candidate on `holdout_fresh`.
2. **The multi-node search fix is general.** It removes a real local-optimum failure in `fit(mode="pareto")` for any
   workflow with more than one LLM leaf.
3. **Long live runs need a host that cannot sleep:** lid open, or `pmset` clamshell settings on AC. `caffeinate -i` alone
   is not enough.
