# 11 — `uthereal-src` Drop-In Integration Spec (`services/foundry/workflows`)

> Scope: promote `operad` (engine, `/workflows/v1` service) into `uthereal-src/services/foundry/workflows`, aligned with
> `uthereal-src` PR #11878 (`feature/eng-000-foundry-vision`: `services/foundry/{cortex,office,predict,research,solve,shared}`; `comply` removed) and `services/foundry/AGENTS.md`. Base: `feature/foundry-workflows-trunk` (Wave 13 + PR #11878 alignment). It covers the store contract test (`apps/dashboard/tests/test_store_contract.py`), tenant erasures (`include_erasures=False` for `build_erasure_router`) and the
> gateway host allowlist (`OPERAD_ALLOWED_GATEWAY_HOSTS`). References are `file` + symbol. "Host app" = the `uthereal-src` FastAPI
> app. "Router" = `operad.platform.service.workflows_router`. "Store" = an object that implements `WorkflowStore`.

## 0. Decisions to confirm before the port

| # | Decision | Recommendation | Alternative and its cost |
| --- | --- | --- | --- |
| D1 | Import name of the engine | Keep the top-level package `operad`. Ship it as a path distribution (`[tool.uv.sources] operad = { path = "services/foundry/workflows/engine" }`), as the SDK partitions do. | Vendor as `services.foundry.workflows.src.operad`: every `class_path` in every spec changes, so every `spec_digest`, bundle, registry entry and cassette key breaks. |
| D2 | App factory | Use `create_foundry_app(...)` (`shared/src/app.py`) with the router in `routers=`. | `operad_dashboard.app.create_app(studio=False)`: no admission, no telemetry, no jobs DB. Use it only for local and staging runs. |
| D3 | Store backend | New `src/store.py`: Postgres schema `workflows` + `FoundryBlobStore` bucket `foundry.workflows`. | Port `operad_dashboard/store.py` (local disk): one replica only; breaks the Foundry "Operational objects" rule. |
| D4 | Graceful shutdown | `HTTP_SHUTDOWN_SECONDS` (15 s, shared) for uvicorn, then `Store.drain` (`DRAIN_S` 10 s). | operad launcher `GRACE_S` 5 s. Either way set the platform termination grace >= graceful + `DRAIN_S` + 5 s. |

## 1. Module and file map

| `operad` repo path | `uthereal-src` target | Rule |
| --- | --- | --- |
| `operad/` (core, ir, runtime, platform, agents, tools, utils) | `services/foundry/workflows/engine/operad/` | Copy unchanged. Keep `py.typed` and the section READMEs. |
| `operad/{eval,optim,train}/` (orch-optim) | same `engine/operad/` | Copy unchanged: `Module.evaluate/repair/fit` resolve them. The service routes never call them. |
| `pyproject.toml` | `services/foundry/workflows/engine/pyproject.toml` | Keep `name`, `version`, `requires-python`, `dependencies`, `[project.scripts]`, hatch wheel. Drop `[project.optional-dependencies] dashboard`, `[dependency-groups]`, `[tool.uv.*]`. |
| — | root `pyproject.toml` group `foundry-workflows` | `operad`, `fastapi`, `uvicorn`, `jobs`, `knowledge-sdk`, `storage-sdk`, `azure-identity`, OTel packages (copy the `foundry-predict` pattern). |
| `operad/platform/service.py` (router, models, `openapi()`) | stays in `engine/operad/platform/` | Mount from `api/router.py`. Do not fork. |
| — | `services/foundry/workflows/api/{main,router}.py` | `main.py`: `create_app(settings)` + `main()` (uvicorn). `router.py`: `TITLE`, `VERSION`, `ROLES`, `build_openapi()`. |
| — | `api/openapi.json`, `api/contract.lock.json` | Generated; see section 5. |
| `apps/dashboard/operad_dashboard/store.py` (`Store`) | `src/store.py` (rewritten, D3) | Keep the `WorkflowStore` contract (operad README section 16 "Store contract"). |
| — | `src/settings.py` | `WorkflowsSettings(FoundryServiceSettings)`, `env_prefix="FOUNDRY_WORKFLOWS_"`. |
| — | `src/admission.py` | ASGI middleware, section 3. |
| — | `src/migrations/0001_baseline.sql` | `erasure_fences`, runs, idempotency keys (section 7). |
| `tests/engine/`, `tests/optim/` | `tests/offline/engine/`, `tests/offline/optim/` | Keep `FakeLeaf` (`tests/engine/conftest.py`). |
| `apps/dashboard/tests/test_service.py`, `test_client.py` | `tests/offline/test_service.py`, `test_client.py` | Replace `create_app` with the host app and a local admission bundle (`IDENTITY_ADMISSION_LOCAL_*`). |
| — (no `tests/integration/` today; `pyproject.toml` marker `integration`) | `tests/integration/` | Put live tests here, gated by `OPERAD_INTEGRATION`. |
| `operad/README.md` §§12, 16 | `services/foundry/workflows/README.md` | Link, do not copy. Add `AGENTS.md` (service rules). |
| `apps/dashboard/` (Studio app, SPA, `Dockerfile`) | not promoted | Developer tool. `/api/*` has no ownership checks. The SPA `frontend/dist` is outside the `operad_dashboard` wheel. |
| `benchmarks/`, `apps/uthereal/`, `scripts/`, `docker-compose.yml`, `Makefile`, `METAPROMPT.md`, `.conductor/` | not promoted | Stay in the `operad` repo. Benchmarks keep using the engine from there. |

### 1.1 Port-time adaptations (inside `engine/`, one commit each, with a test)

| Seam | Current behavior | Required change |
| --- | --- | --- |
| `operad/platform/service.py` `openapi()` | Title "operad workflows"; `importlib.metadata.version("operad")`. | Keep (D1 installs the distribution). Host `build_openapi()` sets `TITLE`/`VERSION`. |
| `operad/platform/_http.py` `pooled()`, `configure_transport()` | **DONE in `operad`** (Wave A): `configure_transport(kind, factory)` registers an `httpx.AsyncClient` factory `(base_url) -> AsyncClient` for `"gateways"`, `"knowledge"`, or `"foundry"`. | Host registers `FoundryServiceSettings.gateways_ai_http` and Entra-signed Knowledge/Foundry transports at startup; zero engine fork. |
| `operad/platform/foundry.py` `PredictNode`, `SolveNode`, `OfficeNode` | **ALIGNED with PR #11878**: closed `PredictRequest` (+ `X-Uthereal-Workspace` + JSON `spent_microusd`), closed `SnapshotRunInput` (+ `202` `/solve/jobs/{run_id}` poll + unmetered `uses_gateways=False`), strict `POST /office/v1/deliverables` (`kind: word\|sheet\|slides`, `.to_wire()` handles, `202` `/office/v1/deliverables/{build_id}` poll); per-service `FOUNDRY_{PREDICT,SOLVE,OFFICE}_URL` env fallback; `configure_transport("foundry", ...)`. | Host registers the Entra-signed transports via `configure_transport("foundry", ...)`; zero engine fork. |
| `operad/platform/gateways.py` + `_http.py` | **ALIGNED with PR #11878 `GatewayProxy`**: sanitizes `x-uth-attribution` labels to `^[a-z0-9_-]{1,64}$`, retries only `{429, 502, 503, 504}` + pre-dispatch `(ConnectError, ConnectTimeout)` within 20 s honoring `Retry-After` (`0.25–10 s`), sends `X-Request-ID` & `Accept-Encoding: identity`. | Host registers `FoundryServiceSettings.gateways_ai_http` via `configure_transport("gateways", ...)`. |
| `operad/runtime/context.py` `_HEADER_MAX` | **DONE in `operad`** (Wave 22): `caller_scope` <= 16384, the same cap as `shared/api/auth.py` `CallerScopeHeader`. | — |
| `operad/runtime/trace.py` `to_otlp()` | **DONE in `operad`** (Wave A): `to_otlp(service_name=None)` reads `service_name`, else `OTEL_SERVICE_NAME`, else `"operad"`. | Host sets `OTEL_SERVICE_NAME=foundry-workflows` (no engine edit). |

## 2. Production ASGI mount

| Item | Rule |
| --- | --- |
| App | `create_foundry_app(title=TITLE, version=VERSION, settings=..., roles=ROLES, routers=(service_routes,), readiness_checks=(store_ready,), lifespan_hook=serving, job_settings=..., operation_prefix="workflows")`. |
| Router flags | CLOSED: `service_routes = workflows_router(store, include_health=False, include_erasures=False, require_positive_budget=True)`. `include_health=False` leaves out `/healthz` and `/readyz`; `include_erasures=False` leaves out standalone `/workflows/v1/erasures` so the host mounts `services/foundry/shared/api/erasures.py:build_erasure_router` (`202 AccountErasure` + permanent `erasure_fences` -> `403 tenant_closed`); `require_positive_budget=True` rejects `max_cost_microusd <= 0` with `422`. |
| Settings & Terraform | `WorkflowsSettings(FoundryServiceSettings)` with `uses_gateways = True`; OpenTofu root calls `shared/infra/modules/python_service` with required `harness = true` and `gateways = true`; register pool budget in `services/foundry/shared/infra/resources/database_budget.json` and `local.services` (`predict`, `solve`, `research`, `office`, `workflows` — `comply` removed in PR #11878). |
| Readiness | `async def store_ready() -> bool: return await asyncio.to_thread(store.ready)`. Add a DB ping and a blob probe for D3. |
| Lifespan | `serving` yields, then calls `await store.drain()` (<= `DRAIN_S` = 10 s, `apps/dashboard/operad_dashboard/store.py`) and `await operad.platform._http.aclose_all()`. Same order as `operad_dashboard.app.create_app` `lifespan`. |
| Server | `uvicorn.run(app, host=settings.host, port=settings.port, access_log=False, timeout_graceful_shutdown=HTTP_SHUTDOWN_SECONDS)`. Open SSE streams never end on their own: this bound cuts them so the drain runs. |
| Workers | One uvicorn worker per container. Idempotency, SSE logs, slots and prime keys are per process. Scale with replicas (section 7). |
| Termination grace | >= `HTTP_SHUTDOWN_SECONDS` + `DRAIN_S` + 5 s (30 s with D4). Runs that are live at the end persist as `cancelled` ("server shutdown"). |
| Body caps | Router: `IMPORT_MAX_BYTES` 5 MiB (`/import`), `INVOKE_MAX_BYTES` 64 MiB (other POSTs), `413`. Set the ingress cap >= 64 MiB on invoke, or lower both together. |
| Proxy | SSE answers carry `Cache-Control: no-store`, `X-Accel-Buffering: no`; `: keepalive` every `KEEPALIVE_S` = 15 s. Set the ingress idle timeout > 15 s. |
| Local and staging only | `operad studio --service-only` = `operad-dashboard --service-only` = `create_app(data_dir, studio=False)` + uvicorn `timeout_graceful_shutdown=GRACE_S` (5 s). |

## 3. Auth and admission wiring point

The router trusts every header it receives. It does no authentication. It reads the tenant and the caller scope from
`X-Uthereal-Tenant` and `X-Uthereal-Caller-Scope`. Without a tenant it uses the shared namespace and, for outbound
calls, `UTHEREAL_TENANT` or `DEFAULT_TENANT` (`_http.py`). Thus put admission in front of the router.

| Rule | Detail |
| --- | --- |
| Where | `src/admission.py`: a pure ASGI middleware on `/workflows/v1*` (not `/healthz`, `/readyz`). Do not use a router dependency: the router's `ErrorRoute` turns `AdmissionRefused` (an `HTTPException`) into `invalid_request` without `WWW-Authenticate`, and `FoundryError` into `500`. |
| Admit | `await request.app.state.admission.admit(Request(scope), ROLES_FOR_ROUTE)` (Entra v2 Bearer, signature, audience, roles). `tenant_id is None`: `400 tenant_required`. Refusal: answer `ErrorResponse{code, message}` (shared `install_error_handlers` shape) from the middleware. |
| Roles | `Foundry.Workflows.Run` (list, invoke, resume, runs get, events, otel); `Foundry.Workflows.Manage` (import); `Foundry.Workflows.Service` (forwarded caller scope); `Foundry.Erase`. Add them to `services/identity/api/roles.json` and `local.services` in one PR. |
| Rewrite | Remove every inbound copy of the headers below, then set them from the admitted caller. The router then sees only verified values. |
| Budget | CLOSED (`d09379c`): `require_positive_budget=True` (section 2) rejects `null` and `0` with `422`. To use a per-role default instead, set it in the middleware. |

| Header | Set by the middleware to | Router validation (`operad/runtime/context.py`) |
| --- | --- | --- |
| `X-Uthereal-Tenant` | `admitted.tenant_id` (UUID, `TENANT_ID_PATTERN`). Always set. | `check_tenant`: printable ASCII, no `;` `,` `=` or space, <= 256. |
| `X-Uthereal-Caller-Scope` | Verified `CallerScope` JSON (`parse_caller_scope`) when the role is `Service` and the caller is a platform principal; else removed. | `_check_header`: printable ASCII, <= 16384. |
| `x-uthereal-caller` | Kept only for a platform principal (`CustomerCaller.from_header`); else removed. | `_check_header`, <= 4096. |
| `traceparent`, `tracestate` | The host server span context (`HttpTracingMiddleware`), so workflow spans join the request trace. | `_check_header`; `tracestate` <= 512. |
| `Idempotency-Key`, `Prefer`, `Last-Event-ID` | Unchanged. | Idempotency scope = (operation, tenant, caller scope). |

Run ownership: GET run, events, otel and resume answer `404` unless (tenant, caller scope) equal the pair that started
the run (`workflows_router` `owned`). The rewrite above makes this check safe.

## 4. Environment contract

Every `os.environ` / `os.getenv` read in `operad/` and `apps/dashboard/operad_dashboard/` (grep at Wave 22).

| Variable | Read by (file : symbol) | Default | Purpose | Production |
| --- | --- | --- | --- | --- |
| `GATEWAYS_AI_URL` | `platform/gateways.py` : `GatewaysAI.__init__`, `client_for`; `platform/foundry.py` : `_FoundryNode` call; dashboard `app.py` health | `http://127.0.0.1:18443` | Model gateway base. Only this base gets `GATEWAYS_AI_TOKEN`. | Same name as shared `URL_ENV`. Set. |
| `GATEWAYS_AI_TOKEN` | `platform/gateways.py` (via `_http.credentials`) | `local-benchmark-token` | Static Bearer. | Replace (§1.1). |
| `KNOWLEDGE_QUERY_URL` | `platform/knowledge.py` : `_identity`; dashboard `app.py` : `_knowledge_url` | `http://127.0.0.1:18500` | Knowledge Query base. | Same name as shared settings. Set. |
| `KNOWLEDGE_HARNESS_URL` | `platform/knowledge.py` : `_identity` | `http://127.0.0.1:18500` | Knowledge Harness base (`KnowledgeAsk`). | Set: the default is the local bridge. |
| `KNOWLEDGE_TOKEN` | `platform/knowledge.py` : `_identity` (via `credentials`) | placeholder | Static Bearer. | Replace (§1.1). |
| `FOUNDRY_URL` | `platform/foundry.py` | `GATEWAYS_AI_URL` | Predict / Solve / Office base. | Replace with SDK partitions (§1.1). |
| `FOUNDRY_TOKEN` | `platform/foundry.py` | `GATEWAYS_AI_TOKEN` if base = gateway, else placeholder | Static Bearer. | Replace (§1.1). |
| `UTHEREAL_TENANT` | `platform/_http.py` : `credentials` | `722917c9-…` (`DEFAULT_TENANT`) | Outbound tenant when the run has none. | Unset; §3 always sets the run tenant. |
| `KNOWLEDGE_TIMEOUT_S` | `platform/knowledge.py` : `SEARCH_TIMEOUT_S` (import time) | `90` | Search read timeout; `0` disables. | Keep. |
| `OPERAD_HYBRID_DEADLINE_S` | `platform/knowledge.py` : `HYBRID_DEADLINE_S` (import time) | `18` | Hybrid/dense attempt deadline. | Keep. |
| `OPERAD_HEDGE_AFTER_S` | `platform/knowledge.py` : `HEDGE_AFTER_S` (import time) | `10` | Lexical hedge start; `0` disables. | Tune per bridge latency. |
| `OPERAD_KNOWLEDGE_SLOTS` | `runtime/slots.py` : `SlotRegistry.__init__` | `8` | `knowledge` lane width per loop; int >= 1, else the default. | Size with §7 quota math. |
| `OPERAD_KNOWLEDGE_CACHE_DIR` | `platform/knowledge.py` : `CACHE_DIR_ENV` | unset (no disk cache) | Disk cache of pinned, immutable answers. No retention. | Per-replica volume, or unset. |
| `OPERAD_PRIMER_MS` | `core/operators.py` : `Map._forward`; `eval/evaluate.py` | `400` | Leader item warms the prompt cache first; `0` disables. Not an int: `ValueError`. | Keep. |
| `OPERAD_ALLOWED_GATEWAY_HOSTS` | `core/config.py` : `Configuration` host check; model client host resolution | empty | Comma-separated host names (`gw.example.com`) or origins (`https://gw.example.com:8443`) that a `Configuration.host` may use, in addition to the gateway origin. Comparison ignores case. Any other host: `ValueError`. | Set only the hosts that tenants may use. Else leave empty. |
| `OPERAD_TRUSTED_IMPORTS` | `ir/spec.py` : `TRUSTED_IMPORTS_ENV` | unset (`operad` only) | Extra `class_path` prefixes specs may load. | Unset, or the exact service package. |
| `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` | `runtime/trace.py` : `post_otlp` | unset | OTLP/HTTP JSON endpoint. | Shared collector. |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `runtime/trace.py` : `post_otlp` | unset | Base; `/v1/traces` is added. | Shared collector. |
| `OTEL_EXPORTER_OTLP_TRACES_HEADERS`, `OTEL_EXPORTER_OTLP_HEADERS` | `runtime/trace.py` : `post_otlp` | unset | `k=v,k2=v2`, URL-encoded. | As platform. |
| `OPERAD_OTLP_AUTO_EXPORT` | dashboard `store.py` : `AUTO_EXPORT_ENV` | unset (off) | `1` + an OTLP endpoint: each `ok`, `error` and `rejected` run pushes its trace (a failed run: the partial trace; `uthereal.outcome=error`, `uthereal.error.code` = `budget_exceeded`, `upstream_unavailable` or `conflict` for a rejected approval). A cancelled run has no trace. Drained at shutdown (`DRAIN_S`). | Host `Store` does the same (section 6). |
| `OPERAD_DATA_DIR` | dashboard `app.py` : `create_app` | `.operad-studio` | Local Store root. | Not used (D3). |
| `OPERAD_MAX_RUNS` | dashboard `store.py` : `max_runs` | unset (no cap) | Finished runs kept on disk. | Not used; retention lives in D3. |
| `OPERAD_CASSETTE_DIR`, `OPERAD_BENCHMARKS_DIR`, `OPERAD_STUDIO_HOSTS` | dashboard `app.py` (Studio routes only) | `<data>/cassettes`, `benchmarks/foundry_workflows`, unset | Studio only. | Not used. |
| `OPERAD_INTEGRATION` | no code reader; convention of the `pyproject.toml` marker `integration` | unset | Opt-in live tests. | CI only. |

The host adds its own `FOUNDRY_WORKFLOWS_*` (shared `FoundryServiceSettings`: host, port, `AZURE_CLIENT_ID`, DB pool),
`STORAGE_URL`, `*_ENTRA_APP_ID`, `JOBS_DATABASE_*`, `IDENTITY_ADMISSION_*`.

## 5. OpenAPI export and CI gating

| Item | Rule |
| --- | --- |
| Export | `operad openapi [--out FILE]`: OpenAPI 3.1.0, sorted keys, no network, no store. Needs FastAPI (else exit 2). Includes the two erasure operations. Byte-identical over runs: record the sha256 of the Wave 23 output at promotion. |
| Host export | `api/router.py` `build_openapi()`: `UtherealAPI(title=TITLE, version=VERSION)` + `include_router(service_routes)` (no runtime). Write `api/openapi.json`; regenerate `contract.lock.json` and the SDK partition in the same change (Predict README "API" rule). |
| Erasure routes | **DONE in `operad`**: `workflows_erasures_create` (`POST /workflows/v1/erasures`), `workflows_erasures_get` (`GET /workflows/v1/erasures/{erasure_id}`), same ids as `build_erasure_router(operation_prefix="workflows")`. Role `Foundry.Erase`. Client: `WorkflowClient.create_erasure`, `get_erasure`. |
| Cortex codegen | **DONE in `operad`** (Wave A): `operad openapi` exports **15 operations** with stable ids: `workflows_health_get`, `workflows_readiness_get`, `workflows_workflows_list`, `workflows_get`, `workflows_workflows_import`, `workflows_from_intent` (`POST /workflows/v1/from_intent`), `workflows_runs_invoke`, `workflows_runs_list`, `workflows_runs_get`, `workflows_runs_cancel`, `workflows_runs_resume`, `workflows_runs_events_stream`, `workflows_runs_otel`, `workflows_erasures_create`, `workflows_erasures_get`. The two health operations are absent with `include_health=False` (§2). |
| CI: contract | `build_openapi()` output must equal `api/openapi.json` (diff = fail). |
| CI: bundles | For each committed bundle: `python -m operad.cli check BUNDLE [--trust PREFIX]`. Prints one JSON line `{ok, name, digest, nodes, pinned_rules_digest, envelope}`. Exit 0 ok; 1 `BuildError` (`schema_drift`, cyclic graph, untrusted import); 2 file or JSON error. |
| CI: imports | `--trust PREFIX` imports the prefix: it must be on `sys.path`. The `operad` console script does not add the working directory; use `python -m operad.cli` from the repo root, or install the package. |
| CI: envelope | Gate on `envelope` fields (`max_llm_calls`, `models`, `has_tools`, `has_images`) per bundle. |

## 6. Observability

| Item | Rule |
| --- | --- |
| Server spans | Host `HttpTracingMiddleware` (OTel SDK) traces each request. |
| Workflow spans | `WorkflowTrace.to_otlp()`: one span per frame, OTLP/JSON. Nothing exports them on its own. |
| Push | CLOSED (`d09379c`): with `OPERAD_OTLP_AUTO_EXPORT=1` the Store calls `await output.trace.export_otlp()` after each `ok`, `error` or `rejected` run (the partial trace of a failed run), in a tracked task (`False` on failure, never raises; drained at shutdown). A cancelled run has no trace: nothing is pushed, and `/otel` answers `409`. `/otel` answers `200` for `ok`, paused, `error` and rejected runs; `409` only while running or cancelled. Remote: `WorkflowClient.export_otlp(run_id, endpoint=None, *, headers=None, timeout_s=5.0, **who)` = `get_otel` + POST. Pull: `GET /workflows/v1/runs/{run_id}/otel`. |
| Endpoint | `endpoint` arg, else `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`, else `OTEL_EXPORTER_OTLP_ENDPOINT` + `/v1/traces`. No platform token is sent. The collector must accept OTLP/HTTP JSON. |
| Trace join | `traceId` = the run's `traceparent` trace id (§3 sets it to the server span), else `run_id`. Root frames take the `traceparent` span id as parent. |
| `uthereal.*` attributes | **ALIGNED with `uth/infra/telemetry/api.py`**: `service="agents"`, `operation` in closed `OPERATIONS` (`agents.run`, `agents.model_call`, `agents.decision`, `agents.tool_call`), `outcome` in `{ok, failed, cancelled, rejected}`, `duration_ms`, `units.tokens_{input,cached_input,output}`, `error.code`, `account` (lowercase UUID only). Plus `operad.node_path` and cost/token/digest attributes (README §12). |
| Cost | `X-Uth-Cost-Microusd` = live spend (cassette replays are $0). `x-uth-attribution: tenant=<t>;operation=<op>` on every model call. |

## 7. Multi-replica scaling checklist

| State | Today (one process) | Multi-replica requirement |
| --- | --- | --- |
| Idempotency | **DONE in `operad`** (Wave A): `workflows_router` checks optional `store.get_idempotency(key)` / `store.set_idempotency(key, val)` (sync or async) before falling back to its in-memory `seen` dict (`IDEMPOTENCY_MAX` = 1024). | Host store implements `get_idempotency` / `set_idempotency` over Postgres `workflows.idempotency` or Redis; zero router fork. |
| Runs | Store run JSON files + LRU index (`INDEX_MAX` 4096). | Postgres rows (summary, status, `last_seq`) + blob (input, output, trace) in `foundry.workflows`. |
| Store contract | `Store` passes `apps/dashboard/tests/test_store_contract.py` (tenant scope, run ownership, idempotency, erasure). | A host store passes the same suite: add its factory (`data_dir -> WorkflowStore`) to `FACTORIES`; run `uv run --no-sync pytest apps/dashboard/tests/test_store_contract.py -q`. |
| Per-run cassettes | `runs/<run_id>.jsonl` for gated runs (`record_missing`). Resume replays it. | Blob per run. A resume on any replica must read the same cassette. |
| Registry | `WorkflowRegistry` files: `registry/` (shared) and `tenants/<sha256(tenant)>/`. Digest files are immutable; `@alias` files move. | Postgres table (namespace, name, digest, aliases) + blob spec. Alias moves need a transaction. |
| SSE logs | In-memory per run, `FINISHED_MAX` = 256 finished logs. | Sticky routing by `run_id` (affinity at ingress), or a shared ordered log (Postgres `LISTEN/NOTIFY` or Redis Streams) keyed by `seq`. Without either, a reconnect to another replica gets only `run_end`. |
| Live run tasks | `Store.spawn` tasks on one loop. | A run lives on the replica that started it. Shutdown persists it `cancelled`. Move long runs to the jobs worker (`JobWorker`) if they must survive a restart. |
| Knowledge LRU | `KnowledgeClient` in-process LRU (`LRU_MAX` 256), keyed by URL + tenant + caller scope + token fingerprint + body. | Per replica is correct (pinned answers are immutable). |
| Knowledge disk cache | `OPERAD_KNOWLEDGE_CACHE_DIR`, pinned routes only, same keys. No retention. | Per-replica `emptyDir`, or unset. Do not share across tenants' volumes. |
| Slots | `SLOTS` semaphores per process per loop (`DEFAULT_LIMITS`). | Total lane width = replicas x limit. Size `gateways-ai` and Knowledge quotas with that product. |
| `prime_once` | Per-process key set. | Per replica is correct (cache warm-up hint only). |
| Bounds | Cassette locks weak; Store LRUs 512 / 4096; Knowledge releases 1024; pools <= 32 bases per loop. | Same per replica. Retention moves to DB/blob TTLs. |
| Erasure | **DONE in `operad`** (Wave A): `workflows_router` calls optional `store.is_erasing(tenant)` (plus an in-process fence set) on import, from_intent, invoke, and resume, returning `409 erasure_in_progress` while erasure runs. | Host store implements `is_erasing(tenant)` over Postgres `erasure_fences` and persists runs, cassettes, registry, idempotency, and erasure receipts in Postgres / Blob. |

## 8. Security notes

| Topic | Rule (source) |
| --- | --- |
| Header trust | The router trusts its headers (§3). Never expose it without the admission middleware. |
| Token host scoping | `GATEWAYS_AI_TOKEN` goes only to the env/default gateway base; a spec `config.host` gets the placeholder (`gateways.py` `client_for`). Keep this rule after §1.1. |
| Trusted imports | `from_spec` loads only `operad.*`, `allow_imports(...)` and `OPERAD_TRUSTED_IMPORTS`. Dunder segments, module hops and objects defined outside trusted prefixes: `invalid_spec` (`ir/spec.py` `load`). |
| `ImagePart` SSRF | `url` is a `data:` URL or an `https://` URL. A `data:` URL must be `data:image/<subtype>[;param=value]*;base64,<data>`. Other media types (for example `data:text/html`) are rejected. An `https://` URL has no userinfo. Its host is a global IP literal (not NAT64 `64:ff9b::/96`; IPv4-mapped addresses are checked as IPv4), or a dotted name whose last label is letters only. So `127.1`, `0177.0.0.1`, `0x7f.0.0.1` and `169.254.43518` are rejected. A name that ends in `.localhost`, `.local` or `.internal` is rejected. No DNS lookup: the gateway fetches the URL. |
| Gateway host allowlist | A `Configuration.host` is valid only if its origin (scheme://host:port) is the gateway origin (`GATEWAYS_AI_URL`), or its origin or host name is in `OPERAD_ALLOWED_GATEWAY_HOSTS`. Any other host: `Configuration` raises `ValueError`. A bundle with such a host fails `POST /workflows/v1/import` with `422 invalid_request` and makes 0 HTTP calls. The model client checks the host again when it resolves it. A tenant bundle cannot send model calls, tenant headers or caller headers to an internal URL (SSRF). It cannot reflect upstream error bodies from it. |
| Body caps | 5 MiB import, 64 MiB other POSTs, read once (`service.py` `read_capped`). |
| Studio | Never deploy Studio. `/api/*` lists every tenant's runs. Deploy only the router (`--service-only` locally). |
| Headers out | CR/LF and non-ASCII rejected on all caller headers (`422`); tenant cannot forge `x-uth-attribution` fields. |
| Serialization | Zero `pickle` in `operad/` (Foundry rule holds). |

### 8.1 Erasure and retrieval (CLOSED in Wave 23)

| Topic | Rule |
| --- | --- |
| Erasure | `POST /workflows/v1/erasures` (`X-Uthereal-Tenant` required, else `422`) cancels the tenant's live runs, then deletes its runs, per-run cassettes, run index, SSE logs, cached idempotency answers and registry namespace `tenants/<sha256(tenant)>/`. Shared data and other tenants stay. Receipt: `Erasure{erasure_id, tenant, status, deleted_runs, deleted_workflows, completed_at}` (`d09379c`). |
| Differences from `shared/api/erasures.py` | `200` receipt, not a `202` job. Tenant from the header, not a body `account`. **DONE in `operad`** (Wave A): `store.get_idempotency`/`set_idempotency` and `store.is_erasing(tenant)` (`409 erasure_in_progress` fence on import, from_intent, invoke, resume) close both multi-replica gaps in the router seam. |
| Fail-soft search | `SearchScreenRead` and `IterativeRetrieve` build their Knowledge search and read nodes with `fail_soft=True` (`73b2bc9`). One `503` keeps sibling citations; all fail: the writer abstains; a client `4xx` still raises. Their `spec_digest` changed: re-save bundles. Studio marks such frames `degraded` (`a2b3636`). |

## 9. Promotion checklist

| # | Step | Verify |
| --- | --- | --- |
| 1 | Confirm D1–D4 with the Foundry owners. | Written sign-off. |
| 2 | Green base in `operad`. | `uv run --no-sync python -c "import operad"`; `uv run --no-sync pytest tests/ apps/dashboard/tests -q`; `uv run --no-sync operad openapi \| shasum -a 256` twice (equal). |
| 3 | Copy `operad/` to `services/foundry/workflows/engine/` with the trimmed `pyproject.toml`; add group `foundry-workflows` and the uv source. | `uv run --group foundry-workflows python -c "import operad, sys; assert 'fastapi' not in sys.modules"` (Python 3.12: root pin `~=3.12.0`). |
| 4 | Apply §1.1 adaptations, one commit each. | Offline tests per seam (respx for the Entra client). |
| 5 | Add `api/`, `src/settings.py`, `src/admission.py`, `src/store.py`, `src/migrations/0001_baseline.sql`. | `tests/offline/test_service.py` over the host app with `IDENTITY_ADMISSION_LOCAL_*`: forged `X-Uthereal-Tenant` is replaced; `workflows_router(include_health=False, require_positive_budget=True)`: no router probes, invoke with budget 0 = `422`; other-tenant run = `404`; no Bearer = `401` + `WWW-Authenticate`. |
| 6 | Generate `api/openapi.json`, `contract.lock.json`, SDK partition. | CI diff of `build_openapi()` = empty. |
| 7 | Add bundle CI gate. | `python -m operad.cli check BUNDLE --trust PREFIX` exit 0 for each bundle. |
| 8 | Identity: roles in `roles.json`, service in `local.services`, login `foundry_workflows`, schema `workflows`, bucket `foundry.workflows`. | `tofu plan` shows only the new identity, schema and bucket. |
| 9 | Image + release target (`infra/image/server`, `infra/release/target.json`), one worker, termination grace >= 30 s. | Container starts; `/readyz` = 200 after admission loads. |
| 10 | Staging: one replica, live Knowledge + `gateways-ai`. | `OPERAD_INTEGRATION=1` tests; invoke, pause/resume, SSE resume, `otel`; `X-Uth-Cost-Microusd` > 0. |
| 11 | Host store passes the conformance suite (§7, Store contract). Multi-replica (§7) after shared idempotency, run store, erasure receipts and SSE affinity land. | Two replicas: same `Idempotency-Key` on both = one run; SSE reconnect on the other replica resumes by `seq`. |
| 12 | Register Cortex tools from `api/openapi.json`; add the consumer to `contract-consumers.json`. | Cortex tool call reaches `workflows_runs_invoke` with a verified tenant. |
