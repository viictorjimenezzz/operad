# orch-engine — Wave 25 Completion Report

Branch `feature/workflows-engine`, base `4acd964` (Engine Wave 24 + Optim Wave 6).

| Commit | Content |
| --- | --- |
| `c65c918` | Track C: Gate 1 latest wave per suite + optional `gate1_meta_bootstrap` pooled row; real Wave 6 audit |
| `904a809` | Tracks A + B: range / list citation markers flagged; trimmed fan-outs note `degraded:` |
| (this report) | — |

## 1. Exit gate

| Check | Result |
| --- | --- |
| `python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` | ok; `fastapi` and `httpx` not loaded by `import operad` |
| `import operad` cumulative | median **1.5 ms** over 11 samples (≤ 5 ms) |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **556 passed** (`tests/optim`: 109 passed) |
| `ruff check --select F` (engine packages, cli, `apps/dashboard`, `tests/engine`; via `uvx`) | **0 findings** |
| `pnpm typecheck && pnpm lint && pnpm build` | clean (rerun after the `runs.tsx` change), 0 new npm deps |
| Headless Chrome, 5 rails, **real merged Wave 6 benchmarks** | **0 console errors, 0 page errors**; every Gate 1–5 card expanded, rows match `/api/benchmarks` (13 / 11 / 6 / 20 / 8) |
| `operad openapi` | OpenAPI 3.1.0, byte-identical over 2 runs |
| Python 3.12 AST portability test | green (in the suite) |
| **Engine LOC** | **8,138 ≤ 8,150** |
| Throwaway files | removed by literal path (`/private/tmp/claude-501/{c25,o25}`); `git status` clean |

## 2. Track A — range / list citation markers (`904a809`)

| Part | Rule |
| --- | --- |
| One regex | `operad/platform/sidecar.py` `_MARKERS` matches `[C#]`, `[C1, T2]`, and also `[C38-C40]`, `[C1–C3]` (en / em dash), `[C1; C2]`, `[T1-T3]` |
| Binding | A clean comma list still binds each alias (`[C1, C2]` → C1, C2), like the eval grader. A range or `;` list is **one raw marker that binds nothing**, so it is always an unknown marker. This matches `CitationGroundingLoss`. |
| `_grounding()` (`patterns.py`) | Reuses that regex (the duplicate `_MARKER` is removed) and reports the compound markers found outside inline code spans |
| `DraftAuditor` | One issue: `Write each citation as its own bracketed tag (e.g. [C38] [C39]), never ranges or comma/semicolon lists: <markers>.`; no duplicate "unknown citation" issue for the same marker |
| `VerifiedSynthesizer` | The repair turn receives that issue and rewrites the markers as separate tags |
| `ConfidenceCascade` | Escalates on ranges (unknown markers). It does not escalate on clean comma lists: they ground, and an escalation costs a frontier call. |
| Spec digests | Unchanged (no rule or model docstring text changed) |

**Tests (`test_patterns.py`, `test_sidecar.py`):**
- the six forms are flagged, and two markers go into one issue;
- `` `[C1-C3]` `` in a code span is ignored;
- `[C38] [C39] [C40]` gives 0 issues;
- 4 repair-turn cases with a scripted `FakeLeaf` writer that fixes only the marker its audit names;
- a range binds no alias.

## 3. Track B — `degraded: trimmed stragglers: N` (`904a809`)

| Consumer | Change / meaning |
| --- | --- |
| `operad/runtime/fanout.py` `note_trimmed` | Writes `degraded: trimmed stragglers: N` on the enclosing frame; status stays `ok` |
| OTLP | Span status OK, no `uthereal.error.code`. `error_code` runs only on error frames, so `errors.py` and `trace.py` are unchanged; a test locks the status. `is_external_error` is unaffected. |
| Studio `runs.tsx` | One predicate: an ok frame with a note, or a note starting `external_service:` or `degraded:` |
| `tests/optim` | 109/109 green |

**Not owned by orch-engine: these orch-optim consumers need a change.**
1. **`benchmarks/foundry_workflows/gates.py:182`** `_TRIM = "external_service: trimmed stragglers: "` now matches nothing, so `_trims()` **silently counts 0 trimmed stragglers**. Set it to `"degraded: trimmed stragglers: "`.
2. **`operad/optim/blamer.py:91`** `_TRIMMED` is stale. New notes still do not match `^external_service:`, so blame stays correct. One edge case: a trimmed count of 429 / 500 / 502–504 would match `_EXTERNAL`'s status-code regex. Set `_TRIMMED = "degraded:"`, and update the `test_blamer.py:272` fixture and `operad/optim/README.md:79`.
3. **Ranges in `unknown_markers` (intended).** Ranges now appear in `unknown_markers`, so the `gates.py` Gate 2 `fabricated_markers` list and Studio's `unverified_markers` (veto) list them, consistent with `CitationGroundingLoss`.

## 4. Track C — real merged Wave 6 Studio (`c65c918`)

**Parse audit: 0 errors.** The new W6 shapes (fit_quality, holdout_gate4, replay_parity, seed arms) already parsed, so the parser needed no fix.

| Dir | Files | Read as |
| --- | --- | --- |
| `baselines/` | 11 | 2 JSON arm files; 9 per-sample `.jsonl` not read by Studio |
| `results/` | 421 | 160 arms / fits, 223 sidecars skipped, 5 gate3 reports, 8 holdout gate4, 5 holdout gate5, 20 replay parity |
| `evidence/` | 15 | 8 gate1_seed_vs_a, 5 gate2, 2 probes skipped |

**Gate 1 policy:**
- **Latest wave:** per suite, only the newest wave's `gate1_seed_vs_a` rows are kept, with all of that wave's splits. Suites that have only older evidence keep theirs.
- **No fallback:** a suite with seed-vs-A evidence gets no point-means fallback rows.
- **Pooled row:** an optional `gate1_meta_bootstrap` file adds one pooled row. It never overrides the per-suite quality rows.
- **Pooled-row shape:** the Wave 7 brief names no JSON layout, so Studio defines one: `{suites[{suite, split, n}], bootstrap{mean_delta, ci_low, ci_high, n, verdict}, cost_cut, wall_p50_cut, wall_p95_cut, model_latency_p50_cut, model_latency_p95_cut}`. The row passes on a Green verdict with positive cost and wall cuts. A file with other fields is reported as a parse error, so **orch-optim Wave 7 must write this shape** (see `apps/dashboard/README.md`).

**`/api/benchmarks` on the real files vs the brief:**

| Gate | Status | Real basis | vs brief |
| --- | --- | --- | --- |
| 1 | fail (13 rows) | W6 t2 holdout, enterpriserag holdout_fresh, graphrag-medical val: all beat A on cost, p50 and p95; quality Yellow (+1.6, +2.2, −1.4 pp). The 13th row is frames val from W5, still pending (3 seed errors; Red −20 pp), because frames has no W6 evidence. | Matches, plus the W5 frames row the brief did not mention |
| 2 | fail (11 rows) | build rejection 21/21 (w6), abstention 22/22 (controls 8/8), termination 10/10, Baseline C 4/4; **grounding 0.9875** on `w6_seed_v2.enterpriserag.holdout_fresh`, shown as fail | Matches |
| 3 | pass | `w5_gate3_report`: n=76, top-1 86.1%, precision 92.9, 0 collateral, 18/18 pinned rules. `w6_gate3_clip_ab.json` is a different kind of file and is skipped as a non-report input (optim Wave 6: "not claimed as a new Gate 3"). | Matches |
| 4 | fail (20 rows) | enterpriserag w5 −0.3 pp Yellow; frames −12.5 pp Red; graphrag-medical w6 −3.6 pp Red; an older unprefixed t2 row 0.0 pp Yellow | — |
| 5 | **pass** | t2 W4: cost −77.1%, model p95 −16.1%, replay 66/66 × 2 | Matches |

The Gate 2 grounding row is the case Track A addresses. It stays a fail until orch-optim re-verifies `holdout_fresh` with the range-marker fix.

**Test:** `test_gate1_latest_wave_per_suite_and_meta_bootstrap_row` (inline `tmp_path` fixtures).

## 5. Docs

| File | Change |
| --- | --- |
| `operad/README.md` | `DraftAuditor` row (range / list issue), trim Trace row (`degraded:`, OTLP OK), sidecar `markers` row (what binds) |
| `apps/dashboard/README.md` | Gate 1 latest wave per suite; the meta-bootstrap row and its fields; skipped `gate3_*` inputs; the `degraded:` pill rule |

## 6. LOC

| Area | Wave 25 start | Now |
| --- | --- | --- |
| Engine | 8,131 | **8,138** (+7: marker regex / binding and the `_grounding` compound field; the duplicate regex removed) |

## 7. Open items

| # | Item | Owner |
| --- | --- | --- |
| 1 | `benchmarks/foundry_workflows/gates.py:182` `_TRIM` → `"degraded: trimmed stragglers: "` (else trims count 0); `blamer.py:91` `_TRIMMED` → `"degraded:"` + `test_blamer.py:272` fixture + `operad/optim/README.md:79` | orch-optim |
| 2 | Re-verify Gate 2 grounding on `enterpriserag holdout_fresh` with the range-marker fix (expected 1.0) | orch-optim |
| 3 | Write `gate1_meta_bootstrap` in the shape of §4, or tell orch-engine the intended shape | orch-optim Wave 7 |
| 4 | Gate 1 frames val is still W5 / pending (seed errors); Gate 4 frames and graphrag-medical are Red | orch-optim |
| 5 | Should `ConfidenceCascade` also escalate on clean comma lists (`[C1, C2]`)? Today it does not, because they ground. | product decision |
| 6 | Carried forward: erasure fence / per-process idempotency; Entra / Admission middleware and shared stores; re-save `SearchScreenRead` / `IterativeRetrieve` bundles; bridge capacity; CLI cold-start floor | as before |
