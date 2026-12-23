# orch-engine — Wave 16 Completion Report

Branch `feature/workflows-engine`, base `2ab6c64`.

| Commit | Content |
| --- | --- |
| `1c16a84` | Track B1: schema-robust agent output (first-object parse, one repair call, HopAuditor fallback); F6 forensics |
| `fe2dcbb` | Track C1: Studio parses all real W1–W4 results; Gate 5 PASS on real t2 data |
| `735f35b` | Track A: delete `check_completeness`; add `EvidenceDistiller` (candidate) |
| `06dae84` | Track B2 diet: 8,299 → 8,098 LOC |
| `7f23a20` | Delete `EvidenceDistiller` (live A/B: no lift) |
| `f4496e0` | Review fixes (9) |
| `8041de8` | ASD-STE100 docs (3 READMEs) |
| (this report) | — |

## 1. Exit gate

| Check | Result |
| --- | --- |
| `import operad, operad.eval, operad.optim, operad.train` | ok; `import operad` median **0.05 s** (9 fresh processes; the diet agent measured 54 ms whole-process); `fastapi` not loaded |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **426 passed** (`tests/optim`: 86 passed) |
| `ruff check --select F` (engine packages, cli, `apps/dashboard`, `tests/engine`) | **0 findings** |
| `pnpm typecheck / lint / build` | not run: frontend not touched this wave (the existing `dist` is served) |
| Headless Chrome, 5 rails, **real merged `benchmarks/foundry_workflows/`** | **pass, 0 console errors**; `/benchmarks`: 10 suites, 107 rows, 10 Pareto SVGs; Vision Gates **pending / pending / pass / fail / PASS** |
| `operad openapi` | OpenAPI 3.1.0, byte-identical over 2 runs |
| **Engine LOC** | **8,040 ≤ 8,100** (no line packing; §4) |
| README Python blocks | all 7 run offline |
| Throwaway files | removed by literal path; `/private/tmp/claude-501/{l16a,l16k,c16a,d16,d16d}` no longer exist; a stray empty `apps/dashboard/.venv` (created by a sub-agent, untracked) removed by literal path; `git status` clean |

## 2. Track A — delete `check_completeness`; `EvidenceDistiller` A/B

**Deleted:** `check_completeness`, `completeness_criteria`, `completeness_threshold`, `DEFAULT_COMPLETENESS`, `_Coverage`, the loop branch and build hook, tests and docs (−73 LOC).
- `_Verify`'s hooks fold back.
- ConfidenceCascade decision keys and digests are unchanged, and a `question` field is still sent whole.
- The only remaining mention is a `TypeError` test asserting the argument is gone.

**Candidate built:** `EvidenceDistiller(max_windows=None, extract=True)` (+65 LOC).
- An `extract` step (luna, reasoning none) lists one cited atomic fact per item, each with its qualifier.
- A $0 `keep` step drops facts that cite windows not shown, then keeps only the windows the facts cite.
- `extract=False` turns it into a plain window cap.

**Live paired proof** on the exact 10 hardest enterpriserag questions (0384/0390/0399/0409, 0341/0349/0360, 0194/0195/0198).
- **Plan:** `from_intent` → `SearchScreenRead(exceptions, expand, deep)` → `VerifiedSynthesizer` (luna), compiled once.
- **Identical retrieval:** each arm ran on a copy of BASE's per-question cassette with `record_missing` + `replay_errors=True`. Retrieval live cost was 0, windows were identical 10/10, and only `llm` lines were new.

| Arm | fact_score (constr / proj / sem) | Vetoes | cited_recall | µ$/q (Δ) | synth p50 / p95 |
| --- | --- | --- | --- | --- | --- |
| BASE | **0.662** (.753 / .314 / .889) | 0 | .867 | 1,620 | 4.7 / 10.0 s |
| DISTILL | 0.687 (.877 / .289 / .833) | 0 | .867 | 2,096 (+475, +29%) | 8.2 / 15.9 s |
| CAP12 (`max_windows=12`, no extract) | 0.569 (.706 / .122 / .833) | 0 | .683 | 1,156 (−29%) | 5.1 / 5.9 s |
| DFULL (facts beside all windows; the one sharper variant) | 0.685 | 0 | .867 | 2,041 (+26%) | 8.6 / 14.8 s |
| NOISE (BASE re-draft) | 0.655 | 0 | .867 | — | — |

- **Class-(a) recovery:** of 8 gold facts that were in BASE's evidence but missing from its answer, the arms recovered DISTILL 5/8, CAP12 3/8, DFULL 3/8, NOISE 3/8.
- **BASE facts lost:** DISTILL 4, CAP12 13, DFULL 4, NOISE 6.
- **Fabrication:** the extractor fabricated 0 aliases in 20 runs.
- **Extract cost:** 991 µ$/q, more than the writer it feeds (417 µ$/q), because it reads all ~45 windows.

**Verdict: not shipped (deleted in `7f23a20`).**
- DISTILL's +0.025 and DFULL's +0.023 fall inside the ±0.05 re-draft noise band (mean per-question swing 0.185). Neither is a pareto gain: both add +26–29% cost and +3.5 s p50.
- CAP12 loses quality.
- DISTILL's 5/8 class-(a) recovery is suggestive on 8 facts only. Its losses come from pruning the writer down to fact-cited windows.
- Under the brief's keep rule, the class-(a) omission bottleneck stays open, and neither post-hoc auditing (W15) nor pre-writer distillation (W16) moves it at n = 10.

## 3. Track B — F6 HopAuditor robustness and engine LOC

**F6 forensics:**
- **One failure shape:** all 18 HopAudit failures in `w4*.frames.*.traces.json` are `Invalid JSON: trailing characters`. Each is a complete first object, then junk text (`<\/final>`, stray tokens), then a copy.
- **Already fixed:** Wave 14's `raw_decode` parse (`1c54819`) handles this. The W4 frames runs used an engine that predates it (`1c54819` is not an ancestor of the W4 results commit).
- **Check:** all 469 recorded HopAudit replies parse on today's trunk. The brief's "even after raw_decode" premise was wrong.

**Hardening shipped anyway** (the brief requires that a malformed audit never abort a run):

| Element | Rule |
| --- | --- |
| `Agent._parse` | Each `{` is tried until one decodes to an object: fences, preamble (including non-JSON braces) and trailing text are tolerated |
| Repair call | A reply that fails validation gets one repair call. It is built on the last request actually sent (tool history, tools, raised cap), goes through `_generate`, uses stable `loc: type` error text, and is charged and recorded. The 2x truncation retry fires at most once per invocation. |
| Max calls per `Agent` invocation | `2 × (1 + max_tool_rounds)`, +1 with `max_output_tokens`; `execution_envelope` counts exactly this, so `max_llm_calls` is a hard bound again |
| HopAuditor fallback | When the repair fails or the output is truncated: `sufficient=True`, no query (the loop stops, evidence is kept). The frame stays ok with the note `hop audit unparsable (fallback: stop)`. It is deliberately **not** an `external_service:` note, so the Blamer's node-fault path still sees a broken auditor. |
| Cassette keys | Well-formed replies are unchanged; repair-call keys are new |

**Engine LOC: 8,285 → 8,040.**

| Step | LOC |
| --- | --- |
| Wave 16 start | 8,285 |
| + Track B hardening | +22 |
| − `check_completeness` / + `EvidenceDistiller` | −73 / +65 |
| Diet (`06dae84`) | −201: **~42 code** (`supports_reasoning` folded, `ContextVar.get` aliases, three `NotImplementedError` hooks, `_sidecar()` inlined, ToolNode `_spec_fields`, `Loop` reuses `Map._trace_graph`); **~159 docstrings** shortened to contract + a README pointer (AGENTS.md §7) |
| − `EvidenceDistiller` | −62 |
| Review fixes | +4 |
| **Wave 16 end** | **8,040** |

- **Honest split:** about 80% of the diet is docstring compression. Every pointer was checked: 26 docstring → README pointers resolve, and the docs side was fixed for 2.
- **Not touched by the diet:** pydantic, archetype-first-line, tool and route docstrings, because they feed schemas, prompts and OpenAPI.
- **Contracts:** a script over 102 cases and 1,052 trace records found them identical.
- **Microbenchmarks:** flat. Minimums before → after: Sequential(20) 9.22 → 7.92 µs/node, Workflow(20) 13.8 → 14.4 µs/step, Map(5000) 19.1 → 19.4 µs/item, cassette 5k load 4.31 → 4.29 ms, `to_otel_spans` 16.4 → 14.6 µs/span, envelope over 104 nodes 0.633 → 0.632 ms. Machine load average was 16–26, so medians are noisy.

## 4. Track C — Studio on real Wave 4 results; patch-turn KV cache

**Real results:** 288 files under `baselines/` + `results/` parse with **0 errors** (3 failed before `fe2dcbb`).
- **Arms:** 106 arm files.
- **Optimizer runs:** 7 `fit_quality`, 6 `pareto_fit`.
- **Gate evidence:** 4 `gate3`, 5 `holdout_gate4`, 5 `holdout_gate5`, 14 `replay_parity`.
- **Skipped records:** 141, including traces, `.blocked.json` and `_probe.json`.

**Fixes needed:**
- `w4b_` and multi-segment run variants (`w4b_axes_`) are recognised; `wNb_` ranks after `wN_`.
- `.blocked.json` and `_probe.json` are skipped records.
- Fits attach to `split or val_split` (enterpriserag val60).
- Gate 4 and Gate 5 pair with the fit run and replays of the same prefix; frames is now in Gate 4.

**Vision Gates on real data:**

| Gate | Status | Basis |
| --- | --- | --- |
| 1 | pending | Cost and latency beat Baseline A; no paired bootstrap against A |
| 2 | pending | Grounding 1.0 over 75 arms, 0 vetoes in 10 holdouts; three criteria have no evidence file |
| 3 | pass | 86.7% top-1, 95.0 precision, 16/16 pinned rules intact |
| 4 | fail | No suite Green on holdout. t2 +0.0 pp; enterpriserag +2.3 pp [−4.9, +9.1] (val60 +17.4 pp Green); frames +0.0 pp [−12.5, +12.5] |
| **5** | **PASS** | t2-ragbench `w4_holdout_gate5`: cost cut 0.771 (2,843 → 651 µ$; threshold ≥ 0.45); `ci_low` 0.0 (≥ −0.01; quality 0.970 → 0.985); model p95 cut 0.1605; replay 66/66 × 2 at seeds 4242 / 7 vs recorded seed 1, no misses, $0. The reviewer re-derived every criterion from the raw files. |

Chrome on the real directory: the Gate 5 badge text and `data-status` are `pass`; the enterpriserag val60 card shows its `w4_*` rows and 2 fit lines; all `w4b_*` frames rows appear; Pareto point counts equal row counts; 0 console errors.

**Patch-turn KV cache (live; no replay seeding).** 6 draft → patch runs (5 luna, 1 terra at low effort), each followed by an identical re-send of the draft as a control.

| Call | Cached / input tokens |
| --- | --- |
| Patch turn | **0 / ~4,930 (6/6)** |
| Byte-identical draft re-send (control) | 4,836 / 4,839 (6/6) |

- **Client side is correct:** draft and patch share ~98% of the rendered prompt (22.9k of ~23.3k chars) and the same `prompt_cache_key`.
- **Gateway behaviour:** it caches **exact prompts only**, so a patch turn costs a full call (luna ≈ 800 µ$ vs ≈ 175–283 µ$ with a cache hit).
- **Not reproduced:** the brief's 10.6× figure. It most likely came from exact-duplicate calls (replays / re-sends). No engine defect.

## 5. Review (R16: 9 findings, all fixed in `f4496e0`)

| Severity | Finding | Fix |
| --- | --- | --- |
| HIGH | The HopAuditor fallback's `external_service:` note made the Blamer abstain, hiding a broken auditor | node-fault-visible note |
| MED | The repair turn dropped the tool history and tools, and bypassed `_generate` | built on the last request sent; goes through `_generate` |
| MED | The envelope no longer counted the repair call (not a hard bound) | `2 × (1 + tool rounds)` (+1) |
| LOW-MED | The repair reset the raised truncation cap (up to 4 calls) | the raised cap carries; one retry per invocation |
| LOW | `_parse` tried only the first `{`; repair text depended on pydantic's wording; the fallback missed truncation; `w4b_` ranked equal to `w4_`; single-segment variants only | all fixed |

The diet and the deletions were checked clean: alias semantics, no leftovers, ConfidenceCascade keys, prompt-feeding docstrings unchanged.

## 6. Open items

| # | Item | Owner |
| --- | --- | --- |
| 1 | **The class-(a) synthesis-omission bottleneck is still open.** Post-hoc audit (W15) and pre-writer distillation (W16) are both inside noise at n = 10. A larger slice is needed to see effects of about 0.03, or a writer-side change (e.g. a stronger writer tier on the hard stratum only, via `ConfidenceCascade`). | engine + orch-optim |
| 2 | Optional: a dedicated Blamer class for `(fallback:` notes, and a Studio flag on ok frames that carry an error note | orch-optim / Studio |
| 3 | Studio shows `.blocked.json` fit records only as skipped; a "blocked fit" row would surface the frames W4 "0 proposals" state | Studio |
| 4 | Patch turns get no prompt-cache discount from the gateway (exact-match caching only); budget the patch turn at full price | program note |
| 5 | Carried forward: thread `replay_errors` into orch-optim fit/repair; `evaluate.py` must catch `WorkflowPaused`; `pareto.calibrate` edge cases; `operad.optim.pullback` shadowing; Gate 4 has no Green holdout; Foundry routes not live; per-process idempotency store; auth in front of `/workflows/v1` (deploy `--service-only`). | as before |
