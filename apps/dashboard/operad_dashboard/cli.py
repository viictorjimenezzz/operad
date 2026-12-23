"""`operad-dashboard --host --port --data-dir [--service-only] [--no-health] [--require-positive-budget]`: serve the unified Studio API and SPA."""

from __future__ import annotations

import argparse

import uvicorn

from operad_dashboard.app import create_app

GRACE_S = 5  # seconds open connections get on shutdown; the run drain (app.DRAIN_S) follows


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="operad-dashboard", description=__doc__)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=7860)
    p.add_argument("--data-dir", default=None, help="default: $OPERAD_DATA_DIR or .operad-studio")
    p.add_argument("--service-only", action="store_true", help="only /workflows/v1 + /healthz /readyz: what Foundry deploys")
    p.add_argument("--no-health", action="store_true", help="omit /healthz /readyz (the host app owns them)")
    p.add_argument("--require-positive-budget", action="store_true", help="invoke needs max_cost_microusd > 0")
    a = p.parse_args(argv)
    app = create_app(a.data_dir, studio=not a.service_only, hosts=(a.host,), include_health=not a.no_health,
                     require_positive_budget=a.require_positive_budget)
    # Open SSE streams never end on their own: cut connections after GRACE_S so the lifespan drain always runs.
    uvicorn.run(app, host=a.host, port=a.port, timeout_graceful_shutdown=GRACE_S)


if __name__ == "__main__":
    main()
