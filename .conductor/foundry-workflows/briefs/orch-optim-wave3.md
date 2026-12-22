# Wave 3 Brief — `orch-optim` (`feature/workflows-optim`)

> **Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-optim` (fast-forwarded to unified trunk `feature/foundry-workflows-trunk` `12545dc` containing `orch-engine` Waves 3–5 + `orch-optim` Wave 2 + Coordinator fixes **E1, E3, E4** — **301/301 tests passing**!).
> **Model discipline:** Delegate coding, live benchmarking, and adversarial review to `opus-5.5` and `sonnet-5.5 (medium)` sub-agents.
> **Mandates:** Zero backwards compatibility; delete superseded code & leftovers; keep tests lean (invariants only); **never** rebuild unnecessary deps/Rust/Docker; keep disk clean (`uv run --no-sync`). **NEVER** restart the shared `live_bridge`.

---

## Wave 2 Feedback (Massive Progress + Exact Root Causes Found!)
Wave 2 merged with **0 conflicts** and already passed:
- **Gate 3 top-1 `Blamer` (`91.7%`) & `wf.repair()` (`10/12` fixed, `0` collateral, `0` canary regressions, `12/12` pinned intact)!**
- **Gate 5 `enterpriserag` locked holdout cost + quality (`-63.6%` µ$ at `-0.6 pp` parity)!**
- **Gate 5 100% byte-identical cassette replay on BOTH suites (`66/66` t2 + `60/60` enterprise, `$0` live spend)!**
- **Artemis (`apps/uthereal`) refactored to declarative `Module` (`5.6k -> 1.7k LOC`, 13/13 green)!**

Meanwhile, our Coordinator Gate 3/4/5 forensic audit (plus your Wave 2 report) pinpointed the **EXACT 5 bugs** blocking clean passes on **ALL 5 VISION GATES** — AND trunk now gives you:
- **E1** (`sidecar.window()` deterministic token tie-break independent of `PYTHONHASHSEED`),
- **E3** (`TraceFrame.replayed_cost_microusd` & `WorkflowTrace.replayed_cost_microusd`),
- **E4** (`DecisionAgent`/`DecisionBatchScorer` criteria & axes in `frame.input_dump` + `rendered_prompt`),
- **`OPERAD_KNOWLEDGE_CACHE_DIR`** (`40–100s -> <1ms` cross-process pinned-search cache!),
- **`NumericCalcTool`**, **`KnowledgeExpand`**, **`IterativeRetrieve`**, **`HybridTabularRetrieve(tabular_mode="routed"|"fallback")`**, and **`Module.save()` / `Workflow.load()` / `Module.summary()`**!

---

## Wave 3 Mission — Clean, Decisive Passes Across ALL 5 Vision Gates!

### 1. Five Surgical Library Fixes (`operad/{optim,train}/`) — Exact Line-Level Plan

1. **Fix 1 — Compact RAG Demo Distillation (`operad/optim/bootstrap.py`):**
   - **Root cause:** `max_tokens=350` dropped **35/35** `t2` writer traces (`423–2052` tok) and **34/34** `enterprise` writer traces (`876–4990` tok) -> `0` writer demos across ALL Gate 4 & Gate 5 runs!
   - **Fix:** Add a compact cited-evidence projection for RAG writer demos (when a `Demo.input` exceeds `max_tokens`, trim `evidence`/`documents` passages not cited in `Demo.output`, or allow `max_tokens=1600` for writer demos — strictly `train_ids` only!). Verify `t2` and `enterprise` writers jump from `0% -> 100%` demo coverage AND push `Synthesizer` static prefixes past `1,024` tokens (unlocking Azure KV cache!).

2. **Fix 2 — `fit(mode="quality")` Representative Canary, Selection, Rules Cap & Live Budget (`operad/train/fit.py`, `operad/optim/rewrite.py`):**
   - **Root cause (a) `+30.1 pp` canary skew:** `_stratified(val, 8)` sorted `enterpriserag`'s 10 strata alphabetically and sliced `[:8]`, 100% omitting `project_related` (`0.23`) and `semantic` (`0.57`), creating a `0.9375` canary vs `0.6361` `val_rest` that killed 6/8 candidates!
     - **Fix:** Rank strata by **lowest seed score first** (or use `canary_k = max(8, len(strata))` covering every stratum, weighted toward failing strata!) AND use a noise-aware canary floor (e.g., `-max(0.03, 1.0 / len(canary))` instead of rigid `-0.02` on LLM-judged metrics!).
   - **Root cause (b) Champion discarding on small `val` (`n=24..30`):** On `n=24`, even a clean `+1 win / 0 loss` (`+4.17 pp`) yields `p_ge_zero = 0.821 < 0.85` (`Yellow`), and `enterpriserag` Step 6 beat seed (`0.7165 -> 0.7204`) yet was thrown away on return!
     - **Fix:** Promote to `best` inside the training loop whenever `grounding_vetoes(sc) <= grounding_vetoes(best)` AND `sc.mean > best.scorecard.mean` (with `p_ge_zero >= 0.70` or `mean_delta >= 0.005`), while keeping strict `B=2,000` paired bootstrap `Green` verification on the final `val` + locked `holdout` report!
   - **Root cause (c) `RULES_CONSTRAINT` & silent drops:** Raise `RULES_CONSTRAINT` item `max_length` from `160 -> 280` (matching real seed rules so `RewriteAgent` isn't forced into lossy compression!) and emit `rejected:rewrite` events whenever `load()` drops an edit.
   - **Root cause (d) Replayed budget overcount:** Use engine **E3** (`trace.cost_microusd - trace.replayed_cost_microusd`) in `Budget.charge()` so `$0` cassette replays NEVER eat into `max_cost_microusd`!

3. **Fix 3 — Gate 3 Abstention `>=90%` P & R + `100%` Top-1 (`operad/optim/blamer.py`):**
   - **Fix `external_service` (`2/4 -> 4/4`):** Check `ctx.error and _EXTERNAL.search(ctx.error)` **BEFORE** `_stopped(f)`! And in `workflows/enterprise.py` (`SafeSearch` / `SafeTabular`), stamp `current_frame().error = f"{type(e).__name__}: {e}"` when catching `503`/`429`/`timeout` before returning empty results so `Blamer` sees the upstream outage!
   - **Fix `data_gap` (`0/5 -> 4–5/5`, `>=90%` abstention P & R):**
     - In `_evidence_lacks(ctx.input, ctx.expected, platform)`: subtract question words (`_WORD.findall(as_text(ctx.input).lower())`) so only **answer-novel** tokens count (`qst_0030`); do NOT short-circuit to `numbers(gold)` when novel content words exist (`qst_0046` `'5'` bug!); search `all_text(f.output_dump)` (not raw JSON UUIDs/timestamps); on numeric-only QA (`t2`), suppress false positives when the writer actually computed from present operands rather than abstaining!
     - Replace the impossible universal-negative rule in `BlamerAgent.rules[1]` with: *"Return `data_gap` when `evidence_lacks_gold` is true and the retrieval queries/SQL already reasonably targeted the question's entities, topic, and period (do not speculate about hypothetical broader queries unless a query is clearly off-topic or missing key entities/periods)."*
     - Add deterministic guardrail: if `gap` is True and `decision.kind == "node"` blames a platform search node that ran with `top_k >= 8` on a query containing the question's core terms, map to `data_gap`!
   - **Fix `screen` (`0/2 -> 2/2`, `100%` top-1 actionable!):** In `_cone()`, do NOT clip `DecisionBatchScorer`'s `prompt`/criteria at `220` chars (keep up to `800` chars for `prompt` / `axes`), and summarize `DecisionBatchScorer` output as `relevant=[...], irrelevant=[...]` so inverted criteria jump off the page!

4. **Fix 4 — Full Pareto Compression (`-60% to -85%` Cost + `-25% to -45%` Model p95!) (`operad/train/pareto.py`):**
   - **Extend `EFFORT_STEP`:** `{None: "low", "high": "medium", "medium": "low", "low": "none"}` (fixes `enterpriserag` `luna` writer staying at default effort and regressing model p95 `+33.5%` -> turns it into a **`-25% to -45%` model p95 cut**!!).
   - **Stop cache-busting `top_k` moves & rejected leaks:** Remove `top_k` downshift from `default_downshift` (it saved `-3.7%` while busting search cache and exploding p95 `+727%`!), and NEVER add a candidate that fails `MIN_COST_CUT` into `pareto_front` / `chosen`!
   - **Fix `DISTILL_FLOOR` & small-`val` high-savings gate:** Allow high-savings moves (`cost_cut >= 0.40`) on small `val` (`n < 50`) to trigger compact Teacher-Trace Distillation even on a 1-sample flip (`DISTILL_FLOOR = max(0.06, 2.0 / len(val))`), and include `gpt-6-luna(medium)` as an intermediate step before `gpt-6-luna(low)` -> unlocks **`writer: terra -> luna` + `planner: terra -> luna` on `t2-ragbench` (`-80%+` cost cut + `-30%` model p95 cut at `>= 0.0 pp` parity!!)**!
   - **Bound blame penalty in `_ranked()`:** `cost / (1 + blamed / max(1, total_failing))` (capped at `2×`, never dividing the 68% cost writer by `37×`!).

5. **Fix 5 — Benchmark Protocol Hygiene (`benchmarks/foundry_workflows/`):**
   - On `t2-ragbench`, use official **`verified_acc`** as primary optimization & Gate 1/4/5 metric on `export90` (`val` / `holdout`) while continuing to report raw `numerical_accuracy_tol` alongside it (see `.conductor/foundry-workflows/09-WAVE3-FORENSICS.md` §1!). On `t2-ragbench` `train`, filter out unscaled-decimal ConvFinQA gold anomalies or normalize via `alt_gold_match` so `Blamer`/`RewriteAgent` never hallucinate fraction-vs-percent rules!
   - Use `OPERAD_KNOWLEDGE_CACHE_DIR` (`benchmarks/foundry_workflows/.kcache`) alongside `record_missing` cassettes for lightning-fast cross-process runs!

---

### 2. Upgrade Flagship Seed Workflows & Run Live Proving Across ALL 5 Vision Gates (`benchmarks/foundry_workflows/`)

Apply `09-WAVE3-FORENSICS.md` F1–F5 + new engine Wave 3–5 primitives to crush **ALL 5 GATES**:
1. **Gate 1 (Execution — All 3 Corpora, Decisive Wins over Baseline A!):**
   - **`t2-ragbench` (`T2FinancialWorkflow` v2):** Replace zero-hit `TableLookup` (`20.2%` wasted cost) with `HybridTabularRetrieve(tabular_mode="routed")` + `NumericCalcTool` + sign-invariant rule + `verified_acc` primary. Target: **`>= 0.96–1.00` `verified_acc` at `< 450 µ$/q` (`-31%+` vs A) and `< 15s` p50**!
   - **`enterpriserag` (`EnterprisePolicyWorkflow` v2):** Apply **F3 + F4 + F5** (`1-axis relevance` `s1-decision` `-60%` screen cost, schema-aware `item_kind`/`tool` SQL locator without `<=3` discard, adaptive `KnowledgeExpand` `max_docs=2..6`, `window_chars=2400`, lexical+conceptual `EvidencePlanner`, `Synthesizer` `reasoning_effort="low"`). Target: **`>= 0.80–0.85+` `fact_score` (decisive Green `+10–15 pp` over Baseline A `0.6976`!) at `< 700 µ$/q` (`-58%` vs A) and `< 25s` p50**!
   - **`legalbench-rag` (`val`, n=24):** Capture Day-0 Baseline A AND run `LegalSpanWorkflow` seed (using fresh-query probes with `OPERAD_KNOWLEDGE_CACHE_DIR` + `record_missing` cassettes — Compass search is healthy now!). Target: **`LegalSpanWorkflow` decisively beats Baseline A char-F1 at lower cost & latency**!
2. **Gate 3 Re-Run (`gate3_report.json` + `gate3_repair.json`, n=41+):**
   - Re-run with Fix 3 (`blamer.py` + `SafeSearch` error stamping + engine E4): hit **`>= 95%` top-1 localization**, **`>= 90%` abstention precision AND recall** (`data_gap`, `control_flow`, `external_service`, `no_fault`), AND `>= 10/12` `wf.repair()` (`0` collateral, `0` canary regressions)!
3. **Gate 4 (`wf.fit(mode="quality")` on `enterpriserag` AND `legalbench-rag` or `t2-ragbench` — Train → Val → Locked Holdout ONCE!):**
   - Start from an **intentionally un-tuned / clean seed** (e.g., clean `EnterprisePolicyWorkflow` v2 seed AND/OR clean `LegalSpanWorkflow` seed — never pre-tuned on val!) and run `wf.fit(mode="quality", steps=8..10)` with Fixes 1 + 2!
   - **Verify real promotions (`>= 2` promotions, `bootstrapped_examples_count > 0`, `0` leaked literals, `0` grounding vetoes)** AND **statistically significant Green `B=2,000` paired-bootstrap lift on LOCKED HOLDOUT!!**
4. **Gate 5 (`wf.fit(mode="pareto")` on BOTH `t2-ragbench` AND `enterpriserag` — Locked Holdout + Replay Parity!):**
   - Run `wf.fit(mode="pareto")` with Fixes 1 + 4 from `gpt-6.1-terra` teacher on BOTH suites!
   - **Target on BOTH suites:** **`>= 55–80%` microdollar cost cut** AND **`>= 20–40%` `model_latency_p95` cut** at **`>= -1.0 pp` locked holdout parity** (`verified_acc` on `t2`, `fact_score` on `enterprise`), `0` grounding vetoes, AND **100% byte-identical cassette replay across processes with DIFFERENT `PYTHONHASHSEED` values (verifying E1!)**!

---

## Strict File Ownership Boundaries (Wave 3)
- **YOU OWN:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/`.
- **DO NOT TOUCH:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `apps/dashboard/`, `tests/engine/`.

---

## Exit Gate & Report
1. Run `uv run --no-sync pytest tests/optim -q` and `uv run --no-sync pytest apps/uthereal/tests -q`; delete any throwaway scripts.
2. Commit cleanly on `feature/workflows-optim`.
3. Write `.conductor/foundry-workflows/reports/orch-optim-wave3.md` with the complete live **5-Gate Scoreboard** (Baseline A vs B v2 vs `fit(quality)` vs `fit(pareto)` on `val` & locked `holdout`, Gate 3 precision/recall/repair table, cross-`PYTHONHASHSEED` replay parity proof, and remaining Wave 4 opportunities!).
