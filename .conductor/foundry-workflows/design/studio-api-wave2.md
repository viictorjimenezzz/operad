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
