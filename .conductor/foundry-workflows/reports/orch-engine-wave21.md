# orch-engine — Wave 21 Completion Report

Branch `feature/workflows-engine`, base `1ca72f2`.

| Commit | Content |
| --- | --- |
| `269f18a` | Track B: Studio on the real merged Wave 5 files; incomplete Gate 1 rows show their bootstrap; synthetic `w6` build-rejection flip test |
| `560c1b0` | Track C1 + A4#2: `operad check BUNDLE`; `WorkflowClient.export_otlp(run_id)` (shared `post_otlp`) |
| `3042f06` | Track A1–A3: `prime_once()`, `Loop(max_iter<1)` → `BuildError`, `is_external_error()`; OTLP `error.code` fix for fail-soft frames |
| `e5e3028` | Docs (ASD-STE100) |
| (this report) | — |

Track A4#1 (the "1-search `SearchScreenRead`") is intended behaviour: no code change (§2).

## 1. Exit gate

| Check | Result |
| --- | --- |
| `python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` | ok; `fastapi` and `httpx` not loaded by `import operad` |
| `import operad` cumulative | **2.3 ms** (`-X importtime`; ≤ 5 ms target) |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **517 passed** (`tests/optim`: 104 passed) |
| `ruff check --select F` (engine packages, cli, `apps/dashboard`, `tests/engine`) | **0 findings** |
| `pnpm` | not run: frontend not touched this wave |
| Headless Chrome, 5 rails, **real merged Wave 5 benchmarks** | **pass, 0 console errors**, 0 parse errors; every Gate 1–5 card expanded with rows matching `/api/benchmarks` (17 / 11 / 6 / 15 / 8) |
| `operad openapi` | OpenAPI 3.1.0, byte-identical over 2 runs |
| **Engine LOC** | **8,077 ≤ 8,080** |
| Python 3.12 AST portability test | green |
| Throwaway files | removed by literal path (`/private/tmp/claude-501/{a21b,b21}` + test temps); `git status` clean |

## 2. Track A — orch-optim Wave 5 requests and Wave 20 open items

| Item | Contract |
| --- | --- |
| `operad.runtime.prime_once(key) -> bool` | True the first time a key is seen in the process (the caller primes), then False. `Map` primes through it. `operad.core.operators._WARM` stays the **same set object**, so orch-optim's `evaluate.py` works unchanged. `window_ms` is omitted: orch-optim's use needs no re-prime window. |
| `Loop(max_iter < 1)` | `BuildError("invalid_spec", "max_iter must be >= 1, got N")` at construction, so `from_spec` rejects it like the other invalid graphs. **orch-optim's Gate 2 build-rejection case set is now 21/21 `BuildError`.** No test expected `ValueError`. |
| `operad.utils.is_external_error(exc)` | **True:** status 0 (no answer), 408, 429, 5xx on any error with an int `status` (Gateway / Knowledge / `FoundryServiceError`); `TimeoutError`; any class with `TransportError` in its MRO (httpx, by name, not imported). **False:** client 4xx, `OutputTruncated`, `CassetteMiss`, `ValidationError`, `BuildError`, `BudgetExceeded`, `ApprovalRejected`, `WorkflowPaused`. |
| Adoption (one truth for the `external_service:` note) | `ServiceNode` fail-soft, the Knowledge hybrid hedge (a non-external primary error now raises at once), `KnowledgeTabular` (a 408 / 429 no longer poses as rejected SQL); `client_error` removed |
| `error_code` (found by A21a) | It now reads through the `external_service: ` prefix, so a fail-soft frame's OTLP `uthereal.error.code` is `upstream_unavailable`, not `internal_error`. Regression test added. |

**For orch-optim** (two lines, from A21a):
- `evaluate.py failed()`: prefix `"external_service: "` when `is_external_error(e)`.
- `blamer.py`: `_EXTERNAL = re.compile(r"^external_service:")`.
- Their tests with `"HTTP 503"` / `ReadError` strings then need typed errors.

**W20 #1, the "1-search `SearchScreenRead`" — not a bug.** The fan-out runs. The Wave 20 proxy saw 1 search because the shared Knowledge client's in-process LRU (256 entries, keyed by URL + tenant + caller scope + token fingerprint + body; answers immutable under a publication pin) served identical bodies left by an earlier run of the same question in the same server process. `head` is never cached, so every run shows 1 head.

| Evidence | Result |
| --- | --- |
| Citation arithmetic | 45 citations need ≥ 3 searches at `top_k=16` |
| Offline repro: fresh process / same process / one new query | 3 / 0 / 1 wire searches, with 46 citations each time |
| Planner echo or blank queries | 1 search, 16 citations (not the W20 signature) |
| One live run, fresh process (~$0.0009) | 2 planned + baseline = 6 wire searches (each slow hybrid also sent its lexical hedge after 10 s); a second run: 2 wire searches |

**Lesson:** proxy call counts are only meaningful in a fresh process or with new questions.

**W20 #2, `WorkflowClient.export_otlp(run_id, endpoint=None, *, headers=None, timeout_s=5.0, **who) -> bool`.**
- It forwards `get_otel` to a collector and shares one `post_otlp` helper with `WorkflowTrace.export_otlp` (same endpoint precedence, env headers, True only on a 2xx).
- It never raises: an unknown run, another tenant's run, or a bad keyword returns False.
- Test: the posted body equals `get_otel`'s; no endpoint gives False; a 404 gives False.

## 3. Track B — Studio on the real merged Wave 5 files

Parse: **0 errors**.
- `baselines/`: 2 arm files.
- `results/`: 130 arms, 18 fits, 1 blocked fit, 5 gate3 reports, 7 holdout gate4, 5 holdout gate5, 18 replay parity, 196 sidecars skipped.
- `evidence/`: 5 `gate1_seed_vs_a` files and 4 `gate2` files; the probe is skipped.

`w5a_` parses and attaches to graphrag-medical val (Δ 0.0, Yellow). It ranks just after `w5_` and before `w6_`, like `w4b_` after `w4_`.

| Gate | Status | Real basis |
| --- | --- | --- |
| 1 | **fail** | 5 `w5_gate1_seed_vs_a` rows: t2 val +4.3 pp Yellow (n 23/24); t2 holdout +3.2 pp Yellow (63/66); enterprise val +3.2 pp Yellow (30/30); enterprise holdout +3.9 pp Yellow (60/60); frames val pending (3 seed errors), its Red −20.0 pp [−45, +5] bootstrap now shown (the fix). Cost < A on all four complete rows; p50 slower on 3. |
| 2 | **fail** (build rejection only) | abstention 22/22 (controls 8/8, 0 fabricated `[C#]`); bounded termination 10/10; Baseline C passes all 4 criteria; grounding 1.0 over 99 arms; 0 vetoes in 10 runs; **build rejection 20/21** |
| 3 | **pass** | `w5_gate3_report` supersedes w3: n=76, top-1 86.1%, DG/CF/NF precision 92.9, 0 collateral edits, 18/18 pinned rules intact |
| 4 | fail | enterprise −0.3 pp Yellow; frames −12.5 pp Red |
| 5 | **pass** | t2 W4: cost −77.1%, model p95 −16.1%, CI low +0.0 pp, replay 66/66 × 2 |

**Synthetic `w6` proof** (test with inline fixtures in `tmp_path`, plus a scratch copy of the real dir): a 21/21 `w6_gate2_build_rejection.json` supersedes w5 and flips **Gate 2 to pass**. The engine side (`Loop(max_iter=0)` → `BuildError`, `3042f06`) means orch-optim's next build-rejection run should produce that 21/21.

## 4. Track C — `operad check` and hygiene

**`operad check BUNDLE [--trust PREFIX]`:**
- **What it does:** loads under `allow_imports` (reusing `_load`), builds, and prints one JSON line `{ok, name, digest, nodes, pinned_rules_digest, envelope}`.
- **Exit codes:** 0 valid; 1 `BuildError` (schema drift, cyclic graph `[invalid_spec] … cyclic / out-of-order edge`, untrusted import + the `--trust` hint), with one stderr line; 2 file / JSON error.
- **No network:** a test patches provider-client creation to fail during the check.
- **Timing:** the check itself takes **7–14 ms** (2–4 ms warm). A whole CLI process takes **250–390 ms**, missing the brief's < 100 ms. Nearly all of it is the first import of the engine core (`operad.core.agent`, mostly pydantic model setup), which `operad inspect` pays too. Getting under 100 ms needs first-use import work, not CLI work.

**Hygiene:** engine 8,077 ≤ 8,080; `import operad` 2.3 ms; Python 3.12 AST test green; OpenAPI deterministic; ruff 0.

## 5. LOC

| Area | Wave 21 start | Now |
| --- | --- | --- |
| Engine | 8,049 | **8,077** (+28: `operad check` + `export_otlp` +22, priming / Loop / `is_external_error` +6 net after removing `client_error`) |

## 6. Open items

| # | Item | Owner |
| --- | --- | --- |
| 1 | Re-run Gate 2 build rejection on the current engine (expected 21/21 → Gate 2 PASS); switch `evaluate.py` and Blamer to `is_external_error` (two lines, §2); switch to `prime_once` (then the `_WARM` alias can go) | orch-optim |
| 2 | Gate 1 fails on Yellow bootstraps; frames seed errors keep its row pending | orch-optim |
| 3 | `operad check` whole-process time is dominated by engine first-use import (~250–390 ms); a target below 100 ms needs lazier pydantic model construction in `operad.core` | engine (if wanted) |
| 4 | Slow hybrid searches all trip the 10 s hedge (`OPERAD_HEDGE_AFTER_S`) on a cold bridge, doubling wire calls | ops / engine tuning |
| 5 | Carried forward: bright question / database mismatch, graphrag-medical availability, writer premise disclaimers, Foundry routes not live, per-process idempotency store, auth in front of `/workflows/v1` (deploy `--service-only`) | as before |
