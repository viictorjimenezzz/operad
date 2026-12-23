# Brief — `orch-engine` Wave 11 (Foundry `/workflows/v1` Service Contract, Retrieval Speedups, & Midpoint Audit Hardening)

**Base:** trunk `feature/foundry-workflows-trunk` (Wave 10 merged — 359/359 tests green). Fast-forward `feature/workflows-engine` from trunk before starting.
**Authoritative Reference:** `.conductor/foundry-workflows/10-MIDPOINT-AUDITS.md` §1 (generated from Coordinator read-only audits of `operad` + `uthereal-src/services/foundry/*` + `plans/foundry/`).

## Ownership Boundary (Strict — Zero Merge Conflicts)
- **You own:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`.
- **Do NOT touch:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/` (owned by `orch-optim` Wave 4/5).

## Discipline & Resource Rules
- Keep code DRY, minimal LOC, first-principles, zero backwards-compatibility shims, zero legacy leftovers.
- Always use `uv run --no-sync`. Never rebuild deps, Rust, Docker, or `node_modules`.
- Never restart shared `live_bridge` (`:18443` / `:18500`).
- Clean up throwaway scripts by explicit literal file path only (never `rm -rf $VAR/...`).

---

## Track A — Engine Speed Breakthroughs, Correctness Fixes & DRY Homogenization

Execute every engine-owned item in `10-MIDPOINT-AUDITS.md` §1.1–1.3:

1. **Retrieval Speed Breakthroughs (`operad/agents/retrieval.py`):**
   - **Skip wasted final-hop `HopAuditor` LLM call in `IterativeRetrieve`:** on the final hop (`hop + 1 >= max_hops`, where `Loop` will exit unconditionally regardless of `sufficient`/`next_query`), skip computing `hop_digest` and skip invoking `auditor`! Verify offline + live that this saves 1 LLM call + 1 RTT on every max-hop run with zero regression.
   - **Parallelize baseline `KnowledgeSearch(x.query)` with `QueryPlanner(x)` in `SearchScreenRead`:** when `expand=True` and `reasoning=False`, launch `KnowledgeSearch(x.query)` concurrently with `QueryPlanner(x)` (deduping if planner repeats `x.query` so we never issue duplicate searches). Hides baseline search RTT behind planner latency.
   - **Live probe `:18500` for Stage-2 KnowledgeQuery parameters:** run ONE quick probe against `http://127.0.0.1:18500` (check `/compass/search` or available endpoints) to verify whether `per_source` / `exclude_sources` / `attributes` are accepted by the live Knowledge bridge. Only wire parameters that the bridge actually supports cleanly (and only send them when non-None/non-empty so existing cassette keys do not churn!).
2. **Engine Correctness, Security & Seam Hardening (`10-MIDPOINT-AUDITS.md` §1.2):**
   - `operad/core/render.py` + `operad/core/llm.py`:
     - `user_parts()` dumps `x` with `context=REDACT` (avoid serializing multi-MB base64 `ImagePart`s just to replace them with `"<image n>"`).
     - `image_fields()` handles `list[ImagePart] | None` and `Sequence[ImagePart]` cleanly.
     - Accept whitespace/newline-wrapped base64 in `ImagePart`; reject malformed `data:` URLs cleanly.
   - `operad/utils/cassette.py` + `operad/runtime/effects.py`:
     - Record and replay `OutputTruncated` distinctly (not collapsed into `"GatewayError"`), and handle unknown `"__error__"` names gracefully instead of raw `KeyError`.
     - Isolate returned/stored cassette dicts (no caller mutation corrupting in-memory cache); skip loading existing JSONL into RAM when `mode="record"`.
   - `operad/core/module.py`:
     - `Module.stream()`: forward `outer.slots` and `outer.cassette` into child `run_context`, and shield `await asyncio.wait([task])` inside `finally:` against caller cancellation.
     - `Module.__deepcopy__()`: reset live `_client` to `None` instead of deep-copying an open httpx client.
     - Add canonical `Module.pinned_rules_digest() -> str` (using `sha256_hex`) and use it in `operad/cli.py`, `operad/ir/views.py`, and `apps/dashboard/operad_dashboard/optimize.py`.
   - `operad/runtime/trace.py` + `operad/runtime/context.py`:
     - Fix `_attr()` checking `isinstance(value, bool)` BEFORE `int`!
     - Two-pass `parent_seq` resolution in `to_otel_spans()`; assign `seq` safely when appending frame in `node_frame.__enter__`.
     - Emit Foundry standard `uthereal.*` attributes (`uthereal.service="workflows"`, `uthereal.operation`, `uthereal.model`, `uthereal.outcome`, `uthereal.duration_ms`, `uthereal.error.code`, plus `uthereal.account` when tenant is set) alongside `operad.*`.
   - `operad/core/operators.py`: reject `merge is not None` on single-label `Router` at `build()`.
   - `operad/agents/retrieval.py`: guard `ctx is None` / `sc is None` in `_ApproveDocuments.forward`.
   - `operad/platform/gateways.py`: memoize `_prompt_hash` when `req.tools` is non-empty; move `resolve_model` import to top-level.
   - `operad/platform/knowledge.py`: eliminate double `json.loads` in `_disk_read` → `_shared`; replace `_disk_write` with `operad.utils.files.atomic_write(..., mkdir=True)`.
   - `operad/platform/registry.py` + `apps/dashboard/operad_dashboard/store.py`: enforce `_check("name", name)` in `WorkflowRegistry.versions(name)`; reject `"."`/`".."` in `Store._run_path`; stop storing duplicate job events in both `job["events"]` and `self._events[job_id]`.
3. **DRY Utilities & Dead-Code Cleanup (`10-MIDPOINT-AUDITS.md` §1.3):**
   - Add `extract_strings(x, *, include_numbers=False)` and `dump_json(x, *, redact=False)` in `operad/utils/hashing.py` (or `operad/utils/text.py` if cleaner — re-export from `operad.utils`), and adopt them across engine + Studio (`render.py`, `patterns.py`, `evidence.py`).
   - Replace inline error formatting with `operad.utils.errors.error_text(e)` across `context.py`, `tools/__init__.py`, `knowledge.py`, `scorecards.py`, `app.py`.
   - Prune confirmed-dead engine symbols (`OperadOutput`, `abuild`, unused `Source` `"item"`, Wave-9 `patterns.py` `__getattr__` shim if zero callers across entire repo — grep first!, stale `.conductor/` wave-doc references in public docstrings/comments). Note: check `tests/optim` and `operad/{eval,optim,train}` with `grep` before removing any symbol so you never break `orch-optim`!

---

## Track B — Production Foundry Service Contract (`/workflows/v1`) & `operad openapi`

Make `operad` drop-in mountable into `uthereal-src/services/foundry/workflows` and immediately consumable by Cortex & Foundry SDK codegen (`10-MIDPOINT-AUDITS.md` §1.4):

1. **Outbound Context & Header Propagation (`operad/runtime/context.py`, `operad/platform/_http.py`):**
   - Add optional `caller_scope: str | None = None`, `caller: str | None = None`, `traceparent: str | None = None`, `tracestate: str | None = None` to `run_context` / `RunContext`.
   - Forward `X-Uthereal-Caller-Scope`, `x-uthereal-caller`, `traceparent`, and `tracestate` on outbound HTTP requests in `_http.py` when present (never fail or alter cassette keys!).
2. **Foundry Service Router (`operad/platform/service.py`, lean ~140–180 LOC, mounted onto `apps/dashboard/operad_dashboard/app.py`):**
   - `GET /healthz` → `200 {"status": "ok"}`
   - `GET /readyz` → `200 {"status": "ready"}` (or `503` with `ErrorResponse` if backing store/registry is inaccessible)
   - `/workflows/v1/*` with explicit Foundry `operation_id="workflows_<noun>_<verb>"`:
     - `GET /workflows/v1` (`workflows_workflows_list`)
     - `POST /workflows/v1/import` (`workflows_workflows_import`, honors `Idempotency-Key` header!)
     - `POST /workflows/v1/{digest}/invoke` (`workflows_runs_invoke`, honors `Idempotency-Key`, `X-Uthereal-Tenant`, `X-Uthereal-Caller-Scope`, `x-uthereal-caller`, `traceparent`; supports `Prefer: respond-async` returning `202` + `Location: /workflows/v1/runs/{run_id}`; sync `200` returns `{run_id, digest, output, citations, tables, cost_microusd, duration_ms}` + `X-Uth-Cost-Microusd` + `X-Operad-Run-Id` headers!)
     - `GET /workflows/v1/runs/{run_id}` (`workflows_runs_get`, sets `X-Uth-Cost-Microusd` header)
     - `GET /workflows/v1/runs/{run_id}/events/stream` (`workflows_runs_events_stream`): **resumable SSE** emitting `id: <seq>\nevent: <name>\ndata: <json>\n\n`, honoring `Last-Event-ID` header and `?after=<seq>`, `: keepalive\n\n` heartbeat, `Cache-Control: no-store`, `X-Accel-Buffering: no`.
     - `GET /workflows/v1/runs/{run_id}/otel` (`workflows_runs_otel`)
   - **Closed Foundry `ErrorResponse{code: str, message: str, details: dict | None = None}`** (`snake_case` codes: `invalid_request`, `not_found`, `budget_exceeded`, `upstream_unavailable`, `internal_error`) on all `/workflows/v1/*` error responses (keep existing `/api/*` untouched for Studio UI!).
3. **`operad openapi` CLI subcommand (`operad/cli.py`):**
   - `operad openapi [--out FILE]` prints deterministic OpenAPI 3.1 JSON schema for the `/workflows/v1` Foundry service router (zero network, zero provider touch).

---

## Track C — Live Verification & Production E2E Proof

1. **Live Latency/Cost Proof of Track A Retrieval Speedups (via `:18443` / `:18500`):**
   - Measure live BEFORE vs AFTER on a small clean real slice (e.g. 4–6 `frames` multi-hop questions for `IterativeRetrieve` final-hop `HopAuditor` skip, and 4–6 `enterpriserag` questions for `SearchScreenRead` parallel `QueryPlanner` + baseline search). Report exact LLM calls saved, cost delta, wall p50/p95 delta, and recall parity.
2. **Live Full-Lifecycle Production E2E Journey:**
   - Run one real end-to-end journey against `:18443`/`:18500` + local `uvicorn` (`apps/dashboard`):
     `Workflow.from_intent()` → `wf.save()` → `operad inspect` → `POST /workflows/v1/import` (verify `Idempotency-Key` dedupe) → `POST /workflows/v1/{digest}/invoke` (with `X-Uthereal-Tenant`, `X-Uthereal-Caller-Scope`, `traceparent`, verify `X-Uth-Cost-Microusd`, `citations`, `run_id`) → `POST /workflows/v1/{digest}/invoke` with `Prefer: respond-async` (`202` + `Location`) → `GET /workflows/v1/runs/{id}/events/stream` (`Last-Event-ID` resume verified) → `GET /workflows/v1/runs/{id}/otel` (`uthereal.*` attributes verified) → `operad replay` (`$0`, byte-identical) → `operad openapi` (valid OpenAPI 3.1 JSON with every `/workflows/v1` route having an `operation_id`).
   - Verify `/healthz` (`200`) and `/readyz` (`200`), and verify Studio UI still passes headless Chrome / frontend build if touched.

---

## Exit Gate
1. `uv run --no-sync python -c "import operad"` passes.
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` passes (100% green, lean invariant tests only).
3. `ruff check --select F` on all engine/CLI/Studio files = `0` findings.
4. `pnpm typecheck && pnpm lint && pnpm build` clean (if frontend touched).
5. Update `README.md`, `operad/README.md`, and `apps/dashboard/README.md` (ASD-STE100) for `/workflows/v1`, `/healthz`, `/readyz`, and `operad openapi`.
6. Clean `git status`, zero throwaway scripts left behind.
7. Write high-signal completion report to `.conductor/foundry-workflows/reports/orch-engine-wave11.md` and commit cleanly on `feature/workflows-engine`.
