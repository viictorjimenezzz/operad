# Build context is the operad repo root (not apps/dashboard/).
# A Node stage builds the SPA into apps/dashboard/frontend/dist; the backend serves it at `/`.

FROM node:22-alpine AS frontend
WORKDIR /workspace/apps/dashboard/frontend
COPY apps/dashboard/frontend/package.json apps/dashboard/frontend/pnpm-lock.yaml ./
RUN corepack enable && corepack prepare pnpm@10.30.2 --activate && pnpm install --frozen-lockfile
COPY apps/dashboard/frontend ./
RUN pnpm build


FROM python:3.12-slim AS base

# uv is the canonical install path; pin a known version for reproducibility.
COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /usr/local/bin/uv

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1

WORKDIR /workspace

COPY pyproject.toml README.md LICENSE.txt ./
COPY operad ./operad
COPY apps/dashboard/pyproject.toml apps/dashboard/README.md ./apps/dashboard/
COPY apps/dashboard/operad_dashboard ./apps/dashboard/operad_dashboard
COPY --from=frontend /workspace/apps/dashboard/frontend/dist ./apps/dashboard/frontend/dist

# Editable install keeps `operad_dashboard/../frontend/dist` resolvable at runtime.
RUN uv pip install --system -e /workspace -e /workspace/apps/dashboard

EXPOSE 7860
VOLUME ["/app/.dashboard-data"]

ENTRYPOINT ["operad-dashboard"]
CMD ["--host", "0.0.0.0", "--port", "7860", "--data-dir", "/app/.dashboard-data"]
