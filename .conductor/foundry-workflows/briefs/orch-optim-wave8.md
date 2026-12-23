# orch-optim — Wave 8 Brief (100% Gate 2 PASS + Dual-Corpus Gate 4/5 Mastery + Full Vision End-to-End Proof)

**Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-optim` (`feature/workflows-optim`, fast-forwarded to merged Engine Wave 25 + Optim Wave 7 trunk).
**Owned paths:** `operad/{eval,optim,train}/`, `benchmarks/`, `tests/optim/`, `apps/uthereal/`.
**Infra rules:** Always use `uv run --no-sync`, wrap long live runs with `caffeinate -i`, keep `benchmarks/foundry_workflows/cassettes/` `< 350 MB` (gzip new cassettes by literal path), NEVER restart shared `live_bridge` (`:18443`/`:18500`), run `tests/` and `apps/uthereal/tests` in separate pytest invocations.

---

## Wave 7 Victory Recap & Wave 8 Mission

Wave 7 achieved our **first decisive Gate 4 GREEN on locked holdout** (`t2-ragbench` generic `0.379 → 0.864`, **`+48.5 pp [+34.8, +62.1]`, `p=1.0`**, `0` leaks/vetoes, `66/66 × 2` `$0` replay parity) AND proved **0 false promotions / 0 RED regressions** on both negative controls (`graphrag-medical`, `enterpriserag` generic).

Engine Wave 25 is now merged onto trunk (fixing compound/range citation markers `[C38-C40]` in `DraftAuditor` and switching trimmed fan-out notes to `degraded: trimmed stragglers: N`).

In **Wave 8**, we close **EVERY remaining Vision Gate gap** and push to **multi-corpus perfection**:

---

## Track A — Engine Wave 25 Seam Alignment + Wave 7 Optimizer Refinements

1. **Engine Wave 25 `degraded:` straggler seam (required!):**
   - `benchmarks/foundry_workflows/gates.py:182`: update `_TRIM = "degraded: trimmed stragglers: "` (else `_trims()` silently counts 0 trimmed stragglers!).
   - `operad/optim/blamer.py:91`: update `_TRIMMED = "degraded:"` (so trimmed counts like 503 can never trip external-error heuristics), update `tests/optim/test_blamer.py:272`, and update `operad/optim/README.md:79`.
2. **Rules growth cap tuning for empty/short-rules seeds (`operad/optim/rewrite.py` / `operad/train/fit.py`):**
   - Wave 7 showed `max(20%, 280 chars)` blocked 14 compact 1–2 rule edits on empty-rules seeds (at 281–774 chars).
   - Change the text-item growth allowance for `rules` edits to **`+max(20%, 560)` chars** (2 concise rules × 280 chars) while keeping the strict **answer-length inflation guard (`<= 1.20×`)**, **`cluster_fix_rate >= 0.5`**, and **strict `supported()` (`p_ge_zero >= 0.90 and ci_low > 0`)** as the true anti-bloat/anti-noise gates! Add a focused test in `tests/optim/test_rewrite.py` or `test_train.py`.
3. **Optional Baseline C comparison on `t2-ragbench` generic `holdout66` (`$0.30`):**
   - Studio Gate 4 currently shows `t2-ragbench holdout fit vs blind rewrite (baseline_c): no holdout run`.
   - Run a single blind-rewriter (Baseline C) arm on `t2-ragbench` generic (`train -> val -> holdout66`, reusing W7's retrieval cassette!) and record `fit vs blind_rewrite` in `w8_holdout_gate4.t2-ragbench.json` (or confirm whether `w7_holdout_gate4` stays or is superseded cleanly by a `w8_` comparison that ALSO beats Baseline C!).
   - *Guardrail:* Do NOT re-fit `t2` generic on holdout66 (that would spend holdout twice for selection). Simply compare the **already-frozen Wave 7 fitted `t2` workflow** against a 1-shot blind-rewriter Baseline C arm on `holdout66`!

## Track B — Turn Gate 2 Into 100% UNDISPUTED PASS (Engine W25 Range-Marker Verification)

Right now Gate 2 has **10/11 checks passing** and fails ONLY because of the pre-W25 range-marker vetoes (`[C38-C40]`):
- `w6_seed_v2.enterpriserag.holdout_fresh.json` (`0.9875`, 1/80 range marker on `qst_0376`)
- `w7_fit_quality_best.enterpriserag.val100.json` (`0.97`, 3/100 range markers)

With Engine Wave 25's `DraftAuditor` range-marker repair loop now merged on trunk:
1. Re-run `enterpriserag v2` seed on `holdout_fresh` (`n=80`, `w8_seed_v2.enterpriserag.holdout_fresh.json`, reusing W6's retrieval recordings / live LLM synthesis so cost is minimal and retrieval is apples-to-apples; also emit updated `evidence/w8_gate1_seed_vs_a.enterpriserag.holdout_fresh.json` comparing against W6 Baseline A if fair, OR keep Gate 1 untouched and just save the `w8_seed_v2` arm + check grounding!).
2. Re-run `enterpriserag generic` seed on `val100` (`w8_seed_generic.enterpriserag.val100.json`, reusing W6's frozen retrieval).
3. **Success criterion:** BOTH arms hit **`citation_grounding_rate = 1.000` (`0` vetoes, `0` fabricated or range markers)** — confirming Engine Wave 25's repair loop eliminated `qst_0376`'s `[C38-C40]` and all 3 `val100` range markers! **Gate 2 flips to 100% PASS (`11/11`) in Studio!**

## Track C — Clean `frames` Wave 8 Supersession (Clears Stale W5 Red Rows in Gate 1 & Gate 4!)

Today Studio shows two stale **Wave 5** failures on `frames`:
1. **Gate 1:** `w5_gate1_seed_vs_a.frames.val.json` (`3 seed errors`, Red `-20 pp`) — run before Engine W22/W23's `8` knowledge slots, `fail_soft=True`, and `straggler_grace_s=5.0`!
   - Run a clean fair interleaved same-window `frames val` (`n=20`) comparison (`w8_seed_stock` vs `w8_day0_monolithic`) on the Engine W25 stack and emit `evidence/w8_gate1_seed_vs_a.frames.val.json`. Verify **`0` seed errors**!
2. **Gate 4:** `w5_holdout_gate4.frames.json` (`-12.5 pp Red` from the old pre-W7 optimizer!).
   - Run `fit(mode="quality")` on `frames` using the **Wave 7/8 strict optimizer** (`val` + strict `supported()` + negative-control discipline, budget `<= $1.50`).
   - **If `val` is NOT Green:** `fit()` cleanly ends on the seed (`diffs=[]`, `0` false promotions, `holdout40` untouched), superseding the stale W5 Red row in Studio — **turning Gate 4 = 100% PASS in Studio!**
   - **If `val` IS decisively Green (`p >= 0.90 and ci_low > 0`):** run locked `holdout40` ONCE to test for a **2nd Gate 4 GREEN holdout win**! (Zero gaming — strictly follow the pre-registered val-Green gate!)

## Track D — Gate 5 SECOND CORPUS PASS (`graphrag-medical` OR `enterpriserag` `holdout60`)

Today Gate 5 passes on `t2-ragbench` (`-77.1%` cost, `-16.1%` model p95, `+1.5 pp`, `66/66 × 2` replay parity), while `enterpriserag` still shows stale `w3_holdout_gate5.enterpriserag.json` (`+0.0%` cost because W3 picked the teacher).
- Run `fit(mode="pareto")` with **zero-reasoning fast tiers (`gpt-6-luna(none)` / `gpt-5.4-nano(none)`) + teacher-trace distillation** on **`enterpriserag` (`val -> holdout60`, NOT `holdout_fresh`)** — OR **`graphrag-medical` (`val40 -> holdout60`, `k=3` judge)** if `enterpriserag` already uses `luna` and has less tier-down compression margin!
  - Pick whichever corpus has a frontier/medium teacher (`gpt-6.1-terra(low)` or `gpt-6.1-sol(low)`) where distilling down to `gpt-6-luna(none)` / `gpt-5.4-nano(none)` + compact teacher demos can achieve **`>= 45%` cost cut + model p95 cut + `CI low >= -1.0 pp` parity + `60/60 × 2` cross-`PYTHONHASHSEED` (`4242` & `7`) `$0` replay parity**!
  - Note: if you supersede `enterpriserag` `w3_holdout_gate5`, Studio Gate 5 will show **2/2 PASSING CORPORA**!

## Track E — Full Vision End-to-End Live Journey Proof (`from_intent → evaluate → fit → save → operad check → WorkflowClient → $0 replay`)

Run a clean live E2E verification script (and delete the temporary script by literal path after recording its concise JSON summary in `benchmarks/foundry_workflows/evidence/w8_vision_e2e_journey.json` — wait: put it in the report or `SKIP` pattern so Studio has `0` parse errors! Better yet: report the exact verified metrics & commands in `.conductor/foundry-workflows/reports/orch-optim-wave8.md` without adding an unrecognized file to `evidence/`!):
1. Compile a workflow from natural language via `Workflow.from_intent(...)` on a live corpus (`t2-ragbench`).
2. Run `wf.evaluate()` → `wf.fit(mode="quality")` (small 2-step smoke or frozen-cassette verify) → `wf.save(bundle_dir)`.
3. Validate `bundle_dir` with `operad check bundle_dir` (exit 0).
4. Serve via `operad studio --service-only` + invoke via typed async `WorkflowClient` (`import_bundle`, `invoke`, `export_otlp`).
5. Replay the saved cassette at `$0` with byte-identical output & `0` grounding vetoes.

---

## Exit Gate

1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` passes.
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` AND `uv run --no-sync pytest apps/uthereal/tests -q` — 100% green.
3. `ruff check --select F` = `0` findings on `operad/{eval,optim,train}/`, `benchmarks/`, `tests/optim/`, `apps/uthereal/`.
4. `benchmarks/foundry_workflows/cassettes/` `< 350 MB` (gzip new cassettes by literal path).
5. Secret scan clean, `git status` clean, zero temporary scripts left behind.
6. Write concise ASD-STE100 report to `.conductor/foundry-workflows/reports/orch-optim-wave8.md` and commit all changes on `feature/workflows-optim`.
