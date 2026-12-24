# orch-optim — Wave 11 report (offline)

Branch `feature/workflows-optim`, base trunk `72c938a`. Commit `874dbea`, plus this report. Live spend: **$0**. No calls
went to `:18443` or `:18500`.

## Exit gate

| check | result |
|---|---|
| Imports and `callable(operad.optim.pullback)` | pass |
| `pytest tests/ apps/dashboard/tests` | **608 passed** (608 before) |
| `pytest apps/uthereal/tests` | **13 passed** |
| `ruff --select F` (owned paths) | 0 findings |
| Studio `benchmarks()` | `errors == []`; Gates **2, 3, 4, 5 pass**; Gate 1 fail (unchanged) |
| `operad/{eval,optim,train}` LOC | **3,024** (from 3,165, −141); target ≤ 3,000 **missed by 24** |
| `cassettes/` | **150 MB** (from 227 MB; target < 215) |
| Secret scan, `git status` | clean, clean |
| Temporary scripts | none in the repo; the scratch checkers are deleted |

## Track A: code diet (3,165 → 3,024 LOC)

| file | before | after |
|---|---|---|
| `optim/blamer.py` | 521 | 496 |
| `train/fit.py` | 480 | 451 |
| `train/pareto.py` | 364 | 323 |
| `optim/rewrite.py` | 295 | 284 |
| `train/repair.py` | 277 | 263 |
| `eval/evaluate.py` | 198 | 193 |
| `optim/bootstrap.py` | 173 | 167 |
| `eval/seam.py` | 177 | 176 |
| `optim/backward.py` | 70 | 62 |
| `train/__init__.py` | 23 | 22 |

- **Docstrings.** Module docstrings that repeated the READMEs almost word for word were cut to their contract essentials.
  The contract details now sit on the functions that own them (`at_parity`, `calibrate`, `_ranked`, `Budget`), and each
  module points to its README.
- **DRY.**
  - `pareto` reuses `fit._node`, so the duplicate `_owner` is deleted.
  - One relative-cut helper replaces 4 copies.
  - One `bootstrap.node_views(trace, node)` serves `repair` and `fit`.
  - One `blamer.query_writer` serves `_resolve` and `pullback`.
- **Dead code.** The unused `TraceFrame.tool_calls` Protocol field and stale wave and finding references are gone.
- **Invariants.** Every `__all__` is unchanged. The spec digests of the t2 and enterprise (generic, v2) seeds are
  identical. Test counts are identical.
- **Benchmarks.** No unreferenced definitions. `gate3_blamer.clip()` is a documented no-op after `71a5c7e`; it is kept so
  the W6 A/B stays reproducible.

**Why 3,024 and not ≤ 3,000.** The last 24 lines could come only from three places:
1. Cutting contract docstrings.
2. Formatting tricks (collapsing exploded `__all__` lists and calls), which the brief rules out.
3. Deleting **public API that nothing uses**: `RubricDrafter`, `RubricDraftInput`, `RubricDraft` and `draft_rubric_loss`
   in `optim/losses/judge.py` (about 30 LOC). They are exported, but no code, test or app uses them.

The brief requires an identical public API, so I kept them. **Decision for the Coordinator:** if unused exports may go,
deleting them brings the total to about 2,994.

The diet also rejected four candidates that would not pay off:
- Shared helpers for `_derivable` lookups and the score-then-charge step: each adds as many lines as it saves.
- A single reachability search for `upstream` and `_feeds_cognitive`: they differ subtly.
- A merged gradient-merge for `fit` and `criterion`: different semantics.
- Edits to the agent prompts: they would change cassette keys.

## Track B: cassette hygiene (227 → 150 MB)

- **Deleted by literal path: the aborted dark-wake files.** The 3 W10 `*.aborted1` files and the 3 W8 frames
  `*.aborted1` files. No committed result references them.
- **Deleted by literal path: the W5 cassettes.** 17 files, about 73 MB. Their LLM keys stopped replaying at Engine W16
  (W6 confirmed it), so they are dead. None is a code-default path.
- **Gzipped:** `w4.judge.jsonl`, `w6.ent.judge.jsonl`, `w6.grb.judge.jsonl`.
- **Kept plain:** `judge.jsonl` (`harness`/`fit_runs` default, tested), `w5_gates.judge.jsonl` (`gates.py` default) and
  `w5.gate2_abstention.jsonl` (the `gates.py` abstention phase). `CassetteSession` cannot read `.gz`.
- **Result:** `du -sh cassettes/` = **150M**.

## Track C: ASD-STE100 docs

| README | lines |
|---|---|
| `operad/eval/README.md` | 65 → 59 |
| `operad/optim/README.md` | 92 → 87 |
| `operad/train/README.md` | 103 → 114 (now holds the complete 32-value `LIVE_PRICE` table) |
| `apps/uthereal/README.md` | 56 → 56 |

The total stays at 316 lines (bytes −0.6%). There is no README under `benchmarks/foundry_workflows/`.

**Corrected against the code:**
- **`CompositeCriterion`.** The veto-only rule is the mean of the rated veto scores. All-unrated non-veto criteria give NaN.
- **Exact growth caps.** `rules`: `max(1.2x, x+560)`. `text`: `min(max(2x, 400), max(1.2x, x+280))`.
- **Outage rule.** The verdict names the first failing leaf. `degraded:` notes are never outages.
- **Pareto.**
  - The front holds every non-vetoed move that cuts cost ≥ 0.15 vs the teacher, up to 6 members.
  - With no joint winner, the fit keeps the candidate the search ended on.
  - The ratio is capped at 1, and an unpriced tier projects at the full current cost.
  - Distilled parity is `-max(0.06, 2/n)`.
- **Quality-mode only.** Outage unpairing and the `val_confirm` budget reserve apply in quality mode only.
- **Canary floors.** The train canary floor is `-1/k`; the val canary floor is `-max(0.03, 1/n)`.
- **Signatures.** Missing parameters and defaults were added (`propose(path=)`, `RubricJudgeLoss(name=)`, and the
  `repair`/`blame`/`calibrate` defaults). `steps` is marked as required.
- **uthereal.** `fix` and `verify` take `--rag-base-url` and `--selfserve-root`.

**Verified:** 345 backticked symbols and paths, 0 broken. Every documented signature and default matches
`inspect.signature`.

**Two stale code comments fixed:**
- `apps/uthereal/apps_uthereal/cli.py`: the rule cap is 8 × 280, not 160.
- `operad/train/pareto.py`: the module docstring's fallback wording.
