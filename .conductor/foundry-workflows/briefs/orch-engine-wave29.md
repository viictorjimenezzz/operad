# orch-engine — Wave 29 Brief (Determinism Audit `med_all_1377` + Real Merged Wave 9 4/5-Gates-PASS Headless Chrome Verification)

**Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-engine` (`feature/workflows-engine`, fast-forwarded to merged Optim Wave 9 trunk).
**Owned paths:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`, `.conductor/foundry-workflows/11-UTHEREAL-SRC-INTEGRATION-SPEC.md`.
**Hard limits:** Engine LOC **`<= 8,150`** (`8,145` now), `import operad <= 5 ms` cumulative, `0` new deps, `0` backwards-compat shims.

---

## Why Wave 29 Exists

Optim Wave 9 merged cleanly (**619/619 repo tests green**, Studio `errors == []`, and **4 OF 5 VISION GATES ARE NOW `PASS`**: Gate 2 `PASS 11/11`, Gate 3 `PASS`, Gate 4 `PASS` true `n=63` `+50.8/+69.8 pp` Green, Gate 5 `PASS`!).

Wave 9 surfaced one focused engine forensic question (`med_all_1377` replay/recording latency drift) plus we want fresh headless Chrome DOM verification of the **4/5 Vision Gates `PASS`** Studio build.

---

## Track A — Determinism Forensics (`med_all_1377` W8 vs W9 Recording)

Optim Wave 9 observed:
> The teacher's val sample `med_all_1377` replays at 3,817 ms and 4,725 µ$ in W9 (identical across 3 runs). In W8 it was 5,531 ms with ~1,556 µ$ more (~3 extra planner calls in the W8 recording) for the identical answer.

Investigate read-only in `benchmarks/foundry_workflows/results/w8_pareto_teacher.graphrag-medical.val.traces.json` vs `w9_pareto_teacher.graphrag-medical.val.traces.json` (and `operad/runtime/effects.py`, `operad/agents/retrieval.py`, `operad/core/operators.py`):
1. Determine definitively WHY `med_all_1377` had different recorded planner/LLM calls in W8 vs W9:
   - Was it simply **two separate live LLM captures** (different non-deterministic live LLM output or `QueryPlanner` fan-out / retry on W8's live capture vs W9's live capture, where each individual cassette replays 100% deterministically across repeated runs)?
   - OR is there an actual **engine/cassette non-determinism bug** (e.g., `Parallel`/`Map` task ordering, `set` iteration in prompt rendering, or cassette effect-key instability)?
2. If you find a real engine non-determinism bug, fix it cleanly with a regression test (keeping Engine `<= 8,150 LOC` and spec digests unchanged).
3. If it is purely two separate live LLM captures (and cassette replay is 100% deterministic), document the exact trace-frame comparison clearly in `.conductor/foundry-workflows/reports/orch-engine-wave29.md` — **do NOT make speculative engine churn!**

## Track B — Real Merged Wave 9 Studio Headless Chrome Verification (4/5 Gates `PASS`!)

1. Run live `operad studio` + headless Chrome across all 6 routes (`/`, `/workflows`, `/runs`, `/fit`, `/benchmarks`, `/cassettes`) on the REAL merged Wave 9 `benchmarks/foundry_workflows/` directory:
   - Assert **`errors == []`**
   - Assert **0 console errors, 0 page errors, 0 failed requests**
   - Expand all 5 Vision Gate cards and verify DOM matches `/api/benchmarks` (`0` mismatches):
     - Gate 2 **`PASS`** (`11/11`, `citation grounding rate = 1.0`)
     - Gate 3 **`PASS`**
     - Gate 4 **`PASS`** (`t2-ragbench` true `n=63` `+50.8 pp` vs Day-0 seed Green AND `+69.8 pp` vs blind rewrite Green, `0` vetoes, `0` leaks)
     - Gate 5 **`PASS`**
2. Update `apps/dashboard/README.md` `Live check` row to Wave 9 (current JSON file count, 4/5 Gates `PASS`).

## Exit Gate

1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` + `import operad` cumulative **`<= 5 ms`**.
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` AND `uv run --no-sync pytest apps/uthereal/tests -q` — 100% green.
3. `ruff check --select F` = `0` findings on owned paths.
4. Headless Chrome 6-route verification clean (`0` errors, 4/5 Gates `PASS` in DOM).
5. Engine LOC **`<= 8,150`**, clean `git status`, throwaway `/tmp` files removed by literal path.
6. Write report to `.conductor/foundry-workflows/reports/orch-engine-wave29.md` and commit all changes on `feature/workflows-engine`.
