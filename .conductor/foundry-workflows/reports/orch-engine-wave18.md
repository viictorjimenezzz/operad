# orch-engine — Wave 18 Completion Report

Branch `feature/workflows-engine`, base `af4c348`.

| Commit | Content |
| --- | --- |
| `57863db` | Track A3: `ImagePart` SSRF guard |
| `9d99b8f` | Track A1–A2: tenant-namespaced registry, collision-free plan imports, lifespan drain, bounded caches |
| `2bd5651` | Track B: ReAct turns hit the prompt cache; surgical `PATCH_RULE` |
| `f161dc9` | LOC trim (8,103 → 8,095) |
| `87ffcef` | Docs (ASD-STE100) |
| `1a44bc3` | Bounded graceful shutdown: open SSE streams no longer block the drain (soak finding) |
| (this report) | — |

## 1. Exit gate

| Check | Result |
| --- | --- |
| `import operad, operad.eval, operad.optim, operad.train` | ok; `import operad` median **0.04 s** (9 fresh processes); `fastapi` not loaded |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **455 passed** (`tests/optim`: 86 passed) |
| `ruff check --select F` (engine packages, cli, `apps/dashboard`, `tests/engine`) | **0 findings** |
| `pnpm` | not run: frontend not touched this wave |
| Headless Chrome, 5 rails, **real merged `benchmarks/foundry_workflows/`** | **pass, 0 console errors**, 0 parse errors; Vision Gates pending / pending / pass / fail / **PASS** |
| `operad openapi` | OpenAPI 3.1.0, byte-identical over 2 runs |
| **Engine LOC** | **8,095 ≤ 8,100** |
| README Python blocks | all 7 run offline |
| Throwaway files | removed by literal path (`/private/tmp/claude-501/{a18,b18,c18,d18,w18d1}`); no stray `.venv`; `git status` clean |

## 2. Track A — registry isolation, shutdown, bounds, SSRF guard

| Item | Rule |
| --- | --- |
| Registry namespaces | Tenant requests import into `tenants/<sha256(tenant)>/<name>`. The tenant is hashed: tenants may hold `/` or `..`, and macOS folders ignore case. A tenant sees its own namespace + the shared one (operator catalog), never another tenant's. Invoking a digest the caller cannot see returns the unknown-digest 404. `GET /workflows/v1` takes `X-Uthereal-Tenant` (own rows first). Tenant-less requests use the shared namespace. Studio `/api/*` is a developer view of every namespace; its import / publish / promote write to the shared one. |
| Plan imports | `PlannedWorkflow` roots (from `from_intent`) import as `planned_<12 hex of spec digest>`: different plans never 409 without `?name=`, and the same bundle is idempotent |
| Lifespan drain | Studio and `--service-only`: cancel and await run / job tasks up to `DRAIN_S = 10 s`; persist still-live runs as `cancelled` ("server shutdown") so a 202 run id answers after a restart; `_http.aclose_all()` closes pooled clients. The launcher sets uvicorn `timeout_graceful_shutdown = GRACE_S = 5 s` (`1a44bc3`, §4). |
| Bounds | Cassette locks: `WeakValueDictionary`. Studio specs / run index: LRU 512 / 4,096 (`runs()` no longer depends on the cache). Knowledge clients: the bounded `_memo` (1,024). |
| `ImagePart.url` | `data:image/...;base64` or `https://` to a public host only. The check is on the literal host (no DNS). Rejected with a ValidationError: http / file / ftp, userinfo, single-label hosts, `*.localhost`, and private / loopback / link-local / reserved IP literals (IPv4-mapped IPv6 unwrapped). |

## 3. Track B — ReAct prompt cache and patch fidelity

**ReAct.** `Scratchpad.render_last = ("steps",)`: a reasoner whose input subclasses `Scratchpad` sends turn 1's exact prompt plus one trailing `<update>` holding the steps. Turns 2..N therefore reuse turn 1's cached prefix.
- The `<update>` is *replaced* each turn, not appended, so turn N reuses turn 1's prefix, not turn N−1's; the measured gap is small.
- A reasoner input that does not subclass `Scratchpad` keeps the old layout. Changing the caller's class automatically would not survive a spec reload.

Live 3-turn run with `calculate` over a ~2,800-token synthetic spec (both layouts answered correctly):

| Turn | Before: cached / input, µ$ | After: cached / input, µ$ |
| --- | --- | --- |
| 1 | 0 / 2,830, 400 | 0 / 2,828, 396 |
| 2 | 0 / 2,880, 396 | **2,825 / 2,893 (97.6%), 74** |
| 3 | 0 / 2,930, 392 | **2,825 / 2,945 (95.9%), 73** |
| Total | 1,188 µ$ | **543 µ$ (−54%; turns 2–3 −81%)** |

**`PATCH_RULE`.**
- Before: "return `draft` with exactly its `errors` fixed; keep everything else verbatim".
- After: "copy every unflagged `draft` sentence verbatim; change ONLY the citation / quote / claim its `errors` name".

Live check on 6 hard enterpriserag questions (0384 / 0390 / 0399 / 0409 / 0341 / 0349), Wave 17 method: retrieval replayed identically, ` [C999]` injected so every question patches, 2 runs per rule.

| Rule | Exact preservation | Sentences kept | Audit ok | Vetoes | Patch cache (first send) | fact_score | µ$ / patch |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Old | 9/12 | .917 / .833 | 12/12 | 0 | 94.1% / 93.7% | .666 / .662 | 194 / 202 |
| **New** | **11/12** | **.979 / 1.000** | 12/12 | 0 | 93.0% / 93.4% | .707 / .683 (neutral, within noise) | 248 / 233 |

Kept: fewer rewrites, with audit, vetoes and cache unchanged. Patches cost about 20% more because drafts under the new rule are about 10% longer.

## 4. Track C — 100-run `--service-only` soak and shutdown

**Setup.** Real uvicorn in-process on a frozen `9d99b8f`, offline fakes whose priced effects go through `effect()`.
- **Load:** 4 tenants × 1–2 caller scopes, 20-way concurrency, 100 runs, run twice on the same data dir.
- **Mix:** plan imports without `?name=`, sync invoke with `traceparent`, async + SSE resume, ApprovalGate approve / reject / bad override, `/otel`, health probes.
- **End:** shutdown with 4 async runs in flight, then a restart.

| Check | Result |
| --- | --- |
| Unexpected non-2xx | **0** (expected: 576× 404 cross-owner probes, 28× 409, 24× 422 bad overrides with runs still paused) |
| Cross-tenant leaks | **0**: lists, invoke-by-digest (404), run get / stream / otel / resume, before and after restart |
| Imports | `planned_<12hex>`, no 409; the same bundle is idempotent; one plan in 4 tenants gives no collision |
| `/otel` with `traceparent` | 48/48: caller's trace id, root span parented under the caller's span |
| SSE resume | 20/20 contiguous via `Last-Event-ID`, ending `run_end`, then 204 |
| Cost accounting | approve 12 / 7 / header 5 (14/14); reject 7 / 7 / 0 (10/10); paused 7 / 0 / 7 |
| Memory (`tracemalloc` after GC) | 29.98 MiB → 30.50 (25 runs) → 30.66 (100) → 30.31 after shutdown: **flat**, caches inside their bounds (also checked with lowered caps) |
| Shutdown | 0.24 s; 0 live runs, 0 store tasks, **0 leaked tasks**; pools closed |
| Restart | all 100 run ids answer; the 4 in-flight ones `cancelled`; paused runs resume across a restart with exact cost |

**Soak defect D1 (MED), fixed in `1a44bc3`.**
- **Defect:** an open SSE stream kept uvicorn's graceful shutdown waiting forever, because streams only end at `run_end` / `run_paused` or on disconnect. The lifespan drain therefore never ran, and under SIGTERM followed by SIGKILL an in-flight async run would have been lost.
- **Fix:** the launcher passes `timeout_graceful_shutdown=GRACE_S` (5 s), so connections are cut and the drain runs (worst case about 15 s).
- **Verified:** repro with real uvicorn, a 30 s async run and an open stream: before, no exit after 12 s; after, the server exits in 1.13 s and the run is persisted `cancelled`. A launcher test asserts the bound.
- **Foundry:** a host that runs its own ASGI server must set the same bound (documented).

## 5. LOC

| Area | Wave 18 start | Now |
| --- | --- | --- |
| Engine | 8,085 | **8,095** (+10) |
| Dashboard backend | 1,412 | 1,486 |
| Tests (`tests/engine`, `apps/dashboard/tests`) | — | +128 / −10 |

Engine LOC by change:

| Change | Lines |
| --- | --- |
| SSRF guard | +15 |
| Registry / lifespan / bounds | 0 net (offset by folding `found()` into `owned()` and small trims) |
| ReAct / `PATCH_RULE` | +1 |
| Trims: `WorkflowStore` docstring cut to a README pointer; SSRF scheme check folded | −8 |

## 6. Open items

| # | Item | Owner |
| --- | --- | --- |
| 1 | ReAct reasoners must subclass `Scratchpad` (with a default `steps`) to get the cache; `Scratchpad` is importable from `operad.agents.patterns` but not in `operad.agents.__all__` | engine |
| 2 | The ReAct `<update>` is replaced per turn (it reuses turn 1's prefix, not turn N−1's); appending one message per step needs a `render.py` change, measured as a small gain | engine |
| 3 | `KnowledgeClient._releases` grows with publication ids (small); the Knowledge disk cache and run files have no retention policy | engine / ops |
| 4 | The shared registry namespace is visible to every tenant (an operator catalog). Strict isolation is one line in `Store._visible` if required. | product decision |
| 5 | Carried forward: `replay_errors` in orch-optim fit/repair; `evaluate.py` must catch `WorkflowPaused`; class-(a) synthesis omissions; Gate 4 has no Green holdout; Foundry routes not live; per-process idempotency store; auth in front of `/workflows/v1` (deploy `--service-only`); `operad/train/pareto.py:58` F401. | as before |
