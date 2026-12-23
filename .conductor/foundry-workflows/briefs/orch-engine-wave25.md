# Brief — `orch-engine` Wave 25 (Gate 2 Range-Marker `DraftAuditor` Fix, Structured `degraded: trimmed` Notes, & Real Merged Wave 6 Studio Verification)

**Base:** trunk `feature/foundry-workflows-trunk` (Engine Wave 24 + Optim Wave 6 BOTH merged cleanly — zero conflicts!). Fast-forward `feature/workflows-engine` from trunk before starting.

## Ownership Boundary (Strict — Zero Merge Conflicts)
- **You own:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`.
- **Do NOT touch:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/` (owned by `orch-optim` Wave 7).

## Discipline & Resource Rules
- Keep Engine LOC **`<= 8,150`** (no line-packing!) and `import operad` **`<= 5 ms` cumulative** (`fastapi` and `httpx` NOT loaded by `import operad`).
- Keep code DRY, first-principles, zero backwards-compatibility shims, zero legacy leftovers.
- Always use `uv run --no-sync`. Never rebuild deps, Rust, Docker, or `node_modules`.
- Never restart shared `live_bridge` (`:18443` / `:18500`).
- Clean up throwaway scripts by explicit literal file path only (never `rm -rf $VAR/...`).

---

## Track A — Fix Gate 2 Compound/Range Citation Markers in `DraftAuditor` (`operad/agents/patterns.py`)

`orch-optim` Wave 6 caught a real Gate 2 grounding bug on `enterpriserag holdout_fresh` (`qst_0376`): the writer emitted a compound range marker `[C38-C40]`, which `DraftAuditor` missed (it only matched single `[C#]`/`[T#]` tags) and `CitationGroundingLoss` properly vetoed as an unknown citation!
1. Teach `DraftAuditor` (and the shared `_grounding()` check used by `VerifiedSynthesizer` & `ConfidenceCascade`!) to detect and flag **compound/range/list citation markers** outside inline code spans — e.g., `[C38-C40]`, `[C1–C3]`, `[C1, C2]`, `[C1,C2,C3]`, `[T1-T3]`, `[C1; C2]` — emitting a crisp surgical repair issue:
   `"Write each citation as its own bracketed tag (e.g. [C38] [C39]), never ranges or comma/semicolon lists: <offending_markers>."`
2. Add lean offline tests in `tests/engine/test_patterns.py` proving:
   - `[C38-C40]`, `[C1–C3]`, `[C1, C2]`, `[T1-T2]` are flagged by `DraftAuditor` and trigger `VerifiedSynthesizer`'s repair turn cleanly;
   - Code spans like `` `[C1-C3]` `` are still ignored;
   - Valid separate tags `[C38] [C39] [C40]` pass with `0` issues!

---

## Track B — Structured `degraded: trimmed` Frame Notes (`operad/runtime/fanout.py`, Studio `runs.tsx`)

Closes `orch-optim` Wave 6 Engine Request #5:
1. Change `operad/runtime/fanout.py` (`note_trimmed`) from `"external_service: trimmed stragglers: N"` to **`"degraded: trimmed stragglers: N"`** so consumers (Blamer, Studio, OTel) cleanly distinguish intentional `straggler_grace_s` partial trims from genuine upstream `external_service:` 503 outages without fragile substring parsing!
2. Update `operad/utils/errors.py` (`error_code`) / `operad/runtime/trace.py` if needed, update Studio's `degraded` frame pill check (`apps/dashboard/frontend/src/pages/runs.tsx`) to match `degraded:` alongside `external_service:` and `fallback:`, and update affected engine tests (`tests/engine/`). *(Note: check `tests/optim/test_blamer.py` read-only — `blamer.py` already matches `trimmed stragglers`, so switching the prefix from `external_service:` to `degraded:` keeps `tests/optim` 100% green AND cleaner!)*

---

## Track C — Real Merged Wave 6 Studio Verification & Gate 1 Supersession (`apps/dashboard/`)

Trunk now contains ALL of `orch-optim` Wave 6's real files (`evidence/w6_gate2_build_rejection.json` `21/21`, `evidence/w6_gate1_seed_vs_a.{t2-ragbench,enterpriserag,graphrag-medical}.*`, `results/w6_gate3_clip_ab.json`, `results/w6_fit_quality.*`, `results/w6_holdout_gate4.graphrag-medical.json`, `results/w6_replay_parity.*`)!
1. Audit `apps/dashboard/operad_dashboard/scorecards.py` against the **REAL merged trunk** `benchmarks/foundry_workflows/`:
   - Confirm **0 parse errors** across EVERY file (`baselines/`, `results/`, `evidence/`)!
   - **Gate 1 latest-wave-per-suite policy (Wave 6 Finding #4):** When a newer wave `w6_gate1_seed_vs_a.<suite>.<split>.json` exists for a suite (`t2-ragbench`, `enterpriserag`, `graphrag-medical`), keep ONLY the latest wave per `suite` (so stale W5 cold-Compass `val` rows don't clutter Gate 1 alongside W6 fair interleaved rows!), while still supporting an optional `w7_gate1_meta_bootstrap.json` pooled row when Wave 7 produces it!
   - Confirm Studio accurately reflects Wave 6 truth:
     - **Gate 1:** 3/3 fair interleaved W6 suites (`t2`, `enterpriserag`, `graphrag-medical`) beating A on cost, p50, and p95 (quality Yellow).
     - **Gate 2:** `build_rejection 21/21 PASS`, `abstention 22/22 PASS`, `termination 10/10 PASS`, `baseline_c PASS`, and honestly flagging `grounding 0.9875` on `w6_seed_v2.enterpriserag.holdout_fresh` until re-verified with Track A's range-marker fix!
     - **Gate 3:** `w5_gate3_report` (`n=76`, `PASS`) cleanly preserved (not clobbered by `w6_gate3_clip_ab.json`).
     - **Gate 5:** `t2-ragbench` W4 **PASS** (`-77.1%` cost, `-16.1%` model p95, `66/66 × 2` cross-seed replay).
2. Run `pnpm typecheck && pnpm lint && pnpm build` + **headless Chrome across ALL 5 rails** + expandable Gate 1–5 tables on the real merged trunk (`0` console errors, `0` parse errors!).
3. Update `operad/README.md` and `apps/dashboard/README.md` (ASD-STE100) for range-marker auditing, `degraded: trimmed` notes, and latest-wave-per-suite Gate 1 display. Keep Engine LOC **`<= 8,150`**!

---

## Exit Gate
1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` passes (`fastapi` and `httpx` NOT loaded by `import operad`, cumulative `<= 5 ms`).
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` passes (100% green, lean invariant tests only).
3. `ruff check --select F` on all engine/CLI/Studio files = `0` findings.
4. `pnpm typecheck && pnpm lint && pnpm build` clean + headless Chrome 5 rails on REAL merged Wave 6 benchmarks = `0` console errors.
5. `operad openapi` deterministic OpenAPI 3.1.0 JSON clean.
6. Engine LOC `<= 8,150`.
7. Clean `git status`, zero throwaway scripts left behind.
8. Write high-signal completion report to `.conductor/foundry-workflows/reports/orch-engine-wave25.md` and commit cleanly on `feature/workflows-engine`.
