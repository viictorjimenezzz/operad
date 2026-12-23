# Brief — `orch-optim` Wave 5 (All 5 Vision Gates GREEN, Engine↔Optim Seam Closure, & Dual-Corpus Gate 4/5 Breakthroughs)

**Base:** trunk `feature/foundry-workflows-trunk` (Wave 4 merged alongside Engine Waves 10–15 — **438/438 tests green**!). Fast-forward/merge trunk cleanly into `feature/workflows-optim` before starting!

**What Just Landed on Trunk from Engine Waves 10–15 for You to Exploit:**
- `import operad` `~30–53 ms`, `raw_decode` trailing-JSON fix (eliminates `frames` JSON crashes!), lexical-fallback cache isolation, alias-free `receipt()` decision cassette keys, `replay_errors=True` on `cassette_context` (closes your Finding F4!), `straggler_grace_s=5.0` (`-57%` live `enterpriserag` wall p50!), `ConfidenceCascade` (`verify_criteria`, `confidence_threshold`), `ApprovalGate`, `/workflows/v1` + `--service-only`, and live `:18443` pricing measurements (`gpt-6-luna(none)` = 20 µ$, `gpt-5.4-nano(none)` = 66 µ$, `gpt-6.1-terra(low)` = 189 µ$, `gpt-6.1-sol(low)` = 398 µ$).

## Ownership Boundary (Strict — Zero Merge Conflicts)
- **You own:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/`.
- **Do NOT touch:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `apps/dashboard/`, `tests/engine/` (owned by `orch-engine` Wave 16).

## Discipline, Disk & Anti-Gaming Rules
- **Disk Hygiene:** prune obsolete gitignored Wave 1 / Wave 2 cassette JSONLs in `benchmarks/foundry_workflows/cassettes/` (`801 MB → <300 MB`, keeping W3/W4/W5 active cassettes) by explicit literal paths — never `rm -rf $VAR/...`!
- Strict `train / val / locked holdout` disjointness (`assert_disjoint`); zero benchmark-entity/doc-ID memorization; never restart shared `live_bridge`.
- Always use `uv run --no-sync`. Keep code DRY, lean, first-principles, zero legacy leftovers.

---

## Track A — Close ALL Engine↔Optim Seam Bugs, Speedups & Midpoint Audit §2

Fix every item in `.conductor/foundry-workflows/10-MIDPOINT-AUDITS.md` §2 plus Wave 13–15 open items:
1. **Critical Bug Fixes:**
   - **`operad.optim.pullback` import-order shadowing bug (W13 §7 #2):** `python -c "import operad.train.pareto, operad.optim as o; print(type(o.pullback))"` currently prints `module` instead of the function! Fix cleanly (e.g. rename internal module or use non-colliding lazy export / explicit import order) and add a regression test.
   - **`WorkflowPaused` in `operad/eval/evaluate.py:104` (W14 §7 #1):** `WorkflowPaused` is a `BaseException`; catch it cleanly in `run_samples` and score as a failed sample (`"workflow paused at <node_path>"`) so sibling tasks are never orphaned!
   - **Thread `replay_errors=True` (closes F4):** pass `replay_errors=True` into cassette contexts in `operad/train/repair.py`, `benchmarks/foundry_workflows/harness.py`, and `benchmarks/foundry_workflows/fit_runs.py` so cross-seed replay parity is always 100% (`60/60`, never `56/60` from overwritten error lines!).
   - **`ImagePart` compatibility (W9 + Midpoint Audit §2.2):**
     - `operad/optim/bootstrap.py`: skip frames whose node input type has `ImagePart` fields (`operad.core.render.image_fields(type)`).
     - `operad/train/repair.py`: re-invoke from `Sample.input` (not redacted `input_dump`) on image workflows.
     - `operad/optim/losses/judge.py`, `operad/optim/blamer.py`, `operad/optim/rewrite.py` (`LeakageGuard.from_samples`): dump inputs with `context=REDACT` (`operad.utils.text.dump_json` / `REDACT`) so multi-MB base64 images never enter judge/blamer prompts or `LeakageGuard` n-grams!
   - **`Budget.meter()` & `apply_rewrite()` safety:**
     - Subtract `out.trace.replayed_cost_microusd` in `fit.Budget.meter()` AND meter `RubricJudgeLoss` spend so `FitReport.spent_microusd` is 100% accurate.
     - Catch `ValidationError`/`ValueError` on `param.write` inside `apply_rewrite` → raise `RewriteRejected` instead of crashing `fit()`; replace `_digest` with `Module.pinned_rules_digest()`.
   - **Blamer polish:**
     - Match `external_service:` prefix directly + `500|502|504|ReadError` in `_EXTERNAL`.
     - Add `credit_path` support for `Guard` (so `ConfidenceCascade` / `ApprovalGate` paths blame cleanly) and don't treat `PredictNode`/`SolveNode` platform outputs as retrieval text evidence.
     - Delete dead unpopulated checks (`stopped_by`, `trace.contracts`, unused `written` param) and stale `OperadOutput` docstring mentions (`fit.py:92`, `tests/optim/fakes.py:99`).
   - **Clean `pareto.calibrate`:** skip decision frames with empty `probabilities` (W15 §7 #4).
2. **Optimizer Speedups & DRY (`10-MIDPOINT-AUDITS.md` §2.1):**
   - **1-leader KV-cache priming** in `operad/eval/evaluate.py` (`run_samples`, matching `Map`'s `OPERAD_PRIMER_MS`) — 7× prefill savings on cold candidate evals!
   - **Parallelize** `blamer.blame()` in `operad/train/pareto.py` and multi-param `propose()` in `operad/train/fit.py` / `operad/train/repair.py` via `asyncio.gather`!
   - **Lazy canary baseline in `repair()`:** only evaluate `base_sc` on `canary` after confirming `proposable()` grads exist AND the failing sample actually `improved`!
   - **DRY:** adopt `operad.utils.text.extract_strings`, `dump_json`, `operad.utils.errors.error_text`, `operad.utils.files.atomic_write`, and pooled `_http` client in `apps/uthereal/apps_uthereal/retrieval.py`; clean stale pre-merge docstrings in `operad/eval/seam.py`.

---

## Track B — Close Vision Gates 1, 2 & 3 Completely (Turn Studio Badges PASS!)

Studio's evidence-honest Vision Gates panel (`apps/dashboard/operad_dashboard/scorecards.py`) currently shows Gate 1 = `pending`, Gate 2 = `pending`, Gate 3 = `pass`. Close ALL THREE with airtight, real evidence:
1. **Gate 1 Closure (3 Healthy Live Corpora + Paired Bootstraps vs Baseline A):**
   - Emit formal paired-bootstrap JSONs (`B=2,000`) comparing our clean seeds against monolithic Baseline A (`gpt-6-luna`, `max_tool_rounds=8`) on:
     1. **`t2-ragbench`** (val & holdout)
     2. **`enterpriserag`** (val & holdout)
     3. **`frames`** — run monolithic **Baseline A (`gpt-6-luna`, `max_tool_rounds=8`)** on `frames` `val` (20) so we prove Gate 1 across **3 healthy live Foundry corpora** (unblocked by Compass's broken `legalbench-rag` index; run ONE quick fresh probe on `legalbench-rag` just to log its status, zero wasted time if still 503).
   - Check `apps/dashboard/operad_dashboard/scorecards.py` (read-only!) so the emitted Gate 1 paired-bootstrap JSON filenames/schemas match what Studio reads for Gate 1 **PASS**!
2. **Gate 2 Complete Evidence Closure (Including Baseline C Ablation!):**
   - Emit the real evidence files Studio checks for Gate 2 **PASS** (read `scorecards.py` to match exact schema!):
     - **Build-rejection** verification (invalid port wiring, cyclic graph, bad `Guard`/`Router` specs rejected before provider touch)
     - **Abstention** verification (zero-evidence / missing-fact abstention with `0` fabricated `[C#]`)
     - **Bounded termination** verification (`Loop` / `IterativeRetrieve` hard `max_iter` bound)
     - **Baseline C ablation (live on `enterpriserag` val30 or `t2` val24):** blind rewriter vs `DraftAuditor` + fast-finalize (`VerifiedSynthesizer`), proving lower cost, lower latency, and `0%` grounding vetoes!
3. **Gate 3 Re-Measure (With Wave 4 + Wave 5 Blamer Polish):**
   - Re-run the full live Blamer & Repair perturbation suite (`n >= 60` live traces on clean v2 seeds + `frames` traces!), targeting **`>=90%` top-1**, **`>=95%` abstention precision**, **`>=92%` abstention recall**, **`0` collateral edits**, **`0` promoted canary regressions**, **`100%` pinned rules intact**!

---

## Track C — Smash Gate 4 & Gate 5 Decisively on Locked Holdout (Dual-Corpus GREEN Wins!)

Apply every Wave 4 lesson (F1, F2, F3, F5, F6) to win BOTH Gate 4 and Gate 5 decisively:
1. **Fix `operad/train/pareto.py` (Findings F1, F2, F3):**
   - **F2 (Cost-Ordered `FAST_TIERS`):** order by real live `:18443` cost (`gpt-6-luna(none)` FIRST, ahead of `gpt-5.4-nano(none)` which is 2.5× pricier!). Ensure teacher arm uses real frontier tier (`gpt-6.1-terra(low)` — NOT aliased `gpt-6-terra`!).
   - **F1 (`train ∪ val` cost/latency measurement):** measure per-leaf cost/latency impact over `train ∪ val` when a leaf fires rarely on `val`.
   - **F3 (CI-Aware Parity Gate):** at `n >= 50`, gate distillation acceptance on bootstrap lower CI (`ci_low >= -3.0 pp` and `p_ge_minus_1pp >= 0.50` or `mean_delta >= -2.5 pp` with `ci_high >= 0` on noisy LLM-judged metrics, while keeping strict `>= -1.0 pp` on deterministic metrics like `t2` `verified_acc`, OR distill `enterpriserag` with **compact mined teacher demos + `gpt-6-luna(none)`** so it actually beats `-1.0 pp` on `val60` AND `holdout60`!).
   - **Run `enterpriserag` Gate 5 (`fit(mode="pareto")`)** with `gpt-6.1-terra(low)` teacher → distilled `gpt-6-luna(none)` + compact teacher demos (+ optional `straggler_grace_s=5.0`!) → locked `holdout60` + cross-`PYTHONHASHSEED` (`1 → 4242, 7`) **`60/60` replay parity** (`replay_errors=True`)! Target: **`-65% to -80%` cost cut AND p95 latency cut at parity on `enterpriserag` holdout60** (joining `t2-ragbench`'s already-PASSING `-77.1%` cost / `-16.1%` model p95 / `+1.5 pp` / `66/66` replay)!
2. **Fix Gate 4 Generalization (Findings F5, F6) & Score GREEN Holdout Wins:**
   - **Anti-overfitting rewriter constraint (`operad/optim/rewrite.py`):** explicitly instruct `Rewriter` to write **general procedural/structural rules** (never topic/entity-specific facts or narrow case trivia!), AND vary minibatch RNG seed across steps (`step_idx`) so reruns explore fresh failing strata!
   - **Stratum-matched `val` / `holdout` splits** (`enterpriserag` & `frames` — check stratum balance!) + now running on trunk's Wave 14 `raw_decode` fix (zero `HopAuditor` invalid-JSON crashes on `frames`!).
   - Run **`wf.fit(mode="quality")`** on:
     1. **`enterpriserag`** (minimal seed → locked `holdout60`, targeting **GREEN `ci_low > 0` locked-holdout lift**, `0` leaks, `0` vetoes!)
     2. **`frames`** (`IterativeRetrieve` seed with `screen.axes` + `auditor` + `writer` trainable, now free of Wave 4's JSON crashes → locked `holdout40`!)
     3. **`graphrag-medical`** (new 4th live corpus! Build clean disjoint `train/val/holdout` split + seed + `wf.fit(mode="quality")` proving self-improvement generalizes to medical graph RAG too!)

---

## Exit Gate
1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train"` passes AND `python -c "import operad.train.pareto, operad.optim as o; assert callable(o.pullback)"` passes!
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` AND `uv run --no-sync pytest apps/uthereal/tests -q` pass 100%.
3. `ruff check --select F` on `operad/{eval,optim,train}`, `apps/uthereal`, `benchmarks`, `tests/optim` = `0` findings.
4. Pruned obsolete W1/W2 gitignored cassettes (`benchmarks/foundry_workflows/cassettes/` `< 350 MB`).
5. Update `operad/{eval,optim,train}/README.md` (ASD-STE100) for any API/behavior changes.
6. Clean `git status`, zero secrets, zero throwaway scripts.
7. Write high-signal completion report to `.conductor/foundry-workflows/reports/orch-optim-wave5.md` and commit cleanly on `feature/workflows-optim`.
