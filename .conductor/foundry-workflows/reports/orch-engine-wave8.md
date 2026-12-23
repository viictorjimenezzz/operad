# orch-engine — Wave 8 Completion Report

Branch `feature/workflows-engine`, base `9bb7138`.

| Commit | Content |
| --- | --- |
| `49a390a` | `Module.stream()`, OTLP spans, Studio `/otel` |
| `8d10942` | `rrf_fuse` + `screen_k` cap + writer cap |
| `1e5ae05` | review fixes |
| `eb4eba8` | ASD-STE100 docs |
| this report | — |

## 1. Exit gate

| Check | Result |
| --- | --- |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **328 passed in 5.8 s** |
| `pnpm typecheck && pnpm lint && pnpm build` | clean (0 new npm deps) |
| `uv run --no-sync python -c "import operad"` | ok |
| `ruff check --select F` (engine pkgs, cli, `apps/dashboard`, `tests/engine`) | **0 findings** |
| Headless Chrome, 5 rails (seeded offline run) | **pass, 0 console errors** |
| `/api/runs/{id}/otel` on the seeded run | 15 spans, 1 root, all span ids unique |
| README code blocks | quickstart, `stream()` + `to_otlp()` and cassette snippets run offline. They ran with cwd = a temp dir, which was then deleted by literal path. |
| Live BRIGHT | **cost target met (577 µ$/q ≤ 650); ndcg10 target missed (0.648 < 0.68)** (§3) |

## 2. Streaming and OTLP export

**`Module.stream(x, **ctx_kw) -> AsyncIterator[dict]`**
- It runs `invoke(x)` in its own `run_context(**ctx_kw)`. An observer feeds a queue, and the generator yields from it.

| Event | Fields |
| --- | --- |
| `node_start` | `type`, `run_id`, `node_path`, `node_kind`, `composite_kind`, `iteration_or_item_index`, `status`, `latency_ms`, `cost_microusd` |
| `node_end` | the `node_start` fields + `model`, `error` |
| `run_end` (last) | `type`, `run_id`, `status`, `output` (`WorkflowOutput` or `None`), `error` |

- **Failure:** the generator yields `run_end(status="error")`, then re-raises the original exception.
- **Early stop:** `break`, `aclose()` or caller cancellation cancels the run task and awaits it. No orphaned tasks. This was checked with `asyncio.all_tasks()` under `-X dev`.
- **Bad arguments:** a bad `ctx_kw` raises `TypeError` before the run starts. No `run_end` is emitted.
- **Inside an active run:**
  - the stream shares the outer `BudgetMeter` unless the caller passes a budget keyword;
  - its frames never enter the outer trace (`run_context` resets the trace sinks).
- **Studio:** the run loop now consumes `stream()`. SSE event names and payloads are unchanged.

**`WorkflowTrace.to_otel_spans()` / `to_otlp()`**
- Zero dependencies. Output is OTLP/JSON.
- `TraceFrame` gains `seq` (start order within the run) and `parent_seq` (the enclosing frame). Parents are therefore exact even with concurrent Map items and Loop iterations.

| Span field | Rule |
| --- | --- |
| `traceId` | `run_id` (32 hex; otherwise `sha256(run_id)[:32]`) |
| `spanId` | `sha256(run_id, seq)[:16]`: unique across invokes in one run. Frames without `seq` use `(path, index, n)`. |
| `parentSpanId` | from `parent_seq`. Frames without `seq` use the nearest preceding frame at the longest strict path prefix. |
| times / status | `startTimeUnixNano` / `endTimeUnixNano` as strings; `status.code` 1 = ok, 2 = error (+ `message`) |
| attributes | `operad.{node_kind, composite_kind, node_class, model, cost_microusd, replayed_cost_microusd, input_tokens, cached_input_tokens, output_tokens, spec_digest, minted_citations_count, iteration_or_item_index}`. int64 values as strings; `None` values left out. |

- `to_otlp()` wraps the spans in `resourceSpans` with `service.name=operad`.
- Studio `GET /api/runs/{run_id}/otel` returns the envelope: 404 for an unknown run, 409 while there is no output.

**Microbenchmark parity** (medians of 7; same harness before and after):

| Measure | Before | After | Wave 4 reference |
| --- | --- | --- | --- |
| Sequential(20), µs/node | 7.34 | 7.5–7.8 | 9.24 |
| Traced Workflow(20), µs/step | 11.0 | 11.6 | 12.5 |
| Map(5000), µs/item | 12.85 | 12.3–12.9 | 11.38 |
| `import operad`, wall ms | 226 | 178 | 194 |

- `await wf(x)` has no measurable overhead: the `ObserverBus` stays inactive when nothing observes it.
- `stream()` costs about 8–9 µs/node more than `invoke`: about 70 µs fixed per run plus about 2.5 µs per event.
- `to_otel_spans()` costs about 8 µs per span.

## 3. `rrf_fuse` and BRIGHT cost/quality

**What changed**
- `rrf_fuse(ranked_lists, *, k=60, key=...)` is free and deterministic. Score = Σ 1/(k + rank). Ties break by first appearance, rank by rank. Duplicates within one list count once.
- In the expanded `SearchScreenRead`, the merge node now fuses the per-query rankings and screens only the top `merge.screen_k` candidates. `screen_k` is a hyperparameter: default 16, choices 8/12/16/24/32. The old union could be 16–64 items on a 4-query fan-out.
- `build()` rejects `screen_k < approve.keep_k`.

**Writer cap**
- A live probe showed that luna reasoning tokens count against `max_output_tokens`, and 1024 truncated the JSON.
- After review: `SYNTHESIS_CONFIG.max_output_tokens=3072`. The cap only clips runaway replies; the live maximum was 894 tokens.
- A truncated reply (`LLMResponse.truncated`) is retried once at twice the cap. A second truncation raises `OutputTruncated`; before this, it was an opaque JSON parse error.

**Live run**
- HEAD `8d10942`, before review. Writer cap 1536; no sample came close to it.
- Cold: empty kcache, empty `record_missing` cassette.
- 12 ids: the 8 Wave 7 ids, which are re-runs, plus 4 fresh ids (164 aops, 098 biology, 129 economics, 068 leetcode).
- 12 of 12 scored, 0 excluded.

| Subset | ndcg10 | cited_ndcg10 | recall10 | all_support10 | µ$/q | Planner / screen / writer | p50 / p95 s |
| --- | --- | --- | --- | --- | --- | --- | --- |
| All 12 | **0.648** | 0.429 | 0.847 | 0.75 | **577** | 128 / 121 / 327 | 11.5 / 20.6 |
| 8 repeat ids | 0.642 | 0.470 | 0.812 | 0.75 | **540** | 130 / 121 / 289 | 11.7 / 20.6 |
| Wave 7, same 8 | 0.685 | 0.432 | 0.887 | 0.75 | 901 | 137 / 380 / 384 | 7.9 / 16.0 |
| 4 fresh | 0.661 | 0.348 | 0.917 | 0.75 | 651 | 126 / 122 / 404 | 10.2 / 12.3 |

**Cost: target met.**
- 577 µ$/q overall, under the 650 target.
- On the repeat ids: −40% vs Wave 7 and −60% vs Wave 6's 1,357 µ$/q.
- Screen cost fell −68%, from 380 to 121 µ$/q; every sample screened exactly 16 items.
- The writer outlier (165) fell from 1,085 to 529 µ$. There were no truncation or validation errors.
- Grounding stayed at 1.00: 30 of 30 markers resolved, and 12 of 12 audits were ok.

**ndcg10: target missed.**
- 0.648 vs the 0.68–0.72 target.
- On the 8 repeat ids it fell by 0.043, which is within single-sample noise at n=8. The failures:
  - **165:** a second gold doc fell from inside the top 10 to rank 47, outside the 16-candidate screen.
  - **173 and 042:** the writer cited non-gold docs ahead of gold at ranks 10 and 8.
  - **139:** still a total retrieval miss.
- The cost/recall trade-off sits on the `merge.screen_k` knob (8–32), a target for `wf.fit(mode="pareto")`. More hand-tuning on these ids would overfit.

**Latency:** p50/p95 rose to 11.5/20.6 s from 7.9/16.0 s. This is cold-bridge search time.

## 4. Review (8 findings, all fixed in `1e5ae05`)

| Severity | Finding | Fix |
| --- | --- | --- |
| HIGH | A truncated writer reply crashed with an opaque parse error, was recorded as a success, and never retried; a truncated tool call raised a raw `JSONDecodeError` with no cost charged | `LLMResponse.truncated`; tool calls are dropped and cost is charged; one retry at 2× the cap (new effect key); `OutputTruncated`; cap 3072 |
| MED | A `stream()` inside a running node fed the outer trace and corrupted span parents | `run_context` resets the trace sinks |
| MED | Two invokes in one run produced clashing span ids | `spanId` comes from `seq` |
| MED | A nested `stream()` escaped the outer budget | It shares the outer `BudgetMeter` |
| LOW | Frames without `seq` (old or ingested runs) exported as flat roots | Path-prefix parent fallback |
| LOW | A bad `ctx_kw` was reported as a run failure | Arguments are bound before the task starts |
| LOW | `screen_k < keep_k` silently overrode `keep_k` | `BuildError` at build |
| NOTE | The writer cap changes `config_hash` and spec digests | Recorded below |

**Cassette and digest impact:** the writer cap is part of the gateway `config_hash` and of compiled specs. Existing writer cassettes miss on replay, and compiled Knowledge-plan digests change. Re-record BRIGHT and frames cassettes, and re-publish registry aliases.

## 5. Docs (ASD-STE100)

| File | Lines | Change |
| --- | --- | --- |
| `operad/README.md` | 359 | Module API `stream` row; `stream()` event / end-behavior tables, including budget sharing and isolation; span field and attribute tables; offline `stream()` + `to_otlp()` snippet; `rrf_fuse` table and the `merge.screen_k` row; writer cap 3072 with the retry and `OutputTruncated`; `TraceFrame.seq` / `parent_seq` |
| `README.md` | 141 | Patterns and Runtime rows name `rrf_fuse`, `Module.stream`, `to_otlp` |
| `apps/dashboard/README.md` | 108 | `GET /api/runs/{id}/otel` row + status codes |

`operad/README.md` is over its ~310-line target. The required new tables need about 70 lines, so the target was not reachable without cutting existing content.

**LOC**

| Area | Wave 8 start | Now |
| --- | --- | --- |
| Engine | 7,458 | 7,641 |
| tests/engine | 3,081 | 3,261 |
| Dashboard backend | 1,037 | 1,041 |

## 6. Open items (Wave 9)
1. **BRIGHT quality:** tune `merge.screen_k` and writer citation choice with `wf.fit(mode="pareto")` on train ids (orch-optim).
2. **Blamer:** the `external_service` regex change from the Wave 7 report §2 is still pending in `operad/optim/blamer.py` (orch-optim).
3. **Cassettes:** re-record after the cap change (§4).
4. **Bridge:** Cloud Compass contention still drives cold p95.
