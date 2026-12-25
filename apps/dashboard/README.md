# operad Studio (`apps/dashboard`)

One app: `operad_dashboard/` (FastAPI backend) and `frontend/` (React 19 + Vite SPA).
The backend serves `frontend/dist/` at `/` with SPA fallback. All data is under `/api`.
API and graph contract: [`studio-api-wave2.md`](../../.conductor/foundry-workflows/design/studio-api-wave2.md).
Graph projection: `operad.ir.views.to_io_graph(spec, trace=None)`. SDK: [`operad/README.md`](../../operad/README.md).

## Run

| Command (from the repo root) | Result |
| --- | --- |
| `uv sync --extra dashboard` | Install the backend. |
| `operad-dashboard --host 127.0.0.1 --port 7860 --data-dir .operad-studio` | Start the Studio (these are the defaults). |
| `operad studio [--host H] [--port P] [--data-dir D]` | Same launcher; flags that you do not set keep the defaults above. |
| `make dashboard` | Load `.env`, then start on `127.0.0.1:7860` with `./.operad-studio`. |
| `make build-frontend` | Build the SPA into `frontend/dist` (required for `/`). |

Runs execute in the server process: `asyncio.create_task` inside `run_context(observers=[...])`, under
`cassette_context` when the request names a cassette.

| Data path | Contents |
| --- | --- |
| `<data-dir>/registry/` | `WorkflowRegistry`: `<name>/<digest>.json` bundles and `@<alias>` files |
| `<data-dir>/runs/<run_id>.json` | `{summary, spec_digest, output}` (`output` is the `WorkflowOutput` JSON) |
| `<data-dir>/runs/<run_id>.jsonl` | Cassette of a workflow with an `ApprovalGate` (`record_missing`). A request cassette is copied in, never written. |
| `<data-dir>/jobs/<job_id>.json` | Persisted fit and repair job snapshots (`GET /api/jobs`, `GET /api/jobs/{job_id}`). |
| `<data-dir>/blobs/<sha256>` | Extracted `ImagePart` binary blobs served by `GET /api/blobs/{sha256}`. |
| `<data-dir>/ratings.jsonl` | Human run ratings written by `POST /api/runs/{run_id}/rating` (`HumanFeedbackLoss` format). |
| memory | Live runs, jobs and SSE event logs (the last 256 finished are kept); one summary per run file (for `GET /api/runs`) |

## Environment variables

| Variable | Default | Effect |
| --- | --- | --- |
| `OPERAD_DATA_DIR` | `.operad-studio` | Data directory of `create_app()` with no argument. The CLI always passes `--data-dir`. |
| `OPERAD_CASSETTE_DIR` | `<data-dir>/cassettes` | Root of `GET /api/cassettes` and of run `cassette.path`. |
| `OPERAD_BENCHMARKS_DIR` | `benchmarks/foundry_workflows` | Root of `GET /api/benchmarks` (`baselines/`, `results/`, `evidence/`). |
| `GATEWAYS_AI_URL` | `http://127.0.0.1:18443` | Model calls; shown by `/api/health`. |
| `KNOWLEDGE_QUERY_URL` | `http://127.0.0.1:18500` | Knowledge calls, `/api/knowledge/databases` (`/healthz`, 2 s timeout); shown by `/api/health`. |
| `OPERAD_MAX_RUNS` | unset | Keep at most this many finished runs on disk: when a run ends, the oldest finished ones (run file, cassette, index entry) go. The run that just ended stays. Running and paused runs stay and do not count. Read at startup; a value that is not an integer >= 1 gives a warning and no cap. A failed eviction gives a warning; the run is still saved. Set it well above the peak number of concurrent runs. A finished run can go before an async client polls it; that poll then gets `404`. |
| `OPERAD_TRUSTED_IMPORTS` | unset | Extra import prefixes that specs may load (`operad` is always trusted). |
| `OPERAD_STUDIO_HOSTS` | unset | Comma-separated extra `Host` names Studio answers. Always allowed: `localhost`, `127.0.0.1`, `::1` and the `--host` it binds. |

The engine variables (tokens, tenant, timeouts, caches) are in the [root README](../../README.md#environment-variables).

## Rails (frontend)

| Rail | Routes | Content |
| --- | --- | --- |
| Workflows | `/workflows`, `/workflows/:digest` | Registry list with envelope chips, build from intent, and bundle import/export. Graph shows `NodePromptInspector` (`task`/`rules`/`config`, `requires_grad` badges). Includes schema-driven `RunForm` (cassette selector, image upload) and `FitDrawer` (`expected`, `critique`, `trainable`, `draft_rubric`). |
| Runs | `/runs`, `/runs/:runId` | Run list with "Pending Approvals" filter and badge; compound graph with fired/unfired edges; frame timeline grouped by Map/Loop item (`degraded` pills, tool calls, `BlobThumbnails` for `ImagePart` refs). `CheckpointBanner` shows paused gate prompt, payload, citations, comment, JSON override, and Approve/Reject (SSE updates in place). `RatingBar` saves pass/fail/score/note ratings to `ratings.jsonl`. Blame -> Fix -> Verify drawer with side-by-side diffs and 1-click Promote. |
| Optimize | `/fit`, `/fit/:jobId` | `OptimizeConsolePage` lists persisted fit and repair jobs with status filters. `/fit/:jobId` streams SSE progress, shows a clickable `ParetoScatter` (cost vs quality) with candidate inspector, side-by-side diffs, and 1-click `PromoteButton` (`@stable`). |
| Benchmarks | `/benchmarks` | Suite x arm scorecards (`verified_acc` gate column for t2), optimizer runs, clickable `ParetoScatter` per suite. Vision Gates 1–5 come from the latest wave's evidence files. Click a gate to expand its criteria (status, measured value, threshold, evidence files). Gate 5 replays must be cross-seed, miss-free and $0. See "Scorecard files". |
| Cassettes | `/cassettes` | Cassette list with entry metadata, key/kind/model search and filters, expandable request/response previews, and a "Replay run with cassette" workflow link. |

### Scorecard files

| Rule | Detail |
| --- | --- |
| Wave prefix | `w<N>_`, `w<N>b_`, and run variants of one or more segments (`w4b_axes_`, `w4b_axes_v2_`). The latest wave wins: `w4_` < `w4b_` < `w5_`. One latest-wave rule ranks the file name prefix and keeps only the newest wave: Gate 1 `gate1_seed_vs_a` files per suite, Gate 2 grounding arms per suite and split, Gate 4 fit runs per suite. Gate evidence: one file per kind, suite and split; of one wave's files (run variants, one name in `results/` and `evidence/`), the one in `evidence/`, then the newest. |
| Directories | `baselines/`, `results/` and `evidence/`. Each rule applies in all three. |
| Skipped | `*_probe.json` and `*_probe.<suite>.json` service probes (no result), e.g. `w5_gate1_probe.legalbench-rag.json`. `*.traces.json` sidecars, `replay_*` replayed scorecards and `gate3_*` Gate 3 inputs other than `gate3_report`, e.g. `w6_gate3_clip_ab.json` (a clip A/B, not a Gate 3 report). |
| Blocked fit | `*.blocked.json` lists on its suite as a fit with a `blocked` pill and its reason (`status`, e.g. `0 proposals in 8 steps`); never gate evidence. |
| Fit run | Attaches to `split` or `val_split` (e.g. `val60`). A quality fit row keeps `abstained` and `abstain_reason`. The Benchmarks table shows an `abstained` pill and the reason. |
| Gates 4, 5 | Pair the fit run / replays of the same prefix. |
| Gate 4 supersession | Per suite, a supersession can apply. It needs two conditions. The latest-wave `fit_quality` runs are from a newer wave than the latest `holdout_gate4`. Each run ended on the seed (`diffs` is `[]` or `abstained` is true: no holdout spent). Then one neutral row (`ok` null) per run replaces the holdout rows: `<suite> fit (<prefix>)` with `no change shipped (0 promotions; holdout preserved)` or `abstained: <abstain_reason>`. Otherwise the suite keeps its latest holdout rows. Gate 2 grounding vetoes still count the latest holdout run. |
| Gate 4 baseline_c | Per suite: the latest-wave `baseline_c_blind.<suite>.<split>.json` arm (a harness summary). Studio pairs it with `<prefix>holdout_fit_quality.<suite>.<split>.json`, where `<prefix>` is the prefix of the suite's latest `holdout_gate4`. Studio reads `scores` (the per-sample scores) from the two files and calculates a paired bootstrap of fit - blind (`operad.eval.stats.paired_bootstrap`). The row `<suite> holdout fit vs blind rewrite (baseline_c)` shows `mean_delta [ci_low, ci_high] verdict` and the two files. Green passes. Red fails. Yellow is pending. If one of the two files is missing, the row shows `no holdout run` and is pending. |
| Gate 4 status | Fail when a row fails, for example a Red baseline_c row. Pass when one suite has holdout `fit_vs_seed` Green, 0 grounding vetoes and 0 leaks. Otherwise pending. A pending baseline_c or canary row does not stop a pass. |
| Live check | 558 real merged JSON files (Wave 10): 0 parse errors. 4 of 5 gates pass. Gate 1 fails: every suite is Yellow on quality against Baseline A (pooled n=183, +1.2 pp). Gate 2 passes 11/11 (citation grounding 1.0 over 32 latest-wave arms). Gate 3 passes (`w5_gate3_report`, n=76). Gate 4 passes on `t2-ragbench` (n=63): +50.8 pp against the Day-0 seed and +69.8 pp against blind rewrite, both Green, 0 vetoes, 0 leaks. Gate 5 passes through `t2-ragbench` w4 (cost -77.1%, model p95 -16.1%). The w10 `graphrag-medical` rows: cost -87.2%, model / wall p95 -12.5% / -20.0%, replay 60/60 x 2; quality -1.2 pp [-5.2, +2.6] fails the CI low >= -1.0 pp check. Headless Chrome: 6 routes, 0 errors; the DOM equals the API on all 54 gate rows. |

### Gate 1 / Gate 2 evidence contract

orch-optim `benchmarks/foundry_workflows/gates.py` writes these files to `evidence/` as `<prefix>gate<g>_<check>[.<suite>.<split>].json`. Each file has the envelope `{wave, gate, check, suite?, split?, pass, summary}` and the fields below. Studio ignores `pass` and `summary`: it calculates each criterion from the fields. Per kind, suite and split, the file of the latest wave applies. Gate 1 `gate1_seed_vs_a`: per suite, only the latest wave applies. Studio ignores the older waves' splits of that suite. A criterion with no file is pending. A file without a required field goes to `errors`; the gate does not change.

| Gate | File | Required fields | PASS rule |
| --- | --- | --- | --- |
| 1 | `gate1_seed_vs_a.<suite>.<split>.json` | `suite`, `split`, `metric`; `seed{arm, n, errors, mean, cost_microusd_mean, p50_latency_ms, p95_latency_ms}`; `baseline_a{n, mean, cost_microusd_mean, p50_latency_ms, p95_latency_ms}`; `bootstrap{mean_delta, ci_low, ci_high, n, verdict}` (seed - A) | Quality: `bootstrap.verdict` is `Green`. Cost, p50 and p95: seed < A. Pending if `seed.errors` > 0 or `bootstrap.n` != `baseline_a.n` (each sample that A scored must be paired). |
| 1 | `gate1_meta_bootstrap.json` (`gates.py meta`; optional, one row) | `pooled.n_weighted{mean_delta, ci_low, ci_high, p_ge_zero, n, verdict}` (seed - A, stratified by suite); `pooled_cuts{cost, wall_p50_n_weighted_mean_of_suite_cuts, wall_p95_n_weighted_mean_of_suite_cuts, model_p50, model_p95}` (fractions: 0.6 = -60%); `suites[{suite, split, n_paired}]` | As a per-suite row: `verdict` is `Green` (Yellow fails) and the cost, wall p50 and wall p95 cuts are > 0. Studio shows the model cuts but does not check them. The row does not replace the per-suite rows. |
| 1 | no `gate1_seed_vs_a` file for that suite, but a `baseline_a` arm on a suite and split | the newest `b<N>_seed` arm | Quality is pending (point means, no paired bootstrap). Cost, p50 and p95: seed < A. |
| 2 | `gate2_build_rejection.json` | `rejected`, `total`, `provider_calls` | `rejected` = `total` > 0 and `provider_calls` = 0. |
| 2 | arms in `results/` | `citation_grounding_rate` of each val/holdout workflow arm of the latest wave of its suite and split | The minimum is 1.0. The row shows the minimum and its file. |
| 2 | `holdout_gate4/5.<suite>.json` | `grounding_vetoes` of each run | The sum is 0. |
| 2 | `gate2_abstention.json` | `clean_abstentions`, `unrecorded`, `fabricated_markers`, `answerable_controls`, `controls_answered` | `clean_abstentions` = `unrecorded` > 0. A second check: `controls_answered` = `answerable_controls` (pending when `answerable_controls` is 0), so an always-abstaining workflow fails. A third check: `fabricated_markers` = 0. |
| 2 | `gate2_bounded_termination.json` | `bounded`, `total`, `provider_calls` | `bounded` = `total` > 0 and `provider_calls` = 0. |
| 2 | `gate2_baseline_c.<suite>.<split>.json` | `verified` and `blind`, each `{mean, cost_microusd_mean, model_latency_ms{p50, p95}, veto_rate}`; `bootstrap{..., verdict}` (blind - verified) | Verified < blind on cost, model p50 and model p95. Verified `veto_rate` = 0. `bootstrap.verdict` is not `Green`. |

A gate passes only when all its checks pass. It fails when one check fails. Otherwise it is pending. Gate 4: see "Gate 4 status". Gate 5 passes when one suite passes all its checks.

## API

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/api/workflows` | Registry rows `{name, digest, aliases, root, nodes, created_at}`. |
| GET | `/api/workflows/{digest}` | `{spec, graph, mermaid}`. |
| GET | `/api/workflows/{digest}/bundle` | Download a `Module.save`-format bundle (`<name>-<digest[:12]>.json`). |
| POST | `/api/workflows/import[?name=]` | Import a bundle (<= 5 MiB). Rebuilds it with `from_spec`; publishes `@draft`; returns `{name, digest}`. |
| POST | `/api/workflows/from_intent` | `{goal, knowledge, name?}` -> `{name, digest, graph}` (publishes `@draft`). |
| POST | `/api/workflows` | `{name, spec}` -> `{name, digest}`. |
| POST | `/api/workflows/{name}/promote` | `{ref="draft", to="stable"}` -> `{name, digest}`. |
| POST | `/api/workflows/{digest}/runs` | `{input, max_cost_microusd?, cassette?: {path, mode}}` -> `202 {run_id}`. `mode`: `replay` (default) or `record_missing`. |
| POST | `/api/workflows/{digest}/invoke` | Body as `/runs`. Synchronous: runs, persists like `/runs`, returns `200` `WorkflowOutput` JSON. Failure: `{detail, run_id}`. Response headers (errors too): `X-Operad-Run-Id`, `X-Uth-Cost-Microusd`. |
| POST | `/api/runs` | Ingest an external run `{spec, output, name?}` -> `{run_id}`. |
| GET | `/api/runs[?tenant=T][&scoped=true]` | Run summaries, newest first. `tenant`: only runs stored under `T`. `scoped=true`: only runs of the request `X-Uthereal-Tenant` (no header: runs started without one). |
| GET | `/api/runs/{run_id}` | Summary + `output` (the response). |
| GET | `/api/runs/{run_id}/trace` | `{run_id, digest, status, totals, frames, graph, citations, grounding_audit, pinned_snapshots}`. |
| GET | `/api/runs/{run_id}/otel` | OTLP/JSON `ExportTraceServiceRequest` of the run trace (`WorkflowTrace.to_otlp`). `404` unknown run; `409` run has no output (running or cancelled). `ok`, paused, `error` and `rejected` runs answer `200` (a failed run: partial trace, `uthereal.outcome=error`). |
| GET | `/api/runs/{run_id}/frames/{index}/prompt` | `{full_prompt}` of one frame. |
| GET | `/api/runs/{run_id}/events` | SSE: `node_start`, `node_end`, `run_end`. |
| POST | `/api/runs/{run_id}/rating` | `{score, note?}` -> save human rating to `ratings.jsonl` (`RatingBar`). |
| GET | `/api/runs/{run_id}/rating` | Return the latest saved rating for `run_id`. |
| GET | `/api/blobs/{sha256}` | Serve an extracted `ImagePart` binary blob (immutable cache). |
| POST | `/api/runs/{run_id}/blame` | `RepairBody` -> blame verdict JSON. Blame, repair and fit accept `error` and `rejected` runs; `409` for a run with no output. |
| POST | `/api/runs/{run_id}/repair` | `RepairBody` -> `202 {job_id}`; publishes a patched workflow (non-empty diff) as `@repair`. |
| POST | `/api/workflows/{digest}/repair` | `RepairBody` (with `run_id`) -> `202 {job_id}`; repairs a run against `digest`. |
| POST | `/api/workflows/{digest}/draft_rubric` | `DraftRubricBody` -> `{rubric}` drafted via `RubricDrafter` for `FitDrawer`. |
| POST | `/api/workflows/{digest}/fit` | `FitBody` (`train_run_ids`, `val_run_ids`, `expected`, `critique`, `trainable`) -> `202 {job_id}`; publishes the best workflow as `@fit`. |
| GET | `/api/jobs[?kind=fit\|repair][&limit=100]` | List persisted and live optimization jobs (`OptimizeConsolePage`). |
| GET | `/api/jobs/{job_id}` | `{job_id, kind, status, events, result, error}`. |
| GET | `/api/jobs/{job_id}/events` | SSE: `node_end`, `optim`, `job_end`. |
| GET | `/api/benchmarks` | `{suites, gates, errors}`. |
| GET | `/api/knowledge/databases` | `[{id, tables}]` from the bridge; `[]` when offline. |
| GET | `/api/cassettes` | `[{name, size_bytes, modified_at}]` of `*.jsonl`. |
| GET | `/api/cassettes/{name}` | `[{key, kind, response_preview}]`. |
| GET | `/api/health` | `{ok, version, gateways_url, knowledge_url}`. |
| GET | `/{path}` | SPA file, else `index.html`; 404 when `dist/` is missing. |

| Status | Cause |
| --- | --- |
| 202 | Run, repair or fit started. |
| 400 | `Host` not allowed (DNS-rebinding guard, every Studio-mode route; `OPERAD_STUDIO_HOSTS`). Fit without train/val runs, or with a run in both; run without a recorded input; repair/fit runs from more than one tenant; fit/repair of a workflow with an `ApprovalGate`. |
| 402 | `/invoke`: `BudgetExceeded`. |
| 404 | Unknown workflow, run, frame, job or cassette; path outside the configured directory. |
| 409 | Run has no output yet; a job of the same kind runs; import name holds other workflows. |
| 413 | Import body > 5 MiB; any other POST body > 64 MiB. |
| 415 | Studio mode (all POST routes, `/workflows/v1` included): `Content-Type` is not `application/json` (cross-site simple requests cannot send it). `--service-only` has no Host or Content-Type rule: Foundry fronts it. |
| 422 | `/runs`, `/invoke`: the input does not validate against the workflow input (no run starts). Invalid `X-Uthereal-Tenant`. `ValueError` or `BuildError` (unsafe name or digest, forged `spec_digest`, invalid output, unloadable spec); import with `schema_drift` or untrusted imports. |
| 502 | `/invoke`: `GatewayError`, `KnowledgeError` or `OutputTruncated`. Any other error during an `/invoke` run: 500. |

Request header `X-Uthereal-Tenant: <tenant>` on `POST /api/workflows/{digest}/runs`, `.../invoke` and
`/api/workflows/from_intent` runs the work under `run_context(tenant=...)`. Without it: `UTHEREAL_TENANT`, else the default.
The run stores its tenant; blame, repair and fit re-run under that tenant. A tenant must not contain `;`, `,`, `=`,
whitespace or control characters. A client disconnect on `/invoke` does not cancel the run.

## Foundry service (`/workflows/v1`)

`create_app()` mounts `workflows_router(store)` over the Studio `Store`, before the SPA catch-all. `create_app(studio=False)` (`--service-only`) mounts only the service routes: `/api/*` has no ownership checks, so never expose it to tenants. `create_app(include_health=, require_positive_budget=)` and `operad-dashboard --no-health --require-positive-budget` set the router flags (`operad/README.md` section 16); `operad studio` does not pass them.
Full contract (headers, `ErrorResponse` codes, idempotency, SSE resume): [`operad/README.md` section 16](../../operad/README.md#16-foundry-service-operadplatformservice).

| Method | Path | `operation_id` |
| --- | --- | --- |
| GET | `/healthz`, `/readyz` | `workflows_health_get`, `workflows_readiness_get` |
| GET | `/workflows/v1` | `workflows_workflows_list` |
| GET | `/workflows/v1/{digest}` | `workflows_get` |
| POST | `/workflows/v1/import[?name=]` | `workflows_workflows_import` |
| POST | `/workflows/v1/from_intent` | `workflows_from_intent` |
| POST | `/workflows/v1/{digest}/invoke` | `workflows_runs_invoke` |
| GET | `/workflows/v1/runs` | `workflows_runs_list` |
| POST | `/workflows/v1/runs/{run_id}/cancel` | `workflows_runs_cancel` |
| POST | `/workflows/v1/runs/{run_id}/resume` | `workflows_runs_resume` |
| GET | `/workflows/v1/runs/{run_id}` | `workflows_runs_get` |
| GET | `/workflows/v1/runs/{run_id}/events/stream` | `workflows_runs_events_stream` |
| GET | `/workflows/v1/runs/{run_id}/otel` | `workflows_runs_otel` |
| POST | `/workflows/v1/erasures` | `workflows_erasures_create` |
| GET | `/workflows/v1/erasures/{erasure_id}` | `workflows_erasures_get` |

`POST /workflows/v1/erasures` needs the `X-Uthereal-Tenant` header (else `422`). It accepts an `Idempotency-Key` and answers `200` with the `Erasure` receipt. `GET /workflows/v1/erasures/{erasure_id}` answers the receipt to its owner tenant only. Any other caller gets `404`.

`GET /workflows/v1` rows and the import response carry `envelope`: the static bounds of one run (`max_llm_calls`, `max_knowledge_calls`, `max_service_calls`, `max_hops`, `per_item` (kind -> paths), `models`, `bound_databases`, `has_*` flags, `pinned_rules_digest`). Fields: [`operad/README.md` section 16](../../operad/README.md#16-foundry-service-operadplatformservice).

| Envelope chip (Workflows rail) | Meaning |
| --- | --- |
| `max_llm`, `max_know`, `max_svc` | `max_*_calls`; `max_svc` shows when > 0. `+/item`: its kind has a `per_item` path, so the count is not a hard bound (tooltip lists the paths). |
| model names | `models`. |
| `cascade`, `loop` | `has_cascades`; `has_loops` (tooltip `max_hops`). |

The envelope has `has_checkpoints` (an `ApprovalGate`). A paused run has `status="paused"` and a `checkpoint`; resume it with `POST .../resume` `{approved, comment?, override?}` (tenant and caller scope must match, else the unknown-run `404`; `409` when not paused). Its SSE log stays open: `run_paused`, then `run_resumed` ... `run_end`. Rules: [`operad/README.md` section 16](../../operad/README.md#16-foundry-service-operadplatformservice).

| Namespace rule | Detail |
| --- | --- |
| Service routes | A tenant request (`X-Uthereal-Tenant`) imports into `tenants/<sha256(tenant)>/<name>` under `<data-dir>/`. It sees its own namespace + the shared one (`registry/`), never another tenant's. A digest it cannot see: unknown-digest `404`. `GET /workflows/v1` lists own rows first, then shared. No tenant: shared namespace. |
| `/api/*` | Developer view of every namespace. Import, publish and promote write to the shared namespace. |
| Plan roots | `PlannedWorkflow` (`from_intent`) imports as `planned_<12 hex of spec digest>` without `?name=`: no `409`; the same bundle is idempotent. |
| Erasure | `POST /workflows/v1/erasures` (tenant required) deletes the tenant's runs and `tenants/<sha256(tenant)>/`; receipts under `<data-dir>/erasures/`. A run task has its `run_id` as its asyncio task name from creation (`Store.spawn(coro, name=run_id)`). So an erasure cancels a queued run before it starts, and the run writes no files. |
| Auto OTLP | `OPERAD_OTLP_AUTO_EXPORT=1` + an OTLP endpoint env var: each `ok`, `error` and `rejected` run's trace is pushed in the background (default off). |
| Shutdown | Lifespan (Studio and `--service-only`): cancel and await run and job tasks, then pending OTLP exports, up to `DRAIN_S = 10 s`; persist live runs as `cancelled` ("server shutdown"); close pooled HTTP clients. The launcher cuts open connections (SSE) after `GRACE_S = 5 s` so the drain always runs. |
| Bounds | Spec cache LRU 512; run index LRU 4,096. |

Full store contract: [`operad/README.md` section 16](../../operad/README.md#16-foundry-service-operadplatformservice).

`operad openapi [--out FILE]` prints the OpenAPI 3.1 JSON of these routes.

Repair and fit jobs call `operad.train`. Each job has a spend cap: `max_cost_microusd`, else $2
(`optimize.DEFAULT_CAP`). Default trainable globs: `task`, `rules`, `*.task`, `*.rules`.

## Frontend

| Command (in `frontend/`) | Purpose |
| --- | --- |
| `pnpm install --frozen-lockfile` | Install dependencies (`make frontend-install`). |
| `pnpm dev` | Vite on `:5173`; proxies `/api` to `127.0.0.1:7860` (`make dev-frontend`). |
| `pnpm typecheck` | `tsc --noEmit` (`make frontend-typecheck`). |
| `pnpm lint` | `biome check src`. |
| `pnpm build` | Build into `dist/` (`make build-frontend`). |

## Tests

| Command (from the repo root) | Scope |
| --- | --- |
| `uv run --no-sync pytest apps/dashboard/tests -q` | Offline backend tests (`make test-dashboard`). `tests/test_store_contract.py` is the reusable `WorkflowStore` suite: a host adds its factory to `FACTORIES`. |
| `bash scripts/verify.sh` | Engine + Studio tests, then frontend typecheck and build when `pnpm` and `node_modules` exist. |
