# orch-engine — Wave 22 Completion Report

Branch `feature/workflows-engine`, base `4177aba`.

| Commit | Content |
| --- | --- |
| `81bb539` | Track C: `11-UTHEREAL-SRC-INTEGRATION-SPEC.md` (promotion blueprint) + `pyproject.toml` audit (no defects) |
| `bb050f1` | Track B: offline `check` / `inspect` of a plain bundle no longer load `operad.platform` |
| `cb2d977` | Track A: default 8 knowledge slots (measured knee), non-starving lexical hedge, `OPERAD_KNOWLEDGE_SLOTS` |
| `718fa55` | `X-Uthereal-Caller-Scope` cap 4,096 → 16,384 (Foundry's cap; found by the spec audit) |
| (this report) | — |

## 1. Exit gate

| Check | Result |
| --- | --- |
| `python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` | ok; `fastapi` and `httpx` not loaded by `import operad` |
| `import operad` cumulative | median **4.2 ms** over 11 samples (min 3.3 ms; machine loaded; only `operad`, `operad.utils`, `operad.utils.lazy` load) |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **522 passed** (`tests/optim`: 104 passed) |
| `ruff check --select F` (engine packages, cli, `apps/dashboard`, `tests/engine`; via `uvx`) | **0 findings** |
| `operad openapi` | OpenAPI 3.1.0, byte-identical over 2 runs and to the base output |
| `operad check` | the check itself 7–14 ms; offline, no provider (§3) |
| **Engine LOC** | **8,078 ≤ 8,080** |
| Throwaway files | removed by literal path (`/private/tmp/claude-501/{a22,b22,c22}` and test temps); `git status` clean |

## 2. Track A — Knowledge slot knee and non-starving hedge

**Design (`cb2d977`, net 0 engine LOC):**

| Item | Rule |
| --- | --- |
| `OPERAD_KNOWLEDGE_SLOTS` | Read when `SlotRegistry()` is built without explicit limits. An integer ≥ 1; anything else keeps the default (the same rule as the other `knowledge.py` env vars). |
| Non-starving hedge | A lexical hedge (after `OPERAD_HEDGE_AFTER_S`) fires only when the `knowledge` semaphore has a free slot (`Semaphore.locked()`, a public API), so a full or queued lane is never hedged. The hedge runs on its own `knowledge-hedge` lane (now the generic 16) and never takes a search slot. When the hedge is skipped, the race loop still awaits the primary. |
| Slot safety | Cancelled or timed-out searches free every slot; the hedge win / loss / timeout tests also assert no leaked slots |
| Default `knowledge` limit | 4 → **8** |

**Live knee** on `:18500`.
- **Load:** one plan compiled once (`SearchScreenRead(expand=True)` → `VerifiedSynthesizer`); 24 enterpriserag holdout questions in 2 blocks of 12; 4 concurrent runs.
- **Isolation:** fresh process + empty cache per block; frozen exports; order mirrored in the two halves.
- **Instrumentation:** a counting proxy capped at 16 concurrent calls, logging method / path / status / mode only.

| Arm | ok / 24 | Wall p50 / p95 s | Runs / min | Wire calls | Hedges / lexical retries | Upstream 503 | Client timeouts | Unknown markers |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4 slots, old hedge | 20 | 64.5 / 105.7 | 3.14 | 165 | 56 / 0 | 57 | 27 | 0 |
| 4 slots, new hedge | 23 | 72.7 / 113.6 | 3.10 | 142 | 0 / 45 | 19 | 35 | 0 |
| **8 slots, new hedge** | 22 | **40.7 / 77.6** | **4.89** | 142 | 30 / 9 | 25 | 22 | 0 |
| 12 slots | 22 | 45.8 / 79.4 | 4.03 | 148 | 46 / 0 | 19 | 32 | 0 |
| 16 slots | 14 | 85.3 / 104.5 | 2.79 | 205 | 70 / 0 | 95 | 67 | 0 |

**Decision.**
- **8 slots** is the knee. On the same questions it is a median **24.8 s faster** than the old 4-slot baseline, faster on 20 of 24, at **+56% throughput** and with fewer 503s (25 vs 57).
- 12 slots is a median 6.2 s slower than 8. 16 is past the knee: 95 503s and 10 failed runs.
- **The new hedge is kept.** It ties the old hedge on wall time (median 6.2 s faster, mean 1.2 s slower) but cuts 503s to a third (19 vs 57), failed runs from 4 to 1, and wire calls by 14%.

**Caveats:**
- **The shared bridge was degraded throughout.** Hybrid searches often returned 503 "warming or throttled" after 15 s, and lexical searches took about 20 s. Every failed run is one of these 503s.
- **The bridge restarted during the first-half 12-slot block.** It was not restarted by us. Its last calls returned 500s, and the benchmark load may have contributed. That block was discarded; the half was rerun after a successful probe, with a guard that stops on bridge errors.
- **Plan-level failures:** a failed primary plus a failed lexical retry fails the whole run, because the compiled plan's search node is not fail-soft.

## 3. Track B — first-use cold start

Medians of 11 fresh `.venv/bin/python` processes, base and worktree interleaved. `importtime` shows total / operad's own share.

| Path | Wall ms (before → after) | importtime ms |
| --- | --- | --- |
| `python -c pass` (floor) | 29.2 → 29.1 | 11.5 |
| `import operad` | 32.3 → 31.8 | operad 2.5 cumulative |
| `from operad import Agent, Workflow` | 180.8 → 184.0 | 144 → 146 / 27.5 → 28.0 |
| `check` plain Agent bundle | 189.8 → 184.7 | 147 → 143 / 28.3 → 27.3 |
| `check` Knowledge bundle | 197.2 → 196.2 | 148 / 30.0 |
| `inspect` Agent + Fn workflow | 187.8 → 188.3 | 149 → 145 / 29.1 → 28.1 |
| `openapi` | 372.4 → 372.3 | 253 → 252 / 32 |

**What changed.** The only unneeded eager import on the offline paths was `operad.platform` (gateways, `_http`, about 1 ms), reached through `Agent._build` and the leaves / patterns `MAX_QUESTIONS`. `strict_violation` / `_SCHEMA_KEYS` and `MAX_QUESTIONS` now live in `operad.core.llm` (gateways re-exports them), which also removes a duplicated `MAX_QUESTIONS` in `views.py`. httpx, fastapi, knowledge, foundry, service, `ir.intent` and `agents.retrieval` were already lazy for check / inspect. A subprocess test guards the plain-bundle check path.

**Verdict: no measurable wall gain; the ~185 ms is fixed cost.**

| Cost | Approx. | Note |
| --- | --- | --- |
| pydantic | ~45 ms | includes its plugin scan |
| asyncio | ~25 ms | `runtime/slots.py` / `context.py` import it at module top |
| ~26 operad pydantic models | ~28 ms | `defer_build` everywhere saved only ~4 ms for +1 line per model |
| argparse (3.14) | ~10 ms | stdlib |
| `openapi` extra | fastapi / starlette ~80–95 ms | inherent |

Going below about 150 ms needs deferring asyncio and model construction in `operad.core`: a structural change for a CLI-only gain.

## 4. Track C — `uthereal-src` integration spec and packaging

**`pyproject.toml` audit: no defects.**
- **Runtime dependencies:** `pydantic>=2.8`, `httpx>=0.27` only; `requires-python >= 3.12`; Apache-2.0; the wheel ships `operad/`; `uv lock --check --offline` is clean.
- **Entry point:** `operad = "operad.cli:main"`.
- **Notes for promotion:**
  - the `dashboard` extra points at the in-repo `operad-dashboard`; drop it when promoting;
  - the SPA `dist` is not in the dashboard wheel (Studio is dev-only);
  - there is no `[tool.ruff]` config and ruff is not in the venv (use `uvx`).

**`.conductor/foundry-workflows/11-UTHEREAL-SRC-INTEGRATION-SPEC.md`** (190 lines, ASD-STE100, table-first), with every file / symbol / env var verified by grep:

| Section | Content |
| --- | --- |
| Decisions | keep the top-level `operad` import name (moving it breaks every spec digest); app factory; store; shutdown timing |
| File map | `operad/` → `services/foundry/workflows/`; Studio dev-only; what stays out |
| ASGI mount | `create_app(studio=False)` or `workflows_router(store)` on the host app; uvicorn `timeout_graceful_shutdown=5`; lifespan `DRAIN_S=10` |
| Auth / admission | an **ASGI middleware** (not a router dependency) validates the Entra v2 Bearer and overwrites `X-Uthereal-Tenant` / `X-Uthereal-Caller-Scope` / `x-uthereal-caller` with verified values; the router trusts what it receives |
| Env contract | every `os.environ` read with owner and default (gateway, Knowledge, Foundry, OTLP, Studio, slots, hedge, retention) |
| OpenAPI / CI | `operad openapi [--out]` (deterministic, for Cortex codegen); `operad check BUNDLE [--trust]` (use `python -m operad.cli` so the trusted package is on `sys.path`) |
| Observability | `export_otlp`, `WorkflowClient.export_otlp`, `uthereal.*` attributes, `traceparent` join; nothing exports OTLP automatically |
| Multi-replica checklist | idempotency → shared Redis / DB; run store + per-run cassettes → shared blob / Postgres; SSE logs → sticky sessions or a shared log; registry namespaces; per-replica Knowledge LRU / disk cache is acceptable (tenant + scope keyed) |
| Security | token host scoping, trusted imports, ImagePart SSRF guard, body caps, `--service-only` |
| Promotion checklist | ordered steps with verification commands |

**Integration gaps the audit found** (read-only against `uthereal-src`):
1. **Health routes:** the router's own `/healthz` / `/readyz` match before the host's, skipping its admission readiness check. The spec drops the router's two.
2. **Auth placement:** admission as a router dependency would have its errors rewritten (401 loses `WWW-Authenticate`; Foundry errors become 500). The spec puts admission in an ASGI middleware.
3. **Caller-scope cap:** operad capped `X-Uthereal-Caller-Scope` at 4,096 while Foundry allows 16,384. **Fixed in `718fa55`.**
4. **Credentials:** static `*_TOKEN` env tokens vs Foundry's Entra clients / SDK partitions.
5. **Budget:** Foundry requires a positive `max_cost_microusd`; the router accepts `null`.
6. **Data:** no erasure path in the run store, and no automatic OTLP export.

## 5. LOC

| Area | Wave 22 start | Now |
| --- | --- | --- |
| Engine | 8,077 | **8,078** (+1: import relocation; the slot / hedge / env work net 0; the scope cap is a constant) |

## 6. Open items

| # | Item | Owner |
| --- | --- | --- |
| 1 | The shared bridge throttles under 4 × `SearchScreenRead(expand)` load (15 s 503s, ~20 s lexical) and restarted once during the sweep; Knowledge capacity is the real bottleneck | bridge / platform |
| 2 | Plans' search nodes are not fail-soft, so a primary + retry 503 fails the whole run; consider `fail_soft` on compiled search steps | engine / orch-optim |
| 3 | CLI cold start (~185 ms) is pydantic + asyncio + model construction; sub-150 ms needs deferring asyncio / model builds in `operad.core` | engine (if wanted) |
| 4 | Integration gaps §4 items 1, 2, 4, 5, 6 (health-route ownership, auth middleware, Entra credentials, positive budget, erasure, auto OTLP) | promotion work |
| 5 | Carried forward: orch-optim switches to `prime_once` / `is_external_error`, re-runs Gate 2 build rejection (expected 21/21); Gate 1 Yellow bootstraps; bright / graphrag data issues; per-process idempotency store; auth in front of `/workflows/v1` | as before |
