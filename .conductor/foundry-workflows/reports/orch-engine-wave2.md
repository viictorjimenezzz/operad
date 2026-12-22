# orch-engine — Wave 2 Completion Report

Branch `feature/workflows-engine`, based on `5667b14`.
- `f1ca966`: unified Studio.
- `ddf695b`: engine, speed and B5 work.
- Plus this report.

API contract: [`design/studio-api-wave2.md`](../design/studio-api-wave2.md).

## 1. Exit gate

| Check | Result |
| --- | --- |
| `uv run --no-sync pytest tests/engine apps/dashboard/tests -q` | **144 passed in 1.9 s**, no network (engine 140, dashboard 4) |
| `pnpm typecheck` / `pnpm build` (`apps/dashboard/frontend`) | pass; JS is 50.8 KB app + 216.7 KB flow + 265.7 KB react, ≈170 KB gzipped in total |
| Live B5 on :18443 + :18500 | 3/3 corpora build, round-trip with an identical digest, and run live (§3) |
| Real backend + built SPA | every endpoint returns the contracted status; SPA routes serve; a headless Chrome DOM of `/runs/:id` shows the graph, a verified `[C1]` chip, and no error boundary |
| Adversarial review | 10 findings (8 reproduced), all fixed with regression tests (§5) |

## 2. LOC before / after

| Area | Before Wave 2 | After |
| --- | --- | --- |
| Engine (`operad/{core,ir,runtime,platform,tools,agents,utils}` + `__init__`) | 5,226 | 5,835 (+609: B5 archetypes, auditor, Knowledge resilience, prompt registry) |
| `tests/engine` | 1,603 | 2,037 |
| `apps/dashboard` backend (Python src) | 7,046 | **556** |
| `apps/studio` (Python src) | 665 | **0 (deleted)** |
| Dashboard and studio tests | 4,817 | 153 |
| Frontend TS/TSX (`apps/frontend` → `apps/dashboard/frontend`) | 53,921 | **2,149** |

- Backend plus studio together dropped 7,711 → 556 (−93%), and the frontend dropped 53,921 → 2,149 (−96%).
- Frontend dependencies removed: `@json-render/*`, all `@radix-ui/*`, `mermaid`, `recharts`, `react-markdown`/`remark-gfm`, `framer-motion`, `zustand`, `zod`, `clsx`/`tailwind-merge`/`cva`, `@tanstack/react-virtual`, and vitest/testing-library/happy-dom.
- Backend dependencies are now `fastapi` and `uvicorn`; `sse-starlette` and the `uvicorn[standard]` extras are gone. This needed one `uv lock` + `uv sync --extra dashboard`. The frontend was installed once with `pnpm install --prefer-offline` from the existing store.

## 3. Live B5 `Workflow.from_intent()` v2

The architect is `gpt-6.1-terra` and the leaves are `gpt-6-luna`. Two passes were made.

**Pass 1 (agent A).** Full live runs: from_intent → build → `to_spec`/`from_spec` → run. Search was set to `mode="lexical"`, with `KNOWLEDGE_TIMEOUT_S=300` because the upstream search service was contended.

| Corpus | Synthesized topology | Architect | Round-trip | Run | Latency | Run cost µ$ | Citations bound / cited | Audit |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `legalbench-rag` (clause extraction) | `SearchScreenRead` → `VerifiedSynthesizer` | 4.1 s, 4,346 µ$ | equal | ok | 161.6 s | 206 | 16 / 2 | clean on first draft (1 LLM call) |
| `t2-ragbench` (YoY revenue, DuckDB-aware) | `HybridTabularRetrieve` → `VerifiedSynthesizer` | 8.9 s, 4,098 µ$ | equal | ok | 137.6 s | 585 | 8 + T1 / T1 | clean, 1 call; **+33.09%, correct** |
| `enterpriserag` (policy / conflict lookup) | 2×`SearchScreenRead` + 2×`HybridTabularRetrieve` → `VerifiedSynthesizer` | 9.9 s, 5,091 µ$ | equal | ok | 201.1 s | 2,605 | 32 + T1–T2 / 10 | non-verbatim quote caught → 1 surgical patch → clean (2 calls) |

**Pass 2 (orchestrator, after the Coordinator update).** This used `:18443` plus `/knowledge/tabular/*` only; no new search calls. It ran as an inline heredoc, so no file was created.

| Corpus | `catalog_digest` | `from_intent` | Cost µ$ | Cached tokens | Nodes | Archetypes | Round-trip |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `legalbench-rag` | 11 ms (55 chars, no tables) | 3.1 s | 4,390 | 0 | 11 | SearchScreenRead, DecisionBatchScorer, VerifiedSynthesizer | ✓ |
| `t2-ragbench` | 84 ms (907 chars incl. enums) | 5.7 s | 3,421 | 1,895 | 10 | HybridTabularRetrieve, KnowledgeTabular, VerifiedSynthesizer | ✓ |
| `enterpriserag` | 82 ms (1,179 chars incl. enums) | 7.4 s | 4,454 | 1,895 | 15 | SearchScreenRead + HybridTabularRetrieve, VerifiedSynthesizer | ✓ |

- `tabular_values` takes 132 ms live. For example, `t2_ragbench_financials.statement_type` has one distinct value (`other_schedule`) across all 7,293 rows. That is a real data property, the same one 08 §2.2 warns about.
- The KV prefix of `IntentArchitect` hit the cache on its 2nd and 3rd calls (1,895 tokens).
- In Pass 1, almost all run latency was Knowledge search under upstream contention (§4). Tabular and decision steps were all sub-second.
- The legal answer reported clause 14.3 as "not in evidence". That is a retrieval/screen recall gap under lexical search, not an auditor error; it is a Wave 3 target (B2 `precision_spill` / `retrieval_miss`).

## 4. Bridge latency profiling (B1) & fixes

Load average was 15–65, with sibling panes sharing the bridge.

| Route | Observed |
| --- | --- |
| `GET …/head` | p50 3 ms |
| `tabular/values`, `tabular/query` | p50 25 / 15 ms (max 70 ms) |
| `read-objects` | 3–9 ms (bridge object cache) |
| `search` lexical / dense / hybrid, limit 8 | 34–99 s, with frequent timeouts beyond 100–150 s; limit 4/16 no faster; repeated identical query not cached anywhere |
| 4 concurrent searches | 4/4 timed out at 100 s |

**Root cause: upstream, not our parameters.**
- The bridge log showed 43 successful upstream search calls against 142 "503 warming/rate-limited" responses, about 77% rejected.
- That works out to roughly 10 upstream attempts a minute shared by every client.
- The bridge retries each 503 up to 9 times with 1–6 s sleeps, has no search cache, and doesn't cancel requests the client has abandoned.
- So extra client concurrency and retries only add load.
- Bridge-side fixes, out of our ownership: cancel abandoned requests, cache pinned searches, and cap upstream concurrency in `live_bridge.py`.

**Client fixes (`operad/platform/knowledge.py`).**
- **Per-route timeouts:** search 90 s (overridable with `KNOWLEDGE_TIMEOUT_S`); read, read-objects and harness 30 s; head and tabular 15 s.
- **Hybrid/dense fallback:** a 60 s deadline, then one lexical retry on timeout/503/504, recorded as `KnowledgeHits.fallback_mode`.
- **Separate slot lanes** for search (4), reads, and head/tabular, so a slow search can't starve fast routes.
- **Cancellation-safe in-flight coalescing:** each fetch is one task that every caller awaits through `shield`.
- **Bounded process LRU (256 entries) for pinned immutable answers,** stored as JSON text so each caller gets a private copy. Cassette semantics are unchanged: every call is still recorded and replay never consults the LRU. A repeated pinned search drops from 72–100 s to $0 / about 0 ms.
- **Client caches:** `client_for` and `knowledge_client` now key on (url, api/timeout, tenant, token fingerprint), never the raw token.

## 5. Speed, memory & hygiene (B2 + review fixes)

**Speed and memory (B2)**
- **Trace prompt dedup.** On a 5,000-item `Map` with a 20 KB prefix, `WorkflowTrace` shrank from 115.05 MB to 10.63 MB (total retained 117.6 → 13.2 MB). Prompt text went from about 101 MB to about 0.4 MB of suffixes plus one 20 KB registry entry. The ~2 KB per frame that remains is frame objects and I/O dumps.
- **Per-module cache versions.** Each module has `_version`, propagated through weak parent sets, which replaces the global `param_epoch`. Writing to candidate B leaves candidate A's or a judge's cached prefix and spec untouched (tested). `Module.__deepcopy__` relinks parents correctly.
- **Framework overhead, no regressions:**

| Measure | Wave 1 | Wave 2 |
| --- | --- | --- |
| Sequential | 18 µs/node | 12.4–12.6 µs/node |
| Traced graph | 80 µs/step | 29–32 µs/step |
| Map | ~100 µs/item | 19.8–22 µs/item |

  The speedup comes from `new_frame()`, built in field order with fresh factories.

**Review fixes (all verified with regression tests)**
- Path traversal in registry publish/ingest: validated names, aliases and digests; forged digests are rejected (422).
- The dashboard cassette path is confined to `OPERAD_CASSETTE_DIR`, and its mode is limited to `replay | record_missing`.
- A cancelled run used to stay stuck as "running"; now it ends with status `cancelled` + `run_end` via `finally`.
- Cancellation leaked to coalesced Knowledge waiters; fixed by the task + shield design above.
- A child registered under two names lost its parent link and its cache went stale.
- `to_io_graph` `fired` flags: an edge counts as fired only if both source and destination ran; single-label routers get no merge edges; `loop_back` fires per item iteration.
- Atomic run writes and thread-safe run listing.
- Bounded event-log and job memory (256).
- Ingest validates the output before publishing.
- `new_frame` precedence and field order.

**Mid-wave incident.** A sub-agent briefly ran `git stash`/`git stash pop` in the shared worktree. Everything was restored and re-verified by each agent; sub-agents are now told never to stash, checkout or reset.

## 6. New symbols for orch-optim

**From `operad.agents` (`operad/agents/patterns.py`)**
- `Audit{ok: bool, errors: list[str], warnings: list[str], cited: list[str]}`.
- `DraftAuditor()`: node_kind `"transform"`, $0, input `DraftIn{draft}` → `Audit`.
  - Errors are fabricated `[C#]`/`[T#]` (via `sidecar.unknown_markers`), no citation when evidence exists, and a ≥20-character quoted span that fails `matches_quote` against every cited source.
  - Warnings are typed `conflict`s on cited bindings.
- `VerifiedSynthesizer(draft_agent, patch_agent=None, *, max_iter=2)`: a `Loop` of (writer → `DraftAuditor`) until `audit.ok`.
  - A clean first draft costs 1 LLM call.
  - A patch turn gets `PatchIn{..., draft, audit}`.
  - Running out of iterations sets `converged=False`.
  - **`Verifier` is deleted.**
- `SearchScreenRead(database, *, top_k=16)`: `KnowledgeSearch` → `DecisionBatchScorer(items=hits.receipts)` → `Fn(approve)` → `KnowledgeRead`.
- `HybridTabularRetrieve(database, *, catalog="")` → `HybridEvidence{evidence, table}`.
- `SQLPlanner` (`KnowledgeQuery` → `SQLPlan{rationale, sql}`) and `PatchIn[Out]`.

**From `operad.ir.intent`**
- `catalog_digest(databases) -> str`, which now includes enum values.
- `compile_plan(plan, tables: Mapping[str, str])`.
- `TASK_MAX = 300`.
- Knowledge-backed plans always finalize through a `VerifiedSynthesizer`.

**From `operad.platform.knowledge`**
- `KnowledgeClient.tabular_values(database_id, table, column, *, limit=10, publication_id=None) -> TabularValues{table, column, values, counts, distinct_count, total_rows, null_count, snapshot_sha256}`. This is `POST /knowledge/tabular/values` with body `{database_id, target: {table, column}, limit≤20}`.
- `KnowledgeHits.fallback_mode`.
- Constants `SEARCH_TIMEOUT_S`, `HYBRID_DEADLINE_S`, `READ_TIMEOUT_S`, `LOCAL_TIMEOUT_S`, `LRU_MAX`.

**Sidecar:** `ArtifactSidecar.markers(text)` is now a public static helper giving the canonical `[C#]`/`[T#]` grammar.

**Runtime and trace**
- `WorkflowTrace.prompt_registry: dict[str, str]`, keyed by `prompt_cache_key` and holding the static prefix.
- `WorkflowTrace.full_prompt(frame) -> str | None`.
- `TraceFrame.rendered_prompt` holds **only the user suffix** when its key is in the registry, so the **Blamer and Studio must read `trace.full_prompt(frame)`**.
- `run_context(..., slots: SlotRegistry | None = None)`, `operad.runtime.current_slots()`, and `operad.runtime.trace.new_frame()`.
- Removed: `param_epoch` and `bump_epoch`; per-module `_version` replaces them.

**Graph projection:** `operad.ir.views.to_io_graph(spec, trace=None)` is the single Studio/Blamer projection.
- Node fields: decision leaf metadata, `pinned_rules_sha256`, `trainable_params`, `loop`/`map`/`router_branches`, `trace_stats`.
- Edge kinds: `contains | data | field_map | router_branch | guard | loop_back`, each with a `fired` flag.

**Registry:** `WorkflowRegistry.publish` raises `ValueError` on unsafe names or aliases and on empty or forged `spec_digest`.

**Studio hooks:** blame, repair and fit call `operad.train` lazily as `blame(module, output, **body)`, `repair(module, output, on_event=..., **body)` and `fit(module, on_event=..., **body)`. They return 501 until orch-optim's `operad.train` lands on trunk.

## 7. Open items (Wave 3)
- **Bridge:** Cloud Compass search contention (§4) dominates end-to-end latency; it needs the bridge-side fixes, and the Coordinator said not to restart the bridge. `/knowledge/read-source` is still 502.
- **Studio:**
  - The Repair and Fit pages are wired but unexercised until `operad.train` exists.
  - The Benchmarks/Cassettes tables render generic rows; they need polish once real scorecards land.
  - There is no `GET /api/knowledge/databases`; Build takes free-typed database ids.
  - There are no per-item Map/Loop selectors or decision probability bars yet, because the contract carries no per-item decision data.
- **Branch tests:** `uv run pytest tests/` still has orch-optim legacy collection errors, all outside the engine boundary. `scripts/verify.sh` runs `tests/engine`, the dashboard tests and the frontend gates.
- **B5 quality:** the legal clause recall gap; plan variety between architect calls; and HybridTabular SQL plans should be scored against holdout answers.
