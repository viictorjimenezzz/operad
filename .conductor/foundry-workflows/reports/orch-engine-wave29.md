# orch-engine — Wave 29 Completion Report

Branch `feature/workflows-engine`, base `d31a4a8` (Optim Wave 9 merged).

| Commit | Content |
| --- | --- |
| (this commit) | Track B: the Studio README live-check row is now Wave 9; this report (Track A forensics) |

**No engine change.** Track A found no non-determinism, so no code changed (Wave 29 rule: no speculative churn).

## 1. Exit gate

| Check | Result |
| --- | --- |
| `python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` | ok; `fastapi` and `httpx` not loaded by `import operad` |
| `import operad` cumulative | median **1.9 ms** over 11 samples (≤ 5 ms; machine load average 13) |
| `pytest tests/ apps/dashboard/tests` / `apps/uthereal/tests` / `tests/optim` | **606** / **13** / **126** passed (606 + 13 = the 619 in the dispatch) |
| `ruff check --select F` (engine packages, cli, `apps/dashboard`, `tests/engine`; via `uvx`) | **0 findings** |
| Headless Chrome, live `operad studio`, 6 routes | **0 console, page or log errors, 0 failed requests**; DOM = `/api/benchmarks` on all **54** gate rows (§3) |
| **Engine LOC** | **8,145 ≤ 8,150** (unchanged) |
| Throwaway files | No repo-adjacent `/tmp` dirs were created. All forensic copies, scripts, the Chrome profile and the Studio data dir are in this session's scratchpad (`…/scratchpad/w29`). Per the standing rule, the scratchpad is left alone (no deletes). Studio and Chrome were stopped; 0 listeners on `:18797` / `:18798`. `git status` clean. |

## 2. Track A — `med_all_1377` forensics

**Verdict:**
- **Cause:** an intended engine behavior change, Engine Wave 27 Track A (`322161d`, bound-range / list expansion in `VerifiedSynthesizer`).
- **Not the cause:** two different live captures, or an engine or cassette non-determinism bug.
- **Replay:** 100% deterministic.
- **Correction to the Wave 9 guess:** the extra W8 call was **one** `VerifiedSynthesizer` patch turn (a terra writer call), not about 3 planner calls.

### 2.1 Evidence

**1. The sidecars.**
- In `w8_pareto_teacher.graphrag-medical.val.traces.json` vs `w9_…`, only 1 of the 40 traces differs: `med_all_1377`.
- That trace has the same `spec_digest` (`a5dcc7c4…`) and the same `hash_content` (the answer). Only `model_latency_ms` differs: 5,531.0 vs 3,817.4.
- The cost totals differ by exactly 1,557 µ$ (206,280 vs 204,723). Both runs were full replays (`wall_s` 0.2).

**2. The cassettes.** I read copies of `operad-optim/.../cassettes/w{8,9}_pareto.graphrag-medical.jsonl.gz`, opened read-only.
- W9 holds all 2,508 W8 entries, byte-identical, plus 81 new `llm` entries (the W9 candidates).
- Neither file has duplicate keys.
- So W9's replay could hit every W8 entry, and the difference must come from the requests the workflow made.

**3. A controlled replay** of `med_all_1377`.
- **Teacher:** rebuilt exactly as `fit_runs.teacher`; spec digest `a5dcc7c4…` matches both sidecars.
- **Mode:** strict `replay` on the cassette copies.
- **Matrix:** 2 engines × 2 cassettes × 2 `PYTHONHASHSEED` values (1, 2). W8 ran with seed `1`, W9 with `random`.
- **"pre-W27" snapshot:** `git archive 73d55a3 operad benchmarks`, the trunk the W8 pareto run used.

| Engine | Cassette | Seed | LLM frames | Cost µ$ | Answer sha |
| --- | --- | --- | --- | --- | --- |
| HEAD | W8 / W9 | 1 / 2 | 3 (planner, screen, writer) | **4,725** | `3bf95a4a…` |
| pre-W27 | W8 / W9 | 1 / 2 | 4 (planner, screen, **writer ×2**) | **6,282** | `3bf95a4a…` |

- **Determinism:** each cell gives the same result for both cassettes and both seeds, so neither the cassette nor set iteration nor hash seed changes the path. Map / Parallel ordering is also stable.
- **What changes the path:** only the engine version.

**4. The frames of the pre-W27 run:**
- **Writer draft 1:** 5 comma-list markers, all aliases bound: `[C1, C2]`, `[C2, C35]` ×3, `[C1, C36]`.
- **Pre-W27 `DraftAuditor` (Wave 25 rule):** one error: `Write each citation as its own bracketed tag (e.g. [C38] [C39]), never ranges or comma/semicolon lists: [C1, C2] [C2, C35] [C2, C35] [C2, C35] [C1, C36].`
- **Patch turn (writer draft 2):** the same text with 12 single tags; the audit passes.
- **The patch-turn entry in the W8 cassette:** `gpt-6.1-terra`, **1,557 µ$**, **1,713.6 ms**, 210 output tokens. This is exactly the sidecar gap: 5,531.0 − 3,817.4 = 1,713.6 ms, and 6,282 − 4,725 = 1,557 µ$.
- **HEAD (Wave 27):** `ArtifactSidecar.expand` splits the same bound lists at $0, so the audit passes on draft 1 and there is no patch turn.
- **Same answer:** the final answer hash is the same under both engines, because the patch turn and the expansion give the same text.

### 2.2 Consequences for orch-optim

| # | Item |
| --- | --- |
| 1 | Recordings made before Wave 27 (W8 and older teacher / seed sidecars) include patch turns that the current engine skips. **Compare latency and cost only within one engine version.** The W9 teacher bar (p95 4,424 ms, 5,118 µ$ mean) is the correct one for the current engine. |
| 2 | "Record the teacher twice and take the median per sample" (Optim W9 next step 1) is not needed for this case: the replay is deterministic. Re-replaying an older recording on the current engine gives the current engine's path at $0, if the entries it needs are in the cassette. |
| 3 | The W8 Gate 5 graphrag rows (model p95 +0.4%) compare a teacher and a candidate that were both replayed on the pre-W27 engine. They are internally consistent, but a re-replay on the current engine can move both sides. |

## 3. Track B — real merged Wave 9 Studio (live `operad studio`, headless Chrome)

**Setup:**
- **Studio:** `operad studio --host 127.0.0.1 --port 18797 --data-dir <scratchpad>/data`, from the worktree root (benchmarks: `benchmarks/foundry_workflows`, 536 JSON files).
- **Chrome:** headless with CDP on `:18798`.
- **Driver:** a node script with an 8 s timeout per CDP command and a 100 s global timeout.

| Route | Console / page / log errors | Failed requests |
| --- | --- | --- |
| `/` | 0 | 0 |
| `/workflows` | 0 | 0 |
| `/runs` | 0 | 0 |
| `/fit` | 0 | 0 |
| `/benchmarks` | 0 | 0 |
| `/cassettes` | 0 | 0 |

**`/api/benchmarks` (= DOM, 0 mismatches over 54 rows, all gate cards expanded):** `errors == []`.

| Gate | Status | Rows | Basis |
| --- | --- | --- | --- |
| 1 | fail | 17 | Every suite is Yellow on quality vs A. The pooled row is n=183, +1.2 pp Yellow. frames w8 wall p50 is 92.8 s vs A 78.6 s. |
| 2 | **pass** | 11 | 11/11 rows pass. Citation grounding is **1.0** (min of 28 latest-wave arms); vetoes 0 (15 holdout runs); build rejection 21/21; abstention 22/22; controls 8/8; termination 10/10; Baseline C. |
| 3 | **pass** | 6 | `w5_gate3_report`, n=76, 18/18 pinned rules |
| 4 | **pass** | 8 | `t2-ragbench` holdout: fit vs Day-0 seed **+50.8 pp [+36.5, +65.1] Green**; fit vs blind rewrite (baseline_c) **+69.8 pp [+55.6, +82.5] Green**; 0 vetoes; 0 leaks. Other suites: no change shipped. |
| 5 | **pass** | 12 | `t2-ragbench` w4: cost −77.1%, model p95 −16.1%, replay 66/66 × 2 |

**Docs:** the `apps/dashboard/README.md` "Live check" row is now Wave 9: 536 files, 4 of 5 gates pass, the exact Gate 2 and 4 numbers, and the Chrome result.

## 4. Open items

| # | Item | Owner |
| --- | --- | --- |
| 1 | Gate 1 is the one failing gate. It needs about 10× the paired samples or a real quality edge over Baseline A. | orch-optim |
| 2 | Compare latency and cost only within one engine version (§2.2) | orch-optim |
| 3 | Carried forward: erasure fence for a run that starts during an erasure; Entra / Admission middleware and shared stores | promotion work |
