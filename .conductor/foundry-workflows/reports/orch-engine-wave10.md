# orch-engine — Wave 10 Completion Report

Branch `feature/workflows-engine`, base `3dc9397`.

| Commit | Content |
| --- | --- |
| `3fcd0ec` | Engine stress fixes. Also carries the `operad/README.md` ImagePart + `calculate` snippet. |
| `ab0d93f` | Studio real-data scorecards, run index, tenant filter |
| `9d0f905` | Review fixes: evidence-honest gates |
| (this report) | — |

## 1. Exit gate

| Check | Result |
| --- | --- |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **346 passed in 3.5 s** (`tests/optim`: 79 passed) |
| `pnpm typecheck && pnpm lint && pnpm build` | clean, 0 new npm deps |
| `uv run --no-sync python -c "import operad"` | ok |
| `ruff check --select F` (engine packages, cli, `apps/dashboard`, `tests/engine`) | **0 findings** |
| Headless Chrome, 5 rails, Studio on the **real** `benchmarks/foundry_workflows/` | **pass, 0 console errors**. `/benchmarks`: 6 suites, 73 arm rows, 6 Pareto SVGs, Baseline A rows, `verified_acc` column. |
| Live `VisualTableWorkflow` (`ImagePart` + `calculate`) | **all checks pass**; replay is byte-identical at $0 (§4) |
| Throwaway files | all stress, PNG and Chrome helpers deleted by literal path. `/private/tmp/claude-501/{se10,ss10,v10}` no longer exist. |

## 2. Stress and scaling (SE10, engine)

**Test setup**
- Workflow: 19 frames per run. `SearchScreenRead` does a planner LLM call, a `Map` of 3 searches, a 32-question s1-decision screen and a read. A `Parallel` of 2 writers follows, then a synthesizer and sidecar grounding.
- Providers: mocked with respx; the critical path is 81 ms.
- Shared state: tenants a, b and c mixed, every question asked by every tenant, one shared `SlotRegistry`, one shared `CassetteSession`, and a separate budget per run.

| 100-way metric | Result |
| --- | --- |
| Throughput, record | `invoke` 112–131 wf/s; `stream` 131–154 wf/s. Same as HEAD within noise. |
| Throughput, replay | `invoke` 295–344 wf/s; `stream` 233–260 wf/s |
| Framework overhead, single run | p50 7–13 ms / p95 10–18 ms |
| Framework overhead, 100-way | p50 ~650 / p95 ~665 / p99 ~670 ms. This is CPU-bound on one event loop: about 2.6 ms per run is operad, the rest is httpx/respx. |
| Peak memory | tracemalloc 105–116 MiB per 200-run wave; RSS max 582 MiB |
| Growth over 5 waves (after GC) | 23.29 → 23.34 MiB: no unbounded growth |
| Leaked tasks / live contexts after GC | 0 / 0, out of 706 contexts |
| Cross-tenant leakage | 0 in traces, citations, pins and knowledge effect keys |
| Cassette under 100 concurrent writers | ~3,070 lines, all valid JSON; replay 200/200 byte-identical, 0 network. 100 OS threads: 900 valid lines. |
| Edge cases | 100 early-closed streams: 0 leaks. 25 runs with a tight budget failed closed, with 0 reservation leaks. |

**Scaling.** Every operation is linear and under 10 ms at 100 nodes.

| Operation | 49 nodes, HEAD → now (ms) | 104 nodes, HEAD → now (ms) |
| --- | --- | --- |
| construct + build | 1.23 → 0.77 | 2.45 → 1.85 |
| `to_spec` | 1.43 → 1.13 | 3.02 → 2.53 |
| `from_spec` | 2.83 → 2.18 | 6.82 → 5.01 |
| `to_io_graph` (with trace) | 0.45 → 0.35 | 0.90 → 0.82 |
| `to_otel_spans` | 0.38 → 0.31 | 0.88 → 0.79 |
| `summary` | 1.78 → 1.42 | 3.88 → 3.28 |

Sidecar with 2,000 citations + 100 tables:
- `bind`: 19 ms total (~10 µs each).
- `receipts()`: **25.2 → 9.2 ms**; on 6 k-char texts, 86–116 → 12–16 ms.
- `window` (all citations): 6.4 ms.
- `resolve_markers` / `unknown_markers` with 6,000 markers: 2.5 ms.
- 100 tables: 0.8 ms.

**Bottlenecks fixed (engine)**

| Defect | Fix | Effect |
| --- | --- | --- |
| `KnowledgeExpand` used plain `gather`; a failed read left sibling reads running and spending under `fail_soft` | structured `gather` | siblings cancelled and awaited; test fails on HEAD |
| Every `Agent()` parametrized `Example[In, Out]`, even with no examples | lazy | construction **48× faster** after GC; benefits `from_spec` and Studio; test |
| Sidecar `_clip` normalized the whole text per receipt field | bounded prefix | `receipts()` −63% at 2,000 citations; 300 k-case fuzz equal to the old output |
| O(N²) graph work | tracer child lookup cache (falls back to a scan for children assigned in `forward()`); `Parallel` edge assembly; router multi-label lookup | linear graph work |

**Microbench parity**

| Benchmark | HEAD | Now |
| --- | --- | --- |
| `Sequential(20)`, µs/node | 7.28 | 7.35 |
| traced `Workflow(20)`, µs/step | 10.65 | 10.70 |
| `Map(5000)`, µs/item | 12.5 | 11.5–12.5 |

**Decision recorded (Wave 9 design, unchanged):** LLM effect keys are tenant-free. In a shared cassette, a byte-identical prompt from tenant B replays tenant A's recorded answer at $0. No data leaks: an identical prompt means identical evidence. Only replay *attribution* is affected. If replay billing must be per tenant, add the tenant to LLM keys; that invalidates existing cassettes.

## 3. Studio: stress, real Wave 3 data, Vision Gates (SS10)

**ASGI stress.** 50 concurrent requests on uvicorn with offline fakes and 3 tenants (machine load 16–18).

| Route | p50 ms | p95 ms |
| --- | --- | --- |
| `/api/health` (floor) | 56 | 75 |
| `POST /invoke` | 258 | 396 |
| `POST /runs` | 163 | 287 |
| SSE `/events` | 147 | 257 |
| `/otel` | 153 | 257 |
| `GET /api/runs` (863 runs) | 247 | 362 |
| `GET /api/runs?tenant=` | 170 | 277 |

- **Caps:** run and job logs stay at exactly 256 after more than 700 runs.
- **Disconnects:** 10 `/invoke` disconnects all completed and were persisted.
- **Errors:** 0 server errors and 0 non-2xx responses.
- **Bottleneck fixed:** `GET /api/runs` re-parsed every run file on every request (~1.0 s at 3,555 runs; 12 s with 10 concurrent). It now uses a cached summary index keyed by `(stem, mtime_ns)`: **40–60 ms**.
- **Tenant filter:** `?tenant=<t>` or `?scoped=true` (uses `X-Uthereal-Tenant`). Empty or conflicting parameters get 422. Documented as a filter, not isolation.

**Real Wave 3 results.** 203 result and baseline files parse with **0 errors**; 37 `w3_*` files errored before the fix. Found by type:
- 72 arms;
- 7 fit runs;
- 19 gate-evidence files;
- 102 sidecars skipped on purpose.

The Pareto view shows the Wave 3 `w3_holdout_pareto_candidate` point: **564 µ$, verified_acc 0.984, −79.7% vs the 2,782 µ$ teacher**.

**Vision Gates 1–5 (real data, after the review fixes).** A badge reads "pass" only when the evidence meets the Vision §3 criteria. An unmeasured criterion is pending.

| Gate | Status | Basis |
| --- | --- | --- |
| 1 | **pending** | Newest seed arm (`b2_seed`) beats A on cost, p50 and p95 in both suites: t2 292/653 µ$, 2.4/30.3 s, 3.4/43.8 s; ent 683/1,690 µ$. Quality has no paired bootstrap vs A, so it stays pending. Point means: t2 verified_acc 1.000 vs 0.957; ent 0.692 vs 0.698. |
| 2 | **pending** | Grounding 1.0 over 44 arms; 0 vetoes over 8 runs. Build rejection, abstention and bounded termination are not measured. |
| 3 | **pass** | 59 traces: 86.7% top-1, 95.0% DATA_GAP/CONTROL_FLOW/NO_FAULT precision, 0 collateral edits, 16/16 pinned rules intact. Meets the Vision's ≥ 85% bar; orch-optim's own report uses ≥ 95%. |
| 4 | **fail** | Holdout fit vs seed is Yellow in both suites (ent +1.0 pp [−4.2, +5.8]). The `baseline_c` and canary rows are pending. |
| 5 | **fail** | No suite meets every criterion. t2: −79.7% cost, CI low ≥ −1 pp and 66/66 replay pass, but model p95 is +32.9%. ent: 0% cost cut, 59/60 replay. |

The panel was first built as pass/pass/pass/fail/fail. The review found Gates 1 and 2 overstated:
- **Gate 1:** it took the best seed across generations and used point means.
- **Gate 2:** it passed on grounding alone.

`9d0f905` fixes both. It also adds:
- latest wave chosen per `(kind, suite)`;
- malformed evidence routed to `errors` (never a 500);
- a deterministic suite primary metric;
- matching of wave-prefixed arms;
- a Gate 5 that uses the bootstrap `ci_low` and passes when any one suite meets every criterion.

**Frontend:** the Pareto y-axis fits the data, and `data-point` markers support DOM checks.

## 4. Live `VisualTableWorkflow` (`ImagePart` + `NumericCalcTool`)

**Input image:** a 1,323-byte stdlib PNG with a 5×7 bitmap font at 3×. It shows `INCOME STATEMENT ($ MILLIONS)`: REVENUE 1,250.0 → 1,437.5 and EBITDA 312.4 → 359.3 for 2023 → 2024.

**Workflow:** `VisualExtractor` (ImagePart → 4 typed figures) → `GrowthCalculator` (Agent with `tools=(calculate,)`, real tool loop). Model `gpt-6-luna`, reasoning effort low. Spec round-trip digest is equal.

| Output | Value | Truth |
| --- | --- | --- |
| Extracted figures | 1250.0 / 1437.5 / 312.4 / 359.3 | exact |
| Revenue YoY % (`round(pct_change(1250.0, 1437.5), 2)`) | 15.0 | 15.00 |
| EBITDA YoY % | 15.01 | 15.01 |
| EBITDA margin 2024 % (`round(ratio(359.3, 1437.5)*100, 2)`) | 24.99 | 24.99 |

**Live run:** 280 µ$ in 4,679 ms.
- Extract: 85 µ$, 2.1 s.
- Calculate: 195 µ$, 2.6 s, with 3 tool calls.

**Redaction:** the trace `input_dump` holds only `sha256:a5f0457…`. There is no base64 in the trace JSON or in full prompts (checked for the PNG signature, payload slices and `base64,`).

**Cassette:** 1,736 B (< 3 KB), 6 lines, no base64.

**Replay**
- Run in a separate process with HTTP blocked.
- **The response is byte-identical**, effect keys are identical, and there are 0 network requests.
- $0 live spend: a 1 µ$ budget cap was not touched; the 280 µ$ shows as `replayed_cost_microusd`.

**Docs:** `operad/README.md` §2 has a 15-line image → `calculate` snippet. All 4 Python blocks run offline with the network blocked. A stale `stream` comment is fixed.

## 5. LOC

| Area | Wave 10 start | Now |
| --- | --- | --- |
| Engine | 7,190 | 7,203 (+13: stress fixes) |
| Dashboard backend | 1,104 | 1,263 (real-data scorecards + gates + index + filter) |

## 6. Open items
1. **Gate 1:** needs a paired bootstrap of the newest seed arm vs Baseline A. Gate 2 needs build-rejection, abstention and termination evidence files (orch-optim harness).
2. **Gate 5:** enterpriserag's replay runs replay the fit/teacher, not the Pareto candidate. t2 needs a model-p95 cut.
3. **Tenant-free LLM effect keys:** decide whether to add the tenant to the keys (§2).
4. **Default `knowledge` slot limit (4):** this caps search throughput at high concurrency. Raise it per deployment.
5. **Formatting:** `ruff format --check` would reformat 7 files (style only; not applied).
