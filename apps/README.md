# `apps/` — sibling apps that consume operad

Each subfolder is an installable project that depends on `operad` like
any other downstream user. Apps do not modify `operad/` internals — if
a primitive belongs in operad, it lands there in a focused commit
first, then the app consumes it.

## Apps

- **[`dashboard/`](dashboard/)** — the unified operad Studio:
  `operad_dashboard/` (FastAPI backend over `WorkflowRegistry`, runs,
  traces, `[C#]` evidence, SSE node events, repair/fit hooks) plus
  `frontend/` (React 19 + Vite SPA with five rails: Workflows, Runs,
  Optimize, Benchmarks, Cassettes). Default port: **7860**.
- **[`uthereal/`](uthereal/)** — Uthereal integration app.

## Run

From the operad repo root:

```bash
uv sync --extra dashboard            # installs fastapi + uvicorn
make build-frontend                  # pnpm build into apps/dashboard/frontend/dist
make dashboard                       # operad-dashboard on :7860 (API + SPA)
```

For frontend dev with HMR, run `make dashboard` in one terminal and
`make dev-frontend` (Vite on :5173, proxies `/api` to :7860) in another.

`docker compose up -d` builds `apps/dashboard/Dockerfile` (Node stage
builds the SPA, Python stage installs the backend) next to Langfuse.
