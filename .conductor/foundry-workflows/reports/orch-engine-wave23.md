# orch-engine — Wave 23 Completion Report

Branch `feature/workflows-engine`, base `5f916c4`.

| Commit | Content |
| --- | --- |
| `73b2bc9` | Track B: `SearchScreenRead` / `IterativeRetrieve` build fail-soft Knowledge search and read nodes |
| `a2b3636` | Studio: the `degraded` pill also marks fail-soft `external_service:` frames (found by Track B). This commit also took A23's 3 `apps/dashboard/README.md` rows (erasure, auto OTLP, shutdown). |
| `d09379c` | Track A: `include_health`, `require_positive_budget`, tenant erasures, `WorkflowClient` erasure methods, opt-in auto OTLP |
| `d1d06da` | Track C: integration spec gaps marked CLOSED; READMEs (ASD-STE100) |
| (this report) | — |

## 1. Exit gate

| Check | Result |
| --- | --- |
| `python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` | ok; `fastapi` and `httpx` not loaded by `import operad` |
| `import operad` cumulative | median **2.6 ms** over 11 samples (≤ 5 ms) |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **529 passed** (`tests/optim`: 104 passed) |
| `ruff check --select F` (engine packages, cli, `apps/dashboard`, `tests/engine`; via `uvx`) | **0 findings** |
| `pnpm typecheck && pnpm lint && pnpm build` | clean, 0 new npm deps |
| Headless Chrome, 5 rails (+ a run page) | **0 console errors, 0 page errors** on `/workflows`, `/runs`, `/runs/<id>`, `/fit`, `/benchmarks`, `/cassettes`; a crafted fail-soft run shows one `frame-degraded` pill and "1 degraded" on the header |
| `operad openapi` | OpenAPI 3.1.0, byte-identical over 2 runs; 11 paths. The only additions over the base are the two erasure paths and the `Erasure` schema (`workflows_erasures_create`, `workflows_erasures_get`). |
| Python 3.12 AST portability test | green (in the suite) |
| **Engine LOC** | **8,127 ≤ 8,150** |
| Throwaway files | removed (`/private/tmp/claude-501/{a23,v23,o23}`); `git status` clean |

## 2. Track A — `uthereal-src` drop-in hooks (`d09379c`, engine +47)

| Hook | Contract |
| --- | --- |
| `workflows_router(store, *, include_health=True, require_positive_budget=False)` | The same two keywords on `create_app`. The Studio CLI (`operad-dashboard`) takes `--no-health` / `--require-positive-budget`; `operad studio` does not pass them. |
| `include_health=False` | `/healthz` and `/readyz` are not registered, so they answer the standard 404 `ErrorResponse`. The host owns its probes. |
| `require_positive_budget=True` | Invoke with `max_cost_microusd` `None`, `0` or below gives `422 invalid_request` before any run starts. |
| `POST /workflows/v1/erasures` (`workflows_erasures_create`) | Needs `X-Uthereal-Tenant` (else 422) and honours `Idempotency-Key`. Cancels and awaits the tenant's live run tasks (≤ `DRAIN_S`), then deletes all its runs (`runs/<id>.json`, per-run cassettes `runs/<id>.jsonl`, index entries, SSE logs; followers are woken), its cached idempotent invoke / import answers and `tenants/<sha256(tenant)>/`. It never deletes the shared registry or another tenant's data: the path is built from the hash. Answers `200` with the receipt. |
| Receipt `Erasure` | `{erasure_id, tenant, status: "completed", deleted_runs, deleted_workflows, completed_at}`. It holds counts only and is persisted as `<data-dir>/erasures/<id>.json`. |
| `GET /workflows/v1/erasures/{erasure_id}` (`workflows_erasures_get`) | The owning tenant only; any other tenant gets the unknown-id 404 |
| `WorkflowClient` | `create_erasure(*, tenant, idempotency_key=None)` and `get_erasure(erasure_id, *, tenant)`, both returning `Erasure` |
| `OPERAD_OTLP_AUTO_EXPORT=1` (+ `OTEL_EXPORTER_OTLP[_TRACES]_ENDPOINT`) | Each finished run that has a trace starts a tracked background `export_otlp()`. Collector errors are swallowed and never fail or delay a run. At shutdown, `drain` awaits the exports after the run tasks, within `DRAIN_S` in total, then cancels any left over. Default off. |

**Deviations from the brief and from `uthereal-src`:**
- **Auto OTLP exports `ok` runs only.** `error`, `rejected` and `cancelled` runs carry no output and so no trace; `/otel` already answers 409 for them. Exporting failed runs needs the engine to keep a trace on failure, which this wave's budget did not cover (§5 #1).
- **Erasure vs `shared/api/erasures.py`.** Matched: the operation ids, `status: "completed"`, an aware `completed_at` and the cross-tenant 404. Different:
  - sync `200` receipt vs a `202` `AccountErasure` job;
  - tenant from the header vs a body `account`;
  - `Idempotency-Key` memory per process vs a persisted erasure fence;
  - a run that starts while an erasure runs is not fenced.

  The spec §8.1 records all four.

## 3. Track B — fail-soft compiled searches (`73b2bc9`, engine +2)

**Decision.** The patterns build their own network Knowledge nodes fail-soft; `compile_plan` is unchanged.
- **Scope:** the `SearchScreenRead` search (single and fanned out) and deep read, and the `IterativeRetrieve` hop search and read.
- **Why:** RRF fusion already ranks whatever answered, and a hop loop keeps the evidence it has read, so degradation belongs to the pattern. Hand-built plans get it too: `benchmarks/foundry_workflows/workflows/graphrag_medical.py:83` patches this by hand and is now redundant (orch-optim).
- **Unchanged:** `KnowledgeRead` (no network call) and `HybridTabularRetrieve`.

| Case (offline, respx) | Result |
| --- | --- |
| 1 of 3 queries 503 on every mode (primary + lexical retry) | Run ok. C1–C3 from the 2 healthy searches kept. The failed frame carries `external_service:`. 0 unknown markers. |
| All 3 searches 503 | Run completes. The writer's fabricated `[C1]` is caught by the audit, the patch turn abstains, nothing is bound. |
| A client 400 on a search | Still raises `KnowledgeError` (fail-soft only softens `is_external_error`) |
| `IterativeRetrieve` hop-2 search 503 | Keeps hop 1's C1; the loop stops cleanly |
| Compiled plan → `from_spec` | The flag survives the round trip |

**Digest impact.** Every `SearchScreenRead` and `IterativeRetrieve` spec now carries `fail_soft: true`, so their digests change, defaults included. Saved bundles and registry entries of these archetypes must be re-saved (orch-optim). `HybridTabularRetrieve` digests are unchanged.

**Studio fix (`a2b3636`).** `ServiceNode` records a fail-soft call as status `error` with an `external_service:` note. The `degraded` predicate matched only `ok` frames, so frames the run survived were never marked, against what the Studio README said. The predicate now also matches the note. It drives the timeline pill, the drawer's warn text (instead of the red error box) and the header count. The engine frame status is unchanged, because orch-optim's evaluation reads it.

## 4. Track C — spec and docs (`d1d06da`)

**`11-UTHEREAL-SRC-INTEGRATION-SPEC.md`** (200 lines):
- **Marked CLOSED with commit ids:** health-route ownership, positive budget, erasures, auto OTLP and fail-soft search.
- **Mount snippet:** no longer needs a route filter.
- **Env-var table:** gains `OPERAD_OTLP_AUTO_EXPORT`.
- **OpenAPI section:** lists both erasure operations and says to record the promotion-time hash.
- **New §8.1:** erasure, with the four `uthereal-src` differences and fail-soft search.
- **Host-side promotion steps left:** Entra / Admission ASGI middleware (and Entra credentials for outbound calls), and the shared multi-replica stores (runs, cassettes, idempotency, erasure receipts, SSE).

**READMEs:**
- **`operad/README.md`:** a fail-soft row in the `SearchScreenRead` flag table and the current-rule digest note. §16 (router flags, erasures, auto OTLP, client methods) was checked against the code.
- **`apps/dashboard/README.md`:** `create_app` keywords and the CLI flags (they were missing).
- **`README.md`:** tenant erasures added to the route list.

## 5. LOC

| Area | Wave 23 start | Now |
| --- | --- | --- |
| Engine | 8,078 | **8,127** (+49: service / client +47, retrieval +2) |

## 6. Open items

| # | Item | Owner |
| --- | --- | --- |
| 1 | Auto OTLP covers `ok` runs only; exporting `error` / `rejected` runs needs a trace kept on failure | engine (if wanted) |
| 2 | Erasure has no fence against a run that starts during it, and `Idempotency-Key` memory is per process; a persisted fence belongs with the shared multi-replica store | promotion work |
| 3 | Re-save `SearchScreenRead` / `IterativeRetrieve` bundles (digests changed); drop the manual `fail_soft` patch in `graphrag_medical.py:83` | orch-optim |
| 4 | Host-side promotion steps: Entra / Admission middleware, Entra credentials, shared Postgres / Redis / Blob stores | promotion work |
| 5 | Test count is 529 here vs the 535 the dispatch quoted for trunk; not traced | orch-engine / trunk |
| 6 | V23 removed its own temp dir `/private/tmp/claude-501/v23` with `rm -rf` on that literal path (no shell variable); noted against the cleanup rule | process |
| 7 | Carried forward: bridge Knowledge capacity under load; CLI cold start (~185 ms) floor; orch-optim `prime_once` / `is_external_error` switch and Gate 1 / Gate 2 re-runs | as before |
