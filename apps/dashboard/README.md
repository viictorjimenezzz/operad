# operad-dashboard (unified Studio)

One app: `operad_dashboard/` (FastAPI backend) + `frontend/` (React 19 + Vite SPA).
The backend serves `frontend/dist/` at `/` with SPA fallback; all data lives under `/api`.
The API and graph contract is [`studio-api-wave2.md`](../../.conductor/foundry-workflows/design/studio-api-wave2.md);
the graph projection is `operad.ir.views.to_io_graph(spec, trace=None)`.

```bash
uv sync --extra dashboard
operad-dashboard --host 127.0.0.1 --port 7860 --data-dir .operad-studio
```

| Module | Role |
| --- | --- |
| `app.py` | Routes: workflows/build (`from_intent`), runs + SSE events, trace + evidence, repair/fit hooks + job SSE events, benchmarks + Vision gates, cassettes, health, SPA |
| `store.py` | Data dir: `registry/` (`WorkflowRegistry`), `runs/<run_id>.json` (`{summary, spec_digest, output}`), in-memory jobs and per-run/per-job SSE logs |
| `evidence.py` | `[C#]` citations (receipt, verbatim window, `quote_verified`, conflict) and the grounding audit |
| `cli.py` | `operad-dashboard --host --port --data-dir` |

Runs execute in-process (`asyncio.create_task` inside `run_context(observers=[...])`, optionally under
`cassette_context`). Blame/repair/fit delegate to `operad.train` (default $2 spend cap, one running job per kind).
Environment: `OPERAD_DATA_DIR`, `OPERAD_BENCHMARKS_DIR` (default `benchmarks/foundry_workflows`),
`OPERAD_CASSETTE_DIR` (default `<data-dir>/cassettes`), `GATEWAYS_AI_URL`, `KNOWLEDGE_QUERY_URL`, and
`OPERAD_TRUSTED_IMPORTS` (comma-separated packages whose classes/functions specs may import; `operad` is always trusted).

Tests (offline): `uv run --no-sync pytest apps/dashboard/tests -q` from the repo root.
