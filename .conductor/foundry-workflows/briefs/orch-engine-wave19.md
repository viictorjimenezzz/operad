# Brief — `orch-engine` Wave 19 (Zero-Shot `from_intent()` v7 Quality Breakthrough Across 5 Corpora, Typed `WorkflowClient` SDK + OTLP Push, & 24/7 Retention Bounds)

**Base:** trunk `feature/foundry-workflows-trunk` (Wave 18 merged — **468/468 tests green**, Engine `8,095 LOC`, `ReAct` multi-turn KV-cache `-81%` turns 2–3 / `-54%` total, tenant-isolated registry, `ImagePart` SSRF guard, bounded graceful shutdown drain!). Fast-forward `feature/workflows-engine` from trunk before starting.

## Ownership Boundary (Strict — Zero Merge Conflicts)
- **You own:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`.
- **Do NOT touch:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/` (owned by `orch-optim` Wave 5).

## Discipline & Resource Rules
- Keep Engine LOC lean (**target `<= 8,200`** even with `WorkflowClient` + OTLP push!) and `import operad` **`< 60 ms`** (`fastapi` NOT imported by `import operad`).
- Keep code DRY, minimal LOC, first-principles, zero backwards-compatibility shims, zero legacy leftovers.
- Always use `uv run --no-sync`. Never rebuild deps, Rust, Docker, or `node_modules`.
- Never restart shared `live_bridge` (`:18443` / `:18500`).
- Clean up throwaway scripts by explicit literal file path only (never `rm -rf $VAR/...`).

---

## Track A — Zero-Shot `Workflow.from_intent()` v7 Quality Breakthrough Across All 5 Live Corpora

Wave 17's 5-corpus showcase passed 5/5 E2E mechanically, **but 3/5 compiled workflows (`bright`, `graphrag-medical`, `frames`) abstained or stopped partway due to retrieval misses** — even though our standalone Wave 5/7/8 runs hit **`0.943`** faithfulness on `graphrag-medical`, **`0.685` `ndcg10` / `0.917` `recall10`** on `bright`, and **`0.725`** on `frames`!

1. **Forensic Diagnosis & Fix (`operad/ir/intent.py`):**
   - Inspect what plans `from_intent()` generated for `bright`, `graphrag-medical`, and `frames` in Wave 17, and compare them against the winning Wave 5–8 retrieval configs (`expand`, `deep`, `keep_k`, `min_keep`, `max_hops`, `reasoning`, `screen` axes, query expansion prompts).
   - Upgrade `IntentArchitect` / `compile_plan()` (`operad/ir/intent.py`) so zero-shot `Workflow.from_intent()` compiles **truly high-recall, low-abstention workflows out-of-the-box** across all 5 distinct corpus types (`tabular/financial`, `policy/enterprise`, `multi-hop encyclopedic`, `reasoning-intensive retrieval`, `medical graph RAG`) — strictly general architectural rules, **ZERO corpus-name or entity hardcoding!**
2. **Live 5-Corpus Quality Proof (via `:18443` / `:18500`):**
   - Run **3 deterministic fresh questions per corpus** across all 5 live corpora (`t2-ragbench`, `enterpriserag`, `frames`, `bright`, `graphrag-medical` = **15 live questions total**), comparing Wave 17 baseline `from_intent()` vs Wave 19 `from_intent()` v7 on:
     - non-abstention answer rate,
     - retrieval recall / `cited_recall`,
     - `100%` citation grounding (`0` fabricated `[C#]`),
     - mean µ$/q & wall p50!
3. **Close Wave 18 Open Items #1 & #3:**
   - Export `Scratchpad` in `operad.agents.__all__` and `operad.__all__`.
   - Bound `KnowledgeClient._releases` (LRU 1,024) and add opt-in disk run retention (`OPERAD_MAX_RUNS`, default `None`/unlimited in dev, cleanly evicting oldest terminal runs — never active or `paused` runs! — when set in production) in `Store`.

---

## Track B — Production Python SDK `WorkflowClient` + Zero-Dep OTLP/HTTP Push Exporter

Make `foundry/workflows` immediately consumable from Cortex and Python customer apps with zero extra dependencies (`pydantic` + `httpx` only!):

1. **Typed Async HTTP/SSE Client (`operad/platform/client.py`, lean ~110–140 LOC, lazy-exported from `operad.platform` and `operad`):**
   - Reuses `operad.platform._http` pooled `httpx.AsyncClient`.
   - Methods matching every `/workflows/v1` route in `operad/platform/service.py`:
     - `healthz()`, `readyz()`, `list_workflows(*, tenant=None)`
     - `import_bundle(bundle, *, name=None, tenant=None, idempotency_key=None)`
     - `invoke(digest, input, *, tenant=None, caller_scope=None, caller=None, traceparent=None, tracestate=None, idempotency_key=None, async_=False)`
     - `get_run(run_id, *, tenant=None, caller_scope=None)`
     - `resume(run_id, *, approved, comment=None, override=None, tenant=None, caller_scope=None, idempotency_key=None)`
     - `stream_events(run_id, *, after=0, tenant=None, caller_scope=None, reconnect=True)` — async iterator yielding `(seq, event, data)` frames with automatic `Last-Event-ID` reconnect until `run_end` / `run_paused` / HTTP `204`!
     - `get_otel(run_id, *, tenant=None, caller_scope=None)`
   - Raises typed `FoundryServiceError(status, code, message, details)` parsed cleanly from `/workflows/v1` `ErrorResponse`.
2. **Zero-Dep OTLP/HTTP Push Exporter (`operad/runtime/trace.py`, ~25 LOC):**
   - Add `async def export_otlp(self, endpoint: str | None = None, *, headers: dict[str, str] | None = None, timeout_s: float = 5.0) -> bool` on `WorkflowTrace`: posts `self.to_otlp()` JSON to `endpoint` (or `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` / `OTEL_EXPORTER_OTLP_ENDPOINT + "/v1/traces"`) using pooled `httpx`, returning `False` cleanly if no endpoint configured or push fails (never crashes a workflow!).
3. **Full Client ↔ Server Integration Verification (`tests/engine/test_client.py`):**
   - Test `WorkflowClient` directly against real ASGI `create_app(studio=False)` (`--service-only`, via `httpx.ASGITransport` or in-process `uvicorn`):
     - `healthz` / `readyz` → `import_bundle` (idempotent!) → sync `invoke` → `ApprovalGate` pause → `stream_events` (including simulated mid-stream disconnect + `Last-Event-ID` resume!) → `resume(approved=True)` → `get_otel` (verifying `traceparent` join!) → cross-tenant `404` `FoundryServiceError(code="not_found")` → `export_otlp` push!

---

## Track C — Studio Wave 5 Gate 1 & Gate 2 Evidence Compatibility Audit (`apps/dashboard/operad_dashboard/scorecards.py`)

Look at `apps/dashboard/operad_dashboard/scorecards.py`: once `orch-optim` Wave 5 merges, `benchmarks/foundry_workflows/` will include Wave 5's Gate 1 paired bootstraps vs Baseline A, Gate 2 evidence files (build rejection, abstention, bounded termination, Baseline C ablation), and `w5_*` Gate 3/4/5 runs!
1. Audit `scorecards.py` (and `tests/test_studio.py`) to verify:
   - What exact JSON schemas / file prefixes `scorecards.py` expects for **Gate 1 PASS** and **Gate 2 PASS** (and confirm `w5_*` ranks cleanly above `w4b_*` > `w4_*`, and `evidence/` subdirectory is scanned if `orch-optim` writes Gate 1/2 evidence files under `benchmarks/foundry_workflows/evidence/`!).
   - **IMPORTANT:** Check `benchmarks/foundry_workflows/evidence/` (read-only inspect in `operad-optim` if helpful, or support both `results/` and `evidence/` cleanly in `scorecards.py`!) so the second Wave 5 merges, Studio `/benchmarks` parses ALL Wave 5 evidence with `0` errors and renders **honest Gate 1–5 badges** immediately!
   - Document the exact Gate 1 & Gate 2 evidence contract in `apps/dashboard/README.md` (ASD-STE100).

---

## Exit Gate
1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train"` passes (`import operad` `< 60 ms`, `fastapi` NOT loaded).
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` passes (100% green, lean invariant tests only).
3. `ruff check --select F` on all engine/CLI/Studio files = `0` findings.
4. `pnpm typecheck && pnpm lint && pnpm build` clean (if frontend touched) + headless Chrome 5 rails on REAL merged benchmarks = `0` console errors.
5. `operad openapi` deterministic OpenAPI 3.1.0 JSON clean.
6. Engine LOC `<= 8,200` (clean, DRY, zero line-packing).
7. Update `README.md`, `operad/README.md`, and `apps/dashboard/README.md` (ASD-STE100) for `WorkflowClient`, `WorkflowTrace.export_otlp()`, `OPERAD_MAX_RUNS`, `Scratchpad`, and Studio evidence scanning.
8. Clean `git status`, zero throwaway scripts left behind.
9. Write high-signal completion report to `.conductor/foundry-workflows/reports/orch-engine-wave19.md` and commit cleanly on `feature/workflows-engine`.
