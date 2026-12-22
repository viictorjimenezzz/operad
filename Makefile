# operad — common workflows.
#
# Shorthand for the everyday tasks: bring up the docker stack, run the
# apps locally, run tests.
# Most targets read `.env` if present so secrets and Langfuse keys
# stay out of the shell.

SHELL := /usr/bin/env bash

# .env is sourced for every target that depends on it. Targets that
# don't need it skip the source to keep CI / fresh-clone runs fast.
ENV_FILE  := .env
ENV_LOAD  := if [ -f $(ENV_FILE) ]; then set -a; . ./$(ENV_FILE); set +a; fi

# Browser-facing defaults match docker-compose. Override at the CLI:
#   make up LANGFUSE_PUBLIC_URL=http://my-host:3000
LANGFUSE_PUBLIC_URL ?= http://localhost:3000
DASHBOARD_PORT      ?= 7860
DASHBOARD_HOST      ?= 127.0.0.1

.PHONY: help \
        up down restart rebuild logs ps clean \
        env header \
        dashboard \
        test test-dashboard \
        verify \
        cassettes-refresh cassettes-check \
        frontend-install frontend-typecheck \
        build-frontend dev-frontend

# ------------------------------------------------------------------
# Help (default target)
# ------------------------------------------------------------------

help:
	@printf '\noperad — common workflows\n\n'
	@printf '  Stack (docker compose):\n'
	@printf '    make up           Bring up Langfuse + dashboard (background)\n'
	@printf '    make down         Stop the stack (keeps volumes)\n'
	@printf '    make restart      Down + up\n'
	@printf '    make rebuild      Rebuild app images and bring up\n'
	@printf '    make logs         Tail logs (use SVC=name to filter, e.g. SVC=langfuse-web)\n'
	@printf '    make ps           List services\n'
	@printf '    make clean        Down AND wipe volumes (destroys Langfuse data!)\n\n'
	@printf '  First-time setup:\n'
	@printf '    make env          Copy .env.example to .env if .env is missing\n'
	@printf '    make header       Regenerate OTEL_EXPORTER_OTLP_HEADERS in .env from project keys\n\n'
	@printf '  Run apps directly on host (no docker):\n'
	@printf '    make dashboard    operad-dashboard (unified Studio) on :$(DASHBOARD_PORT) (data-dir=./.operad-studio)\n\n'
	@printf '  Demos:\n'
	@printf '  Frontend (apps/dashboard/frontend/):\n'
	@printf '    make build-frontend     pnpm build into apps/dashboard/frontend/dist (served by operad-dashboard)\n'
	@printf '    make dev-frontend       Vite dev server (:5173, proxies /api to :$(DASHBOARD_PORT))\n'
	@printf '    make frontend-typecheck pnpm tsc --noEmit in apps/dashboard/frontend/\n\n'
	@printf '  Tests:\n'
	@printf '    make test               Full offline suite\n'
	@printf '    make test-dashboard     Just the dashboard tests\n'
	@printf '    make verify             scripts/verify.sh — tests + app test suites\n'
	@printf '    make cassettes-refresh  Re-record all offline cassettes (needs a live backend)\n'
	@printf '    make cassettes-check    Report cassettes older than their agent source files\n\n'

# ------------------------------------------------------------------
# Stack
# ------------------------------------------------------------------

up:
	docker compose up -d
	@$(ENV_LOAD); \
	echo; \
	echo "Stack starting. Watch progress: make logs SVC=langfuse-web"; \
	echo "Dashboard: http://localhost:$(DASHBOARD_PORT)"; \
	echo "Langfuse:  $${LANGFUSE_PUBLIC_URL:-$(LANGFUSE_PUBLIC_URL)}  (first boot ~2-3 min for migrations)"

down:
	docker compose down

restart: down up

rebuild:
	docker compose up -d --build

logs:
	docker compose logs -f $(SVC)

ps:
	docker compose ps

clean:
	docker compose down -v

# ------------------------------------------------------------------
# First-time setup helpers
# ------------------------------------------------------------------

env:
	@if [ -f $(ENV_FILE) ]; then \
		echo "$(ENV_FILE) already exists — leaving it alone."; \
	else \
		cp .env.example $(ENV_FILE); \
		echo "Wrote $(ENV_FILE). Edit it to set:"; \
		echo "  - LANGFUSE_INIT_PROJECT_PUBLIC_KEY"; \
		echo "  - LANGFUSE_INIT_PROJECT_SECRET_KEY"; \
		echo "  - LANGFUSE_INIT_USER_PASSWORD"; \
		echo "Then run: make header"; \
	fi

header:
	@bash scripts/langfuse_otel_header.sh --update

# ------------------------------------------------------------------
# Host-mode app launchers (no docker)
# ------------------------------------------------------------------

dashboard:
	@$(ENV_LOAD); \
	uv run --extra dashboard operad-dashboard \
		--host $(DASHBOARD_HOST) \
		--port $(DASHBOARD_PORT) \
		--data-dir ./.operad-studio

# ------------------------------------------------------------------
# Tests
# ------------------------------------------------------------------

test:
	uv run pytest tests/ -q

test-dashboard:
	uv run --no-sync pytest apps/dashboard/tests -q

verify:
	bash scripts/verify.sh

cassettes-refresh:
	OPERAD_CASSETTE=record uv run pytest tests/ -v -k "cassette"

cassettes-check:
	uv run python scripts/cassettes_check.py

# ------------------------------------------------------------------
# Frontend (apps/dashboard/frontend/) — pnpm-driven React 19 SPA
# ------------------------------------------------------------------

FRONTEND := apps/dashboard/frontend

frontend-install:
	cd $(FRONTEND) && pnpm install --frozen-lockfile

frontend-typecheck: frontend-install
	cd $(FRONTEND) && pnpm typecheck

# operad-dashboard serves $(FRONTEND)/dist at / (SPA fallback) when it exists.
build-frontend: frontend-install
	cd $(FRONTEND) && pnpm build
	@test -f $(FRONTEND)/dist/index.html \
	    || { echo "ERROR: dist/index.html missing after pnpm build"; exit 1; }

dev-frontend:
	cd $(FRONTEND) && pnpm dev
