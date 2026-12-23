# orch-engine — Wave 19 Completion Report

Branch `feature/workflows-engine`, base `3e9caa2`.

| Commit | Content |
| --- | --- |
| `ef1efd6` | Track A3: `Scratchpad` export, `_releases` LRU, opt-in `OPERAD_MAX_RUNS` retention |
| `e295d99` | Track B: typed async `WorkflowClient` + zero-dep `WorkflowTrace.export_otlp()` |
| `8f39b0a` | Track C: Studio reads Wave 5 Gate 1 / Gate 2 evidence (`evidence/`) |
| `043e076` | Cyclic / unknown-step Workflow graphs rejected at build (a Gate 2 blocker C19 found); LOC trim |
| `28210ec` | Docs (ASD-STE100) |
| `8c32573` | Review fixes (10) + `import operad` on Python 3.12 / 3.13 |
| (this report) | — |

Track A1–A2 (`from_intent` v7) shipped no code: the live A/B was negative and the change was reverted (§2).

## 1. Exit gate

| Check | Result |
| --- | --- |
| `import operad, operad.eval, operad.optim, operad.train` | ok. operad's own import is **4.7 ms** cumulative (`-X importtime`). A whole fresh process takes 70 ms vs 60 ms for a bare interpreter on this loaded machine. `fastapi` and `httpx` are not loaded. Also imports on 3.11 now (§5). |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **473 passed** (`tests/optim`: 86 passed) |
| `ruff check --select F` (engine packages, cli, `apps/dashboard`, `tests/engine`) | **0 findings** |
| `pnpm` | not run: frontend not touched this wave |
| Headless Chrome, 5 rails, **real merged `benchmarks/foundry_workflows/`** | **pass, 0 console errors**, 0 parse errors; Vision Gates pending / pending / pass / fail / PASS (unchanged) |
| `operad openapi` | OpenAPI 3.1.0, byte-identical over 2 runs |
| **Engine LOC** | **8,200 = the cap.** No line over about 138 characters; the repo already has many 120–135 lines. |
| README Python blocks | all 8 run offline, including a new `WorkflowClient` example against `create_app(studio=False)` |
| Throwaway files | removed by literal path (`/private/tmp/claude-501/{a19a,c19,f19,f19b,d19}`); `git status` clean |

## 2. Track A — `from_intent` v7 (negative, reverted) and operability items

**Diagnosis** (pilot ids kept disjoint from the evaluation: `bright_096`, `bright2_191`, `frames_full_817`, `graphrag_med_090`).

| Corpus | Plan vs the Wave 5–8 winner | Where quality was lost |
| --- | --- | --- |
| bright | `deep=True` was added; the word "documents" in a generic goal triggers deep reads | **Data defect:** the live `bright` database is the bright-p2 corpus (`bright2_*` docs), but the brief's `bench-hub/exports/bright/raw/questions.jsonl` questions have `bright_*` gold docs that are not in it, so recall is always 0. That probably explains Wave 17's "no evidence retrieved". With the right source, the eval questions (coding questions) needed language-reference docs that the mechanism planner does not search for. |
| frames | Identical to the winner (`IterativeRetrieve`, max_hops=3) | A hop for the second entity's fact is not found; the writer adds premise disclaimers despite `ANSWER_RULE` / `HOP_RULE` |
| graphrag-medical | `SearchScreenRead(deep)`, the same as the winner | **Not measurable:** the live database returned 503 `database_unavailable` for the whole window (13:05–13:47) |

**Rules frozen before the 15-question run** (general, no corpus text): reasoning goals turn `deep` off; every compiled `SearchScreenRead` gets `MIN_KEEP = 4`.

**15-question live result** (3 per corpus, first holdout ids by sort order; fresh caches per arm; grounding 1.00, 0 unknown markers everywhere).

| Corpus | Non-abstention BEFORE → AFTER | Quality | Cost µ$/q |
| --- | --- | --- | --- |
| t2-ragbench | 2/3 → 3/3 (same plan: noise) | verified_acc 1 → 1 | 543 → 551 |
| enterpriserag | 3/3 → 3/3 | fact 1 → 1 | 1,018 → 1,227 (+21% from `min_keep`) |
| frames | 2/3 → 2/3 (same plan) | judge 0.67 → 0.67 | 819 → 717 |
| bright | **2/3 → 0/3** | ndcg10 0.049 → 0.039; cited_recall 0.037 → 0 | 755 → 580 |
| graphrag-medical | 503: 6/6 errored in both arms | — | — |

**Verdict: reverted (net 0 LOC).**
- Without deep reads, bright lost the neighbouring API windows its writer needed.
- `min_keep` cost +21% on enterpriserag with no gain.
- The real causes are data (the bright question/corpus mismatch, the graphrag outage) and writer behaviour (premise disclaimers, a target for `fit()`), not plan rules.
- Spend was about $0.07.

**Operability items (`ef1efd6`):**
- `Scratchpad` is exported from `operad` and `operad.agents`.
- `KnowledgeClient._releases` is an LRU capped at 1,024.
- `OPERAD_MAX_RUNS` (Studio `Store`, opt-in): keeps the newest N terminal runs (ok / error / cancelled / rejected) and deletes older run files, their per-run cassettes and index entries. Running and paused runs are never evicted and never counted. Since `8c32573` it reads summaries through the index cache, parses the cap once, and never raises out of `save()`.

## 3. Track B — `WorkflowClient` SDK and OTLP push

| Element | Contract |
| --- | --- |
| `WorkflowClient(base_url, *, token=None, transport=None)` | One method per `/workflows/v1` route: `healthz`, `readyz`, `list_workflows`, `import_bundle`, `invoke` (`async_` → 202 `Accepted`), `resume`, `get_run`, `get_otel`, `stream_events`. It returns `service.py`'s own models. Calls use the running loop's pooled client, or an own client over `transport` (`aclose()` / `async with`). |
| `**who` keywords | `tenant`, `caller_scope`, `caller`, `traceparent`, `tracestate`, `idempotency_key` map to the service headers. An unknown key is a `TypeError`. CR/LF and length are checked client-side (the same rules as the server). |
| `stream_events` | Yields `(seq, event, data)`. Errors are suppressed only after a 200 starts streaming. It re-opens with `Last-Event-ID` = the last yielded seq, backing off 0.5 s doubling to 8 s (reset by each event), and raises after 5 re-opens without an event. It stops at `run_end`, `run_paused` or 204. `reconnect=False` stops at the first drop. |
| Timeouts | Calls: read 300 s, connect 10 s, pool 30 s. Streams: read and write 30 s (two keepalives). |
| Errors | Non-2xx → `FoundryServiceError(status, code, message, details)`: an `ErrorResponse` code is kept verbatim; otherwise the status's code (401/403 → `invalid_request`, 429 → `upstream_unavailable`). |
| `WorkflowTrace.export_otlp(endpoint=None, *, headers=None, timeout_s=5.0) -> bool` | POSTs `to_otlp()` to the endpoint, else `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`, else `OTEL_EXPORTER_OTLP_ENDPOINT` + `/v1/traces`. Headers come from the argument over `OTEL_EXPORTER_OTLP_(TRACES_)HEADERS`. True only on a 2xx; False and never raises otherwise. Sends no platform token. |

**Integration test** (`apps/dashboard/tests/test_client.py`), against `create_app(studio=False)` over `httpx.ASGITransport`:
- health and readiness;
- an idempotent import (the same key twice);
- a sync invoke that pauses at an `ApprovalGate`;
- a stream cut **inside a frame** that reconnects with contiguous seq and no duplicates, ending at `run_paused`;
- `resume(approved=True)`, then the stream continues `run_resumed … run_end`, then 204;
- `get_otel` with the caller's traceId;
- another tenant's run gives `FoundryServiceError(404, "not_found")`;
- `export_otlp` returns True against a mocked collector, and False with no endpoint, on a 500 and on a connection error.

## 4. Track C — Studio Wave 5 evidence

| Item | Before | Now |
| --- | --- | --- |
| Directories scanned | `baselines/`, `results/` | + `evidence/` |
| Gate 1 | Point means of the newest `b<N>_seed` vs `baseline_a` (could never pass) | `w5_gate1_seed_vs_a.<suite>.<split>`: quality needs a Green paired bootstrap, plus seed < A on cost, p50 and p95. Pending on seed errors or unpaired A samples. |
| Gate 2 | Grounding + vetoes only; build rejection / abstention / termination marked "not measured" | + `w5_gate2_build_rejection`, `_abstention` (answered controls required), `_bounded_termination`, `_baseline_c` (pending until present) |
| Evidence rules | — | Every criterion is computed from raw fields, never the file's own `pass`. One file per key: latest wave, then `evidence/` over `results/`, then newest. Probe logs skipped. |

- **Contract:** documented in `apps/dashboard/README.md` (file, required fields, PASS rule per criterion).
- **Today's data:** gates unchanged.
- **A copy of orch-optim's in-progress Wave 5 files:** 0 parse errors. Gate 1 **fail** (every bootstrap Yellow, matching orch-optim's own verdicts). Gate 2 **fail** on a real engine bug, fixed next (`043e076`).

**Engine bug found by C19, fixed in `043e076` / `8c32573`.**
- **The bug:** a cyclic `WorkflowSpec` loaded through `from_spec`. When a step on the cycle also read an LLM leaf, it called the gateway and hung. A plain cycle raised `KeyError` instead of a `BuildError`.
- **The fix:** `Workflow._set_graph` now validates loaded and traced graphs before anything runs:
  - every step is a known child, listed once, and reads only earlier steps;
  - `depends_on` equals what each binding reads;
  - `#n` ids count up from their base step;
  - every loaded binding goes through the tracer's port check (field paths, types, constants → `port_mismatch`);
  - edges under a non-node parent are invalid.
- **Result:** orch-optim's 21 W5 invalid-graph cases are 21/21 rejected with 0 provider calls. 20 give the expected `BuildError`; `Loop max_iter=0` is still a constructor `ValueError`, as before. Legal `Loop` back-edges are unaffected.

## 5. Review (R19: 10 findings, all fixed in `8c32573`) + one latent bug

| Severity | Finding | Fix |
| --- | --- | --- |
| HIGH | `stream_events` reconnected in a tight loop with no backoff (a drop-after-accept server: 201 requests in a row) | suppress only mid-stream; backoff; fail after 5 re-opens without an event |
| HIGH | The build check was topology only: a bad binding path, a ghost edge parent and `a#7` without `a` all loaded | tracer port check on loaded bindings; contiguous `#n`; parent check |
| MED | Retention re-parsed every run file per save on the loop and could raise out of `save()` (500 for a saved run; `drain()` stopped early) | index cache, guarded per file, cap parsed once, never raises |
| MED | Eviction raced `runs()` / `run()` (500s) | skip / 404 |
| MED | `timeout=None` disabled connect / pool timeouts (64 streams could hang every later call) | finite timeouts |
| MED | Gate 2 abstention passed an always-abstaining workflow | answered controls required |
| LOW | Duplicate evidence counted; `**who` unchecked; error-code mapping; OTLP env headers; evicted pooled clients never closed | all fixed |
| **Latent** (found during the fix pass) | `operad/__init__.py`'s `load(path: str \| Path)` used a TYPE_CHECKING-only name without `from __future__ import annotations`. `import operad` raised `NameError` on Python 3.12 / 3.13, although `requires-python = ">=3.12"` (since Wave 14; hidden because the venv runs 3.14 with deferred annotations). | annotations quoted (0 lines); no other module has the pattern |

## 6. LOC

| Area | Wave 19 start | Now |
| --- | --- | --- |
| Engine | 8,095 | **8,200** (+105: `WorkflowClient` + `export_otlp` +125, graph check +6 and review fixes, scattered `_releases` / exports; offset by trims: about 33 code folds and 24 docstring lines in `043e076`, plus small cuts) |
| Dashboard backend | 1,486 | 1,592 |

The engine sits exactly at its cap. The next feature needs a trim or a cap decision.

## 7. Open items

| # | Item | Owner |
| --- | --- | --- |
| 1 | **Benchmark data:** the brief's bright question source (`bench-hub/exports/bright`) does not match the live `bright` database (bright-p2); graphrag-medical was 503 for the whole window. Fix the question sources / database health before judging `from_intent` on these corpora. | bench / bridge ops |
| 2 | Writers add premise disclaimers despite `ANSWER_RULE` / `HOP_RULE` (counted as abstention): a `fit()` target. The mechanism planner misses language-reference docs on coding questions. | orch-optim / engine |
| 3 | orch-optim Wave 5 Gate 1 reads fail on their current evidence (Yellow bootstraps); Gate 2 needs a re-run on the fixed engine (build rejection now 21/21), plus Baseline C evidence | orch-optim |
| 4 | Engine LOC is at the 8,200 cap | program decision |
| 5 | `OPERAD_MAX_RUNS=0` keeps the run just saved (cap counts it) | doc'd |
| 6 | Carried forward: `replay_errors` in orch-optim fit/repair; `evaluate.py` must catch `WorkflowPaused`; class-(a) synthesis omissions; Foundry routes not live; per-process idempotency store; auth in front of `/workflows/v1` (deploy `--service-only`); `operad/train/pareto.py:58` F401. | as before |
