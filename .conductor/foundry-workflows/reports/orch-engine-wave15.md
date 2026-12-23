# orch-engine — Wave 15 Completion Report

Branch `feature/workflows-engine`, base `3eaa835`.

| Commit | Content |
| --- | --- |
| `e64e225` | Track C3: remove unused `KnowledgeClient.read_source` |
| `3ae125d` | Track B1: `replay_errors` (closes orch-optim F4) |
| `48bfae7` | Track A: `VerifiedSynthesizer(check_completeness=)` |
| `22e2691` | Run ownership: tenant + caller scope isolate get / stream / otel / resume / idempotency (stress-test findings) |
| `6a822fa` | Completeness audit sees cited evidence first; `--service-only` app mode (review + live findings) |
| `606e3af` | `DraftAuditor` ignores quote marks inside inline code (live finding) |
| `5d1f83c` | ASD-STE100 docs (3 READMEs) |
| (this report) | — |

## 1. Exit gate

| Check | Result |
| --- | --- |
| `import operad, operad.eval, operad.optim, operad.train` | ok; `import operad` median **0.03 s** (7 fresh processes, ≈ bare interpreter); `fastapi` not loaded |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **418 passed** (`tests/optim`: 79 passed) |
| `ruff check --select F` (engine packages, cli, `apps/dashboard`, `tests/engine`) | **0 findings** |
| `pnpm typecheck && pnpm lint && pnpm build` | clean, 0 new npm deps |
| Headless Chrome: 5 rails + Approve / Reject CDP (final `6a822fa` frontend) | **8/8 checks pass, 0 console errors** (§4) |
| `operad openapi` | OpenAPI 3.1.0, byte-identical over 2 runs |
| README Python blocks | all 7 run offline |
| Throwaway files | all removed by literal path; `/private/tmp/claude-501/{l15a,l15b,l15c,c15a,c15b,d15}` no longer exist; `git status` clean |

## 2. Track A — `VerifiedSynthesizer` completeness audit

**Feature.** `VerifiedSynthesizer(..., check_completeness=False, completeness_criteria=DEFAULT_COMPLETENESS, completeness_threshold=0.75)`.
- **Node:** `loop.body.completeness`, a `_Verify` subclass. It is one `/v1/decisions` call returning `VerifyOut` (min P(pass), per-criterion scores). The threshold lives at `loop.body.completeness.confidence_threshold`, so `pareto` can calibrate it after `mark_trainable`.
- **Evidence:** all cited aliases first, then shown-but-uncited aliases, up to 12 × 1,200 chars. Only bracketed `[C#]` / `[T#]` markers or `alias` fields count.
- **State:** a `question` field is the focus and is never truncated.
- **When it calls:** never on the loop's last round and never without evidence. Each issue names the failing criterion and the uncited aliases to check, and feeds the existing shared-prefix `PatchIn` turn.
- **Default off:** default digests and the $0 fast path are unchanged.

**Live paired proof.** The exact 10 hardest enterpriserag questions from Wave 14: holdout 0384/0390/0399/0409 (constrained), 0341/0349/0360 (project_related), 0194/0195/0198 (semantic).
- **Plan:** `SearchScreenRead(exceptions, expand, deep)` → `VerifiedSynthesizer`, compiled once.
- **Identical retrieval:** BASE recorded one cassette per question. Every other arm ran on a copy under `record_missing` with `replay_errors=True`. Retrieval live cost was 0, alias bindings were identical, and BASE's first draft replayed byte-identically, so each delta is pure audit + patch.
- **Scoring:** `judge_enterprise` + `_score_enterprise`, with the judge cached by answer.

| Run | Arm | fact_score | Vetoes | Patch fired | Cost Δ (µ$/q) |
| --- | --- | --- | --- | --- | --- |
| 1 (`22e2691`) | BASE | 0.693 | 0 | 1/10 | — |
| 1 | CC 0.75 (0.70 and 0.85 identical) | 0.720 (0.660 counting its veto) | 1 | 9/10, incl. both perfect answers | +903 (+60%) |
| 1 | Claim-list writer (one first-principles variant) | 0.614 | 0 | 1/10 | +206 |
| 1 | BASE re-draft (noise reference) | 0.644 | 0 | 2/10 | — |
| 2 (`6a822fa`, evidence fix) | BASE | 0.703 | 0 | — | — |
| 2 | CC 0.75, `max_iter=3` | **0.682** | 0 | 6/10 | **+1,148 (+68%)** |
| 2 | BASE `max_iter=3` (control) | 0.703 | 0 | — | +0 |

**Diagnosis** (28 gold facts missed by BASE across 8 questions).

| Class | Count | What it means |
| --- | --- | --- |
| (a) In the evidence the writer saw, but omitted | **15** | defaults turned into targets, range "from" ends, region qualifiers, secondary steps, a causal link, the wrong one of two conflicting records |
| (b) Retrieved but not shown to the writer | 3 | |
| (c) Document retrieved, passage never bound | 7 | five on one question |
| (d) Judge or gold artefact | 3 | |

**Why the audit does not lift `fact_score`:**
1. **Run 1 had a defect:** the answer's cited windows were cut from the audit's evidence (cited-source overlap 0/3 … 2/9). P(pass) tracked that overlap, so the gate fired on perfect answers. This is fixed in `6a822fa`, and the overlap is now 100%.
2. **Run 2, the audit sees too little:** 12 windows, while the writer sees a median of about 43 (13–66).
3. **Run 2, catches don't convert:** where the audit did see an omitted fact, it passed the draft (P 0.95 / 0.92) or the patch did not add the fact. Gate precision on class (a) was 3/6 and recall 3/5, but only one catch was real, and its patch did not recover the fact.
4. **Noise:** at n = 10 the writer's own re-draft noise is about ±0.05 mean, so every observed delta is inside noise.

**Verdict: `check_completeness` stays off by default.**
- It costs about 154 µ$/q in decision calls, not the brief's 3–5 µ$ per call (64–121 µ$ each), plus about 1.1–1.3k µ$ per patch. The patch figure is an upper bound: the provider cache was cold because the patch followed a *replayed* draft, so the brief's 10.6× KV reuse was not measured here.
- The bottleneck is confirmed as synthesis omission (class a). The next lever is the writer seeing and using the evidence it already has: fewer, denser windows, or an extraction step. A post-hoc judge over a 12-window sample is not that lever.

**Defect found live, fixed in `606e3af`:** `DraftAuditor` read a `"` inside backtick code spans as a quote mark. That produced false "quote not verbatim" errors and a wasted patch turn.

## 3. Track B — F4 error parity, `per_source` re-measure, describe probe

**`replay_errors` (`3ae125d`).** `cassette_context(path, mode, *, replay_errors=False)`.

| Mode | Behaviour |
| --- | --- |
| `record_missing` + `replay_errors=True` | A recorded `__error__` is raised again (same type, status, message); no upstream call, no write, $0, file byte-identical |
| `record_missing` (default) | Retries and updates, as before |
| `replay` | Always replays errors |
| `record` | Never reads the cassette, so the flag does nothing |

- **Test:** a recorded 503 under fail-soft `KnowledgeSearch`. With the flag, two runs give the same empty output and note, 0 upstream calls and identical bytes. Without it, one retry appends the success.
- **The live completeness proof used it** for every non-base arm.
- **Not reachable from fit/repair:** orch-optim's `train/repair.py:43` and the fit cassette contexts open their own sessions, so they must pass the flag. One-line opt-in at `benchmarks/foundry_workflows/fit_runs.py:180` (or `harness.py:122`): `cassette_context(..., mode, replay_errors=True)` (§7).

**frames `per_source=2` with the over-fetch fix.** Same 10 questions as Wave 14 and the same compiled plan; BASE vs `per_source=2` only (no `dual_search`); fresh caches; ABBA order; 0 errors.

| | BASE | PS2 | Δ |
| --- | --- | --- | --- |
| gold_recall_r10 | 0.617 | 0.622 | +0.005 |
| all_support_r10 | 0.40 | 0.20 | −0.20 |
| cited_recall | 0.212 | 0.306 | +0.094 |
| judge_correct | 4/10 | 3/10 | −1 |
| Hits per hop / distinct sources at hop 1 | 8.0 / 3.9 | 7.8 / **5.0** | the over-fetch now diversifies, with no pool shrink |
| Knowledge calls / run; cost / q | 12.2; 1,311 µ$ | 13.1; 1,317 µ$ | +7%; +0.5% |

**Verdict: keep `per_source` opt-in.** It diversifies hop 1 but gives no end-to-end gain. There is one residual case: a lexical-answered search concentrates on 2–3 sources, so the cap still leaves 4–6 hits.

**`:18500` describe probe** (read-only GETs). `/compass/describe`, `/knowledge/describe`, `/describe`, `/knowledge/databases/{id}/describe`, `/openapi.json` and `/docs` all return 404. `/knowledge/databases/{id}` returns only database ids. There is no structured describe endpoint, so `from_intent` is unchanged.

## 4. Track C — `ApprovalGate` stress, CDP sign-off, dead-feature audit

**20-way multi-tenant stress** (in-process uvicorn; offline gated workflow, prefix cost 7, post-gate cost 3).
- **Load:** 60 runs over 3 tenants × 2 caller scopes, sync and async, 20 requests in flight.
- **Mix:** approve, reject, override, bad override, idempotent retry and conflict, wrong tenant / scope, double resume, SSE readers across resume.

| Check | Result |
| --- | --- |
| Unexpected non-2xx | 0 (360 2xx; expected 30× 404, 84× 409, 18× 422) |
| Prefix re-execution on resume | **0** (60 live prefix calls before resumes, 60 after) |
| Accounting | 138/138 exact: approved 10 / 7 / 3, rejected 7 / 7 / 0, paused 7 / 0 / 7 (cost / replayed / header) |
| Double concurrent resume | 6/6 exactly one 200 + one 409 |
| Leaked tasks after quiesce | 0 (`Store._tasks`, live runs, signals, extra asyncio tasks) |

**Isolation defects found and fixed in `22e2691` / `6a822fa`:**
- **D1:** an idempotent replay skipped the caller-scope check. Slots are now `(op, (tenant, caller_scope), key)`.
- **D2:** Studio could not resume scoped runs. It now sends `X-Uthereal-Caller-Scope`.
- **D3:** `GET` run / events stream / otel were readable by any tenant. One `owned()` check now returns 404 on all of them, as on resume.
- **D4:** a doc drift.
- **Review follow-up:** Studio's `/api/*` lists every run with its tenant and scope, on the same port. `operad studio --service-only` (`create_app(studio=False)`) serves only `/workflows/v1`, `/healthz` and `/readyz`; **Foundry must deploy this mode**.

**Final CDP sign-off** (`6a822fa`; headless Chrome; Network capture; 0 console errors throughout).

| Check | Result |
| --- | --- |
| 5 rails | all render, `console_errors []` |
| Paused rows | prompt, Approve / Reject, collapsible payload view |
| Approve (t-a) | request `X-Uthereal-Tenant: t-a` + `Idempotency-Key: <run>:<checkpoint>:true` → `ok` |
| Reject (t-b) | key `…:false` → `rejected` |
| Real double-click Approve | exactly 1 resume request → `ok`, no error box |
| Approve on a scoped run (t-a + s1) | request carries tenant **and** `X-Uthereal-Caller-Scope: s1` → `ok` (broken before `22e2691`) |
| Owner GET | 10 / 7 / header 3 (ok), 7 / 7 (rejected); another tenant or none → 404 |
| `--service-only` | `/api/runs` 404, `/workflows/v1` 200, `/healthz` 200 |

**Dead-feature audit.**

| Symbol | Callers outside its own test | In `00-VISION.md` | Action |
| --- | --- | --- | --- |
| `Debate`, `BestOfN`, `SelfRefine` | none (`Debate` only in `operad/optim/README.md`) | **yes** (§1 composites) | kept, per the brief's rule |
| `ReAct` | none | yes | kept (brief's keep list) |
| `KnowledgeClient.read_source` | none | no | **deleted** (`e64e225`) |
| `TransferableMechanism` | not in the repo | — | nothing to keep |

## 5. Review (R15: 6 findings) + live / stress findings, all fixed

| Severity | Finding | Fix |
| --- | --- | --- |
| HIGH | Ownership bypass via Studio `/api/*` on the same port | `--service-only` mode; documented deployment rule |
| HIGH (stress) | Idempotency replay crossed caller scopes; GET / stream / otel unscoped | `owned()` on every run route; scoped slots |
| MED (review + live) | Audit evidence cut the cited windows; bare `C#` / `T#` tokens counted | cited first; bracketed markers only; 12 × 1,200 budget |
| MED | Focus and state used the first string field; question truncated | `question` field preferred, never truncated |
| MED | Coverage call on the last round or with no evidence (dead cost) | skipped |
| MED | Issues restated the criterion | issues name the criterion and the uncited aliases |
| MED (stress) | Studio could not resume scoped runs | caller-scope header |
| LOW | Import idempotency used the raw tenant; quote marks inside code spans | validated tenant; code spans ignored |

## 6. LOC

| Area | Wave 15 start | Now |
| --- | --- | --- |
| Engine | 8,200 | 8,285 (+85: completeness audit ≈ +73, ownership +11, `replay_errors` +5, `read_source` −6, fixes) |
| Dashboard backend | 1,338 | 1,343 |
| Tests (`tests/engine`, `apps/dashboard/tests`) | — | +138 / −14 |

**The < 8,100 LOC target is missed.** The dead-feature rule leaves only `read_source` to delete, and the new completeness feature (+73) measured no lift. Deleting `check_completeness` would save about 75 lines; I kept it as an opt-in, documented negative result, which is the program's decision (§7).

## 7. Open items

| # | Item | Owner |
| --- | --- | --- |
| 1 | **Keep or delete `check_completeness`.** It is off by default with two negative live results. Deleting it would save about 75 engine LOC. The synthesis-omission lever is the writer's evidence (denser windows / extraction), not a post-hoc judge. | program decision |
| 2 | Thread `replay_errors=True` into `operad/train/repair.py:43` / fit cassettes and `benchmarks/foundry_workflows/fit_runs.py:180` / `harness.py:122` for cross-seed parity (F4). | orch-optim |
| 3 | `operad/eval/evaluate.py:104` must catch `WorkflowPaused` (a `BaseException`) (carried from Wave 14). | orch-optim |
| 4 | `pareto.calibrate` counts skipped completeness frames (confidence 1.0, empty `probabilities`): skip frames with empty `probabilities`. | orch-optim |
| 5 | Measure the patch turn's KV reuse on a live (not replayed) draft; the 10.6× figure was not reproduced in replay-seeded arms. | engine / orch-optim |
| 6 | Carried forward: `operad.optim.pullback` shadowing; Blamer `credit_path` for Guards; Gate 5 enterpriserag cross-seed evidence; `FIRST_RESERVE_MICROUSD` estimates; Foundry routes not live; per-process idempotency store; authentication in front of `/workflows/v1`. | as before |
