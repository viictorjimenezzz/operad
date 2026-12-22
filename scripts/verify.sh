#!/usr/bin/env bash
# Wave 2 gate: engine tests, unified Studio backend tests, and (when available) the frontend typecheck + build.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== tests/engine =="
uv run --no-sync pytest tests/engine -q

echo "== apps/dashboard tests =="
uv run --no-sync pytest apps/dashboard/tests -q

FRONTEND=apps/dashboard/frontend
if command -v pnpm >/dev/null 2>&1 && [ -d "$FRONTEND/node_modules" ]; then
    echo "== $FRONTEND (typecheck, build) =="
    ( cd "$FRONTEND" && pnpm typecheck && pnpm build )
else
    echo "[skip] pnpm or $FRONTEND/node_modules missing; skipping frontend gates."
fi

echo "verify complete."
