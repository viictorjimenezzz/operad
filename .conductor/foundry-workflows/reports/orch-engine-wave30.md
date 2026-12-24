# orch-engine — Wave 30 Completion Report

Branch `feature/workflows-engine`, base `72c938a` (Optim Wave 10 merged). All work was offline and local.

| Commit | Content |
| --- | --- |
| (this commit) | Track C docs (9 long sentences split, a stale import-time claim, the retention caveat, live check = Wave 10) and this report |

**No engine change.** Track A found no bug and no regression (rule: zero speculative churn).

## 1. Exit gate

| Check | Result |
| --- | --- |
| `python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` | ok |
| `import operad` cumulative | median **1.7 ms** over 11 samples (load 5.2; ≤ 5 ms). `pydantic`, `httpx`, `fastapi` and `asyncio` are **not** in `sys.modules`. |
| `pytest tests/ apps/dashboard/tests` / `apps/uthereal/tests` / `tests/optim` | **608** / **13** / **128** passed (608 + 13 = the 621 in the dispatch) |
| `ruff check --select F` (owned paths, via `uvx`) | **0 findings** |
| `pnpm typecheck && pnpm lint && pnpm build` | clean; `package.json` and `pnpm-lock.yaml` unchanged (0 new npm deps) |
| Headless Chrome, live `operad studio`, 6 routes | **0 console, page, log or network errors**; DOM = `/api/benchmarks` on all **54** gate rows (§3) |
| `test_store_contract.py` | **8 passed** |
| **Engine LOC** | **8,145 ≤ 8,150** (unchanged) |
| Throwaway files | `/private/tmp/claude-501/{a30,b30,d30}` removed by literal path; Studio and Chrome stopped; `git status` clean |

## 2. Track A — final offline performance, scale and isolation

**Environment:**
- **Machine:** Apple M4 Pro (14 cores), macOS 25.5, Python 3.14.6, HEAD `72c938a`.
- **Load:** the core numbers are medians at load average 2.5–3 (the first run, at load 11.7, is discarded). Each row states its N and warm-up.

| # | Metric | Value | N / method |
| --- | --- | --- | --- |
| 1 | `import operad` cumulative (`-X importtime`) | **1.5 ms** (1.47–1.69) | median of 11 fresh processes; 65 modules; no pydantic / httpx / fastapi / asyncio |
| 2 | `Sequential` dispatch, 20 `Fn` nodes | **4.6 µs/node** (marginal 3.9) | 7 rounds × 200 invokes; marginal = (N-node − 1-node) / (N − 1); a 1-node invoke is 17.1 µs |
| 2 | `Sequential` dispatch, 100 `Fn` nodes | **3.9 µs/node** (marginal 3.7) | 7 × 50 |
| 2 | The same, `$0` `Agent` leaves (20 / 100) | 5.1 / 4.4 µs/node | 7 rounds |
| 3 | `Map`, 5,000 items, `Fn` body | **6.9 µs/item**, peak **14.7 MiB** | median of 5; 5,001 frames; peak from a separate `tracemalloc` run |
| 3 | `Map`, 5,000 items, `Agent` body | 8.1 µs/item, peak 17.1 MiB | median of 5 |
| 4 | `CassetteSession` load, 5,000 real `tool` effect lines (589 KB) | **1.7 ms** | median of 11 |
| 4 | `$0` replay, 10-effect workflow | **4,524 wf/s** (45.2k effects/s) | strict `replay` (a miss raises); outputs checked |
| 4 | `$0` replay, 1-effect workflow | 37,287 wf/s | 3 × 5,000 |
| 5 | `WorkflowTrace.to_otel_spans()` | **6.6–7.9 µs/span** in a fresh process (12.0 inside the bench process because of GC); 5.8 µs/span on 101 frames | 5,001-frame trace; linear from 500 to 5,000 frames |
| 5 | `ArtifactSidecar.expand()` | **283 µs/draft** (about 2 µs per marker) | 7-field draft, 3.5 KB, about 139 markers (ranges, `;` lists, code spans, unbound `[C1-C99]`), 60 bindings |
| 5 | `execution_envelope(spec)` | VerifiedSynthesizer **18.9 µs**; SearchScreenRead(expand, deep) 35.0 µs; compiled plan (26 nodes) 84.9 µs | 7 × 200 |
| 6 | `operad check BUNDLE` (plain `Agent` bundle) | **135 ms** wall (129–140) | median of 7 fresh processes; a Python no-op is 19.7 ms |
| 6 | `operad openapi` | **249 ms** wall (244–274) | median of 7; OpenAPI **3.1.0**, **11** operations, byte-identical over 8 stdout runs and 2 `--out` files |
| 7 | 100-way `/workflows/v1` stress | **496 wf/s** (461–549) | in-process ASGI, `create_app(studio=False)`; median of 5 processes × 3 timed batches (after 1 warm-up) |

**Stress mix per batch (100 concurrent requests, 4 tenants):**
- each tenant: 10 sync invokes, 10 `respond-async` invokes with `GET /runs/{id}` polling, and 5 `ApprovalGate` runs;
- each gate run: pause → resume attempt from another tenant (404) → resume → `GET /otel`;
- at the end, `POST /workflows/v1/erasures` for one tenant, with `OPERAD_MAX_RUNS=50`.

| Assertion | Result |
| --- | --- |
| Unexpected HTTP errors | **0** (9–13 batches × 5 processes) |
| Cross-tenant leaks | **0 of 200** checks per process. Another tenant or no tenant gets 404 on `GET /runs/{id}` and on resume. Invoking another tenant's digest gives 404. Own runs show only their own tenant. OTLP `uthereal.account` = the tenant. |
| Erasure | `completed`. The tenant's runs give 404 and 0 of its files stay on disk. Other tenants' runs give 200, including a paused run. Its digest gives 404. The receipt answers its owner only. |
| Retention | 50 run files after every batch, 0 stray `.jsonl`; gate cassettes go with their runs |
| Leaked asyncio tasks | **0** after the store settles and after `drain()` (`_tasks`, `live`, `_exports` empty) |
| `tracemalloc` per batch | It rises until the `FINISHED_MAX=256` SSE log buffer is full, then is flat: **+0.09 KiB/batch** over batches 10–40, plateau about 1.19 MiB |

**Notes from Track A (no code bugs):**

| # | Note | Action |
| --- | --- | --- |
| 1 | With `OPERAD_MAX_RUNS=50` and 100 concurrent runs, 12–18% of async polls got `404`. Their run had ended `ok` and the store removed it before the next 5 ms poll: eviction runs at each run end (`store.py` `Store.save`). This is the documented behavior. | `apps/dashboard/README.md`: set `OPERAD_MAX_RUNS` well above the peak number of concurrent runs, else an async client can get `404` |
| 2 | `operad/README.md` line 6 said "`import operad` takes about 50 ms"; it is about 2 ms cumulative | fixed |

## 3. Track B — real merged Wave 10 Studio (live `operad studio`, headless Chrome)

**Setup:**
- **Studio:** `operad studio --host 127.0.0.1 --port 18807`, run from the worktree root on `benchmarks/foundry_workflows` (558 JSON files).
- **Chrome:** headless with CDP on `:18808`.
- **Driver:** node, with an 8 s timeout per CDP command and 100 s in total.

| Route | Errors | Failed requests |
| --- | --- | --- |
| `/`, `/workflows`, `/runs`, `/fit`, `/benchmarks`, `/cassettes` | 0 each | 0 each |

**`/api/benchmarks` = DOM (0 mismatches over 54 rows, every gate card expanded):** `errors == []`.

| Gate | Status | Rows | Basis |
| --- | --- | --- | --- |
| 1 | fail | 17 | Every suite is Yellow on quality against Baseline A; pooled n=183, +1.2 pp |
| 2 | **pass** | 11 | 11/11; citation grounding **1.0** (min of 32 latest-wave arms); vetoes 0 (15 holdout runs) |
| 3 | **pass** | 6 | `w5_gate3_report`, n=76, 18/18 pinned rules |
| 4 | **pass** | 8 | `t2-ragbench` n=63: fit vs Day-0 seed **+50.8 pp [+36.5, +65.1] Green**; fit vs blind rewrite **+69.8 pp [+55.6, +82.5] Green**; 0 vetoes, 0 leaks |
| 5 | **pass** | 12 | Through `t2-ragbench` w4: cost −77.1%, model p95 −16.1%, replay 66/66 × 2. The w10 `graphrag-medical` rows pass cost −87.2%, model / wall p95 −12.5% / −20.0% and replay 60/60 × 2. They fail quality: −1.2 pp [−5.2, +2.6], with CI low below −1.0 pp. |

## 4. Track C — final ASD-STE100 verification

**Long sentences.** I counted each table cell and list item as its own text, with code skipped.

| File | > 35 words, before → after |
| --- | --- |
| `README.md` | 0 → 0 |
| `operad/README.md` | 6 → 0 (graph check, `ReAct`, patch-turn cache, auto OTLP, lifespan, `stream_events`) |
| `apps/dashboard/README.md` | 3 → 0 (Runs, Benchmarks, Gate 4 supersession) |
| `11-UTHEREAL-SRC-INTEGRATION-SPEC.md` | 0 → 0 |

**References:**

| Category | Checked | Broken |
| --- | --- | --- |
| `from operad… import` lines | 13 (26 symbols) | 0 |
| `operad.x.y` dotted paths | 26 | 0 |
| Backticked identifiers | 722 | 0. The 25 with no match are named `uthereal-src` target-state names in the spec, e.g. `create_foundry_app`, `FoundryBlobStore`. |
| Env vars | 28 | 0 |
| File paths | 96 | 0. The misses are `uthereal-src` target paths in the spec. |
| CLI commands and flags | all | 0 (`--help` matches) |
| HTTP routes | all `/workflows/v1`, `/api`, health routes | 0 |
| Operation ids | 11 | 0 |

**Stale claims:**
- **Fixed:** the import time (§2) and the retention caveat. The `Live check` row is now Wave 10.
- **Checked, already correct:** the 11 operations, the knowledge slot default 8, the caller-scope cap 16,384, `DRAIN_S` 10 and `GRACE_S` 5. The historical "Wave 22 / 23" phrases say "Done" / "CLOSED", which is correct.

## 5. Open items

| # | Item | Owner |
| --- | --- | --- |
| 1 | Gate 1 is the one failing gate (pooled +1.2 pp Yellow) | orch-optim |
| 2 | The graphrag Gate 5 rows fail only the quality check (CI low −5.2 pp). Gate 5 passes through t2. | orch-optim |
| 3 | A Foundry host sizes `OPERAD_MAX_RUNS` (or its shared store's retention) above peak concurrency | promotion work |
| 4 | Carried forward: erasure fence for a run that starts during an erasure; Entra / Admission middleware and shared stores | promotion work |
