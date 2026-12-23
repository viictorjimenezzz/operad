# Unified Studio (apps/dashboard) — Wave 2 API Contract (backend ⇄ frontend)

One app: `apps/dashboard/` = `operad_dashboard/` (FastAPI backend, <= 600 LOC) + `frontend/` (React 19 + Vite SPA,
moved from `apps/frontend/`). `apps/studio/` and `apps/frontend/` are deleted. Backend serves the built SPA
(`frontend/dist/`) at `/` with SPA fallback; all data under `/api`. JSON only; zero pickle.

## Graph projection (engine: `operad/ir/views.py::to_io_graph(spec, trace=None) -> dict`)
```
{ "spec_digest", "root": "<class name>",
  "nodes": [{ "path", "parent_path", "name", "class", "node_kind", "composite_kind",
              "input_type", "output_type", "model" (resolved model id | null), "is_decision_leaf": bool,
              "decision": {"axes"?: [str], "criteria"?: [str], "confidence_threshold"?: float} | null,
              "pinned_rules": [str], "pinned_rules_sha256": str | null,
              "trainable_params": [{"name", "kind", "requires_grad"}],
              "loop": {"max_iter", "until"} | null, "map": {"concurrency"} | null, "router_branches": [str],
              "trace_stats": {"executions", "status", "latency_ms", "cost_microusd", "cached_input_tokens",
                              "citations_minted", "fired_branches": [str]} | null }],
  "edges": [{ "id", "source", "target", "edge_kind": "contains|data|field_map|router_branch|guard|loop_back",
              "field_mappings": [{"target_field", "source"}], "fired": bool | null }] }
```
`fired` is null when no trace is given; with a trace, unfired Router/Guard branch edges are `false`.

## Endpoints (all JSON; SSE where noted)
| Rail | Method & path | Body → Response |
| --- | --- | --- |
| Workflows | `GET /api/workflows` | `[{name, digest, aliases: {draft?, stable?}, root, nodes, created_at}]` from `WorkflowRegistry` |
| Workflows | `GET /api/workflows/{digest}` | `{spec: WorkflowSpec, graph: to_io_graph(spec), mermaid}` |
| Build | `POST /api/workflows/from_intent` | `{goal, knowledge: [str], name?}` → `{name, digest, graph}` (publishes `@draft`) |
| Build | `POST /api/workflows` | `{name, spec}` (WorkflowSpec JSON) → `{name, digest}`; `POST /api/workflows/{name}/promote` `{ref}` |
| Runs | `POST /api/workflows/{digest}/runs` | `{input: {...}, max_cost_microusd?, cassette?: {path, mode}}` → `202 {run_id}` |
| Runs | `GET /api/runs` | `[{run_id, digest, name, status, started_at, latency_ms, cost_microusd, cached_input_tokens, citations}]` |
| Runs | `GET /api/runs/{run_id}` | run summary + `{output, error}` |
| Runs | `GET /api/runs/{run_id}/trace` | `{run_id, digest, status, totals: {latency_ms, cost_microusd, budget_cap_microusd, input_tokens, cached_input_tokens, output_tokens}, frames: TraceFrame[], graph: to_io_graph(spec, trace), citations: [{alias, handle, title, section_path, receipt, window, quote_verified, conflict}], grounding_audit: {verified_markers, unverified_markers, quote_mismatches, veto}, pinned_snapshots: [Pin]}` |
| Runs | `GET /api/runs/{run_id}/events` (SSE) | `event: node_start|node_end|run_end`, `data: {run_id, node_path, node_kind, status, latency_ms, cost_microusd}` |
| Runs | `POST /api/runs` | ingest an externally executed run: `{spec, output: WorkflowOutput JSON}` → `{run_id}` |
| Repair | `POST /api/runs/{run_id}/blame`, `POST /api/runs/{run_id}/repair` | delegates to `operad.train`/`operad.optim` (always importable); repair → `202 {job_id}` + `GET /api/jobs/{job_id}` |
| Optimize | `POST /api/workflows/{digest}/fit` → `202 {job_id}`; `GET /api/jobs/{job_id}` | `{status, events: [...], result}` |
| Benchmarks | `GET /api/benchmarks` | scorecard JSON files under `$OPERAD_BENCHMARKS_DIR` (default `benchmarks/foundry_workflows/`), read-only |
| Cassettes | `GET /api/cassettes`, `GET /api/cassettes/{name}` | list JSONL cassettes under `$OPERAD_CASSETTE_DIR`; entries `[{key, kind, response_preview}]` |
| Meta | `GET /api/health` | `{ok, version, gateways_url, knowledge_url}` |

State: `$OPERAD_DATA_DIR` (default `.operad-studio/`): `registry/` (WorkflowRegistry), `runs/<run_id>.json`
(`{summary, spec_digest, output}`), in-memory job table. Runs execute in-process via `asyncio.create_task`
with an `ObserverBus` observer that fans `node_start/node_end` dicts into per-run SSE queues.

## Frontend (5 rails, react-router)
`/workflows` (list + Build-from-intent form + graph), `/runs` + `/runs/:runId` (compound graph with fired/unfired
edges, s1-decision teal cards, `🔒 N pinned` badges, `$0` transform pills, Map/Loop containers; frame timeline;
`<CitationText>` clickable `[C#]` chips → `<EvidenceDrawer>` with receipt + verbatim window + handle; Blame→Fix→Verify
drawer calling blame/repair), `/fit/:jobId` (Pareto scatter cost vs quality from job
result), `/benchmarks` (scorecards table), `/cassettes` (list + entries). Data via TanStack Query; SSE via EventSource.

## Wave 3 additions (backend ⇄ frontend; authoritative)
- `GET /api/knowledge/databases` → `[{id, tables: [str]}]` from `:18500/healthz` (`corpora`, `tabular_tables`; tables
  mapped to a corpus by `<slug with - → _>_` prefix), 2 s timeout, `[]` when offline. Build rail renders selectable chips.
- `GET /api/runs/{run_id}/frames/{index}/prompt` → `{full_prompt: str | null}` (= `trace.full_prompt(frames[index])`, 404 out of range); bulk trace frames omit it (fetched lazily when the viewer is expanded).
  Frames keep `iteration_or_item_index`; the Run inspector groups frames under a Map/Loop node by that index (selector).
- `to_io_graph(spec, trace)` node `trace_stats.decision` (decision leaves only, null otherwise):
  `{n: int, escalations: int, mean_confidence: float, mean_entropy: float, labels: [{label, mean_p}]}`
  aggregated from frame `output_dump`s (`DecisionOut` or `ScoredBatchOut.items[].scores[axis]`; for the scorer also
  `axes: [{axis, labels: [{label, mean_p}], escalations}]`, and the top-level fields are the first (relevance) axis's,
  never pooled across axes). Frontend draws probability + entropy bars.
- `GET /api/benchmarks` → `{suites: [{suite, split, primary_metric, arms: [{arm, n, primary_mean, by_stratum: {..},
  citation_grounding_rate, mean_cost_microusd, p50_latency_ms, p95_latency_ms, source}]}]}` parsed from
  `$OPERAD_BENCHMARKS_DIR/{baselines,results}/*.json` (Baseline A `day0_monolithic.json` → arm `baseline_a`;
  `Scorecard`-shaped JSONs → arm from file stem / `arm` field; unknown shapes skipped with `errors: [{file, error}]`).
  Frontend: suite comparison table + SVG Pareto scatter (x = mean cost µUSD, y = primary score, r ∝ p95, tooltip).
- Blame/Repair/Fit adapt Studio records to the REAL `operad.train` / `operad.optim` API (see operad/train/{repair,fit}.py,
  operad/optim/blamer.py, operad/eval/seam.py); responses: blame → `BlameVerdict` JSON; repair/fit → `202 {job_id}` +
  `GET /api/jobs/{job_id}` `{status, events, result}` where fit `result.candidates: [{digest?, cost_microusd, quality, p95_ms, ci?}]`.
  One running job per kind (else `409`); each job runs under `max_cost_microusd` (default `optimize.DEFAULT_CAP` = $2).

## Wave 4 additions (backend ⇄ frontend; authoritative)
- `GET /api/jobs/{job_id}/events` (SSE): replays the job's log, then follows it live: `event: node_end` (one per evaluated
  top-level invocation, `{job_id, event, node_class, status, latency_ms, cost_microusd}`), `event: optim` (operad.train
  `on_event` progress `{type: blame|proposal|candidate|promoted|rejected|done, ...}`, passed only when the installed
  `repair`/`fit` accepts `on_event`), terminal `event: job_end` `{job_id, status, error}`. 404 for unknown jobs.
  The frontend `useJob` fetches the job once, follows SSE while `running`, refetches on `job_end` (no polling).
- Repair and fit job `result` also carry `pinned_rules: {intact, before: {path: sha256}, after: {path: sha256}}` (SHA-256 of
  each node's `pinned_rules`, from the specs before/after), `delta: {metric: "canary"|"val", before, after}` (repair: the
  pre-patch canary pass vs the post-patch canary mean; fit: seed val mean vs best), `grounding_vetoes` (post-patch canary /
  best val scorecard), `cost_spent_microusd` (job budget meter, helper LLMs included), `cap_microusd`.
- `GET /api/benchmarks` → `{suites, gates, errors}`. Arms add `secondary: {metric: mean}` and `errors` (errored samples);
  suites add `gate_metric` (`verified_acc` for `t2-ragbench` per 09 §1, else `primary_metric`) and `fits: [{mode, steps,
  source, val_history, vs: {ref: Bootstrap}, live_spend_microusd, leaks, chosen? (pareto: `pareto_front<i>`), diffs? (quality)}]`
  (val split only). Parsed: harness summaries `<name>.<suite>.<split>[.limitN].json` (`b_seed`, `baseline_c`, `pareto_front*`,
  `fit_seed`, ...; arm = file stem's first segment), Baseline A, raw Scorecards, optimizer runs (`mode` in quality|pareto:
  `fit_quality.<suite>.json`, `pareto_fit.<suite>.json`), `gate3_report.json`. Skipped: `*.traces.json`, other `gate3_*`,
  `holdout_gate*`, `replay_*`; anything else → `errors`.
- `gates: [{gate: 1..5, target, status: pass|fail|pending, checks: [{label, value, ok: bool|null}]}]` (fail if any check
  fails, pass if all pass, else pending). Gate 1: per suite with `baseline_a`, the best complete (same n, 0 errors)
  non-baseline arm, preferring arms that beat A on gate metric, mean cost and p50 latency. Gate 3: `gate3_report.json`
  (>= 40 traces, top-1 >= 85%, DG/CF/NF abstention precision >= 90%, 0 collateral edits, pinned intact). Gates 2, 4, 5: pending.

## Wave 5 additions
- `to_io_graph` `trace_stats` gains `iterations` (Loop: max body iterations in any run), `converged` (Loop: false when any run hit `max_iter`), and `verdicts` (leaves inside a Loop body whose output *produces* a boolean `sufficient`/`ok`: `[{iteration, ok, next_query?, missing_bridge?}]`); all null elsewhere. The Run inspector groups frames under their innermost Map/Loop body.

**Wave 6 additions:** `GET /api/workflows/{digest}/bundle` downloads a `Module.save`-format WorkflowBundle (`<name>-<digest[:12]>.json`, metadata name/operad_version/created_at); `POST /api/workflows/import[?name=]` takes that bundle JSON, 422s on schema_drift or untrusted imports (rebuilds via `from_spec`; trust via `allow_imports` / `OPERAD_TRUSTED_IMPORTS`), publishes alias `draft`, returns `{name, digest}`.

**Wave 8 additions:** `GET /api/runs/{run_id}/otel` → the run trace as an OTLP/JSON `ExportTraceServiceRequest` (`WorkflowTrace.to_otlp()`: `resourceSpans[0].resource` `service.name=operad`, `scopeSpans[0].scope.name=operad`, one span per frame from `to_otel_spans()`; 404 unknown, 409 while running or without output). The run loop consumes `Module.stream()`; SSE `node_start|node_end|run_end` payloads are unchanged.

**Wave 9 additions:**
- Tenant: an `X-Uthereal-Tenant` request header on `POST /api/workflows/{digest}/runs`, `.../invoke` and `/api/workflows/from_intent` runs the work under `run_context(tenant=...)`; GatewaysAI and Knowledge calls then send `X-Uthereal-Tenant: <t>` + `x-uth-attribution: tenant=<t>;operation=<op>` (op: the request `operation` for Gateways, the route lane for Knowledge). Without the header: the env (`UTHEREAL_TENANT`) / default tenant. Knowledge coalescing, LRU and disk-cache keys and per-request-tenant knowledge effect keys hold the effective tenant; LLM effect keys do not.
- `POST /api/workflows/{digest}/invoke`: body as `/runs` (`{input, max_cost_microusd?, cassette?}`), synchronous. The run is persisted like an async run (`/api/runs`, `/trace`, `/otel`). `200` → `WorkflowOutput` JSON; failures → `{detail: "<Type>: <msg>", run_id}` with `402` BudgetExceeded, `422` invalid input (ValidationError/ValueError, BuildError), `502` GatewayError/KnowledgeError, else `500`; `404` unknown digest. Every response (errors included) carries `X-Operad-Run-Id` and `X-Uth-Cost-Microusd` (the output's cost; on failure the budget meter's spend before it).

**Wave 10 additions:**
- `GET /api/runs?tenant=<t>` lists only the runs stored under tenant `t`; `?scoped=true` lists only the runs of the request's `X-Uthereal-Tenant` (no header: the runs started without one). No query: every run (unchanged). A malformed or empty `tenant`, or `tenant` with `scoped=true`: `422`. It is a listing filter, not tenant isolation: any caller can list any tenant's runs. The store keeps an in-memory summary index keyed by run file and mtime (a changed file is re-parsed; listings return copies), so a listing does not re-read every run file.
- `GET /api/benchmarks` reads wave-prefixed files (`w3_*`): arm names keep the prefix; `SKIP` patterns match the name without it. Arms add `metric` (the arm's own primary metric, which `by_stratum` uses; none recorded: the suite's). The suite's `primary_metric` is `baseline_a`'s, else the suite's gate metric, else the most common arm metric. When an arm's metric differs from it (t2 arms since Wave 3 score `verified_acc`), `primary_mean` is re-keyed to the suite metric and the arm's own mean goes to `secondary[metric]`. Pareto `chosen` = the front member with the chosen `values` (`<prefix>pareto_front<i>`); fit `leaks` count `leak_check_edited` when present.
- Gate evidence: per (evidence kind, suite) the latest wave wins (`gate3_report`: `after_fix` preferred). A gate shows `pass` only when every check is established; an unmeasured criterion is `ok: null` (`pending`). An evidence file without a string `suite` or the fields its gate reads goes to `errors`; a gate that still fails to evaluate is `pending` with an `evaluation error` check (never a 500). Gate 1: per suite the newest-generation seed arm (`b_seed` < `b2_seed` < `w4_b3_seed`; fit and pareto arms re-score from cassettes, so their latency is replay latency) vs `baseline_a` on mean cost, p50 and p95 latency; the gate-metric row is pending until a paired bootstrap vs A exists (point means shown). Gate 2: `build()` rejection, clean abstention and bounded termination rows are pending (no evidence file); minimum `citation_grounding_rate` of the val/holdout workflow arms and the grounding vetoes of the holdout gate runs. Gate 3: `gate3_report[.after_fix].json` (DG/CF/NF precision pooled from `abstention_per_kind`, plus the 4-kind pooled P / R). Gate 4: per suite `holdout_gate4.<suite>.json` (holdout `fit_vs_seed` must be Green; the val verdict is evidence text) and the same wave's `fit_quality` run (edited-value leaks); "beats baseline_c on the holdout" and "canary-regressing candidates rejected" are pending. Gate 5 ("discovers"): passes when at least one suite meets all of: `holdout_gate5.<suite>.json` cost cut >= 45%, model-latency p95 cut > 0, bootstrap `ci_low >= -0.01`, and that suite's `replay_parity.*.json` runs identical (scorecard and all traces).
- On the real `benchmarks/foundry_workflows/`: 0 parse errors; Gate 1 pending (newest seed arms `b2_seed` beat A on cost, p50 and p95 in both suites; no paired bootstrap vs A; enterpriserag fact_score 0.692 vs A 0.698), Gate 2 pending (three criteria unmeasured), Gate 3 passes, Gate 4 fails (holdout fit vs seed Yellow: t2 +0.0 pp, enterpriserag +1.0 pp), Gate 5 fails (t2: -79.7% cost, CI low +0.0 pp, 66/66 replay parity, but model p95 +32.9%; enterpriserag: 0% cut, 59/60 replay).

**Wave 11 additions (Foundry service contract; `operad/platform/service.py`):**
- `workflows_router(store)` is a FastAPI `APIRouter` over a `WorkflowStore` protocol (`ready`, `workflows`, `import_bundle`, `new_run`, `spawn`, `run`, `events(run_id, after)`). Studio mounts it with its `Store` (before the SPA catch-all); Foundry can mount it with its own store. FastAPI is imported lazily: `import operad` does not import it. `/api/*` is unchanged.
- `GET /healthz` → `200 {"status":"ok"}` (`workflows_health_get`). `GET /readyz` → `200 {"status":"ready"}`, or `503` `ErrorResponse` (`upstream_unavailable`) when the registry or runs dir is missing or not writable (`workflows_readiness_get`).
- Each `/workflows/v1` error (request validation included) is a closed `ErrorResponse{code, message, details: dict | null}`: `invalid_request` (400/405/413/422: validation, unsafe digest, bad tenant/caller header, input the workflow rejects), `not_found` (404), `conflict` (409: Idempotency-Key reuse, import name clash, otel of a run without output), `budget_exceeded` (402), `upstream_unavailable` (502 Gateways/Knowledge, 503 readiness), `internal_error` (500 and any unexpected failure). A failed run's error has `details.run_id`.
- `GET /workflows/v1` (`workflows_workflows_list`) → `[{name, digest, aliases, root, nodes, created_at}]`.
- `POST /workflows/v1/import[?name=]` (`workflows_workflows_import`): body is a `WorkflowBundle`; same rules as `/api/workflows/import` (`Store.import_bundle`, shared) → `{name, digest}`.
- `POST /workflows/v1/{digest}/invoke` (`workflows_runs_invoke`): body `{input, max_cost_microusd?}`. Headers `X-Uthereal-Tenant`, `X-Uthereal-Caller-Scope`, `x-uthereal-caller`, `traceparent`, `tracestate` go to `run_context(tenant=, caller_scope=, caller=, traceparent=, tracestate=)` (control characters: 422). Sync `200` → `{run_id, digest, status, output, citations, tables, cost_microusd, duration_ms, error}` with `X-Uth-Cost-Microusd` and `X-Operad-Run-Id`. `Prefer: respond-async` → `202 {run_id, status: "running"}` with `Location: /workflows/v1/runs/{run_id}`, `Preference-Applied: respond-async`, `X-Operad-Run-Id`.
- `Idempotency-Key` (import, invoke and resume; scoped per operation, `X-Uthereal-Tenant` and `X-Uthereal-Caller-Scope`; last 1024 keys in memory, per process): the same key with the same request (path digest, body, `?name=`, sync/async) replays the first response (status, body, headers) and does not publish or run again. A concurrent duplicate waits for the first. The same key with a different request → `409 conflict`. A request rejected before any work (404/422) forgets its key. A run that started stays cached, also when it failed. A client disconnect does not cancel the work.
- `GET /workflows/v1/runs/{run_id}` (`workflows_runs_get`) → the same `RunResult` (`output: null` while running) with `X-Uth-Cost-Microusd`.
- Run ownership: a run is visible only to the `X-Uthereal-Tenant` and `X-Uthereal-Caller-Scope` that started it (absent matches absent). Get, events stream, otel and resume answer `404 not_found` for another tenant's or caller scope's run, the same as an unknown run.
- `GET /workflows/v1/runs/{run_id}/events/stream` (`workflows_runs_events_stream`): SSE frames `id: <seq>\nevent: node_start|node_end|run_end\ndata: <json>\n\n`. `seq` starts at 1 and increases by 1 per run (`Store` event logs are `{seq, event, data}`). The stream replays only events with `seq > max(?after, Last-Event-ID)`, follows live events, sends `: keepalive\n\n` every 15 s while quiet, and ends after `run_end`. Headers: `Cache-Control: no-store`, `X-Accel-Buffering: no`. When the log of a run is retired from memory (or the run was ingested), the stream sends only a `run_end` rebuilt from the summary, numbered `after + 1`.
- `GET /workflows/v1/runs/{run_id}/otel` (`workflows_runs_otel`) → `WorkflowTrace.to_otlp()` (404 unknown run, 409 while running or without output).
- `operad openapi [--out FILE]` prints the OpenAPI 3.1 JSON of this router only (sorted keys, no network). It needs FastAPI (`operad[dashboard]`), else it prints a hint and exits 2.
- Store fixes: `Store._run_path` rejects run ids that are not one safe file-name segment (`.`, `..`, separators; lookups → 404, ingest → 422). A job's events are stored once, in its SSE log: `GET /api/jobs/{id}` builds `events` from that log (payloads before `job_end`, each with `job_id`).

**Wave 14 additions (`ApprovalGate` pause / resume; `operad/platform/service.py` + `Store`):**
- Recording: a run of a workflow that holds an `ApprovalGate` and has no explicit cassette records to `<data dir>/runs/<run_id>.jsonl` (`record_missing`). The summary keeps `cassette` (`{path, mode}`) and `checkpoint`.
- Pause: a run that reaches an `ApprovalGate` without a decision ends `status: "paused"`. It persists the partial output (trace, cost, citations, tables) and `checkpoint: {checkpoint_id, node_path, prompt, payload}`. Sync invoke → `200 RunResult` with `status: "paused"` and `checkpoint` (`citations` and `tables` added: what the run bound so far). Async → `202` as before; `GET /workflows/v1/runs/{id}` shows `paused`.
- `POST /workflows/v1/runs/{run_id}/resume` (`workflows_runs_resume`): body `{approved: bool, comment?: str, override?: {field: value}}`. Headers as invoke (`Idempotency-Key` per op `resume`, tenant and caller scope; `X-Uthereal-Tenant`, caller and trace headers; `Prefer: respond-async`). The run keeps its `run_id`: the store runs the same digest on the saved input under the saved cassette, with `run_context(approvals={node_path: {...decision, checkpoint_id}})`. The prefix replays at $0 with the same `[C#]` / `[T#]`; only the nodes after the gate run live. `404`: unknown run, or the request tenant or caller scope is not the run's. `409`: the run is not paused (also a second resume with another key), or the Idempotency-Key was used with another body. A rejection ends the run `status: "rejected"` (`200`, `error: "ApprovalRejected: <path> rejected[: comment]"`, `output: null`); nothing downstream runs. A changed gate payload pauses again.
- `RunResult`: `status` is one of `running|ok|error|cancelled|paused|rejected`; adds `checkpoint` (`Checkpoint | null`) and `replayed_cost_microusd` (the part of `cost_microusd` replayed from the cassette at $0). `X-Uth-Cost-Microusd` (invoke, resume, run get) is the live spend: `cost_microusd - replayed_cost_microusd`.
- SSE: a pause logs `run_paused` (`data.checkpoint`) and the stream ends after it. A reconnect with `Last-Event-ID` = the `run_paused` seq gets `204` (this stops the reconnects of an `EventSource`); after the resume, open the stream again from that seq. A resume continues the same log: `run_resumed` (`node_path`: the gate), the node events (replayed prefix included), then `run_end`; seq stays contiguous. When the log is gone (restart), the store rebuilds `run_paused` from the summary at its `last_seq` and a resume continues after it.
- Studio Runs rail: a paused row shows a `paused` pill, the checkpoint prompt and Approve / Reject buttons (`data-testid` `paused-run`, `checkpoint-prompt`, `approve`, `reject`). The buttons call `POST /workflows/v1/runs/{id}/resume` with the run's `tenant` and `caller_scope` (from its `/api/runs` row) as `X-Uthereal-Tenant` / `X-Uthereal-Caller-Scope`, and refresh the list. `rejected` is terminal (warn tone).
