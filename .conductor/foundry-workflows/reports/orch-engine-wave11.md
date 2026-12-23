# orch-engine — Wave 11 Completion Report

Branch `feature/workflows-engine`, base `06fcd78`.

| Commit | Content |
| --- | --- |
| `c00942e` | Track A: final-hop auditor skip, parallel baseline search, midpoint audit hardening, caller/trace context |
| `879c393` | Track B: `/workflows/v1`, `/healthz`, `/readyz`, resumable SSE, `operad openapi` |
| `d299712` | Review fixes (11 findings) |
| `a373898` | `operad replay` prints `replayed_cost_microusd`; `Store.job()` tolerates a missing log |
| `37920bd` | ASD-STE100 docs (3 READMEs) |
| (this report) | — |

## 1. Exit gate

| Check | Result |
| --- | --- |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **361 passed in 4.1 s** (`tests/optim`: 79 passed) |
| `import operad, operad.eval, operad.optim, operad.train` | ok; `fastapi` not loaded by `import operad` |
| `ruff check --select F` (engine packages, cli, `apps/dashboard`, `tests/engine`) | **0 findings** |
| `pnpm typecheck / lint / build` | not run: frontend not touched (0 `.ts/.tsx` changes) |
| Headless Chrome, 5 rails (seeded offline Studio, final code) | **pass, 0 console errors**; benchmarks rail: 6 suites, 73 rows, 6 Pareto SVGs |
| Route boundary (final code) | `/healthz` 200, `/readyz` 200, `/workflows/v1/typo` → 404 `ErrorResponse`; SPA deep links `/workflows`, `/workflows/<digest>` still serve `index.html` |
| Live E2E (§4) | **all 11 steps pass** |
| Throwaway files | all removed by literal path; `/private/tmp/claude-501/e11` no longer exists; `git status` clean |

## 2. Track A — retrieval speedups and hardening

**Speedups**

| Change | Mechanism | Offline invariant |
| --- | --- | --- |
| `IterativeRetrieve` final-hop skip | The last hop runs a $0 `last_hop` (keeps spare windows, `sufficient=False`) instead of `hop_digest` + `HopAuditor`. A Guard `audit` replaces the `auditor` + `advance` pair. | `max_hops=3`, never-sufficient auditor: **2 auditor calls (was 3)**; `max_hops=1`: 0 |
| `SearchScreenRead(expand=True, reasoning=False)` parallel baseline | The stripped original query is searched in parallel with `QueryPlanner` through the same `Map` child (one `search.body.top_k` knob). `Expansion.searched` stops the planner from repeating it. `_Fuse` takes `base` first, so the RRF inputs are unchanged. Blank query: no baseline search. | the planner blocks until the baseline search arrives (sequential would time out); searches sent: exactly `["q", "Notice  period"]` |

**Breaking changes (zero-BC):**
- The trainable auditor path is now `loop.body.audit.otherwise.auditor`; nothing in `optim`, `eval`, `train`, `benchmarks` or `apps/uthereal` used the old `loop.body.auditor` path.
- A run that hits `max_hops` reports `converged=False`.

**Live Knowledge parameter probe** (`:18500`, report only, nothing wired)

| Parameter | Result |
| --- | --- |
| `per_source: 1` | 200; adds `groups[{source, hits[...]}]`; `objects` unchanged. Already forwarded by `search(**filters)`; it would only matter if `KnowledgeHits.from_wire` read `groups`. |
| `exclude_sources` | 200 but silently dropped (not echoed, no effect). Do not wire. |
| `attributes` | 400: it must be `[{kind: ..., ...}]`; the rest of the schema is unknown |

**Hardening (midpoint audit §1)**

| Area | Fix |
| --- | --- |
| `ImagePart` | `user_parts()` dumps with `REDACT`; `list` / `Sequence[ImagePart]` with `\| None`; whitespace-wrapped base64 stored unwrapped; strict `data:` URLs (malformed → `ValueError`). Prompt bytes and cache keys unchanged. |
| Cassette / effects | unknown `__error__` names replay as `GatewayError("<Name>: <msg>")`; raw-line storage (callers cannot mutate stored responses); `put` keeps only the latest line per key; `record` mode never loads the file (torn tail still handled). The `OutputTruncated` entry was removed as dead code: the agent raises it after its effects return. |
| `Module` | `stream()` forwards `slots` / `cassette` and re-cancels while it waits for its task; `__deepcopy__` drops the live client; new `pinned_rules_digest()`, used by `operad inspect` (same output) |
| OTLP | bool before int (`boolValue`); two-pass parent resolution; `seq` set on append; `WorkflowTrace.tenant`; `uthereal.{service, operation, model, outcome, duration_ms, error.code, account}` |
| Context | `run_context(caller_scope, caller, traceparent, tracestate)`, inherited by nested runs; `outbound_headers()` |
| Header rules | Caller/trace headers: printable ASCII; `tracestate` ≤ 512, others ≤ 4096. Tenant: printable non-space ASCII without `;` `,` `=`, ≤ 256. Else `ValueError` (422 at the service edge). |
| Gateways / Knowledge | outbound headers merged in `_http.headers()` per request, **never in effect / cassette keys**; prompt-hash memo extended to tool requests; single-parse disk cache via `atomic_write`; **caller scope keys the Knowledge coalescer, LRU and disk cache** (as tenant does), so one scope's answer never reaches another |
| Operators / retrieval | single-label `Router` + `merge` → `BuildError("invalid_spec")` (the dead `views._multi_label` was removed); `_ApproveDocuments` falls back to `approve` with no context or sidecar |
| Registry / errors | `versions()` name check; `error_text` adopted; one `error_code()` mapping (Foundry snake_case) for spans and the service |
| DRY / pruning | `extract_strings`, `dump_json` (`operad.utils.text`); removed `OperadOutput`, the `"item"` ref source, `render._json`, `patterns._strings`. Kept on purpose: `abuild` (benchmarks use it) and the `patterns` → `retrieval` forward (`t2.py`, `enterprise.py`). |

## 3. Track B — Foundry contract (`operad/platform/service.py`)

`workflows_router(store)`. `fastapi` is imported lazily. It is mounted on Studio and also used by `operad openapi`.

| Method | Path | `operation_id` |
| --- | --- | --- |
| GET | `/healthz` | `workflows_health_get` |
| GET | `/readyz` (503 if registry or runs dir is missing or not writable) | `workflows_readiness_get` |
| GET | `/workflows/v1` | `workflows_workflows_list` |
| POST | `/workflows/v1/import[?name=]` | `workflows_workflows_import` |
| POST | `/workflows/v1/{digest}/invoke` | `workflows_runs_invoke` |
| GET | `/workflows/v1/runs/{run_id}` | `workflows_runs_get` |
| GET | `/workflows/v1/runs/{run_id}/events/stream` | `workflows_runs_events_stream` |
| GET | `/workflows/v1/runs/{run_id}/otel` | `workflows_runs_otel` |

| Rule | Detail |
| --- | --- |
| `ErrorResponse` | closed `{code, message, details}`; codes `invalid_request` (400/405/413/422), `not_found`, `conflict`, `budget_exceeded`, `upstream_unavailable` (502/503), `internal_error`. Covers FastAPI validation and unmatched 404/405 under the prefix. `/api/*` keeps `{detail}`. |
| Idempotency | `Idempotency-Key` on import and invoke; scope operation + tenant. Same key + same request: first response replayed. Different request: 409. A key is forgotten only if the request is rejected before the run; a failure after the run starts is a cached 500. Running entries are never evicted. **Per process, 1024 keys.** |
| Async | `Prefer: respond-async` → 202 + `Location` + `Preference-Applied` |
| Sync invoke | `{run_id, digest, status, output, citations, tables, cost_microusd, duration_ms, error}` + `X-Uth-Cost-Microusd`, `X-Operad-Run-Id`; output via `jsonable()` (NaN → null) |
| SSE | `id: <seq>` from 1; resume after `max(?after, Last-Event-ID)`; `: keepalive` every 15 s; ends after `run_end`. A finished run with the cursor at or past `last_seq` → **204** (stops `EventSource` reconnect loops). A retired log rebuilds `run_end` with its real `seq`. |
| Body caps | 5 MiB import; 64 MiB other POSTs (`ImagePart` inputs) → 413 |
| OpenAPI | `operad openapi [--out FILE]`: OpenAPI 3.1.0, sorted keys, byte-identical across runs. It declares the contract headers (`Idempotency-Key`, tenant, caller, `traceparent`, `tracestate`, `Prefer`, `Last-Event-ID`). |

Studio store: `_run_path` rejects unsafe ids; job events have one source, the SSE log; `import_bundle` is shared by `/api` and `/workflows/v1`.

## 4. Track C — live proof

**C1 setup.**
- **Plan:** the architect ran once per suite, and the same compiled plan ran on both sides.
- **Before:** `06fcd78` from a read-only `git archive` export. **After:** HEAD `879c393`.
- **Isolation:** each side had its own empty knowledge cache and a fresh `record_missing` cassette. The two sides ran concurrently, one run in flight each.

**C1a frames** (`IterativeRetrieve`, `max_hops=3`, 5 deep multi-hop questions, 0 errors)

| Metric | Before | After | Δ |
| --- | --- | --- | --- |
| HopAuditor calls / run | 3 ×5 (15) | 2 ×5 (10) | **−1 per run**; every run reached 3 hops |
| LLM calls | 38 | 32 | −6 (5 auditor + 1 SQL-fallback variance) |
| Cost / question | 1,682 µ$ | 1,243 µ$ | −26.1% (−16% without the SQL fallback) |
| HopAuditor cost / time per run | 1,753 µ$ / 4.3 s | 1,113 µ$ / 2.7 s | **−36.5% / −1.6 s** |
| Wall p50 / p95 | 79.2 / 94.0 s | 87.1 / 118.8 s | noise: Knowledge search 9–93 s per run |
| gold_recall_r10 / all_support_r10 | 0.787 / 0.40 | 0.707 / 0.20 | n=5 noise: the LLM auditor writes different hop-2/3 bridge queries. The skip only drops the audit after the last read. |
| cited_recall / judge_correct | 0.399 / 0.20 | 0.461 / 0.20 | same 1/5 correct |

**C1b enterpriserag** (`SearchScreenRead(expand=True, reasoning=False)`, 5 multi-part holdout questions)

| Metric | Before | After | Δ |
| --- | --- | --- | --- |
| LLM / search calls | 15 / 15 | 15 / 15 | 0: this change targets latency only |
| Cost total | 7,896 µ$ | 7,254 µ$ | −8.1%, writer variance (planner and screen equal) |
| Wall p50 / p95 | 31.4 / 72.7 s | 35.9 / 68.0 s | noise |
| retrieved_recall / cited_recall | 0.844 / 0.589 | 0.867 / 0.489 | retrieval at parity; the cited drop is one question's writer citation choice (1.0 → 0.5) |

**Verdict.**
- **Final-hop skip:** a proven, deterministic saving of one auditor call per max-hop run (about −36% auditor cost and −1.6 s of auditor time per run).
- **Parallel baseline:** it works as designed (the baseline search starts at t = 0.0 s, before t ≈ 1.0–1.3 s), but it gives **no measurable live gain**. The critical path is the slowest planner query search (7–37 s live), so the ~1.1 s planner overlap never shows.
- **Statistical power:** n = 5 with 7–93 s live search variance. Wall time and quality deltas are not significant.

**C2 production E2E** (`operad studio` on :7871, live `:18443` / `:18500`). All steps pass.

| Step | Result |
| --- | --- |
| `from_intent` → `save` → `operad inspect` | exit 0; 16 nodes; pinned-rules digest printed |
| import ×2, same `Idempotency-Key` | 200 / 200, identical bytes; registry file not rewritten; 1 list entry. Same key + different body: 409 `conflict` |
| sync invoke with tenant / caller-scope / caller / `traceparent` / `tracestate` | 200, all body keys; cost 1,188 µ$ = `X-Uth-Cost-Microusd`; 50 citations; 13.2 s |
| header propagation | all 6 headers + `x-uth-attribution` on 6/6 gateway and 43/43 Knowledge calls |
| otel | 19 spans, one traceId; `uthereal.service=workflows`, `operation`, `outcome`, `duration_ms`, `account=<tenant>` on every span; `uthereal.model` on the 3 model spans |
| `Prefer: respond-async` | 202 + `Location` + `Preference-Applied`; same key → same run_id |
| SSE resume | ids 1–5, disconnect, `Last-Event-ID: 5` → 6–39 ending in `run_end`; no gaps, no duplicates. `?after=19` → 20–39 with identical data |
| runs get | 200, cost 1,713 = header |
| `operad replay` | exit 0 in 9 ms; byte-identical response; $0 live spend (1,513 µ$ replayed) |
| `operad openapi` | 3.1.0, 8 paths, unique `workflows_*` ids (structural check; no validator installed) |
| `/healthz`, `/readyz` | 200 `ok` / 200 `ready` |

C2 ran on `879c393`, before the review fixes. Those fixes were proven offline (361 tests) and in the route-boundary probes on the final code (§1). A defect found in C2, `operad replay` not showing the $0, is fixed in `a373898`.

## 5. Review (11 findings, all fixed in `d299712`)

| Severity | Finding | Fix |
| --- | --- | --- |
| HIGH | A finished run with non-JSON output (NaN) became a 422; its idempotency key was dropped, so a retry re-ran and re-charged it | `jsonable()` responses; forget a key only on pre-run rejection; post-run failure = cached 500 |
| MED-HIGH | Non-ASCII caller headers passed validation, then broke every outbound call; no size cap | printable ASCII + length caps (tenant too) |
| MED | SSE rebuilt `run_end` as `after + 1`, giving unstable ids and endless `EventSource` reconnects | `last_seq` in the summary; 204 past the end |
| MED | Unmatched 404/405 under `/workflows/v1` were not `ErrorResponse`; the SPA served `index.html` | prefix error handler; SPA exclusion (narrow: `/workflows` SPA routes kept) |
| MED | OpenAPI did not declare the contract headers | `Header(alias=...)` params |
| MED | `/workflows/v1/import` had no body cap | 5 MiB import, 64 MiB other POSTs |
| LOW | `stream()` could absorb a second external cancel | re-cancel in the wait loop |
| LOW | Baseline searched the raw (unstripped, blank) query | strip; blank → none |
| LOW | `uthereal.error.code` was a class name | `error_code()` Foundry codes |
| LOW | Idempotency eviction could drop a running entry | evict finished entries only |
| LOW | Dead `OutputTruncated` replay entry | removed |

## 6. LOC

| Area | Wave 11 start | Now |
| --- | --- | --- |
| Engine (`core, ir, runtime, platform, tools, agents, utils`, `__init__`, `cli`) | 7,203 | 7,734 (+531, of which 353 is the new `service.py`) |
| Dashboard backend | 1,263 | 1,278 |
| Tests (`tests/engine`, `apps/dashboard/tests`) | — | +392 / −17 |
| READMEs (`README`, `operad/README`, `apps/dashboard/README`) | 141 / 413 / 116 | 150 / 478 / 133 |

`service.py` is above the ~180-line target. The extra comes from the typed response models (needed for the OpenAPI schema), the error route class, and the review's idempotency and SSE fixes.

## 7. Open items

| # | Item | Owner |
| --- | --- | --- |
| 1 | **Idempotency store is per process.** A multi-replica Foundry deployment needs a shared key store (Redis or a DB), or sticky routing. | Foundry / deploy |
| 2 | **Parallel baseline search has no live gain** while planner-query searches dominate. A further latency win needs faster or hedged Knowledge search, or a lower planner fan-out. | engine / bridge |
| 3 | `KnowledgeHits.from_wire` could read the `per_source` `groups`, if source diversity is wanted. `exclude_sources` is a bridge no-op; `attributes` schema is unknown. | engine, after bridge docs |
| 4 | `operad/train/fit.py:92` and `tests/optim/fakes.py:99` still name `OperadOutput` in docstrings. | orch-optim |
| 5 | Carried forward: bootstrap/repair rebuild inputs from `input_dump` (images); Blamer `external_service` regex; tenant in LLM effect keys; Gates 1/2 evidence. | orch-optim / decision |
| 6 | Live auth: `/workflows/v1` trusts the tenant and caller headers. Foundry must authenticate in front of it. | Foundry |
