# Brief — `orch-optim` Wave 6 (Close Gate 2 PASS 21/21, High-SNR Gate 4 GREEN on Fresh Untouched Holdouts, & Fair Interleaved Gate 1 Across 3 Healthy Corpora)

**Base:** trunk `feature/foundry-workflows-trunk` (Optim Wave 5 + Engine Waves 16–19 ALL merged cleanly — zero conflicts!). Fast-forward `feature/workflows-optim` from trunk before starting.

**What Just Landed on Trunk from Engine Waves 16–19 for You to Exploit:**
- **Gate 2 cyclic/port-checked `WorkflowSpec` build rejection FIXED (`043e076`, `8c32573`)** — all 21/21 invalid-graph cases now reject with 0 provider calls!
- **Schema-robust `Agent._parse` + tool-aware repair + `HopAuditor` fallback (`1c16a84`, `f4496e0`)** — 0 JSON crashes on `frames`!
- **Message-boundary KV-cache (`cd458ac`, `2bd5651`)** — `-69%` to `-88.5%` live patch cost (`93–98.4%` cached tokens) and `-81%` `ReAct` turns 2–3!
- **Studio `evidence/` Gate 1 & Gate 2 scanner (`8f39b0a`)** — computes every Gate 1–5 criterion from raw fields (`apps/dashboard/README.md` documents the exact schema)!
- **Note for `orch-engine` Wave 21:** your Wave 5 §Findings #6 engine requests (public priming helper, `Loop(max_iter=0)` `BuildError`, structured external error classification) will be dispatched to `orch-engine` Wave 21 right after Wave 20 finishes.

## Ownership Boundary (Strict — Zero Merge Conflicts)
- **You own:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/`.
- **Do NOT touch:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `apps/dashboard/`, `tests/engine/` (owned by `orch-engine`).

## Discipline, Disk & Anti-Gaming Rules
- **Disk Hygiene:** keep `benchmarks/foundry_workflows/cassettes/` strictly **`< 350 MB`** (gzip or delete superseded cassettes by explicit literal paths — never `rm -rf $VAR/...`!).
- **Strict Anti-Gaming:** fresh untouched holdouts MUST pass `assert_disjoint` against ALL prior train/val/holdout splits and be evaluated **EXACTLY ONCE** per final candidate! Never tune on holdout!
- Always use `uv run --no-sync`. Never restart shared `live_bridge`.

---

## Track A — Instant Gate 2 PASS (21/21) + High-SNR Optimization Library Upgrades (Wave 5 Findings #1–#3, #5)

1. **Close Gate 2 = 100% PASS Immediately (`benchmarks/foundry_workflows/gates.py`):**
   - Re-run `gates.py build-rejection` against trunk (`043e076`/`8c32573`) → emit `evidence/w6_gate2_build_rejection.json` proving **21/21 rejected with 0 provider calls** (note: `Loop(max_iter=0)` raises `ValueError` at construction — confirm `gates.py` treats construction-time `BuildError`/`ValueError` as rejected before any provider call, matching Studio's raw-field check in `apps/dashboard/operad_dashboard/scorecards.py`!).
   - Verify **Gate 2** now passes ALL 5 criteria (`grounding 100% / 0 vetoes`, `build_rejection 21/21`, `abstention 22/22 + 8/8 answered controls`, `bounded_termination 10/10`, `baseline_c PASS`)!
2. **Implement Wave 5 High-SNR Library Upgrades (Dry, Lean, First-Principles):**
   - **Precision + Recall `TextualGradient` (`benchmarks/foundry_workflows/scorers.py` / `workflows/graphrag_medical.py`):** expose per-statement `TP / FP / FN` counts + concise-vs-verbose signal in `TextualGradient.message` (strictly zero gold text!) so `wf.fit()` optimizes F1 precision AND recall on `graphrag-medical` instead of bloating answer length!
   - **`k=3` Judge Voting (`benchmarks/foundry_workflows/scorers.py` / `fit_runs.py`):** add opt-in `judge_votes: int = 1` (e.g. `judge_votes=3` mean/majority vote across 3 independent judge calls/temperatures) for LLM-judged suites to cut judge variance by `1/sqrt(3)`!
   - **Cross-Stratum Held-Out-Train Canary (`operad/train/fit.py`):** before promoting a rewritten rule on `val`, check that the candidate lifts across `>= 2` distinct train strata (or a held-out-train slice outside the minibatch) so topic-specific train rules are rejected early!
   - **Blamer Output Clip Upgrade (`operad/optim/blamer.py`):** widen node output excerpt around cited spans (`220+220 → 600+600` chars) so gold figures aren't hidden from the Blamer. Verify on a **fresh disjoint perturbation slice (`n >= 24` new cases)** without touching Wave 5's `n=76` set!
   - Check `ruff --select F` across all owned paths = `0` findings.

---

## Track B — Gate 4 DECISIVE GREEN Locked-Holdout Breakthrough (Fresh Untouched Holdouts + Replay-Frozen Retrieval)

Directly execute Wave 5 Finding #1 to kill the `±9 pp` live Compass variance and prove genuine, statistically significant (`ci_low > 0`, **GREEN**) locked-holdout generalization:

1. **Corpus 1 — `graphrag-medical` (100% UNTOUCHED `holdout60`!!):**
   - *(Note: `graphrag-medical` had a temporary 503 window 13:05–13:47 CET; run 1 fresh probe first — if healthy, run now; if temporarily 503, start Corpus 2 first and retry later!)*
   - Freeze retrieval cleanly on `val40` and `holdout60` (so `seed` and `fit` see **identical retrieved evidence** — 100% of the measured delta is pure synthesis/prompt optimization, zero Compass lexical-fallback confound!).
   - Run `wf.fit(mode="quality")` with the new precision+recall `TP/FP/FN` gradient + `k=3` judge votes + cross-stratum canary → evaluate **ONCE** on the **100% untouched locked `holdout60`**!
2. **Corpus 2 — `enterpriserag` (BRAND-NEW Fresh Untouched Splits Drawn from the Untouched Pool!):**
   - Inspect the untouched `enterpriserag` pool (disjoint from all prior W1–W5 `train`/`val`/`val60`/`holdout60` splits, verified by `assert_disjoint`!) and build a clean larger `val` (`val100` or as large as the untouched pool allows) + **100% fresh never-before-evaluated locked `holdout`** (`holdout_fresh`, `n >= 60..80`, stratum-matched!).
   - Freeze retrieval cleanly on `val` and `holdout_fresh` (same retrieved windows for `seed` and `fit`!), enable `k=3` judge votes, start from `minimal` seed (with `straggler_grace_s=5.0` during initial retrieval capture!), run `wf.fit(mode="quality")` with the cross-stratum anti-overfitting gate → evaluate **ONCE** on `holdout_fresh`!
   - Target: **DECISIVE GREEN locked-holdout lift (`ci_low > 0`, `p >= 0.95`)** with `0` leaks, `0` vetoes, and `100%` cross-seed `$0` replay parity!

---

## Track C — Gate 1 Fair Interleaved Apples-to-Apples Closure (3 Healthy Live Corpora) + Optional Dual Gate 5

1. **Fair Interleaved Gate 1 (`seed(straggler_grace_s=5.0)` vs Monolithic Baseline A `gpt-6-luna`, Interleaved in the SAME Live Window!):**
   - In Wave 5, Gate 1 lost wall p50 on 3/4 rows ONLY because seeds ran un-graced during a 23 Dec Compass slowdown while Baseline A ran in an earlier window.
   - Run **interleaved (ABBA) paired live evaluations** comparing our clean seed (with `straggler_grace_s=5.0`, which cut live `enterpriserag` wall p50 by `-57%` in Wave 12!) against monolithic Baseline A (`gpt-6-luna`, `max_tool_rounds=8`) across **3 healthy live corpora**:
     1. **`t2-ragbench`** (`holdout`, `n=66` — interleaved so latency is apples-to-apples!)
     2. **`enterpriserag`** (`holdout_fresh`, `n >= 60` — interleaved with `straggler_grace_s=5.0`!)
     3. **`graphrag-medical`** (`val40` or `holdout60` — `SearchScreenRead`+`VerifiedSynthesizer` vs Baseline A `gpt-6-luna`!)
   - Emit `evidence/w6_gate1_seed_vs_a.<suite>.<split>.json` matching Studio's raw-field contract (`apps/dashboard/README.md`)!
   - *(Keep `legalbench-rag` to 1 single fresh probe max — zero wasted time if still 503.)*
2. **Gate 5 Dual-Corpus Push (After Track B Locks Gate 4 GREEN!):**
   - If budget & time allow cleanly, run `wf.fit(mode="pareto")` with `k=3` judge votes + replay-frozen retrieval on `graphrag-medical` OR `enterpriserag` (`gpt-6.1-terra(low)` → `gpt-6-luna(none)` + compact teacher demos) to try adding a **2nd Gate 5 PASS corpus** alongside `t2-ragbench` (`-77.1%` cost, `-16.1%` model p95, `+1.5 pp`, `66/66 × 2` cross-seed replay)!

---

## Exit Gate
1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` passes.
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` AND `uv run --no-sync pytest apps/uthereal/tests -q` pass 100%.
3. `ruff check --select F` on all owned paths = `0` findings.
4. `benchmarks/foundry_workflows/cassettes/` `< 350 MB` (clean disk hygiene!).
5. Update `operad/{eval,optim,train}/README.md` (ASD-STE100) for any API/behavior changes.
6. Clean `git status`, zero secrets, zero throwaway scripts.
7. Write high-signal completion report to `.conductor/foundry-workflows/reports/orch-optim-wave6.md` and commit cleanly on `feature/workflows-optim`.
