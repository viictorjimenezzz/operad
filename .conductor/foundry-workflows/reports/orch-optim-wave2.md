# orch-optim — Wave 2 Report

**Branch:** `feature/workflows-optim`, base `a864c0e`. **Status:** `WAVE_2_DONE`.

- **Passed:**
  - Gate 3 localization (91.7%) and repair (10/12, 0 collateral edits).
  - Gate 5 replay parity on both suites.
  - **Gate 5 cost and quality on enterpriserag:** −63.6% µ$ at −0.6 pp holdout.
- **Not passed:**
  - Gate 1 (no decisive B > A win).
  - Gate 4 (0 promotions on either suite).
  - Gate 5 on t2 (−24.5%, −1.5 pp).
  - Gate 5 p95 (model latency rose on both suites).
  - Gate 3 abstention precision (80% vs 90%).
- **Blocked:** everything on legalbench-rag, by Compass `/knowledge/search` 503s.

Every number below comes from a real live run, or from a $0 cassette replay of one. All live runs were recorded under `record_missing`. No benchmark was tuned on val or holdout: seeds were developed on train, and val and holdout were each run once per frozen design.

## 1. Commits

| Commit | Content |
| --- | --- |
| `4fde53a` | `benchmarks/foundry_workflows/harness.py`: shared cassette runner over `operad.eval` (suite scorer + `CitationGroundingLoss`, memoised enterprise judge, results JSON) |
| `d3f0b30` | **B1–B4 + Studio hooks** in `operad/{eval,optim,train}` |
| `203f47b` | **Artemis**: `apps/uthereal` as a declarative `Module` graph (app 5.6k → 1.7k LOC, tests 3.4k → 0.3k, 13 green) |
| `0f50b74`, `09e97a9`, `4555b22` | Seed workflows (Baseline B): `workflows/{t2,enterprise,legal}.py` |
| `671d60c` | Hygiene: `UTHEREAL_ROOT`; judge `store:false` + `prompt_cache_key`; cassette-backed Baseline A with `--retry-errors` |
| `d9d223d` | Baseline C ablation (enterpriserag) |
| `cff133a` | Enterprise read-determinism fix (fixes cassette replay misses) |
| `d177396`, `92e2132` | Gate 3 suite + live results; library fixes (partial traces, `gold_answer_text`, leak constants, leaf-targeted external verdicts, `fit(concurrency=)`, Pareto `requires_grad`); Gate 3 re-measured |
| `1435b38` | Gate 4/5 on t2-ragbench + replay parity |
| `c586370` | Adversarial-review fixes: proposable pullback, safe calibration, NaN-proof promotion pairing, errored-run cost |
| _this commit_ | enterpriserag Gate 4/5 results (`fit_runs.py` enterpriserag line) + this report |

**Tests:** `uv run --no-sync pytest tests -q` gives **211 passed**, of which `tests/optim` is 73. `apps/uthereal` has 13 passed. `import operad, operad.train` works.

## 2. Library: what B1–B4 now do (`operad/{eval,optim,train}`)

- **B1 (`fit.py`), multi-fidelity gating:**
  - Val is split, deterministically and stratified, into a canary of ≤8 samples and the rest.
  - On the canary, a candidate is rejected if grounding vetoes rise or Δ ≤ −0.02. Only survivors run the rest of val.
  - The promotion bootstrap (B=2000) runs on the full val, on the champion's ids. A sample the candidate left unrated counts as 0.
  - `cassette_path=` is supported on `fit` and `repair`.
  - In a unit test, a bad candidate cost 8 runs instead of 16. In t2's live Gate 4, one canary rejection skipped 16 val runs.
- **B2, blame taxonomy and dispatch:**
  - Failure tags are a closed set of 7.
  - Clipping keeps 220 chars of head and 220 of tail, and uses `trace.full_prompt(frame)`.
  - `pullback` dispatches by tag:
    - `retrieval_miss` → proposable `top_k`/`mode` hyperparameters, else the upstream planner;
    - `decision_boundary` → `criteria`/`axes`/`confidence_threshold`;
    - `capacity` → `.config`, falling back to prompt params when no proposable config route exists.
  - `propose()` handles dict `criteria`/`axes` and constrained `HyperParameter`s, with `LeakageGuard` on every string leaf.
- **B3 (`pareto.py`), compression:**
  - `confidence_threshold` calibration is $0, with no workflow or LLM calls (asserted). It only considers thresholds at or above the current one, uses the same confidence the leaf escalates on, and is re-gated on val.
  - Downshift candidates are ranked by `cost_share / (1 + blame_count)`.
  - Moves: model tier, then `reasoning_effort` high→medium→low, then `top_k` halved down to 8. Each is followed by teacher-trace distillation of demos from train.
- **B4, hard anchors and rule compression:**
  - Anchors are the hardest passing samples in the same stratum: lowest score, then entropy, then Jaccard similarity to the failures.
  - The `RewriteAgent` is told to refine or merge rules before appending.
  - The example miner scores candidates by coverage + 0.5·hardness.
- **Hooks:**
  - `operad.train.blame(wf, output, …)`, plus `on_event` on `fit` and `repair`.
  - A configurable `pass_threshold`.
  - Blamer and rewriter spend is charged to `Budget`.
- **Correctness:** two independent adversarial reviews and the live Gate 3/4 runs surfaced 17 library defects, all fixed (`92e2132`, `c586370`). One is still open and is engine-side (§7, E3).

## 3. Gate 1: seed workflows (B) vs monolithic Baseline A (val)

| Suite | A (gpt-6-luna tool loop) | B (seed `Module` workflow) | Paired B−A | Cost µ$/q A → B | p50 / p95 A → B |
| --- | --- | --- | --- | --- | --- |
| t2-ragbench (n=24) | 0.7083 (ConvFinQA 0.286) | **0.6667** committed b_seed (2 search-503 errors; 0.7083 on the clean rerun in fit_seed); ConvFinQA 0.143 | −0.042, p≥0 = 0.30 (n.s.) | 653 → 535 (−18%) | 30.3 s / 43.8 s → 30.6 s / 94.8 s (live search contention) |
| enterpriserag (n=30) | 0.6976 | **0.7304**; constrained 1.00 (vs 0.42), intra-doc 1.00 (vs 0.67), project_related 0.23 (vs 0.42) | +0.033, p≥0 = 0.64 (Yellow) | 1,690 → 974 (−42%) | 63.2 s / 157.5 s → 55.7 s / 144.5 s |
| legalbench-rag (n=24) | **not measured** (search 503) | **not measured** (`LegalSpanWorkflow` built and passes an offline end-to-end check) | — | — | — |

**Verdict: Gate 1 NOT MET.** Both measured suites are cheaper and enterprise quality is slightly up, but neither shows a decisive quality win.

**Grounding:** 1.00, with 0 `CitationGroundingLoss` vetoes, in every arm. When retrieval replays from the cassette, enterprise p50 is 3.7 s. Live latency is dominated by contended upstream search (8–90 s per call).

## 4. Gate 2: epistemic decay and Baseline C (enterpriserag val, n=30)

| Arm | fact_score | Grounding | Vetoes | False abstention | Mean µ$ |
| --- | --- | --- | --- | --- | --- |
| B replay (seed, `DraftAuditor` fast-finalize) | 0.7165 | 1.00 | 0 | 0.200 | 1,000 |
| C (seed + blind fresh-context luna rewriter) | 0.7343 | 1.00 | 0 | 0.167 | 1,143 |

- **C − B:** +0.018, 95% CI [−0.014, +0.056]. This is a **tie**. The library's verdict says Green because p≥0 = 0.861; the CI includes zero.
- **No decay:** zero epistemic decay in either arm. The −2.88/−8.54 pp penalty for blind rewriters (law 1) does **not** reproduce on this seed, because the rewriter kept the verified `[C#]` markers.
- **Yellow paths:** `info_not_found` abstention is 1.00 in A, B and C.
- **Verdict:** Gate 2's grounding criterion **holds**: 0% fabricated `[C#]` and 0 quote-boundary vetoes across every live run this wave. The decay-penalty hypothesis is not supported.

## 5. Gate 3: Blamer and `repair()` (41 live failing train traces on t2 + enterprise; Blamer on gpt-6.1-terra)

| Metric | Target | Before fixes | After fixes (same 41 cases) | Verdict |
| --- | --- | --- | --- | --- |
| Top-1 localization (24 planted node faults) | ≥85% | 87.5% | **91.7%** (cone 91.7%; no-LLM 54.2% → 62.5%) | **PASS** |
| Abstention precision, data_gap / control_flow / no_fault | ≥90% | 80.0% (recall 61.5%) | **80.0%** (recall 61.5%) | FAIL |
| Any structural abstention, precision / recall | — | 100% / 70.6% | 100% / 70.6% | — |
| `repair()`: fixed / rolled back / collateral edits / promoted canary regressions | 0 collateral | 9 / 3 / 0 / 0 | **10 / 2 / 0 / 0**; pinned_rules intact 12/12 | **PASS** |

- **Confusion after fixes:** control_flow 4/4, no_fault 4/4, external_service 2/4, data_gap 0/5. The 5 data_gaps are all blamed on a retrieval node: the deterministic flag now fires on 3/5 (was 1/5), but the BlamerAgent overrides it.
- **Enterprise external_service:** two cases read as control_flow, because the seed's `SafeSearch` swallows 503s, so no frame records an error.
- **Seeds are robust to planted defects:** 52 of 76 planted single-parameter defects never failed a run and were excluded. Of the 24 actionable cases, 21 are writer nodes.
- **What's synthetic:** the planted defects, data_gap via withheld gold docs, injected 503s, control_flow via budget exhaustion, and no_fault via re-rating. All LLM and retrieval effects are live, recorded once.
- **Wave 3 fix for abstention:** make the deterministic data_gap screen authoritative when it fires, or give the BlamerAgent the coverage result explicitly.

## 6. Gate 4 and Gate 5 (live `fit`)

### Gate 4: `fit(mode="quality")` (train → val gate → holdout once)

| Suite | Steps | val: A / B seed / fit | Promotions | holdout: seed vs fit | Verdict |
| --- | --- | --- | --- | --- | --- |
| t2-ragbench | 8 × mb 8 | 0.7083 / 0.7083 / 0.7083 | 0 (7 Yellow, 1 canary-rejected, 1 data_gap) | 0.5758 vs 0.5758 (Δ 0, CI [0, 0]) | FAIL |
| enterpriserag | 8 × mb 8 | 0.6976 / 0.7165 / 0.7165 | 0 (7/8 canary-rejected, 154 val runs skipped; 1 Yellow) | 0.6439 vs 0.6439 (Δ 0, CI [0, 0]) | FAIL |

**Why nothing was promoted (Wave 3 priority).** Rejecting candidates was correct here; what failed is that no candidate was good enough to promote.
1. **The bottleneck has no parameters.** On t2 the failures are rounding and scale formatting inside `compose`, a `Fn` node. The Blamer credits the writer prompt, which can't fix them.
2. **The gate can't see small gains on this val.** With 24–30 val samples, Green (p≥0 ≥ 0.85, ties counting half) needs several net wins in a single step. The candidates were neutral, at 7×0.7083.
3. **0 demos were mined**, because few train runs pass at the 0.8 bar.
4. **The canary floor is too tight for judge-scored metrics (enterpriserag).**
   - The champion's canary replays from the cassette, while each candidate re-generates its answers live.
   - On a judge-scored metric, one changed answer moves an 8-sample canary by 4–15 pp, far past the −0.02 floor.
   - The fix is a noise-aware floor, e.g. a bootstrap CI or a one-sample tolerance.

All three are actionable (§8).

### Gate 5: `fit(mode="pareto")` (teacher = all LLM leaves on gpt-6.1-terra) and cassette determinism

| Suite | Teacher → candidate, val | Holdout quality | Mean µ$/q, holdout | Cost cut | Model-latency p95, holdout | Verdict |
| --- | --- | --- | --- | --- | --- | --- |
| t2-ragbench | 0.750 → 0.750 | 0.5606 → 0.5455 (Δ −1.5 pp, CI [−4.5, 0]) | 4,312 → 3,258 | **−24.5%** | 5.8 s → 6.7 s (+14%) | FAIL (target ≥45%, ≥ −1.0 pp) |
| enterpriserag | 0.7886 → 0.7884 (Δ −0.03 pp) | 0.6805 → 0.6745 (Δ −0.6 pp, CI [−5.5, +3.6]) | 7,733 → 2,818 | **−63.6%** | 12.3 s → 16.4 s (+34%); wall-clock p95 −67%, but the candidate replayed retrieval, so not comparable | **cost and quality PASS (≥45%, ≥ −1.0 pp); p95 FAIL** |

- **t2 front:** 4 members. Teacher; planner→luna; that + `top_k` 8; and writer→luna. Writer→luna is 65% cheaper but costs −4.2 pp on val, so it was rejected.
- **t2 chosen candidate edits:** planner on luna, plus 3 train demos, threshold 0.70 → 0.90, and `top_k` 16 → 8.
- **enterpriserag chosen candidate:** exactly one edit, `answer.loop.body.writer.config` → gpt-6-luna. Moving the writer down a tier was the lever, as the t2 forensics predicted.
- **enterpriserag teacher (terra) vs luna seed on holdout:** 0.6805 vs 0.6439. The frontier tier helps out of sample as well.
- **Replay byte-parity (`holdout_pareto_candidate`, replay mode): PASS on both suites.**
  - **t2:** scorecard and summary identical; 66/66 traces match on `spec_digest` and `hash_content`; 0 misses, $0.
  - **enterpriserag:** scorecard identical; 60/60 traces match; 0 misses, $0. The only summary difference is `judge_cost_microusd`, because memoised judge hits cost $0.
  - This holds **only with a fixed `PYTHONHASHSEED`** (engine issue E1).
- **Leaks and vetoes:** `LeakageGuard.from_samples(train)` reports 0 violations on every final trainable string. Every demo id is from train. 0 grounding vetoes in every Gate 4/5 run.

## 7. Engine issues for the Coordinator (verified; we did not edit engine code)

| # | File:line | Defect | Fix |
| --- | --- | --- | --- |
| E1 | `operad/platform/sidecar.py:~240` `window()` | Focus tokens come from a `set`, sorted by length only, so tie order depends on `PYTHONHASHSEED`. Writer prompts then differ across processes and replays miss. | `key=lambda t: (-len(t), t)` |
| E2 | `operad/runtime/effects.py:51` | Failed effects aren't recorded, so a call that failed while recording (then swallowed by `SafeSearch`) goes live on replay. | Record `{error,status}` and re-raise it on replay, as tools already do. |
| E3 | `runtime/effects.py:61-64` | Replayed calls carry their recorded cost, so `Budget` overstates spend (t2 Gate 4 reported 549k vs ~491k live). | Add `TraceFrame.replayed_cost_microusd` and set it when the response came from the cassette. `Budget.charge` then subtracts it. |
| E4 | `operad/agents/leaves.py:260` | The DecisionBatchScorer trace omits axis criteria, so the Blamer can't see an inverted screen (2 Gate 3 misses). | Include `criteria` in `input_dump`. |
| E5 | `knowledge.py:301` | Results from the hybrid→lexical fallback are recorded permanently (10 t2 holdout searches were cached in degraded mode). | Don't cache fallback results, or key them by mode. |
| E6 | `KnowledgeSearch` / `KnowledgeTabular` | Raise on a persistent 503 or rejected SQL, which kills the sample. Every seed wraps them in `Safe*`. | A fail-soft option that records `frame.error`; this would also let the Blamer detect external_service. |
| E7 | `SearchScreenRead` | Can't filter by source or object kind, `approve` only reads a `relevance` axis, receipts are clipped to 220 chars and carry no title. | Use the configured axes, add a `source`/`kinds` filter, add titles to receipts. |
| E8 | `Router` | Requires a `label` field, so Artemis uses `Guard`, and the Blamer can't credit a Guard's unfired branch. | — |
| E9 | `Configuration` | Allows `reasoning_effort="minimal"`, which `gpt-6-luna` rejects. | — |
| E10 | Tool cassette keys | Use `fn.__module__`, which is `__main__` under `python -m`. | — |
| E11 | Studio (`apps/dashboard`, engine-owned) | `test_studio.py:116` still expects `/blame` to return 501. The `repair`/`fit` endpoints need a server-side registry of criteria, rewriters and canaries (a JSON body can't carry them). | Update the assertion; add the registry. |

## 8. Top failure forensics, to guide Wave 3

1. **Make fit able to win.** Also make the B1 canary floor noise-aware (§6, cause 4).
   - (a) Expose formatting and composition knobs as parameters (a `compose` template, or a final formatter `Agent`), so a format-bound failure has something to edit.
   - (b) Pool gating evidence: either gate on train-holdout-of-minibatch plus val, or use a larger val (dev100-style for enterprise), so a +1–2-sample improvement can register.
   - (c) Lower the miner's pass bar for demos, or bootstrap demos from repaired traces.
2. **Make Pareto compression work:**
   - (a) Route on `needs_escalation`, so calibrated thresholds actually cut cost.
   - (b) Use real wall-clock p95 for the latency objective (not replay-zero latency) and choose the candidate within fit's own gate.
   - (c) Downshift the writer with teacher distillation **before** gating. writer→luna was the main lever: 63.6% on enterpriserag (accepted), 65% on t2 (rejected at −4.2 pp).
3. **Gate 3 abstention:** make the data_gap screen authoritative; record swallowed 503s on frames (E6).
4. **t2 accuracy:**
   - ConvFinQA (0.14–0.29) is the stratum to fix.
   - The SQL branch was cited in 0/24 train answers.
   - The hub's verified-gold accuracy (0.95) is far above the official tolerance score (0.67–0.71), so many misses are relabelled golds or ratio-vs-percent convention mismatches.
5. **Enterprise accuracy:**
   - project_related (0.23) and multi-part questions fail when one part is never retrieved.
   - Paraphrased semantic questions resolve to a similar but wrong entity.
6. **legalbench-rag:** run Baseline A (`baseline_a --suite legalbench-rag --split val --retry-errors`) and the `LegalSpanWorkflow` seed as soon as fresh-query Compass search is healthy. Probes must use fresh queries: a repeated query is answered from the bridge cache in about 1 ms and hides the outage.

## 9. Spend and hygiene

- **Spend:** about $5.0 of live gateway spend this wave across all agents (seeds ~$0.3, Gate 3 ~$1.0, t2 Gate 4/5 ~$1.58, enterprise Gate 4/5 $1.92 incl. $0.07 judge, Baseline C ~$0.07, legal ~$0.01).
- **Secrets:** zero on disk. Cassettes are keyed only on method/url/body and are gitignored under `benchmarks/foundry_workflows/cassettes/`.
- **Bridge:** never restarted by us. Someone else restarted it at 22:05 CET.
- **Workspace:** no throwaway scripts remain in the repo. Diagnostic scripts live only in the session scratchpad.
