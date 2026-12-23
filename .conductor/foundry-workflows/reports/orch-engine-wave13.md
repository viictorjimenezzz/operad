# orch-engine — Wave 13 Completion Report

Branch `feature/workflows-engine`, base `94a354a`.

| Commit | Content |
| --- | --- |
| `00555e9` | Track A: calibrated `ConfidenceCascade` gate (`verify_criteria`, `confidence_threshold`, `require_citation_when_evidence`) |
| `d0cfb31` | Track B: `from_intent(straggler_grace_s=)`, `Module.envelope()`, first-call reservations, Studio `w4_*` + envelope chips |
| `565c9e3` | Engine test kept free of `operad.train` (exposes an orch-optim import-order bug, §7) |
| `49d3cc0` | Track C diet pass 1: one retry policy, `ServiceNode`, one children map |
| `dbfee45` | Track C diet pass 2: cascade predicate from port refs, `Turn(Scratchpad)`, dead helper options |
| `dd73d06` | Review fixes (10 findings) |
| `a198267` | ASD-STE100 docs (3 READMEs) |
| (this report) | — |

## 1. Exit gate

| Check | Result |
| --- | --- |
| `import operad, operad.eval, operad.optim, operad.train` | ok; `import operad` does not load `fastapi` |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **398 passed** (`tests/optim`: 79 passed) |
| `ruff check --select F` (engine packages, cli, `apps/dashboard`, `tests/engine`) | **0 findings** |
| `pnpm typecheck && pnpm lint && pnpm build` | clean, 0 new npm deps |
| Headless Chrome, 5 rails (seeded Studio, final code) | **pass, 0 console errors**; envelope chips render; `/healthz` 200, `/readyz` 200 |
| `operad openapi` | OpenAPI 3.1.0, 8 paths, byte-identical over 2 runs |
| README Python blocks | all 6 run offline |
| Throwaway files | all removed by literal path; `/private/tmp/claude-501/{l13,c13,c13b,d13}` no longer exist; `git status` clean |

## 2. Track A — calibrated `s1-decision` gate

**Graph.** `fast` → [`verify`] → `check` ($0) → `escalate` (Guard). `frontier` sits at `escalate.then.frontier`.

| Element | Rule |
| --- | --- |
| `verify` (only with `verify_criteria`, 1..64) | One `/v1/decisions` call, one pass/fail question per criterion. State: `question` (the input's strings, ≤ 2,000 chars), `answer` (fast output without `confidence`), `evidence` (≤ 8 cited receipts × 1,200 chars). Output `VerifyOut(DecisionOut)`: `confidence` = min P(pass); `criteria` = per-criterion P(pass) (`c0..cN`); `needs_escalation` = `confidence < confidence_threshold`. Labels match in any case; a missing answer scores 0. |
| `confidence_threshold` | Renamed from `threshold`, zero-BC: old `threshold=` calls and specs fail. With `verify_criteria` it is `verify.confidence_threshold`, the decision leaf's own trainable param; else `check.confidence_threshold` (the `Out.confidence` rule). |
| Escalation | grounding failure (`audit_grounding`) OR uncited answer while evidence exists (`require_citation_when_evidence`) OR `cited < min_citations` OR `verify.needs_escalation`, else the self-confidence rule |
| Calibration | `pareto.calibrate("<path>.verify", runs)` reads the verify decision frames with **zero orch-optim changes**. The self-confidence path has no decision frames, so it cannot be calibrated. |

**Live proof** (`565c9e3`, frozen export; `:18443` / `:18500`, about $0.10 total).
- **Workflows:** the shipped `T2FinancialWorkflow` and `EnterprisePolicyWorkflow`, with only the answering step swapped.
- **Arms:**
  - F = always `gpt-6.1-terra(low)`;
  - S = always `gpt-6-luna(none)`;
  - C = `ConfidenceCascade(S, F, verify_criteria=3 generic criteria, confidence_threshold=0.75)`.
- **Retrieval:** recorded once and reused identically by all arms.
- **Criteria:** fixed before any run, with no piloting.
- **Slice:** 22 questions, chosen deterministically: 18 t2-ragbench holdout ids after the Wave 12 slice (round-robin strata), plus all 4 enterpriserag `constrained` questions. It was extended block by block until S had at least 3 errors; 5 wrong fast answers resulted.

**(1) Error detection** (positives = wrong fast answers; 23 cascade invocations)

| Gate @ 0.75 | TP / FP / FN | Precision | Recall | AUROC |
| --- | --- | --- | --- | --- |
| `verify.needs_escalation` | 2 / 5 / 3 | 0.29 | 0.40 | 0.48 |
| self-confidence < 0.75 | 0 / 0 / 5 | — | 0.00 | 0.87 |

**(2) Arms**

| Arm | Accuracy | t2 verified_acc | Cost (Δ vs F) | Answer step p50 / p95 | Escalation |
| --- | --- | --- | --- | --- | --- |
| F | 0.773 | 16/18 | 71,621 µ$ | 1.88 / 4.07 s | — |
| S | **0.864** | 16/18 | 8,986 µ$ (−87.5%) | 1.80 / 2.76 s | — |
| C | 0.818 | 16/18 | 14,197 µ$ (−80.2%, cache-biased; cache-neutral −64.1%) | 2.19 / 5.30 s | 6/22 questions |

**(3) Offline $0 sweep** over the recorded verify scores (no new calls)

| t | 0.50 | 0.65 | 0.75 | 0.85 | 0.95 |
| --- | --- | --- | --- | --- | --- |
| Accuracy | 0.818 | 0.818 | 0.818 | 0.818 | 0.818 |
| Cost Δ vs F | −84.8% | −77.7% | −64.1% | −28.3% | −4.6% |
| Escalation | 4.5% | 13.6% | 27.3% | 63.6% | 90.9% |

`pareto.calibrate`:
- `solve.verify` → **0.90**: covering one wrong answer at p = 0.89 needs that.
- `answer.verify` → **None**: the wrong enterprise answers score 0.94–0.98, above the top `SWEEP` value.

**(4) Replay:** one escalated and one bypassed run replay byte-identically at $0 with every service URL unreachable.

**Verdict: negative on this slice.**
- The gate machinery is proven: decision frames, per-criterion scores, the $0 sweep, `calibrate` and replay.
- **The gate does not beat self-confidence at ranking errors (AUROC 0.48 vs 0.87).** It wins only at the fixed 0.75 threshold, because luna(none) squashes self-confidence into 0.96–1.0.
- **Escalation never fixed a wrong answer.** Both t2 errors are retrieval misses the frontier repeats, and the frontier was worse than luna on enterprise. Accuracy is flat across t, there is no knee, and always-luna dominates.
- **A real test needs a slice where the frontier model fixes the fast model's errors.** That is a benchmark-selection task (orch-optim), not an engine change.

## 3. Track B — `from_intent` v6, budget, Studio

| Item | Result |
| --- | --- |
| `straggler_grace_s` | A keyword on `from_intent` / `compile_plan` (and `Workflow.from_intent`), set on every compiled `SearchScreenRead` / `IterativeRetrieve`. It is a caller latency policy, never planned by the architect. `None` leaves plans and digests unchanged. |
| `Module.envelope()` | `execution_envelope(self.to_spec())`; lazy import, no import-time cost. `Envelope.per_item` is now `{kind: [paths]}`. |
| First-call reservations | `FIRST_RESERVE_MICROUSD = {predict: 10,000, solve: 50,000, office: 50,000}` (estimates, about one top-tier LLM call; revise when Foundry publishes prices). The first call of these kinds fails closed when the cap is below the seed. A learned 0 keeps the seed. A paid call with no reported cost is charged its reservation and fails closed. `llm` / `decision` keep 0, because their cost spans about 100–50k µ$. |
| `w4_*` scorecards | Wave 4 names already parsed. Two fixes: fits attach to the split that holds their chosen arm (`val60`), deterministically; Gate 5 replay parity requires a **cross-seed** (`pythonhashseed != recorded_pythonhashseed`), miss-free, $0 replay of the candidate run (`holdout_pareto_candidate`). The w4 fixture test PASSES Gate 5, and a same-seed replay fails. |
| Real Gate 5 data (now stricter) | t2-ragbench still meets the replay criterion (two cross-seed replays). enterpriserag reads `60/60 × 1` without seed fields and fails: its old count included teacher replays. |
| Envelope chips | Workflows rail: `max_llm`, `max_know`, `max_svc` (> 0), models, `cascade` / `loop`; `+/item` only on the counts `per_item` affects. A spec whose envelope fails lists with `envelope=null`. |

## 4. Track C — code diet and microbenchmarks

| Stage | Engine LOC |
| --- | --- |
| Wave 13 start (`94a354a`) | 8,277 |
| + Tracks A + B | about +78 |
| Diet pass 1 (`49d3cc0`): one `_http.send` retry policy (`retry` / `delays` / `budget_s`), one pool-limit table, `ServiceNode` fail-soft base for Knowledge + Foundry, `client_error`, `tenant_key`, one children map in `views`, `TraceGraph` in `build`, `render.user_message` deleted | −24 |
| Diet pass 2 (`dbfee45`): cascade predicate from port refs, `Turn(Scratchpad)`, `intent._node`, dead `extract_strings(include_numbers=)` / `dump_json(redact=)` | about −30 |
| Review fixes (`VerifyOut`, criteria bounds, alias-free receipts, budget, envelope) | +22 |
| **Wave 13 end** | **8,320 (+43, +0.5%)**: target "flat or negative" **missed** |

**Why the target was missed.** Both diet passes checked every top-level symbol across `operad`, `apps`, `tests`, `benchmarks` and `scripts`, and found no more dead code. The remaining duplication is fixed by the spec format: merging spec-named internal classes, or replacing the `_from_spec` overrides, changes digests. Reaching flat would need line packing or the removal of contract docs.

**Contracts are byte-identical across both diet passes**, checked by script over 256 sections:
- spec JSON and digests for every pattern and archetype;
- `compile_plan` outputs;
- envelopes, Mermaid diagrams and io graphs;
- offline trace frames;
- llm / decision / knowledge / predict effect keys, with and without tenant and caller;
- the `operad openapi` sha;
- the Blamer-matched error texts.

**Microbenchmarks** (median of ≥ 5; base snapshot vs diet pass 1; two runs each)

| Benchmark | Before | After |
| --- | --- | --- |
| `import operad` (ms) | 194–199 | 193–202 |
| `Sequential(20)` (µs/node) | 8.1–9.6 | 8.0–8.2 |
| traced `Workflow(20)` (µs/step) | 12.2–12.3 | 11.7–12.4 |
| `Map(5000)` (µs/item) | 12.8–14.0 | 11.9–12.5 |
| `CassetteSession` load, 5,000 lines (ms) | 3.4–3.5 | 3.2–3.4 |
| `to_otel_spans`, 100 spans (µs/span) | 8.3–9.3 | 8.4–8.7 |
| `execution_envelope`, 104 nodes (ms) | 0.37–0.38 | 0.38–0.39 |

All within noise. Later commits touch no hot path; pass 2's contract check confirmed identical trace frames.

## 5. Review (R13: 11 findings, 10 fixed in `dd73d06`, 1 informational)

| Severity | Finding | Fix |
| --- | --- | --- |
| HIGH | Decision (screen) keys hashed run-relative `[C#]` aliases: identical hits bound later in a run (cascade frontier branch, fail-soft retry) missed the cassette and ran live. This explains the live cassette misses. | `receipt()` is alias-free (screen items, `HopAuditor` digests); writers keep aliased `receipts()` |
| HIGH | `_Verify` label casing (`Pass`) inverted P(pass); a missing answer raised `KeyError` | any-case labels; missing → 0 |
| MED | Verify state sent the whole input, the evidence twice, and fast's own confidence (anchoring) | bounded question, confidence-free answer |
| MED | An empty evidence map always failed verification | evidence clause only when something is cited |
| MED | Per-criterion scores were lost | `VerifyOut.criteria` |
| MED | Gate 5 did not check cross-seed replay | seed, miss and $0 checks; candidate-name match |
| LOW-MED | A paid call with no cost dropped its spend | charge the reservation |
| LOW | Empty or > 64 criteria crashed at run time; misleading chips; a failing envelope 500'd the listing; arbitrary `val60` split pick | build check; `per_item` by kind + `max_svc`; `envelope=null`; deterministic split |

**Cassette impact:** screen, `HopAuditor` and cascade-verify keys changed. Re-record local SearchScreenRead / IterativeRetrieve / cascade cassettes. The repo commits none.

## 6. LOC

| Area | Wave 13 start | Now |
| --- | --- | --- |
| Engine | 8,277 | 8,320 (+43) |
| Dashboard backend | 1,282 | 1,293 |
| Frontend `src` | — | +45 / −1 |
| Tests (`tests/engine`, `apps/dashboard/tests`) | — | +186 / −28 |

## 7. Open items

| # | Item | Owner |
| --- | --- | --- |
| 1 | **Gate evaluation slice.** The cascade needs questions where the frontier model fixes the fast model's errors; the current hard slice has retrieval misses that both repeat. Calibrate `verify.confidence_threshold` with `fit(mode="pareto")` on such data. | orch-optim |
| 2 | **Import-order bug:** importing `operad.train.pareto` (via `operad.optim.blamer`) before `operad.optim`'s lazy `__getattr__` leaves `operad.optim.pullback` bound to the submodule, so `from operad.optim import pullback` returns a module. Repro: `python -c "import operad.train.pareto, operad.optim as o; print(type(o.pullback))"` prints `module`. | orch-optim |
| 3 | Blamer `credit_path` for a selector-less Guard (cascade `escalate`); Predict/Solve outputs treated as evidence (carried from Wave 12) | orch-optim |
| 4 | enterpriserag Gate 5 replay evidence needs cross-seed fields (`pythonhashseed`, `recorded_pythonhashseed`) under the stricter rule | orch-optim |
| 5 | `FIRST_RESERVE_MICROUSD` values are estimates; revise when Foundry publishes prices. Foundry routes are still not live. | Foundry / engine |
| 6 | Engine LOC +43 vs the flat target (§4); the next cut needs a spec-format decision (shared `_from_spec`, merging spec-named internal classes) | engine, with a digest-break decision |
| 7 | Gateway llm/decision effect keys stay tenant-free (unlike Knowledge / Foundry); per-tenant replay attribution needs the tenant in the key | decision (carried) |
| 8 | Carried forward: idempotency store per process; auth in front of `/workflows/v1`; orch-optim `input_dump` image rebuilds | as before |
