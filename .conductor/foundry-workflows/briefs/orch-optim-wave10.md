# orch-optim — Wave 10 Brief (Multi-Node Pareto Search Breakthrough + Complete `LIVE_PRICE` + 2nd Gate 5 Corpus & Gate 1 Challenge on Untouched `graphrag-medical holdout_fresh`)

**Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-optim` (`feature/workflows-optim`, fast-forwarded to merged Engine Wave 28 + Optim Wave 9 trunk).
**Owned paths:** `operad/{eval,optim,train}/`, `benchmarks/`, `tests/optim/`, `apps/uthereal/`.
**Infra rules:** Always use `uv run --no-sync`, wrap long live runs with `caffeinate -i`, keep `benchmarks/foundry_workflows/cassettes/` `< 350 MB` (gzip new cassettes by literal path), NEVER restart shared `live_bridge` (`:18443`/`:18500`), run `tests/` and `apps/uthereal/tests` separately.

---

## Wave 9 Victory Recap & Wave 10 Breakthrough Opportunity

Wave 9 achieved **4 OF 5 VISION GATES `PASS`** in Studio (`errors == []`, `619/619` tests green):
- **Gate 2:** `PASS` (`11/11`, `1.000` grounding across 31 latest-wave arms!)
- **Gate 3:** `PASS`
- **Gate 4:** `PASS` (true `n=63` `t2-ragbench` locked holdout **`+50.8 pp`** vs Day-0 seed AND **`+69.8 pp`** vs Baseline C, both Green!)
- **Gate 5:** `PASS` (`t2-ragbench`, `-77.1%` cost, `-16.1%` model p95, `+1.6 pp` at `n=63`, `66/66 × 2` `$0` replay)

AND Wave 9 Track C preserved `graphrag-medical` `holdout_fresh` (`n=60`, 100% disjoint from every split and panel) **COMPLETELY UNSPENT**, while uncovering a **classic local-optimum bug in `operad/train/pareto.py`**:
- In Wave 8, `writer → luna(none)` cut **80% of cost** (`+0.9 pp`), and chaining `planner → nano(none)` cut **14.9% of model p95** (`-87%` total cost, **`-15.1%` model p95**, `+0.8 pp` on val!).
- In Wave 9, greedy single-node latency rejection killed `writer → luna(none)` (`+1.9%` p95 alone) **BEFORE** it could ever combine with `planner → nano(none)` (`-14.9%` p95)!
- Meanwhile, `gpt-6-luna(low)` had no `LIVE_PRICE` entry, so `Budget.affords` projected it at full teacher cost and halted the search early!

---

## Track A — Non-Dominated Multi-Node Pareto Search + Complete `LIVE_PRICE` (`operad/train/pareto.py`)

1. **Complete `LIVE_PRICE` table:**
   - Measure live `:18443` prices (tiny 1-call probe per missing tier, `$0.01` total) for every `(model, reasoning_effort)` tier that `default_downshift` can propose (including `gpt-6-luna(low)` and any other missing tier) and add them to `LIVE_PRICE`.
2. **Fix the greedy coordinate-descent trap in `pareto.py`:**
   - Inside the search loop, do **NOT** reject an intermediate node downshift just because that single node alone has slightly higher p95 (`+1.9%`) when it cuts cost dramatically (`-80%`) and preserves quality (`val_ok`)!
   - Instead:
     - **Step acceptance during search:** accept/advance on any candidate that preserves quality (`val_ok`) AND strictly improves **cost OR latency** (i.e., is not dominated on `(cost, model_p95)` — optionally guard against absurd latency blowups like `> 1.5×` teacher p95 so `nano(none)` `+128%` writer slowdowns are still filtered out cleanly!).
     - **Final `chosen` selection from the non-dominated Pareto front:** among all non-dominated quality-preserving candidates in `front`, prefer candidates that satisfy **BOTH** `cost_cut >= target` AND `model_p95 < teacher_p95` (lowest cost among joint winners; else fall back to existing selection rule).
     - Bonus: verify whether `writer → luna(none)` + `planner → nano(none)` is naturally discovered in 2 steps now!
   - **Unit test (`tests/optim/test_train.py`):** Construct a synthetic 2-node workflow where node 1 cuts cost 80% (+3% model p95) and node 2 cuts model p95 20% (-10% more cost). Assert `pareto_fit` discovers the joint 2-node winner (`-82%` cost, `-17%` p95) that the old greedy single-node latency gate rejected!

## Track B — Gate 5 SECOND CORPUS `PASS` on Untouched `graphrag-medical` `holdout_fresh` (`n=60`)

1. Run `fit(mode="pareto")` on `graphrag-medical` `val40` (`terra(low)` teacher → downshift writer + planner + compact teacher demos, `k=3` judge, `--parity noisy`, `caffeinate -i`).
2. **Pre-registered holdout rule:** proceed to untouched `holdout_fresh` (`n=60`) ONLY IF the chosen val candidate achieves **`cost cut >= 45%`**, **`val Δ >= -1.0 pp`**, AND **`val model_p95 < teacher`** (and `train ∪ val` model_p95 `< teacher` if available).
3. If val passes: evaluate teacher + chosen student **ONCE** on untouched `holdout_fresh` (`n=60`), plus **`60/60 × 2` cross-`PYTHONHASHSEED` (`4242` & `7`) `$0` replay parity**!
   - Emit `w10_holdout_gate5.graphrag-medical.json` + `w10_replay_parity.holdout_pareto_candidate.{h4242,h7}.graphrag-medical.json`.
   - Zero cherry-picking: report the exact honest 1-shot `holdout_fresh` result (do NOT re-run `holdout_fresh` for selection!).

## Track C — Fair Interleaved Gate 1 Challenge on `graphrag-medical` `holdout_fresh` (`n=60`, Distilled Student vs Monolithic Baseline A!)

If Track B produces a Pareto-distilled `graphrag-medical` student (`~660 µ$`, `-70%` cheaper than Baseline A's `2,181 µ$`), run a **fair interleaved same-window Gate 1 comparison** on `graphrag-medical` `holdout_fresh` (`n=60`, `k=3` judge, `caffeinate -i`):
- **Arm 1:** Our Pareto-distilled `graphrag-medical` structured DAG (`luna(none)`/`nano(none)` + distilled demos).
- **Arm 2:** Monolithic Baseline A (`gpt-6-luna`, `max_tool_rounds=8`).
- Emit `evidence/w10_gate1_seed_vs_a.graphrag-medical.holdout_fresh.json` (and update `evidence/w10_gate1_meta_bootstrap.json` pooling all healthy corpora cleanly!).
- **Why this is scientifically compelling:** On `val40`, raw stock `v1` trailed Baseline A by `-1.4 pp`, while our Wave 8 distilled student scored **`0.603`** (`+3.5 pp` above `terra(low)`!) at `664 µ$`. This tests whether our full Foundry Workflows pipeline (structured DAG + `wf.fit(mode="pareto")`) beats monolithic `gpt-6-luna` on **quality, cost (`-70%`), wall p50 (`-60%`), AND wall p95 (`-70%`)** on a fresh untouched holdout! Report the exact honest paired-bootstrap result whether Green or Yellow!

## Track D — Docs, Cassettes & Cleanliness

- Update `operad/train/README.md` (ASD-STE100) for the multi-node non-dominated Pareto search rule and complete `LIVE_PRICE` table.
- Gzip all new W10 cassettes by literal path; keep `benchmarks/foundry_workflows/cassettes/` `< 350 MB`.

---

## Exit Gate

1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` passes.
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` AND `uv run --no-sync pytest apps/uthereal/tests -q` — 100% green.
3. `ruff check --select F` = `0` findings on owned paths.
4. `scorecards.benchmarks(Path("benchmarks/foundry_workflows"))` reports **`errors == []`**, **Gate 2 `pass`**, **Gate 3 `pass`**, **Gate 4 `pass`**, **Gate 5 `pass`**!
5. Secret scan clean, `git status` clean, zero temporary scripts left behind.
6. Write concise ASD-STE100 report to `.conductor/foundry-workflows/reports/orch-optim-wave10.md` and commit all changes on `feature/workflows-optim`.
