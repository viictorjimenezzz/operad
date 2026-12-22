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
| Repair | `POST /api/runs/{run_id}/blame`, `POST /api/runs/{run_id}/repair` | delegates to `operad.train`/`operad.optim` when importable, else `501 {"detail": "operad.train not available"}`; repair → `202 {job_id}` + `GET /api/jobs/{job_id}` |
| Optimize | `POST /api/workflows/{digest}/fit` → `202 {job_id}`; `GET /api/jobs/{job_id}` | `{status, events: [...], result}`; 501 when `operad.train` is missing |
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
drawer calling blame/repair and showing 501 gracefully), `/fit/:jobId` (Pareto scatter cost vs quality from job
result), `/benchmarks` (scorecards table), `/cassettes` (list + entries). Data via TanStack Query; SSE via EventSource.
