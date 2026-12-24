# orch-engine — Wave 27 Brief (Gate 2 Zero-Range-Leak Fix + Bare-String `from_intent` Fix + Studio Gate 4 Baseline C Wiring)

**Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-engine` (`feature/workflows-engine`, fast-forwarded to merged Optim Wave 8 trunk).
**Owned paths:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`, `.conductor/foundry-workflows/11-UTHEREAL-SRC-INTEGRATION-SPEC.md`.
**Hard limits:** Engine LOC **`<= 8,150`** (`8,138` now), `import operad <= 5 ms` cumulative, `0` new deps, `0` backwards-compat shims.

---

## Why Wave 27 Exists

Optim Wave 8 merged cleanly (`584/584` tests green, Studio `errors == []`, **Gates 3, 4, and 5 ALL `PASS`!**). Wave 8 surfaced **3 exact, surgical engine/Studio fixes** that take us to **Gate 2 `100% PASS` (11/11)** and **Gate 4 complete (both Day-0 AND Baseline C green in Studio)**:

---

## Track A — Epistemically Sound Bound-Range Normalization in `VerifiedSynthesizer` (Closes Gate 2 to 100% PASS!)

In Wave 8 Track B, Engine Wave 25's range-marker `DraftAuditor` fix eliminated `qst_0376` (`enterpriserag v2 holdout_fresh` hit **`1.000`** `80/80`!), leaving ONLY 2/100 samples on `enterpriserag generic val100` (`qst_0275` `[C33–C36, C27]` and `qst_0351` `[C51, C56–C58]`). Why did they survive? Draft 1 had no citations, repair 1 emitted range markers, `DraftAuditor` flagged them, and `max_iter=2` exited with the flagged draft.

**First-principles fix (`operad/platform/sidecar.py` + `operad/agents/patterns.py`):**
- Add a tiny deterministic helper (e.g. `expand_bound_markers(text, known)`) that expands compound bracketed citation markers outside inline code spans (e.g., `[C33–C36, C27]` → `[C33] [C34] [C35] [C36] [C27]`, `[C1; C2]` → `[C1] [C2]`, `[C1, C2]` → `[C1] [C2]`) **ONLY WHEN EVERY SINGLE EXPANDED ALIAS EXISTS IN `known` (the bound `sidecar` ledger) AND the range is small & sane (e.g. `1 <= end - start <= 10`, same prefix `C` or `T`)**.
- **Epistemic safety invariant (NON-NEGOTIABLE):** If ANY alias inside a range or list is NOT bound in `known` (or range is inverted / `> 10` items), **DO NOT expand that marker** — leave it untouched so `DraftAuditor` flags it as an ungrounded/unknown citation and `CitationGroundingLoss` vetoes it! Never fabricate a single citation!
- Apply this deterministic `$0` normalization inside `VerifiedSynthesizer` (before `DraftAuditor` runs on each draft / before finalizing) so:
  - Bound ranges/lists like `[C33–C36, C27]` are normalized to `[C33] [C34] [C35] [C36] [C27]` at **`$0` and `0 ms`** without burning a repair turn AND without ever leaking past `max_iter=2`!
  - Ungrounded ranges like `[C1-C99]` (where `C99` is unbound) remain flagged by `DraftAuditor` and trigger the repair loop / veto as before!
- **Tests (`tests/engine/test_sidecar.py`, `tests/engine/test_patterns.py`):**
  1. Bound range `[C33–C36, C27]` and `[C51, C56–C58]` normalize to individual tags `[C33] [C34] [C35] [C36] [C27]` and `[C51] [C56] [C57] [C58]` with **0 issues** and **0 extra LLM repair calls**.
  2. Unbound range `[C1-C4]` when `C3` is missing from `known` is **NOT** expanded and IS flagged by `DraftAuditor`.
  3. Inline code span `` `[C1-C3]` `` is untouched.
  4. Reversed range `[C5-C2]` or huge range `[C1-C50]` is **NOT** expanded and IS flagged.
  5. Do NOT change spec digests of existing workflows (`VerifiedSynthesizer` node prompts/rules stay identical!).

## Track B — Fix `from_intent(knowledge="str")` Footgun + Studio Gate 4 Baseline C Wiring

1. **`Workflow.from_intent(knowledge=...)` bare-`str` handling (`operad/ir/intent.py`):**
   - Wave 8 Track E found that calling `Workflow.from_intent(goal, knowledge="t2-ragbench")` iterates over the `str` into 11 single-character fake database names!
   - Normalize `knowledge` cleanly: if `isinstance(knowledge, str)`, wrap `(knowledge,)` (or `()` if empty/whitespace); keep sequence handling for `list`/`tuple`/etc. Add a focused test in `tests/engine/test_intent.py`.
2. **Studio Gate 4 `vs blind rewrite (baseline_c)` row (`apps/dashboard/operad_dashboard/scorecards.py`):**
   - Wave 8 Track A proved Baseline C blind prompt rewrite on `t2-ragbench` generic `holdout66` (`0.197` vs seed `0.379` vs frozen W7 fit `0.864` → **`fit - blind = +66.7 pp [+53.0, +78.8]`, Green**), stored in `benchmarks/foundry_workflows/results/w8_baseline_c_blind.t2-ragbench.holdout.json` (and its `.traces.json` sidecar).
   - Inspect `w8_baseline_c_blind.t2-ragbench.holdout.json` (and check whether `scores` / `vs_baseline` / `vs_w7_fit` is on the JSON or sidecar). Wire `scorecards.py` so when a `baseline_c_blind.<suite>.<split>.json` arm exists alongside a Gate 4 locked holdout fit arm for that suite/split, Studio computes (or reads) the paired bootstrap `fit vs blind_rewrite` (reusing `operad.eval.stats.paired_bootstrap` on their per-sample `scores`, or reading the recorded bootstrap if present) and displays:
     `t2-ragbench holdout fit vs blind rewrite (baseline_c): +66.7 pp [+53.0 pp, +78.8 pp] Green` → **`ok: True` (`PASS`)**!
   - Add a focused test in `apps/dashboard/tests/test_studio.py`.

## Track C — Real Merged Wave 8 Studio Headless Chrome Check + Docs

- Verify `scorecards.benchmarks(Path("benchmarks/foundry_workflows"))` on the REAL merged Wave 8 trunk:
  - **`errors == []`**
  - Gate 3 **`pass`**, Gate 4 **`pass`** (with BOTH `t2-ragbench holdout fit vs Day-0 seed` `+48.5 pp Green` AND `t2-ragbench holdout fit vs blind rewrite (baseline_c)` `+66.7 pp Green` passing!), Gate 5 **`pass`**.
  - Headless Chrome across all 6 Studio routes (`/`, `/workflows`, `/runs`, `/fit`, `/benchmarks`, `/cassettes`): **0 console/page/DOM errors**.
- Update `operad/README.md` & `apps/dashboard/README.md` (ASD-STE100) for bound-range normalization, bare-string `knowledge`, and Gate 4 `baseline_c_blind` pairing.

## Exit Gate

1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` + `import operad` cumulative **`<= 5 ms`**.
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` AND `uv run --no-sync pytest apps/uthereal/tests -q` — 100% green.
3. `ruff check --select F` = `0` findings on owned paths.
4. `pnpm typecheck && pnpm lint && pnpm build` clean (if frontend touched).
5. Headless Chrome 6-route verification on real merged Wave 8 trunk (`0` parse/console/page errors).
6. Engine LOC **`<= 8,150`** (`8,138` now — keep net delta tight!), clean `git status`, throwaway files removed by literal path.
7. Write report to `.conductor/foundry-workflows/reports/orch-engine-wave27.md` and commit all changes on `feature/workflows-engine`.
