# Wave 4 Brief — `orch-optim` (`feature/workflows-optim`)

> **Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-optim` (fast-forwarded to unified trunk `feature/foundry-workflows-trunk` containing `orch-engine` Waves 6–8 + `orch-optim` Wave 3 — **347/347 repo tests passing in 5.15s**!).
> **Model discipline:** Delegate coding, live benchmarking, and adversarial review to `opus-5.5` and `sonnet-5.5 (medium)` sub-agents.
> **Mandates:** Zero backwards compatibility; delete superseded code & leftovers; keep tests lean (invariants only); **never** rebuild unnecessary deps/Rust/Docker; keep disk clean (`uv run --no-sync`). **NEVER** restart the shared `live_bridge`.

---

## Wave 3 Feedback (MASSIVE BREAKTHROUGHS!)
Wave 3 merged cleanly with **0 conflicts** and **347/347 repo tests passing**:
- **`t2-ragbench` v2 seed:** **`100.0%` `verified_acc`** (`1.000` vs A `0.957`, all 3 strata `1.000`!) at **`-55%` cost** (`291` vs `653 µ$`)!
- **`t2-ragbench` Gate 5 locked holdout (`n=66`):** Distilled `gpt-6-luna(low)` + 3 compact teacher demos **BEAT ITS OWN `gpt-6.1-terra` TEACHER (`98.48%` vs `96.97%`, `+1.52 pp`) at `-79.7%` cost (`564` vs `2,782 µ$`)**, plus **66/66 cross-`PYTHONHASHSEED` byte-identical replay**!
- **Gate 3 (`n=59` live traces):** Pooled abstention precision **`96.3%`** (`control_flow 100/100`, `external_service 100/100`, `data_gap 100` P, `no_fault 100` R), top-1 **`86.7%`** (cone `90.0%`), `repair()` `10/14` fixed, `0` collateral, `16/16` pinned intact!
- **Gate 4 (`enterpriserag`):** `wf.fit(mode="quality")` achieved **3 real promotions + 3 compact mined demos**, lifting `val` **`+6.4 pp` GREEN (`0.6923 -> 0.7562`, `p_ge_zero = 0.99`, `7/10` strata at `100%`)**!

Trunk now also gives you **ALL of `orch-engine` Waves 6–8**:
- **E2** (cassette error envelopes -> unlocks **60/60 `100%`** enterprise replay parity!),
- **E6** (`fail_soft=True` on all Knowledge nodes stamping `external_service:` on `frame.error`),
- **E7** (`SearchScreenRead` `source`/`kinds`/`primary_axis`),
- **E9** (live-probed `reasoning_effort` validation — BOTH `gpt-6-luna` AND `gpt-5.4-nano` accept `reasoning_effort="none"` with `HTTP 200`!),
- **E10** (`__main__`-safe tool cassette keys),
- **Hedged hybrid/lexical search (`18s` deadline + `10s` hedge)**, **`rrf_fuse`**, **`Module.stream()`**, and **`WorkflowTrace.to_otel_spans()`**!

---

## Wave 4 Mission — Turn EVERY Single Vision Gate Into an Undeniable GREEN PASS!

### 1. Library Polish (`operad/{optim,train}/`) — Closing L1, L2, Model p95 Latency, & Blamer Regex
1. **Fast Zero-Reasoning Pareto Tiers (`operad/train/pareto.py` — THE Gate 5 p95 Breakthrough!):**
   - Wave 3 proved `gpt-6-luna(low)` is `-80%` cheaper than `terra`, but slower in model latency (`6.1s` vs `4.6s`) because `effort="low"` generates reasoning tokens!
   - Engine Wave 7 live-probed `:18443` and verified **BOTH `gpt-6-luna(reasoning_effort="none")` AND `gpt-5.4-nano(reasoning_effort="none")`** return `HTTP 200` with **zero reasoning tokens (~1.0–1.5s p95 — 3–4× faster than `terra`!!)**.
   - Update `pareto.py`:
     - **L1:** Skip `EFFORT_STEP` on `s1-decision` (`DecisionAgent`/`DecisionBatchScorer`) leaves.
     - **L2:** Rank compression candidates over `train ∪ val` traces so routed/fallback leaves also compress.
     - Add **`gpt-6-luna(none)`** AND **`gpt-5.4-nano(none)`** as compression targets in `default_downshift` / `EFFORT_STEP` (trying `luna(none)` / `nano(none)` + compact Teacher-Trace Distillation!) and score moves on **both cost cut (`>=45%`) AND `model_latency_p95` reduction (`>0%`)**!
2. **Blamer Regex & Top-1 Polish (`operad/optim/blamer.py`):**
   - Apply `orch-engine` Wave 7's 1-line `_EXTERNAL` fix: `r"^external_service:|\b(?:500|502|503|504|429)\b|time[d ]?\s?out|connection"`.
   - In `_cone()`, give `DecisionBatchScorer` a concise `relevant=[...], irrelevant=[...]` summary alongside its `axes` criteria, and pass `outcome.gradient.by_field` / per-fact critique into `BlameInput.critique` so Gate 3 top-1 rises `86.7% -> >=92–95%` and pooled abstention hits `>=90%` on BOTH precision and recall!
3. **Seed Hygiene (`benchmarks/foundry_workflows/workflows/{t2,enterprise}.py`):**
   - Replace custom `SafeSearch`/`SafeTabular` wrappers with engine Wave 7's built-in `fail_soft=True` (DRY!).
   - Clean up the 3 pre-existing seed flags noted in Wave 3 report §5–6: drop literal `"2019"` from `t2` writer rule, drop `"25"` from `enterprise` plan rules (or keep SQL limit in code), keep every seed rule `<= 280` chars, and remove any `sample_id=None` hand-written examples so `LeakageGuard` reports **0 violations even on the raw seed**!

### 2. Seal Gate 5 — BOTH Cost (`>=45%`) AND Model p95 Latency Cut + 100% Replay Parity!
1. **`t2-ragbench` (`n=66` locked holdout):**
   - Run `wf.fit(mode="pareto")` with `luna(none)` / `gpt-5.4-nano(none)` + 3 compact teacher demos!
   - **Target:** `verified_acc >= 0.96–0.985` (`>= -1.0 pp` vs `0.970` teacher), **`>= 75–85%` cost cut**, **`>= 20–50%` `model_latency_p95` cut (`<3.5s` vs `4.6s`)**, `0` vetoes, `66/66` cross-`PYTHONHASHSEED` replay parity!
2. **`enterpriserag` (`n=60` locked holdout) — Extended Disjoint `val60` (`L3`)!**
   - Build a clean, deterministic, strictly disjoint **`val60`** from the 400-Q `enterpriserag` pool (`train70 ∩ val60 ∩ holdout60 == ∅`, verified by `assert_disjoint`!) so judged `fact_score` has `2×` tighter confidence intervals!
   - Run `wf.fit(mode="pareto")` on `val60` -> evaluate ONCE on locked `holdout60`:
     - **Target:** **`>= 55–75%` cost cut** AND **`>= 20–45%` `model_latency_p95` cut** at **`>= -1.0 pp` holdout parity**, PLUS verify **`60 / 60` (`100%`) cross-`PYTHONHASHSEED` replay parity** (verifying engine E2 closed `qst_0195`!)!

### 3. Seal Gate 4 — Statistically Significant GREEN `B=2,000` Lift on LOCKED HOLDOUT!
Run `wf.fit(mode="quality")` on **TWO** high-headroom proving grounds (strictly `train -> val -> locked holdout ONCE`, `0` leaked literals, `0` grounding vetoes):
1. **`enterpriserag` (`train70 -> val60 -> locked holdout60`):**
   - Start from a clean, genuinely minimal `EnterprisePolicyWorkflow` seed (generic 1-line rules, 0 hand-crafted examples) so `TBR-GEPA` + compact demo mining has real room to learn domain-general synthesis, entity disambiguation (`semantic`), and multi-doc coverage (`project_related`) rules from `train70`!
   - Verify **GREEN `B=2,000` paired-bootstrap lift on locked `holdout60`** (`p_ge_zero >= 0.85`, positive CI, `bootstrapped_examples_count >= 2`, `0` leaks, `0` vetoes)!
2. **`frames` Multi-Hop (`IterativeRetrieve` -> `wf.fit(mode="quality")` on `frames` `train -> val -> locked holdout`!):**
   - Add a clean disjoint `frames` split loader (`train=40`, `val=20`, `holdout=40`, verified by `assert_disjoint`!) and scorer wrapper (`frames_scorer.py`, remembering macOS `FRAMES_JUDGE_URL` + `FRAMES_JUDGE_CA=/etc/ssl/cert.pem` from `06-WIRE-AND-SCORERS.md`!).
   - Run `wf.fit(mode="quality")` on stock `IterativeRetrieve("frames", tabular_mode="fallback") >> VerifiedSynthesizer(...)` (currently `0.20–0.40` un-tuned!) tuning `loop.body.auditor.{task,rules}` + `writer.{task,rules,examples}` -> **prove massive GREEN `wf.fit(mode="quality")` lift on locked `frames` holdout (`0.30 -> 0.55–0.75+`)!!**

### 4. Capture `legalbench-rag` Baseline A + `LegalSpanWorkflow` (Gate 1 Closure Across All 3 Flagship Corpora!)
- Run a **fresh, question-shaped probe** on `:18500` `legalbench-rag` (using trunk's new hedged `hybrid`/`lexical` search with `18s` deadline!).
- If it returns 200 cleanly in `<25s`, capture `legalbench-rag` Baseline A (`val24`) + `LegalSpanWorkflow` seed (`val24`) + `wf.fit(mode="quality")` into `record_missing` cassettes! (If Compass's legal index is still timing out at 30s upstream, record the probe result honestly and don't stall the wave on it.)

### 5. ASD-STE100 Documentation Cleanup (`operad/{eval,optim,train}/README.md`)
- Delete stale pre-refactor `operad/optim/DETERMINISM.md` and rewrite `operad/optim/README.md` (currently still references deleted `TextualGradientDescent` & `gradmode`!) plus add crisp, table-first ASD-STE100 `operad/eval/README.md` and `operad/train/README.md`!

---

## Strict File Ownership Boundaries (Wave 4)
- **YOU OWN:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/`.
- **DO NOT TOUCH:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `apps/dashboard/`, `tests/engine/`.

---

## Exit Gate & Report
1. Run `uv run --no-sync pytest tests/optim -q` and `uv run --no-sync pytest apps/uthereal/tests -q`; delete any throwaway scripts.
2. Commit cleanly on `feature/workflows-optim`.
3. Write `.conductor/foundry-workflows/reports/orch-optim-wave4.md` with the complete live **5-Gate Scoreboard** (including `t2`, `enterpriserag`, `frames`, and `legalbench-rag` if unthrottled — highlighting Gate 4 GREEN holdout lifts & Gate 5 dual cost+model-p95 wins + 100% cross-seed replay parity!).
