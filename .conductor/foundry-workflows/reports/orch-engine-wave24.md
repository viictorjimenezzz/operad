# orch-engine — Wave 24 Completion Report

Branch `feature/workflows-engine`, base `4e8db81`.

| Commit | Content |
| --- | --- |
| `f74e162` | Track A: failed, budget-exceeded and rejected runs keep their partial `WorkflowTrace` (`/otel` 200, auto OTLP, Studio waterfall) |
| `b2c4868` | Track B: reusable `WorkflowStore` conformance suite; the Protocol declares its hidden contract |
| `6eba4c1` | Track C: integration spec and READMEs (ASD-STE100) |
| (this report) | — |

## 1. Exit gate

| Check | Result |
| --- | --- |
| `python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` | ok; `fastapi` and `httpx` not loaded by `import operad` |
| `import operad` cumulative | median **2.4 ms** over 11 samples (≤ 5 ms) |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **538 passed** (`tests/optim`: 104 passed) |
| `ruff check --select F` (engine packages, cli, `apps/dashboard`, `tests/engine`; via `uvx`) | **0 findings** |
| `pnpm typecheck && pnpm lint && pnpm build` | clean (the frontend needed no change), 0 new npm deps |
| Headless Chrome, 5 rails + 3 failed-run pages | **0 console errors, 0 page errors** on every page (§2) |
| `operad openapi` | OpenAPI 3.1.0, byte-identical over 2 runs and to the base |
| Python 3.12 AST portability test | green (in the suite) |
| **Engine LOC** | **8,131 ≤ 8,150** |
| Throwaway files | removed file by file (`/private/tmp/claude-501/{a24,v24,o24}`); `git status` clean |

## 2. Track A — failure-run traces (`f74e162`, engine 0 net)

**Design: one mechanism, the pause mechanism made general.**

| Part | Rule |
| --- | --- |
| `Module._invoke` | Catches `(Exception, WorkflowPaused)` in one handler and sets `e.partial = WorkflowOutput(response=None, …)`: the run so far, with frames, tenant, traceparent, cost and replayed cost. It re-raises the same exception, so the exception type is unchanged. The outermost invoke wins. |
| `Module.stream` | An error `run_end` carries that partial as `output` |
| Studio `Store` | No logic change: `execute()` already takes `out` from `run_end`, so `error` and `rejected` runs now persist it in the run doc's `output` (as paused runs did). Their summaries also get the real latency and cost; an error run's latency was 0 before. |
| `GET /workflows/v1/runs/{id}/otel` | **200** for `ok`, `paused`, `error` and `rejected` runs. **409** only while a run is running, or for a `cancelled` run (no trace). |
| `OPERAD_OTLP_AUTO_EXPORT=1` | Exports `ok`, `error` and `rejected` runs |

**OTLP on failures.** The root span and the failing span carry `uthereal.outcome="error"`. `uthereal.error.code` comes from the existing `error_code` mapping, not a new one:

| Failure | `uthereal.error.code` | HTTP |
| --- | --- | --- |
| `BudgetExceeded` | `budget_exceeded` | 402 |
| Node `GatewayError(503)` | `upstream_unavailable` | 502 |
| `ApprovalRejected` | `conflict` (the Foundry code set has no `approval_rejected`) | run status `rejected` |

The trace id stays the caller's and the root keeps the caller's parent span.

**Side effects (intended):**
- A failed run's `RunResult` and Studio view now show the citations and tables found before the failure.
- Studio blame / repair / fit now accept `error` and `rejected` runs; they return 409 only when a run has no output.
- `operad/eval/evaluate.py` does not read `.partial`; `tests/optim` is 104/104.

**Tests:**
- **New:** a priced step, a budget cap and a 503. It checks the 402 / 502 with cost header `7`, the spans `Capped` / `pay` / `check` and their codes, `upstream_unavailable` on the root span, the caller's trace id, parent, tenant and costs, the Studio waterfall, and that the respx collector receives both runs.
- **Extended:** the pause / resume test asserts `/otel` on the rejected run: `Gated` (error) → `search` → `draft` → `gate` (error).
- **Updated:** `test_kernel.py` expects the partial output on an error `run_end`.

**Headless Chrome (V24).** Runs were made through Studio's real HTTP path: import, invoke, resume.

| Run | Drawer error text | Frame rows / error rows | `/api/runs/{id}/trace`, `/otel` |
| --- | --- | --- | --- |
| BudgetExceeded (402) | `BudgetExceeded: spent 7 >= max 5 micro-USD` | 3 / 2 | 200, 200 |
| Node 503 (502) | `GatewayError: gateways_ai 503: down` | 3 / 2 | 200, 200 |
| Rejected approval | `ApprovalRejected: gate rejected: no` | 3 / 2 | 200, 200 |

The 5 rails (`/workflows`, `/runs`, `/fit`, `/benchmarks`, `/cassettes`) and the 3 run pages: 0 console errors, 0 page errors.

## 3. Track B — `WorkflowStore` contract (`b2c4868`, engine +4)

**Audit: what the router used from `Store` that the Protocol did not declare.** `service.py` imports nothing from `operad_dashboard`.

| # | Hidden coupling | Now |
| --- | --- | --- |
| 1 | `new_run`'s coroutine result `(summary, WorkflowOutput \| None, BaseException \| None)`; the error may be an `ApiError` | typed inline |
| 2 | Exceptions → status: `KeyError` 404 (unknown id, a digest outside `namespace`), `ValueError` 422, `FileExistsError` 409 (import name taken), `ApiError` as is, `OSError` from `ready` 503 | in the Protocol docstring |
| 3 | Dict shapes: `workflows` rows = `WorkflowInfo` fields; `erase` / `erasure` = `Erasure`; `run` = `{summary, output, input}` | in the Protocol docstring |
| 4 | `spawn` must take any coroutine (the router's idempotent answers too) | inline comment |
| 5 | `namespace=...` means every namespace (resume relies on it) | documented; left typed `Any` (+2 LOC to type) |
| 6 | Summary keys; the event dict `{seq, event, data}` ending at `run_end` / `run_paused` | README §16 (a TypedDict costs about 15 LOC); the `run` row now lists `run_id`, `cost_microusd`, `replayed_cost_microusd`, `latency_ms`, `error` |

**Suite: `apps/dashboard/tests/test_store_contract.py` (116 lines, 8 cases, all pass).**
- **Wiring:** each factory in `FACTORIES = [Store]` gets the test's data dir. A fixture mounts `workflows_router(store)` on a bare FastAPI app behind httpx's ASGI transport.
- **For a host:** a host store (for example `PostgresWorkflowStore`) adds one factory and runs `uv run --no-sync pytest apps/dashboard/tests/test_store_contract.py`.
- **Helpers:** shared with `test_service.py`, not copied.

| Case | Asserts |
| --- | --- |
| Namespaces | tenant isolation + shared catalog visibility |
| Ownership | get, stream, otel, resume, erasure get → 404 for another tenant or caller scope |
| Idempotency | import, invoke, resume: same key + body → same answer; different body → 409. Erasure (no body): same receipt, nothing erased twice. |
| Pause / resume | same `run_id`; the sequence continues with `run_resumed`; prefix replay at $0 (cost 7, replayed 7, live header `0`); `checkpoint_drift` 409 |
| Erasure | only the tenant's runs and namespace go; other tenants and the shared catalog stay; the receipt 404s for others |
| OTel | 200 on `ok`, `error`, `rejected` |

**Limit:** the router does not expose cassettes, so the suite covers their erasure only through the paused run's 404 and `deleted_runs`. The file-level check stays in `test_service.py`.

## 4. Track C — docs (`6eba4c1`)

| File | Change |
| --- | --- |
| `11-UTHEREAL-SRC-INTEGRATION-SPEC.md` | Auto-OTLP / push rows: `ok`, `error`, `rejected` (partial trace; cancelled has none), `uthereal.outcome` and error codes; `/otel` 200 / 409 rule; "Store contract" row in the multi-replica checklist (add a factory to `FACTORIES`, the pytest command); promotion step 11 requires the suite. Two false lines removed ("ok runs only", "error / rejected carry no trace"). |
| `operad/README.md` | `invoke`: every exception carries `.partial`; Store `run` row summary keys; a "Conformance" row; `conflict` row = otel of a running or cancelled run |
| `apps/dashboard/README.md` | failed-run waterfall; `/otel` 200 / 409; blame / repair / fit accept `error` and `rejected`; the conformance suite in the tests row |
| `README.md` | unchanged (nothing false) |

## 5. LOC

| Area | Wave 24 start | Now |
| --- | --- | --- |
| Engine | 8,127 | **8,131** (+4: the Protocol contract; the failure-trace change is 0 net) |

## 6. Open items

| # | Item | Owner |
| --- | --- | --- |
| 1 | `ApprovalRejected` maps to `conflict`; a dedicated code would need a Foundry code-set change | Foundry contract (if wanted) |
| 2 | Summary keys and event dicts are documented, not typed (a TypedDict costs about 15 LOC) | engine (if wanted) |
| 3 | The conformance suite cannot see cassettes through the router; a host store needs its own file / blob deletion check | promotion work |
| 4 | Carried forward: erasure has no fence for a concurrent run and keeps idempotency in process memory; Entra / Admission middleware and shared Postgres / Redis / Blob stores; re-save `SearchScreenRead` / `IterativeRetrieve` bundles and drop the `graphrag_medical.py:83` patch (orch-optim); bridge capacity; CLI cold-start floor | as before |
