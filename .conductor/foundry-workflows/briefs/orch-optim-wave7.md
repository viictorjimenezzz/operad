# Brief — `orch-optim` Wave 7 (Gate 4 Algorithmic Breakthrough per `12-GATE4-FORENSICS.md`, Locked-Holdout GREEN Proof, & Gate 1/2/3 Convergence)

**Base:** trunk `feature/foundry-workflows-trunk` (Optim Wave 6 + Engine Waves 20–24 + Coordinator `12-GATE4-FORENSICS.md` ALL merged cleanly — zero conflicts!). Fast-forward `feature/workflows-optim` from trunk before starting.

**Read First:** `.conductor/foundry-workflows/12-GATE4-FORENSICS.md` — our Coordinator forensic autopsy of W4/W5/W6 Gate 4 runs, which independently converged 100% with your Wave 6 report findings!

**Huge Engine Upgrades Now on Your Trunk (Waves 20–24):**
- **8 knowledge slots + non-starving lexical hedge (`cb2d977`):** `-24.8 s` wall p50 (`-37%`), `-28.1 s` p95, `+56%` throughput, `503`s cut in half!
- **`fail_soft=True` built into `SearchScreenRead` & `IterativeRetrieve` (`73b2bc9`):** partial Compass 503s no longer abort runs! (Drop your manual patch in `benchmarks/foundry_workflows/workflows/graphrag_medical.py:83`!)
- **Public `operad.runtime.prime_once()`, `Loop(max_iter<1)` `BuildError`, and `operad.utils.is_external_error()` (`3042f06`)!**
- **Failure-run `.partial` traces (`f74e162`)** + `operad check` + `WorkflowClient`.
- *(Note: `orch-engine` Wave 25 is running in parallel right now to fix `[C38-C40]` range markers in `DraftAuditor` and `degraded: trimmed` notes!)*

## Ownership Boundary (Strict — Zero Merge Conflicts)
- **You own:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/`.
- **Do NOT touch:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `apps/dashboard/`, `tests/engine/` (owned by `orch-engine` Wave 25).

## Discipline, Disk & Anti-Gaming Rules
- **Disk Hygiene:** keep `benchmarks/foundry_workflows/cassettes/` strictly **`< 350 MB`** (gzip or prune superseded cassettes by explicit literal paths — never `rm -rf $VAR/...`!).
- **Strict Anti-Gaming:** zero entity/doc-ID leakage; `holdout_fresh` (80 enterprise Qs) MUST remain locked until a candidate achieves strict **val-Green**; evaluate any locked holdout **EXACTLY ONCE** per final candidate!
- Always use `uv run --no-sync` (and `caffeinate -i` for long live runs so macOS never sleeps mid-run!). Never restart shared `live_bridge`.

---

## Track A — Implement the 3 Gate 4 Breakthrough Fixes (`12-GATE4-FORENSICS.md` §3) + Engine W21–23 Seam Cleanups

Fix EVERY algorithmic flaw identified in `12-GATE4-FORENSICS.md` §2–3:

1. **Fix 1 — Strict Green Promotion + Split-Val / Mandatory Abstention + Parsimony Objective (`operad/train/fit.py`):**
   - **DELETE** the broken `or b.mean_delta >= PROMOTE_DELTA` bypass (`fit.py:323`)! Require strict statistical support (`b.p_ge_zero >= 0.90 and b.ci_low > 0` for `n >= 40`, or `b.p_ge_zero >= 0.92 and b.mean_delta >= 0.02` for `n < 40`), AND support optional stratified `val_dev (60%) / val_confirm (40%)` split when `len(val) >= 50`!
   - **Mandatory end-of-fit abstention:** if the final `best` is NOT **Green** on `val_confirm` (or strict full `val`), **revert cleanly to seed (`diffs=[]`)** — never ship a Yellow noise promotion to holdout!
   - **Exclude transient `external_service` errors** from paired score diffs (treat as unpaired rather than `0.0`), eliminating ghost 503 lifts.
   - **Parsimony + Length-Regularized Selection Objective:** reject or penalize candidates that bloat prompt tokens or inflate mean answer length (`> +20%` over parent on minibatch/val without TP/recall rising — closing Wave 6 Finding #1!).
2. **Fix 2 — Surgical 1-Axis Atomic Proposals + `min_blamed >= 2` + Cumulative `wins` Anchor Bank (`operad/train/fit.py`, `operad/optim/rewrite.py`, `operad/optim/bootstrap.py`):**
   - **De-bundle proposals (1 axis per candidate):** NEVER rewrite `.task` and `.rules` concurrently on the same step (prefer `.rules` / `.axes` first; cap `kind="text"` `.task` length at `max(2 * len(base_task), 400)` chars in `rewrite.py`), and evaluate **demos-only** independently from **rules-only** so harmful demos never piggyback!
   - **Minimum cluster support (`min_blamed >= 2`):** accumulate per-node critiques across steps until `>= 2` distinct train failures blame the same node/failure_tag before proposing a global prompt rewrite!
   - **Cumulative `wins` anchor bank:** sample `hard_anchors()` from ALL passing train runs across steps (including seed passes & concise high-precision wins), so contrastive anchors are never empty even when a minibatch has `0` passes!
3. **Fix 3 — Contrastive Precision-Aware Reflection + Tightened Train Pre-Screen (`operad/optim/rewrite.py`, `operad/train/fit.py`):**
   - Pass structured contrasts `(failure_critique, failure_output_len, anchor_output_len)` to `RewriteAgent` with an explicit rule: *"Prefer tightening, replacing, or pruning existing rules over appending directives; when failures show false positives, verbosity, or over-looping, shorten instructions."*
   - Tighten `train_canary`: require **`delta >= -0.01`** (not `-0.125`!), fall back cleanly to a held-out train slice outside the minibatch even when failures span every stratum (Wave 6 Finding #2!), AND require **`cluster_fix_rate >= 0.5`** on the blamed failures *before* touching `val`!
4. **Seam & Metering Cleanups (Engine Waves 21–23 + Wave 6 Finding #7):**
   - Switch `operad/eval/evaluate.py` to public `operad.runtime.prime_once` and `operad.utils.is_external_error`; simplify `blamer.py` `_EXTERNAL` accordingly.
   - Drop manual `fail_soft` monkey-patch in `benchmarks/foundry_workflows/workflows/graphrag_medical.py:83` (now built into `SearchScreenRead`!).
   - Meter `graphrag-medical` judge spend directly in `harness.py` (Wave 6 Finding #7!).
   - Add lean offline invariant tests (`tests/optim/test_fit.py`, `test_rewrite.py`) verifying every one of Fixes 1–3 (`FakeLeaf` only).

---

## Track B — Prove Gate 4 Decisively GREEN on Locked Holdouts (Negative Control + Real Vision §1 Zero-Shot Headroom!)

Prove BOTH halves of a truly trustworthy optimizer:
1. **Negative Control (Zero Overfitting / Zero Red Regressions):**
   - Re-run `graphrag-medical` writer-only (`val40`, frozen retrieval, `k=3` judge) with the new Wave 7 `fit.py`: verify that it **EITHER achieves a genuine concise precision lift (`len_ratio <= 1.3×`, `val` Green!) OR cleanly abstains (`diffs=[]`, `0` RED holdout regressions!)** — fixing Wave 6's `-3.6 pp` Red completely!
2. **Real Vision §1 User Journey — Bare Generic Unspecialized Workflow → `wf.fit(mode="quality")` → LOCKED HOLDOUT GREEN (`ci_low > 0`)!!**
   - Remember `12-GATE4-FORENSICS.md`: `enterpriserag minimal` ALREADY equaled hand-tuned `v2` (`0.725` vs `0.724` = 0 pp headroom!). In real Foundry Workflows (`00-VISION.md` §1), a user starts from a **clean, generic 1-line unspecialized workflow** (no hand-engineered domain rules!) and calls `wf.fit(mode="quality")` to learn domain rules & compact demos automatically from `train`!
   - Run `wf.fit(mode="quality")` (strictly train → val → locked holdout **ONCE**!) on **TWO live corpora with genuine real-world headroom**:
     1. **`t2-ragbench` (`variant="generic"` — bare 1-line writer task `"Answer the question using the retrieved evidence and cite sources."`, `rules=()`, `examples=()`, NO hand-coded financial sign/ratio/unit/rounding rules!)**:
        - Deterministic `verified_acc` (0 judge noise!), frozen retrieval, `train → val → locked holdout66` **ONCE**!
        - Target: **`+10 to +25 pp` DECISIVE GREEN (`ci_low > 0`, `p >= 0.99`) on locked `holdout66`**, `0` leaks, `0` vetoes, `66/66 × 2` cross-seed `$0` replay parity!
     2. **`enterpriserag` (`variant="generic"` — bare 1-line unspecialized enterprise writer & planner prompts, `rules=()`, `examples=()`!)** on `train → val100` (frozen retrieval, `k=3` judge, our existing W6 retrieval cassette!) → ONLY if `val100` is strictly **Green**, evaluate **ONCE** on our **100% UNSPENT locked `holdout_fresh` (80 Qs)**!
        - Target: **DECISIVE GREEN (`ci_low > 0`, `p >= 0.95`) on untouched `holdout_fresh` (80 Qs)**, `0` leaks, `0` vetoes, `80/80 × 2` cross-seed `$0` replay parity!

---

## Track C — Stratified Gate 1 Meta-Bootstrap (`n=186`) + Gate 2 Re-Verify Prep

1. **Stratified Pooled Gate 1 Meta-Bootstrap (`benchmarks/foundry_workflows/gates.py`):**
   - Compute a stratified pooled paired bootstrap (`B=2,000`) across all 3 fair interleaved Wave 6 suites (`t2` holdout `n=63` + `enterpriserag` `holdout_fresh` `n=80` + `graphrag-medical` `val` `n=40` = **`n=183` paired live samples**!) reporting pooled quality Δ + CI, mean cost cut (`-58%` to `-71%`), wall p50/p95 cuts, and model p50/p95 cuts into `evidence/w7_gate1_meta_bootstrap.json`.
2. **Gate 2 Cleanliness:** Note that `orch-engine` Wave 25 is fixing `[C38-C40]` range markers in `DraftAuditor` right now; once merged, Wave 8 (or final convergence) will re-verify `enterpriserag holdout_fresh` grounding `1.000` (`0` vetoes) → turning **Gate 2 = 100% PASS**!

---

## Exit Gate
1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` passes.
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` AND `uv run --no-sync pytest apps/uthereal/tests -q` pass 100%.
3. `ruff check --select F` on all owned paths = `0` findings.
4. `benchmarks/foundry_workflows/cassettes/` `< 350 MB` (clean disk hygiene!).
5. Update `operad/{eval,optim,train}/README.md` (ASD-STE100) for Wave 7 `fit()` / `rewrite()` / `bootstrap()` upgrades.
6. Clean `git status`, zero secrets, zero throwaway scripts.
7. Write high-signal completion report to `.conductor/foundry-workflows/reports/orch-optim-wave7.md` and commit cleanly on `feature/workflows-optim`.
