# orch-engine — Wave 20 Completion Report

Branch `feature/workflows-engine`, base `924df1a`.

| Commit | Content |
| --- | --- |
| `ecd0120` | Track B1: Python 3.12+ portability invariant test (audit: 0 findings) |
| `08c08dc` | Track C1: expandable Vision Gate cards (per-criterion status / value / threshold / evidence) |
| `3d1b51d` | Track C2 diet, platform (−53) |
| `56d233a` | Track C2 diet, core / ir / runtime / tools / agents (−76) |
| `1e0a0d7` | Track C2 diet, leaves / retrieval (−22): engine 8,200 → **8,049** |
| (this report) | — |

Track A (live TCP E2E) found no defects, and Track B2 (`HopAuditor` cache) was measured negative: neither needed a code change.

## 1. Exit gate

| Check | Result |
| --- | --- |
| `import operad, operad.eval, operad.optim, operad.train` | ok; `fastapi` and `httpx` not loaded. operad's own import is **2.3 ms** cumulative (`-X importtime`; ≤ 10 ms target); fresh process 0.03 s vs a bare interpreter at 0.02 s. |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **474 passed** (`tests/optim`: 86 passed) |
| `ruff check --select F` (engine packages, cli, `apps/dashboard`, `tests/engine`) | **0 findings** |
| `pnpm typecheck && pnpm lint && pnpm build` | clean, 0 new npm deps |
| Headless Chrome, 5 rails, real merged benchmarks | **pass, 0 console errors**, 0 parse errors; gates pending / pending / pass / fail / PASS; Gate 3 and Gate 5 cards expand to their criteria tables by click and Enter, then collapse (§4) |
| `operad openapi` | OpenAPI 3.1.0, byte-identical over 2 runs and to the base sha |
| **Engine LOC** | **8,049 ≤ 8,050** (§4) |
| Throwaway files | removed by literal path (`/private/tmp/claude-501/{a20,b20a,b20b,c20a,c20b,c20c,c20d}`); `git status` clean |

## 2. Track A — live full-stack TCP proof (no defects)

Setup (frozen `924df1a` export):
- a real uvicorn `--service-only` server on :7960;
- a stdlib OTLP collector on :7961;
- a pass-through counting proxy between the server and the live bridge (`KNOWLEDGE_QUERY_URL` / `KNOWLEDGE_HARNESS_URL` / `GATEWAYS_AI_URL` → :7962 / :7963);
- every call made through **`WorkflowClient`** over real TCP.

| Step | Result |
| --- | --- |
| `healthz` / `readyz` | `ok` / `ready` |
| `from_intent` (generic policy-QA goal, enterpriserag) → `save` → `import_bundle` ×2 (one key) | `planned_aa7484d223a7` (= digest prefix); both answers identical; envelope 16 nodes, max_llm 9, max_knowledge 15 |
| async `invoke` (t-prod / cortex-1 / `traceparent`) → `stream_events` | 202 in 0.13 s; live SSE seq 1–39 contiguous, ends at `run_end` (45.7 s) |
| `get_run` | ok, 778 µ$, 55 citations, a grounded answer |
| `get_otel` | 19 spans; **every traceId = the caller's**; the root's parent = the caller's span; `uthereal.{account=t-prod, duration_ms, model, operation, outcome, service}` |
| `export_otlp` → collector | True; 1 POST of valid OTLP, 19 spans, body byte-identical to `get_otel` |
| Gated `SearchScreenRead → ApprovalGate → VerifiedSynthesizer`: sync `invoke` | `paused` in 13.7 s; checkpoint with 45 citations; 432 µ$ |
| `stream_events` / `resume(approved=True)` | seq 1–31 → `run_paused`; resume ok in 1.4 s: cost 509 = **replayed 432 (whole prefix) + live 77**, **0 Knowledge calls** (proxy), 1 gateway call (the writer); `stream_events(after=31)` 32 `run_resumed` … 73 `run_end`; then 204 |
| Cross-tenant / wrong scope / no headers | `FoundryServiceError(404, "not_found")` on `get_run`; 404 on `resume` as another tenant |

**Notes:**
- `WorkflowClient` has no call that returns a `WorkflowTrace`. The OTLP push used the run record on disk, whose `to_otlp()` equals `get_otel` exactly.
- **Observation:** the gated `SearchScreenRead(expand=True)` made only 1 Knowledge search before the gate (Wave 14 counted 5 calls). It still bound 45 citations.

## 3. Track B — portability and `HopAuditor` cache

**Python 3.12+ audit:** 51 files (all of `operad/` + `apps/dashboard/operad_dashboard/`), **0 findings**.
- **Byte-compile:** every file compiles under real CPython 3.12.12 and 3.13.9 (uv-managed).
- **TYPE_CHECKING names:** no module without `from __future__ import annotations` uses a `TYPE_CHECKING`-only name in an annotation.
- **Stdlib and syntax:** no post-3.12 stdlib APIs, no PEP 696 defaults, no `__annotate__`.
- **Guard:** an invariant test now enforces the 3.12 grammar (`ast.parse(feature_version=(3, 12))`) and the annotation rule repo-wide.

**`HopAuditor` message-boundary cache: negative, nothing changed** (offline measurement, $0; the live step was gated off).

| Fact | Value |
| --- | --- |
| Hops that call `HopAuditor` | hops 1–2 only (the final hop skips the audit since Wave 11) |
| Prompt size | hop 1 ≈ 780–794 tokens; hop 2 ≈ 1,122–1,135 |
| First divergence hop 1 → 2 | inside the user message (`evidence` gains lines), so today only the ~300-token system message could be reused |
| Best `render_last` layout (`evidence`, `searched`) | ≈ 405 reusable tokens |
| Ceiling (hop 2 = hop 1's full prompt + an appended update) | ≈ 780–800 tokens; would also need frozen hop-1 digests and a `render.py` change |
| Gate (≥ 1,024 cached tokens) | not reachable: below it in every layout |

## 4. Track C — Studio gate drill-down and structural diet

**Expandable Vision Gate cards** (`08c08dc`):
- Each gate check now carries `threshold` and `evidence` (relative file paths); the gate rules and statuses are identical.
- Each `/benchmarks` gate card is a button (`aria-expanded` / `aria-controls`) with a "k/n pass" count. It opens a table with criterion, status pill, measured value, threshold and evidence.
- Chrome on the real data, matching the API row for row:
  - Gate 3: 6/6 pass rows (`results/w3_gate3_report.after_fix.json`).
  - Gate 5: 8 rows, including t2 cost −77.1% against a ≤ −45.0% threshold and both replay-parity files.
  - Gate 4: 15 rows.

**Structural diet: 8,200 → 8,049 (−151).**

| Pass | Lines | What |
| --- | --- | --- |
| Platform (`3d1b51d`) | −53 (≈ 26 structural, 17 docstring, 10 layout) | One retry/backoff description in `_http.send`; one `gateways._parse(data, api)`; `ServiceNode.forward` hands the sidecar to `_call(sc, x)`; client headers reuse `runtime.context`'s table |
| Core / ir / runtime / tools / agents (`56d233a`) | −76 (≈ 51 code, 25 docstring / comment) | `composite_kind` implies `node_kind`; one trace-graph chain; `static_prefix` from one section table; predicate operators once; table-driven `intent._node`; reason-carrying `_require`; `to_spec` via `named_modules()`; single-use helpers inlined |
| Leaves / retrieval (`1e0a0d7`) | −22 (9 code, 4 docstring, ~9 reflow) | `_require` for build checks; two single-use helpers inlined; `itertools.batched`; two 120-column reflows |

**What was checked:**
- **Contracts, byte-identical against the base snapshot:**
  - spec JSON and digests for every pattern / archetype / leaf, plus all `compile_plan` cases;
  - offline traces, outputs and prompts;
  - effect keys (llm, decision, knowledge, predict);
  - request bodies, headers and cassette bytes;
  - retry paths and Blamer texts;
  - envelopes, the architect prompt, the OpenAPI sha and every `WorkflowClient` request.
- **Microbenchmarks, flat** (best-of, machine loaded; ms): Sequential(20) 0.316 → 0.268, Workflow(20) 0.405 → 0.372, Map(5000) 117 → 105, cassette 5k load 3.74 → 3.68, `to_otel_spans` (5,001 frames) 104 → 90.

**Honest notes on the diet:**
- About 25% of the cut is docstring trimming (pointers to existing README sections) or reflowing to the repo's 120-column style.
- A few lines sit close to the no-packing rule:
  - multi-entry dicts in `static_prefix` and in the `views.py` sums;
  - `if`/`raise` pairs folded into `_require(...)` calls;
  - two reflowed calls, one of them at 127 characters.
- No multi-statement lines and no new `# fmt: skip` were added.
- Prompt-, schema- and digest-feeding text was frozen. The contract check caught one `EvidenceSet` docstring edit that changed a spec digest, and it was reverted.

## 5. LOC

| Area | Wave 20 start | Now |
| --- | --- | --- |
| Engine | 8,200 | **8,049** (−151) |
| Dashboard backend | 1,592 | 1,598 (gate criteria fields) |

## 6. Open items

| # | Item | Owner |
| --- | --- | --- |
| 1 | The gated `SearchScreenRead(expand=True)` made 1 search before the gate in the live E2E (was 5 calls in Wave 14); worth a look at planner fan-out on that question | engine |
| 2 | `WorkflowClient` has no way to fetch a run's `WorkflowTrace` for `export_otlp` (the service exposes OTLP JSON instead); a client-side `export_otlp(run_id)` passthrough is a possible small addition | engine (if wanted) |
| 3 | Studio threshold strings are display text written to match the rules ("model < 0%" for the p95 row; "all" for the Gate 4 canary row) | Studio |
| 4 | Carried forward: bright question / database mismatch and graphrag-medical availability; writer premise disclaimers (a `fit()` target); orch-optim Gate 1 (Yellow bootstraps) / Gate 2 re-run + Baseline C; `replay_errors` in orch-optim fit/repair; `evaluate.py` must catch `WorkflowPaused`; Foundry routes not live; per-process idempotency store; auth in front of `/workflows/v1` (deploy `--service-only`). | as before |
