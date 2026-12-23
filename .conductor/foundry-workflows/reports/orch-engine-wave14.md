# orch-engine — Wave 14 Completion Report

Branch `feature/workflows-engine`, base `ad1a79e`.

| Commit | Content |
| --- | --- |
| `f2c8e62` | Track A: `dual_search` hop RRF, `per_source` caps, `SearchScreenRead.min_keep` |
| `469ae1f` | Track B1: `ApprovalGate` core: deterministic pause / resume checkpoints |
| `dc1f065` | Track C1: lazy PEP 562 re-exports (`import operad` ~1.9 s → ~50 ms) |
| `2800947` | Track B2: paused runs, `POST /workflows/v1/runs/{id}/resume`, Studio Approve / Reject |
| `b286c3f` | Track C2 diet: platform / runtime (`ServiceNode` spec keys, one Knowledge cache lookup) |
| `578266c` | Track C2 diet: zero-BC spec diet (one spec field list, one default loader) **BREAKING spec JSON** |
| `2848d2a` | Track C2 diet: `KnowledgeClient.read` removed, minor cuts |
| `1c54819` | Review fixes (12) + live-run fixes (4) |
| `5681892` | ASD-STE100 docs (3 READMEs) |
| `d50ad66` | A rejected or failed resumed run reports its replayed prefix cost (live E2E finding) |
| (this report) | — |

## 1. Exit gate

| Check | Result |
| --- | --- |
| `import operad, operad.eval, operad.optim, operad.train` | ok; `import operad` does not load `fastapi` |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **411 passed** (`tests/optim`: 79 passed) |
| `ruff check --select F` (engine packages, cli, `apps/dashboard`, `tests/engine`) | **0 findings** |
| `pnpm typecheck && pnpm lint && pnpm build` | clean, 0 new npm deps |
| Headless Chrome, 5 rails (final code) | **pass, 0 console errors** |
| Approve / Reject UI | B14b: CDP run on a seeded server with 2 paused runs; Approve → `ok`, Reject → `rejected`, 0 console errors. The `1c54819` UI changes (tenant header, Idempotency-Key, payload view) passed typecheck/lint/build and the 5-rail run; the Approve/Reject CDP check was not re-run after them. |
| `operad openapi` | OpenAPI 3.1.0, 9 paths, `workflows_runs_resume` present, byte-identical over 2 runs |
| README Python blocks | all 7 run offline |
| Throwaway files | all removed by literal path; `/private/tmp/claude-501/{l14a,l14b,c14a,c14b,c14c,c14d,d14}` no longer exist; `git status` clean |

## 2. Track A — retrieval recall

| Knob | Mechanism |
| --- | --- |
| `IterativeRetrieve(dual_search=True)` | Each hop's `_SearchNode` sends one search per mode (its mode + `lexical`) and per kind in one fan-out, fused by `rrf_fuse` and cut to `top_k`. A hybrid's lexical hedge coalesces with the explicit lexical leg. |
| `per_source=N` (`IterativeRetrieve`, `SearchScreenRead`) | Sent to the bridge, which leaves `objects` unchanged, so the cap is enforced locally after fusion: at most N hits per source, with an over-fetch of `min(3·top_k, 100)` so the cut still fills `top_k` |
| `SearchScreenRead(min_keep=N)` | When the screen approves fewer than N hits, the best-scored screened candidates backfill (≤ `keep_k`; build error if `min_keep > keep_k`) |

All are off by default; default spec digests are unchanged by Track A.

**Live paired comparisons** (frozen `f2c8e62`; fresh process and empty knowledge cache per arm; ABBA order; deterministic ids chosen before any run).

**frames:** 10 deep multi-hop questions (084–090, 068–070); `IterativeRetrieve(max_hops=3)` → `VerifiedSynthesizer`.

| | BASE | `dual_search` + `per_source=2` | Δ |
| --- | --- | --- | --- |
| gold_recall_r10 | 0.619 | 0.589 | −0.030 |
| all_support_r10 | 0.20 | 0.00 | −0.20 |
| cited_recall | 0.265 | 0.264 | 0 |
| judge_correct | 3/10 | 2/10 | −1 |
| Cost / question (without the SQL-fallback noise) | 8,704 µ$ total | 8,934 µ$ total | +2.6% |
| Wall p50 / p95 | 75.7 / 113.3 s | 62.7 / 116.1 s | noise |
| Knowledge wire calls / run | 10.0 | 14.8 | **+48%** |

**enterpriserag:** 10 hardest holdout questions (all 4 `constrained` + 3 `project_related` + 3 `semantic`); `SearchScreenRead(expand, deep, exceptions)` → `VerifiedSynthesizer`.

| | BASE | `min_keep=3` + `per_source=2` | `min_keep=3` |
| --- | --- | --- | --- |
| retrieved_recall | 1.00 | 1.00 | 1.00 |
| cited_recall | 0.817 | 0.867 | 0.767 |
| fact_score | 0.564 | 0.491 | 0.573 |
| Cost / question | 1,537 µ$ | 1,486 µ$ | 1,499 µ$ |
| Wall p50 / p95 | 14.3 / 25.4 s | 11.8 / 17.9 s | 14.4 / 29.5 s |
| Backfills | — | 1 in 10 runs | 1 in 10 runs |

**Verdict: no recall breakthrough on these slices; all knobs stay off by default.**
- **frames:** the measured `per_source` arm shrank the candidate pool (8 → 6.6 hits per hop) instead of diversifying it. That defect is now fixed by the over-fetch, but the effect is not re-measured. `dual_search` costs +48% Knowledge calls with no recall gain at n = 10.
- **enterpriserag:** retrieval is already at its ceiling (1.00 in all 30 runs). The screen approved ≥ 3 hits in 9 of 10 runs, so `min_keep` rarely fires. The remaining errors are synthesis and fact-coverage errors, not retrieval misses.
- **Next step:** testing `min_keep` needs a slice where the screen actually drops evidence. Re-measure frames `per_source` with the over-fetch.

**Defects the live runs found, all fixed in `1c54819`:**
- run-fatal JSON parse on trailing model text (4 crashes in 24 frames attempts);
- `per_source` pool shrink;
- duplicate lexical hedge;
- a plain lexical answer served to a later hybrid request.

## 3. Track B — deterministic `ApprovalGate` pause / resume

| Element | Contract |
| --- | --- |
| `ApprovalGate(input, prompt=)` | Pass-through `In → In`; a normal spec node; `Envelope.has_checkpoints`. Inside Map/Loop, or invoked twice in a graph: `BuildError`. |
| Decision | `run_context(approvals={node_path: {approved, comment?, override?, checkpoint_id?}})`; nested runs do not inherit it. Approved: pass through, with an `override` validated as `In` (unknown fields rejected). Rejected: `ApprovalRejected`. None: `WorkflowPaused`. |
| `WorkflowPaused` | `BaseException` (never swallowed by fail-soft or tool wrappers; surfaces through Parallel / graph gathers); `checkpoint_id = sha256(node_path, payload)`; `.partial` holds trace, cost, citations and tables; frames status `paused`; `stream()` yields `run_paused` (re-raised inside an outer run) |
| Resume | Re-invoke under the paused run's cassette in `record_missing` with the decision. The prefix replays at $0 with identical `[C#]`/`[T#]`. Straggler tombstones count only inside a grace scope. |
| Service | Gated runs record a private `runs/<id>.jsonl` (a user cassette is copied in, never written). A pause gives `status: "paused"` + `checkpoint {checkpoint_id, node_path, prompt, payload, citations, tables}` and `run_paused` on SSE; the log stays open, and a cursor at `last_seq` gets 204. |
| `POST /workflows/v1/runs/{id}/resume` | `workflows_runs_resume`; body `{approved, comment?, override?}`. Idempotency-Key per op + tenant. Tenant and caller scope must match, else 404. 409 when not paused, on key reuse, or on `checkpoint_drift`. 422 for a bad override (the run stays paused). The same run_id ends `ok` / `rejected` / paused again. Approvals accumulate across gates. The budget cap continues across resumes. `X-Uth-Cost-Microusd` = live spend only. SSE continues with `run_resumed … run_end`. Fit/repair of gated workflows: 400. |
| Studio | Runs rail: `paused` pill, checkpoint prompt, collapsible payload and citations, Approve / Reject (tenant header, Idempotency-Key) |

**Live E2E** (frozen `1c54819`; Studio on :7872 from the export; live `:18443` / `:18500`). A pass-through counting proxy sat between the server and the bridge and logged only method, path and status.
- **Workflow:** `SearchScreenRead("enterpriserag", expand=True)` → `ApprovalGate` → `VerifiedSynthesizer`, imported via `/workflows/v1/import` (`has_checkpoints: true`).

| Step | Result |
| --- | --- |
| Invoke q1 (tenant + caller headers) | 200 `paused`; 30 citations; pre-gate live 561 µ$ = header; 12.0 s; 5 Knowledge + 2 LLM calls; cassette 6 lines |
| GET / SSE | `paused`; SSE ids 1–31 ending in `run_paused` |
| Resume `{approved: true}` | 200 `ok` in **1.88 s**; cost 673 = **replayed 561** + live 112 (header 112). Output cites `[C23]` from the checkpoint; aliases identical. **0 Knowledge calls and 1 LLM call (the writer)** per the proxy; the cassette gained only one `llm` line. The prefix replayed in **6.2 ms** (vs 12.0 s live). |
| Idempotency | Same key + body: identical cached response, 0 upstream calls. Same key + other body: 409. |
| SSE re-open (`Last-Event-ID: 31`) | 32 `run_resumed` … 73 `run_end`, no gaps; then 204 |
| q2 reject | 200 `rejected` in 0.02 s; no writer frame; 0 upstream calls; header 0 |
| Negatives | wrong tenant / wrong caller scope / unknown run: 404; finished or rejected run: 409; bad override (unknown field, wrong type): 422 and the run stays paused with the same checkpoint |
| `operad openapi` | `workflows_runs_resume`; `RunResult.status` includes `paused` / `rejected` |

**Two notes on the E2E:**
- **Cost accounting, fixed in `d50ad66`:** a rejected run used to report cost 0 / replayed 0. It now reports total = replayed prefix + live.
- **Replay speed:** each replayed search leaf took 3.7–4.2 ms, above the brief's "< 2 ms per step"; the whole prefix took 6.2 ms.

## 4. Track C — startup and zero-BC diet

**Startup.** `operad.utils.lazy.lazy_exports` builds PEP 562 `__getattr__` / `__dir__` / `__all__` for `operad`, `agents`, `ir`, `platform`, `utils` and `runtime`. No export shares a submodule name, so the `operad.optim` shadowing bug is not copied.

| Statement (fresh process; machine loaded) | Before | After |
| --- | --- | --- |
| `import operad` | ~1.9 s (C14a profile; HEAD `agents.leaves` pulled the whole platform) | **~30–53 ms** (≈ bare interpreter; loads no pydantic / asyncio / httpx / fastapi) |
| `from operad import Agent, Workflow` (first real use) | ~340 ms | 170–360 ms (load-dependent). The floor is `import asyncio, pydantic` ≈ 156 ms on the same machine. |

- **API:** public names are unchanged (plus `ApprovalGate`, `WorkflowPaused`, `ApprovalRejected`). All 1,138 `operad` import statements across the repo resolve.
- **Trade-off:** type checkers see lazy names as `Any`.

**Diet.**

| Stage | Engine LOC |
| --- | --- |
| Wave 14 start | 8,320 |
| + Track A, ApprovalGate core, lazy inits, service resume | 8,435 (+115 net by the time the diet started) |
| Diet: platform / runtime (`b286c3f`) | −120: about 70 merged or removed, about 50 list/signature reflows under 120 characters (lower-quality savings) |
| Diet: core / ir / agents (`578266c`) | −203: one `_spec_fields` list + one default loader replace about 17 `_spec_attrs` overrides and 7 per-pattern `_from_spec` loaders; `Leaf` owns shared kwargs; `_ApproveRelevant` merged; unused `Loop.init/finalize`, `Module.named_children` removed. About 40 of these lines are signature compaction / `import_module`. |
| Final pass (`2848d2a`) | −9 |
| Review + live fixes (`1c54819`) | +40 |
| **Wave 14 end** | **8,200** (−120 vs wave start, with all of Tracks A + B). Target ≤ 8,100 **missed by 100.** |

**Why the target was missed.** Four diet agents stopped at the same boundary: more cuts would need line packing, behaviour changes, or deleting public SDK features nobody asked to remove (e.g. `Debate`, `ReAct`, `KnowledgeClient.read_source`). The review and live-run correctness fixes (+40) were judged worth more than the LOC.

**Zero-BC spec changes (`578266c`):**
- `Select` stores input / output / paths as flat fields.
- `_Repeat.item` → `input`; `_ToolArgs.turn` → `input`.
- `_Approve*` always store `primary_axis` / `min_keep` / `fallback`.
- `SearchScreenRead` always stores `straggler_grace_s`.
- Digests change for specs containing Select, SelfRefine, BestOfN, ReAct, ConfidenceCascade, SearchScreenRead or IterativeRetrieve. **Re-save those bundles and registry entries.**
- Effect keys, and so cassettes, are unchanged. A contract script over 57 cases confirmed identical traces, outputs, envelopes, parameter paths and effect keys.

## 5. Review (R14: 12 findings) + live-run defects (4), all fixed in `1c54819` / `d50ad66`

| Severity | Finding | Fix |
| --- | --- | --- |
| HIGH | Only the latest approval was sent: multi-gate workflows ping-ponged forever; a gate called twice shared a path | approvals accumulate on the summary; double-invoked gate is a `BuildError` |
| HIGH | A bad `override` turned the paused run into `error` (500) and lost the checkpoint; typos were ignored | validated (extra keys forbidden) before the run → 422, run stays paused |
| HIGH (live) | Trailing text after a model's JSON aborted the run | parse the first JSON value (`raw_decode`) |
| HIGH (live) | A cached plain lexical answer satisfied a later hybrid search | fallback answers cached under their own key |
| MED | Tombstones raised `Trimmed` under `record_missing` with no grace scope | honoured only inside a grace scope |
| MED | A drifted resume silently re-paused | 409 `checkpoint_drift` |
| MED | `WorkflowPaused` escaped Studio jobs (and orch-optim's evaluate) | gated workflows refused for fit/repair (400); a paused job ends in error |
| MED | A user replay cassette made resume impossible / received resume writes | private per-run cassette (user cassette copied in) |
| MED | Budget cap reset on each resume; resume ignored caller scope | spend persisted, cap continues; caller scope must match (404) |
| MED (live) | `per_source` shrank the pool | over-fetch `min(3·top_k, 100)` |
| LOW | Envelope ignored `dual_search`; duplicate lexical hedge; Studio buttons had no tenant / idempotency / payload view; paused SSE logs never retired; approval inheritance by nested runs; nested stream swallowed a pause; rejected run cost 0 | all fixed |

## 6. LOC

| Area | Wave 14 start | Now |
| --- | --- | --- |
| Engine | 8,320 | 8,200 (−120) |
| Dashboard backend | 1,293 | 1,338 |
| Frontend `src` | — | +114 / −10 |
| Tests (`tests/engine`, `apps/dashboard/tests`) | — | +401 / −15 |

## 7. Open items

| # | Item | Owner |
| --- | --- | --- |
| 1 | `operad/eval/evaluate.py:104` catches only `Exception`. `WorkflowPaused` is a `BaseException`, so a gated workflow escapes evaluate and leaves sibling samples orphaned. Score it as a failed sample ("workflow paused at <node_path>"), or refuse gated workflows. | orch-optim |
| 2 | Recall slices: frames `per_source` must be re-measured with the over-fetch fix; `min_keep` needs a slice where the screen drops evidence; enterpriserag errors are synthesis, not retrieval | orch-optim / engine |
| 3 | Engine LOC 8,200 vs ≤ 8,100. The next cuts need a product decision on unused public SDK features (`Debate`, `ReAct`, `KnowledgeClient.read_source`, …). | program decision |
| 4 | Carried: `operad.optim.pullback` lazy-export shadowing bug; Blamer `credit_path` for Guards; Gate 5 cross-seed replay evidence for enterpriserag; `FIRST_RESERVE_MICROUSD` estimates; Foundry routes not live; per-process idempotency store; auth in front of `/workflows/v1`. | as before |
