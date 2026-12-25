#!/usr/bin/env bash
# Full offline verification gate: Python tests, lint, import speed, OpenAPI determinism, and frontend build.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== import operad (cold) =="
uv run --no-sync python -c "import operad, sys; assert not {'fastapi', 'httpx', 'pydantic'} & set(sys.modules)"

if command -v ruff >/dev/null 2>&1; then
    echo "== ruff (pyflakes) =="
    ruff check --select F operad/ apps/dashboard/operad_dashboard/ tests/ benchmarks/foundry_workflows/
fi

echo "== tests/ + apps/dashboard/tests =="
uv run --no-sync pytest tests/ apps/dashboard/tests -q

echo "== apps/uthereal/tests =="
uv run --no-sync pytest apps/uthereal/tests -q

echo "== openapi determinism =="
diff -u <(uv run --no-sync operad openapi) <(uv run --no-sync operad openapi)

FRONTEND=apps/dashboard/frontend
if command -v pnpm >/dev/null 2>&1 && [ -d "$FRONTEND/node_modules" ]; then
    echo "== $FRONTEND (typecheck, biome, build) =="
    ( cd "$FRONTEND" && pnpm typecheck && pnpm exec biome check src && pnpm build )
else
    echo "[skip] pnpm or $FRONTEND/node_modules missing; skipping frontend gates."
fi

echo "verify complete."
