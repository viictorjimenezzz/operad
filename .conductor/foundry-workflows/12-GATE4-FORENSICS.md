# Gate 4 Generalization Forensics Autopsy (`wf.fit(mode="quality")`)

Generated `2026-12-23 18:58 CET` by read-only Coordinator ML research sub-agent (`e7a3b5c4`) analyzing all 4 live Gate 4 runs (`w4`/`w5` `enterpriserag`, `w5` `frames`, `w6` `graphrag-medical`) and `operad/train/fit.py`, `operad/optim/{rewrite,bootstrap,blamer}.py`.

## 1. Exact Failure Anatomy Across All 4 Runs

| Run | Val (seed -> fit, Δ, p, verdict) | Holdout (seed -> fit, Δ, CI, p, verdict) | Promoted Edits & Prompt Growth | Root Failure Modes |
| --- | --- | --- | --- | --- |
| **W4 `enterpriserag`** (`minimal`, val60) | `0.5567 -> 0.7311` (`+17.44 pp`, `p=1.0`, Green) | `0.7150 -> 0.7377` (`+2.27 pp`, `[-4.92,+9.12]`, `p=.742`, Yellow; no-err `+0.74 pp`) | 6 params (`writer.*`, `plan.*`): `399 -> 9,381 ch` (`+2,245 tok`), `6` demos | Identical `spec_digest` (`34f25396`) scored `0.6469` in W5 (`+9.02 pp` pure backend variance). Holdout `minimal` (`0.7254`) already equals `v2` (`0.7236`): **~0 pp headroom**. `plan.examples` mined quoted/OR lexical queries, blowing holdout lexical fallbacks `17 -> 103` (6×) and p50 `24.9s -> 63.5s`. 6/8 steps had `blamed=1`. |
| **W5 `enterpriserag`** (`minimal`, val60) | `0.6469 -> 0.6742` (`+2.73 pp`, `p=.763`, Yellow) | `0.7254 -> 0.7225` (`-0.28 pp`, `[-5.66,+4.19]`, `p=.486`, Yellow) | 3 params (`writer.*`): `134 -> 8,052 ch` (`+1,979 tok`); `task 102 -> 1,453 ch` (**14.2×**), `rules 1 -> 8` (**45×**), `3` demos | Greedy Yellow promotion (`p=0.76`) returned instead of abstaining; `.task` + `.rules` rewritten in parallel duplicated hyper-specific checklists; holdout judge cost `+18.6%` (longer answers). |
| **W5 `frames`** (`FramesWorkflow`, val20) | `0.650 -> 0.800` (`+15.0 pp`, `[-5,+35]`, `p=.920`, Green) | `0.775 -> 0.650` (`-12.5 pp`, `[-22.5,-2.5]`, `p=.0018`, **RED**; `0W/5L/35T`) | 2 params (`auditor.{task,rules}`): `648 -> 1,487 ch`; only 1 candidate reached val from `blamed=2` | Seed val had 2 infra errors (one 503 gifted `+5 pp` free lift). Rewritten `HopAuditor` over-rejected sufficient evidence: holdout `knowledge_query 103 -> 153 (+49%)`, lexical fallbacks `16 -> 40 (2.5×)`, p50 `28.0s -> 53.6s`. |
| **W6 `graphrag-med`** (`GraphRAGMedical`, val40) | `0.4955 -> 0.5023` (`+0.68 pp`, `[-2.66,+4.36]`, `p=.640`, Yellow) | `0.5859 -> 0.5502` (`-3.57 pp`, `[-6.82,-0.19]`, `p=.0215`, **RED**; `19W/36L/5T`) | 2 params (`writer.{task,rules}`, retrieval frozen): `629 -> 1,499 ch`, `0` demos | Promoted on step 1 despite negative train canary (`-0.0012`), `p=0.64 < 0.70`, and `anchors=[]` (`failing=8/8`) via `or b.mean_delta >= 0.005`. Inflated answer length `+0.61×` on both splits (`2.08× -> 2.69×`); holdout recall flat (`0.605 -> 0.605`) while **precision crashed `-7.1 pp` (`0.447 -> 0.377`)**, model p95 `+39%`. |

## 2. Six Root Algorithmic Flaws (`operad/train/fit.py`, `operad/optim/rewrite.py`, `operad/optim/bootstrap.py`)

1. **Broken Promotion Gate & No Final Abstention (`fit.py:61, 323, 328`):** `or b.mean_delta >= PROMOTE_DELTA (0.005)` bypasses `p_ge_zero` completely, promoting coin-flip `+0.68 pp` (`p=0.64`) noise; post-loop returns unverified Yellow `best` instead of reverting to seed when `val_verdict != "Green"`.
2. **Blind Multi-Parameter Bundling & Free-Riding Demos (`fit.py:299-307`, `repair.py:72-89`):** `.task` and `.rules` rewrite simultaneously on the same gradient without seeing each other (duplicating rules into `.task`, 14×–45× bloat), and `.examples` bolts unconditionally onto the same candidate (never testing demos-only vs rules-only).
3. **Unconstrained `.task` Bloat & Recall-Only Additive Bias (`rewrite.py:43, 195-210, 230`):** `kind="text"` (`.task`) has zero length cap; `RewriteAgent` sees only recall-biased failure critiques and monotonically appends "enumerate all X, Y, Z" directives, crashing precision and latency.
4. **Starved Contrastive Anchors & Single-Sample Overfitting (`fit.py:278-297`, `bootstrap.py:114-125`):** `hard_anchors()` samples only from the current minibatch (`anchors=[]` when `failing=8/8`), and `fit.py` triggers global prompt rewrites on `blamed == 1`.
5. **Teethless Canary Gate & Unfiltered Infra Errors (`fit.py:64-66, 255, 266`):** `canary_floor(8) = -0.125` (`-12.5 pp`) rejected `0/21` candidates across W4–W6 (even negative train canaries!), and transient `external_service` 503s stay as `0.0` in paired bootstrap (gifting ghost `+5 pp` lifts).
6. **Val Winner's Curse & Zero Complexity Regularization (`fit.py:278, 308-324`):** Selecting `argmax` over 7–11 candidates on one small `val` with zero prompt-size/answer-length penalty and mutating degraded archive entries.

## 3. Top 3 Algorithmic Breakthroughs for Wave 7 (`orch-optim`)

1. **Two-Stage Split-Val Selection + Strict Green Abstention + Parsimony-Adjusted Objective (`~45 LOC` in `fit.py`):**
   - Split `val` into stratified `val_dev` (60% in-loop hill-climbing) and `val_confirm` (40% untouched until end-of-fit; or Holm-Bonferroni strict `AND` gate `p_ge_zero >= 0.90 and ci_low > 0` for `n >= 40` — **DELETE `or b.mean_delta >= PROMOTE_DELTA`!**).
   - **Mandatory abstention:** if `val_confirm` (or strict final full-val bootstrap) is not Green, **revert cleanly to seed (`diffs=[]`)**. Never ship Yellow noise!
   - **Exclude `external_service` errors** from paired score diffs (`NaN`/unpaired instead of `0.0`), eliminating ghost 503 lifts.
   - **Parsimony-regularized selection objective:** `J(cand) = mean - λ_prompt * max(0, Δprompt_tokens / 1000) - λ_len * max(0, mean_ans_len_ratio - 1.15)` (`λ_prompt=0.005`, `λ_len=0.02`).
2. **Surgical 1-Axis Atomic Proposals + `min_blamed >= 2` Cluster Gate + Cumulative `wins` Anchor Bank (`~55 LOC` in `fit.py`, `rewrite.py`, `bootstrap.py`):**
   - Never rewrite `.task` and `.rules` concurrently on one step; cap `kind="text"` (`.task`) at `max(2 * len(base_task), 400)` chars.
   - Evaluate **demos-only** vs **rules-only** (or single-axis) candidates independently so harmful demos never piggyback on good rules.
   - Require **`min_blamed >= 2`** distinct train failures blaming the same node/failure_tag (accumulating critiques across steps) before proposing a global prompt edit.
   - Draw `hard_anchors()` from the cumulative `wins` pool across all steps (including seed-passing train runs & concise high-precision wins), so contrastive anchors are never empty.
3. **Contrastive Precision-Aware Reflection + Train-Side Pre-Screen (`~40 LOC` in `rewrite.py`, `fit.py`):**
   - Pass structured contrasts `(failure_critique, failure_output_len, anchor_output_len)` to `RewriteAgent` with an explicit rule: *"Prefer tightening, reordering, or replacing an existing rule over appending directives; when failures show false positives, verbosity, or over-looping, shorten/prune instructions."*
   - Tighten `train_canary` to require **`delta >= -0.01`** (not `-0.125`) on a fixed stratified held-out-train slice (`k=12..16`) **AND** verify **`cluster_fix_rate >= 0.5`** on the blamed failures *before* touching `val` (cutting `val` multiple-testing bias 3–5×!).
4. **Honest Headroom Benchmark Protocol:**
   - Verify on **strong already-tuned seeds** (negative control: `graphrag-medical` writer-only, `v2` enterprise) that `fit()` **cleanly abstains (`diffs=[]`, 0 RED regressions)** instead of overfitting noise.
   - Verify on **real zero-shot / unspecialized workflows with confirmed headroom** (`Workflow.from_intent()` or bare generic `T2FinancialWorkflow` / `EnterprisePolicyWorkflow` / `GraphRAGMedical` starting from clean generic 1-line prompts — the true `00-VISION.md` user journey!) that `wf.fit(mode="quality")` discovers compact, generalizable rules & demos delivering a **decisive GREEN (`ci_low > 0`, `p >= 0.95`) lift on a 100% fresh untouched locked holdout**!
