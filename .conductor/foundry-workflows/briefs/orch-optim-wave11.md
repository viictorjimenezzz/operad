# orch-optim — Wave 11 Brief (Offline Code Diet + Cassette Hygiene + ASD-STE100 Final Docs Polish)

**Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-optim` (`feature/workflows-optim`, fast-forwarded to merged Optim Wave 10 trunk `de296bb`).
**Owned paths:** `operad/{eval,optim,train}/`, `benchmarks/`, `tests/optim/`, `apps/uthereal/`.
**Infra rules:** 100% offline wave (zero live `:18443`/`:18500` calls needed while laptop lid is closed!). Always use `uv run --no-sync`, keep `benchmarks/foundry_workflows/cassettes/` `< 220 MB`, run `tests/` and `apps/uthereal/tests` separately.

---

## Why Wave 11 Exists

With **4 of 5 Vision Gates `PASS`** (`621/621` repo tests green, Studio `errors == []`) and the host lid currently closed overnight (`AppleClamshellState = Yes`), Wave 11 executes a **100% offline, high-craft polish pass** directly honoring the `/goal` engineering standards (DRYness, first-principles simplicity, zero leftovers, tight disk usage, and ASD-STE100 docs).

---

## Track A — First-Principles DRY Code Diet on `operad/{eval,optim,train}/` (`3,165 → <= 3,000 LOC`)

Audit `operad/eval/` (`557 LOC`), `operad/optim/` (`1,462 LOC`), and `operad/train/` (`1,146 LOC`) for genuine structural simplifications:
- Factor out repeated helper logic cleanly (without creating speculative abstractions or ugly formatting hacks!).
- Remove any dead helper functions, unused branches, or stale comments left behind by Waves 1–10 iterations.
- Target **`<= 3,000 LOC`** across `operad/{eval,optim,train}/` (saving `>= 165` genuine LOC while keeping code MORE readable, MORE DRY, and 100% identical in public API and behavior!).
- Also check `benchmarks/foundry_workflows/` for any unused functions, dead code, or stale wave comments.
- Do NOT break any public APIs, exports, spec digests, or any existing tests (`621/621` must stay 100% green!).

## Track B — Cassette & Repo Hygiene

1. Delete the aborted Wave 10 dark-wake cassette files (`w10_*.aborted1.jsonl.gz`) in `benchmarks/foundry_workflows/cassettes/` by explicit literal path (they are never referenced by any committed result).
2. Gzip any remaining plain `.jsonl` cassettes or judge memos in `benchmarks/foundry_workflows/cassettes/` by literal path (if safe and transparent to readers; verify all offline tests/replays stay green!).
3. Report exact final `du -sh benchmarks/foundry_workflows/cassettes/` (target **`< 215 MB`**).

## Track C — Final ASD-STE100 Documentation Polish

Audit and polish EVERY documentation file under your owned paths:
- `operad/eval/README.md`
- `operad/optim/README.md`
- `operad/train/README.md`
- Any README under `benchmarks/foundry_workflows/` or `apps/uthereal/` (if present).

Verify:
- Strict **ASD-STE100** technical English (short active-voice sentences `<= 30` words, information-dense tables, zero fluff).
- 100% accuracy against the current Wave 10/11 code (`CompositeCriterion` NaN handling, `degraded:` straggler rule, `rules` `+max(20%, 560)` growth cap, complete `LIVE_PRICE` table, multi-node non-dominated `pareto` search, strict `supported()` promotion & split-val abstention).
- Zero broken file/symbol/import references.

## Exit Gate

1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` passes.
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` AND `uv run --no-sync pytest apps/uthereal/tests -q` — 100% green.
3. `ruff check --select F` = `0` findings on owned paths.
4. `scorecards.benchmarks(Path("benchmarks/foundry_workflows"))` reports **`errors == []`** and **Gates 2, 3, 4, 5 ALL `PASS`**.
5. `operad/{eval,optim,train}/` LOC **`<= 3,000`**; `benchmarks/foundry_workflows/cassettes/` `< 220 MB`.
6. Secret scan clean, `git status` clean, zero temporary scripts left behind.
7. Write concise ASD-STE100 report to `.conductor/foundry-workflows/reports/orch-optim-wave11.md` and commit on `feature/workflows-optim`.
