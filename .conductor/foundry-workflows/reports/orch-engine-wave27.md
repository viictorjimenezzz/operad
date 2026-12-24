# orch-engine — Wave 27 Completion Report

Branch `feature/workflows-engine`, base `73d55a3` (Optim Wave 8 merged).

| Commit | Content |
| --- | --- |
| `322161d` | Track A + B.1: `$0` bound-range expansion in `VerifiedSynthesizer`; `from_intent(knowledge="str")` is one database |
| `279b539` | Track B.2 + C docs: Studio Gate 4 `baseline_c` row (paired bootstrap of fit - blind); Wave 8 live check |
| (this report) | — |

## 1. Exit gate

| Check | Result |
| --- | --- |
| `python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` | ok; `fastapi` and `httpx` not loaded by `import operad` |
| `import operad` cumulative | median **1.3 ms** over 11 samples (≤ 5 ms) |
| `pytest tests/ apps/dashboard/tests` / `apps/uthereal/tests` / `tests/optim` | **590** / **13** / **122** passed |
| `ruff check --select F` (engine packages, cli, `apps/dashboard`, `tests/engine`; via `uvx`) | **0 findings** |
| Frontend | not changed (gate rows render generically); no `pnpm` run needed |
| `/api/benchmarks` on the real merged Wave 8 dir (515 JSON files) | **`errors == []`** |
| Headless Chrome, 6 routes | `/`, `/workflows`, `/runs`, `/fit`, `/benchmarks`, `/cassettes`: **0 console, page or log errors, 0 failed requests**. All 5 gate cards expanded; status, row count, label, pill and value = the API for every row (17 / 11 / 6 / 8 / 12, 0 mismatches). |
| Headless Chrome, direct re-run (after the Mac sleep) | Run by orch-engine itself: Studio on `:18787`, Chrome CDP on `:18788`, an 8 s timeout per CDP command. The same result: 6 routes with 0 errors; statuses `1:fail:17 2:fail:11 3:pass:6 4:pass:8 5:pass:12`; 0 DOM mismatches; both Gate 4 t2 rows (+48.5 pp, +66.7 pp Green) are in the DOM. The first try hung on a CDP reply with no timeout and was stopped. Processes killed; `/private/tmp/claude-501/c27` removed. |
| `operad openapi` | byte-identical over 2 runs |
| Spec digests | `VerifiedSynthesizer` (with and without `patch_agent`) and `SearchScreenRead`: the same digest at `73d55a3` and now |
| **Engine LOC** | **8,150 ≤ 8,150** (+12) |
| Throwaway files | `/private/tmp/claude-501/{b27,v27,o27,d27,c27}` removed by literal path (V27 used `find <literal path> -delete`); `git status` clean |

## 2. Track A — bound-range expansion (`322161d`)

**Design.** It adds no graph node and changes no prompt or rule text, so spec digests do not change.

| Part | Rule |
| --- | --- |
| `ArtifactSidecar.expand(draft)` | Returns a copy of the model. Each range / list marker outside inline code becomes one tag per alias: `[C33–C36, C27]` → `[C33] [C34] [C35] [C36] [C27]`; `[C1; C2]` and `[C1, T1]` → separate tags. Done on the model's JSON dump with the existing `_MARKERS` regex and the code-span regex (moved from `patterns.py`), then validated back. |
| Safety invariant | Expands only if **every** alias is bound this run (citations or tables), each list item has one prefix (`C33–C36`, not `C1-T3` or `C1-3`), and each range goes up with ≤ 11 aliases. Anything else stays as written: `[C1-C99]`, `[C5-C2]`, `[C1-C50]`. The audit flags these and `CitationGroundingLoss` vetoes them. No alias is ever invented, and a huge range is never enumerated. |
| `DraftAuditor` | Audits `sidecar.expand(draft)`. A bound range is not an error and uses no patch turn. |
| `VerifiedSynthesizer` | `_forward` returns `expand(output)`: the same text that the audit checked. A bound range can no longer leak past `max_iter=2`. The writer frame keeps the raw LLM text (truthful trace). |
| `ConfidenceCascade` | Unchanged: it still escalates on range markers (`_grounding` does not expand). |

**Tests:**
- `test_sidecar.py`: 13 cases. These include the brief's two exact markers, the 11-alias cap, unbound, inverted, huge, mixed-prefix, no-prefix and code-span cases.
- `test_patterns.py`:
  - **Auditor cases:** bound ranges and lists give 0 errors; unbound and inverted ones are still flagged.
  - **`VerifiedSynthesizer`, 58 bound citations:** `[C33–C36, C27]` and `[C51, C56–C58]` take **1 writer call** (0 repair calls). The output has single tags, the code span is untouched, and the writer frame keeps the raw text.
  - **Existing repair test:** now runs on unbound / inverted markers.

**Real data check (offline).**
- The W8 vetoes in `w8_seed_generic.enterpriserag.val100` are `[C33–C36, C27]` (qst_0275) and `[C51, C56–C58]`, `[C35–C36, C41]` (qst_0351).
- All three have the shape `expand` resolves when the aliases are bound. These answers cite `C58`, so the ledger had at least 58 aliases.
- The file predates this wave, so Studio still shows Gate 2 grounding **0.98** (§4). It flips only on an orch-optim re-run.

## 3. Track B

### 3.1 `from_intent(knowledge=...)` (`322161d`, engine +0)

| Input | Result |
| --- | --- |
| A `str` | `knowledge.split()`: one name; a blank `str` gives no database; never its characters |
| A sequence | `list(knowledge)`, as before |

The signature is `knowledge: str | Sequence[str] = ()`.

Test `test_from_intent_takes_a_str_as_one_database_name` covers `"t2-ragbench"`-style, `" "` and tuple inputs. It records what `_catalog` receives and stops before the architect call.

### 3.2 Studio Gate 4 `baseline_c` row (`279b539`)

**Inputs:**
- **Blind arm:** `results/w8_baseline_c_blind.t2-ragbench.holdout.json`, which has per-sample `scores` (66 ids). Its `vs_baseline` is blind - seed, not fit - blind.
- **Recorded fit - blind result:** only in the `.traces.json` sidecar, under a wave-named key. Studio skips sidecars and does not hard-code benchmark keys.

**Rule:**
- **Which blind arm:** the latest-wave `baseline_c_blind.<suite>.<split>` arm per suite (`_top`).
- **Pairing:** with `<prefix>holdout_fit_quality.<suite>.<split>`, where `<prefix>` is the prefix of the suite's latest `holdout_gate4` (here `w7_`).
- **Calculation:** `operad.eval.stats.paired_bootstrap(fit scores, blind scores)` with its defaults (the same as `gates.py`). It gives exactly the recorded **+66.7 pp [+53.0, +78.8] Green, n 66**.
- **Result:** Green passes and Red fails the gate. If either file is missing, the row stays pending (`no holdout run`).

**Payload:** per-arm `scores` stay in a private map passed to `gates()`. They are not added to the API rows, so the payload does not grow (~145 KB, not ~325 KB).

**Test:** `test_gate4_baseline_c_row_bootstraps_fit_minus_blind_scores` covers both the pending and the Green row.

## 4. Real merged Wave 8 Studio (`/api/benchmarks` = DOM)

| Gate | Status | Rows | Basis |
| --- | --- | --- | --- |
| 1 | fail | 17 | 3 W6 suites Yellow on quality (beat A on cost, p50, p95). frames **W8** −10.0 pp Yellow; its wall p50 92.8 s is above A's 78.6 s. Pooled +1.2 pp Yellow. |
| 2 | fail | 11 | grounding **0.98** on `results/w8_seed_generic.enterpriserag.val100.json` (the pre-fix range vetoes, §2). All other rows pass: build rejection 21/21, vetoes 0, abstention 22/22, controls 8/8, termination 10/10, Baseline C. |
| 3 | pass | 6 | `w5_gate3_report`, n=76, 18/18 pinned rules |
| 4 | **pass** | 8 | t2-ragbench **fit vs Day-0 seed +48.5 pp [+34.8, +62.1] Green** and **fit vs blind rewrite (baseline_c) +66.7 pp [+53.0, +78.8] Green**, 0 vetoes, 0 leaks. enterpriserag (w7), frames (w8) and graphrag-medical (w7) show no change shipped. |
| 5 | pass | 12 | t2 W4 cost −77.1%, model p95 −16.1%, replay 66/66 × 2. graphrag-medical W8 fails only on model p95 +0.4%. |

## 5. Notes and mismatches vs the brief

| # | Note |
| --- | --- |
| 1 | **Gate 2 is not 11/11 on the current data.** Track A removes the cause, but the 0.98 file was written by the pre-fix engine. A re-run of enterpriserag generic val100 is needed (orch-optim). |
| 2 | Brief API names: the helper is the method `ArtifactSidecar.expand(draft)` on the model, not `expand_bound_markers(text, known)`. The audit and the output use one transform, so what passes the audit is exactly what ships. This also fits the LOC cap. |
| 3 | A bare `str` `knowledge` uses `.split()`. A name with whitespace would become several names, but database ids have none. |
| 4 | A pending `baseline_c` row does not stop a Gate 4 pass (the Wave 26 rule). Its target text names blind rewriting, so a product decision may make the row required. |
| 5 | `w8_baseline_c_blind...json`: `primary_mean` 0.197 vs `secondary.verified_acc` 0.1587 although `primary_metric: verified_acc`. The `scores` average 0.197, so the bootstrap agrees with the stated numbers. |
| 6 | The engine is at the LOC cap exactly (8,150). The next engine feature needs a cut or a higher cap. |

## 6. Docs

| File | Change |
| --- | --- |
| `operad/README.md` | `VerifiedSynthesizer` row: output = the audited, expanded draft; digest unchanged; raw writer frame. `DraftAuditor` row: audits the expansion. New sidecar `expand(draft)` row with the exact rule. §11 `knowledge` `str` rule. |
| `apps/dashboard/README.md` | "Gate 4 baseline_c" row (files, pairing, `scores`, `paired_bootstrap`, pass rule). The Gate 4 status row. The live check row now reports Wave 8 (515 files). |

## 7. Open items

| # | Item | Owner |
| --- | --- | --- |
| 1 | Re-run enterpriserag generic val100 (and its holdout) on this engine; Gate 2 flips to 11/11 if grounding = 1.0 | orch-optim Wave 9 |
| 2 | Re-save bundles only if wanted: digests did not change | — |
| 3 | Gate 1 stays fail while every suite and the pooled row are Yellow; frames wall p50 is above A | orch-optim |
| 4 | Whether a Green `baseline_c` row must be required for Gate 4; whether `ConfidenceCascade` should also expand bound ranges instead of escalating | product decision |
| 5 | Carried forward: erasure fence; Entra / Admission middleware and shared stores | promotion work |
