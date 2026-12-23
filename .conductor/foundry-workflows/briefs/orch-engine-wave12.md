# Brief — `orch-engine` Wave 12 (`ConfidenceCascade`, Foundry Mesh Nodes, Static Envelope & Straggler-Bounded Retrieval)

**Base:** trunk `feature/foundry-workflows-trunk` (Wave 11 merged — 374/374 tests green, `/workflows/v1` production contract + 11/11 live E2E green!). Fast-forward `feature/workflows-engine` from trunk before starting.

## Ownership Boundary (Strict — Zero Merge Conflicts)
- **You own:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`.
- **Do NOT touch:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/` (owned by `orch-optim`).

## Discipline & Resource Rules
- Keep code DRY, minimal LOC, first-principles, zero backwards-compatibility shims, zero legacy leftovers.
- Always use `uv run --no-sync`. Never rebuild deps, Rust, Docker, or `node_modules`.
- Never restart shared `live_bridge` (`:18443` / `:18500`).
- Clean up throwaway scripts by explicit literal file path only (never `rm -rf $VAR/...`).

---

## Track A — `ConfidenceCascade[In, Out]` Declarative Runtime Primitive (`operad/agents/patterns.py`)

Static model downshifting hits an accuracy wall on hard strata (`ConvFinQA`, multi-clause provisos, multi-hop questions). Build a first-principles, 100% JSON-IR-serializable **`ConfidenceCascade`** macro-module so both SDK users and `orch-optim`'s `fit(mode="pareto")` (Wave 5) can route easy queries through fast zero-reasoning models (`gpt-5.4-nano(none)` / `gpt-6-luna(none)`) and escalate ONLY the hard tail to frontier models (`gpt-6-luna(low)` / `gpt-6-terra`):

1. **Contract (`ConfidenceCascade(fast, frontier, *, threshold=0.8, audit_grounding=True, min_citations=0)`):**
   - Composed strictly from standard `Module` / `Guard` primitives (fully inspectable in `to_spec()` / `from_spec()` / Studio DAG / OTel / `$0` cassette replay!).
   - Runs `fast` first (`In -> Out`).
   - Evaluates a `$0` deterministic escalation check on `fast`'s output + active `ArtifactSidecar`:
     - Escalates to `frontier` if:
       1. `audit_grounding=True` and the canonical citation/quote check finds any unknown `[C#]`/`[T#]` marker or non-verbatim quote; OR
       2. `Out` exposes a numeric `confidence` field (`float`) and `out.confidence < threshold`; OR
       3. `min_citations > 0` and the number of valid `[C#]`/`[T#]` markers in `out` is `< min_citations`.
     - Otherwise returns `fast`'s output directly (zero extra LLM calls!).
   - Exposes `threshold` as a trainable `Parameter` (kind `"hyper"`, range `[0.0, 1.0]`, default `0.8`) so `wf.parameters(trainable_only=True)` discovers it and `orch-optim` can tune it automatically!
   - Emits clean trace visibility (escalation branch fired vs bypassed; `frontier` appears in `trace.unfired` when fast succeeds!).
2. **Export:** export `ConfidenceCascade` from `operad.agents` and `operad`.
3. **Offline + Live Verification:**
   - Offline invariant tests: fast-path bypasses `frontier` (`frontier` in `trace.unfired`, `$0` frontier spend), low confidence or ungrounded citation escalates cleanly, `threshold` parameter round-trips through `save()`/`load()` and `to_spec()`/`from_spec()`, `operad replay` is byte-identical.
   - **Live proof (via `:18443` / `:18500`):** run `ConfidenceCascade(fast=gpt-5.4-nano(none), frontier=gpt-6-terra)` on a clean 8–10 question `t2-ragbench` or `enterpriserag` slice vs always-`terra` teacher; report escalation rate, accuracy parity, cost cut (%), and p50/p95 latency cut (%)!

---

## Track B — Native Foundry Mesh Nodes (`operad/platform/foundry.py`) & Static Execution Envelope

Fulfill `00-VISION.md` §1 & `plans/foundry/vision/00-overview.md` §2: make `foundry/workflows` the typed, lossless compiler for the entire Foundry active-intelligence mesh (`Knowledge -> Predict -> Solve -> Office`) with pre-flight cost/structure visibility for Cortex:

1. **Lossless `KnowledgeTableRef` Wire Handle (`operad/platform/sidecar.py`):**
   - Extend `KnowledgeTableRef` with optional `source_mode: Literal["verified_tabular", "ko_projection"] = "verified_tabular"` and `snapshot_sha256: str | None = None` (keeping default values so existing specs/cassettes are 100% compatible).
2. **Typed Foundry Sibling Mesh Nodes (`operad/platform/foundry.py`, ~140–170 LOC):**
   - Build one shared thin async Foundry HTTP helper (reusing `operad.platform._http` pooled client, `outbound_headers()`, `BudgetMeter` escrow charging `x-uth-cost-microusd`, and `CassetteSession` effect recording/replay at `$0`!) powering 3 typed `Module[In, Out]` nodes:
     - **`PredictNode`** (`POST {base_url}/predict/endpoints/{endpoint_id}/predict`): accepts typed features + optional `table_ref: KnowledgeTableRef | None` (passed by reference, zero CSV prose telephone!), returns typed `PredictOut(predictions, model_version, cost_microusd)`.
     - **`SolveNode`** (`POST {base_url}/solve/snapshots/{snapshot_id}/runs`): accepts typed decision payload + optional `table_refs: list[KnowledgeTableRef]`, returns `SolveOut(status, objective, solution, run_id, cost_microusd)`.
     - **`OfficeNode`** (`POST {base_url}/office/v1/deliverables`): accepts `title`, `kind` (`"docx"|"pptx"|"xlsx"|"pdf"`), `sections`, `citations` (auto-resolved from `ArtifactSidecar` if omitted!), and `table_refs`, returns `OfficeOut(deliverable_id, download_url, citation_count, cost_microusd)`.
   - All 3 nodes use `node_kind="tool"` (or `"service"` if `NodeKind` allows — check `operad/runtime/trace.py` & `tests/optim` first; keeping `node_kind="tool"` avoids breaking `orch-optim` `NodeKind` literals!), support `fail_soft: bool = False`, serialize cleanly through `WorkflowSpec`, and have full offline `respx` + cassette replay + multi-tenant header propagation tests!
   - Export `PredictNode`, `SolveNode`, `OfficeNode` from `operad.platform` and `operad`.
3. **Static Pre-Flight Execution Envelope (`operad/ir/views.py` + `operad/cli.py` + `operad/platform/service.py`):**
   - Add `$0` static analyzer `WorkflowSpec.envelope()` (or `execution_envelope(spec) -> dict` in `operad/ir/views.py`, ~45 LOC): computes `{node_count, max_llm_calls, max_knowledge_calls, max_service_calls, max_hops, models, bound_databases, has_tools, has_images, has_loops, has_cascades, pinned_rules_digest}` deterministically from `WorkflowSpec` without executing a single LLM token!
   - Surface `envelope` in `operad inspect`, `GET /workflows/v1`, and `POST /workflows/v1/import` (updating OpenAPI schema deterministically).

---

## Track C — Straggler-Bounded Live Retrieval Latency + `per_source` Support + Lean Code Diet

1. **Straggler-Bounded Parallel Fan-Out (`operad/agents/retrieval.py`):**
   - Live Wave 11 telemetry showed single Knowledge search stragglers (`7–93 s`) dominate `SearchScreenRead` & `IterativeRetrieve` wall p95 even when sibling queries already returned strong hits in `<2s`.
   - Add opt-in `straggler_grace_s: float | None = None` on `SearchScreenRead` and `IterativeRetrieve`:
     - When `straggler_grace_s` is set and parallel fan-out queries run: once at least 1 search succeeds with `>= 1` hit, start a bounded grace timer of `straggler_grace_s` seconds; any remaining slow stragglers that don't finish within the grace window are cleanly cancelled and awaited (using structured cancellation, zero leaked tasks!), while completed hits proceed straight to RRF fusion & screening!
     - When `straggler_grace_s is None` (default), behavior is 100% unchanged; during cassette replay (`<1ms`), all recorded searches complete instantly before the grace window fires.
   - **Live benchmark (via `:18443` / `:18500`):** compare `straggler_grace_s=None` vs `straggler_grace_s=5.0` on a live 5–6 question `enterpriserag` or `frames` slice (fresh uncached knowledge dir!), reporting wall p50/p95 cut, stragglers trimmed, and retrieval recall parity!
2. **`per_source` Grouped Response Support (`operad/platform/knowledge.py`):**
   - Wave 11 proved `:18500` accepts `per_source: int` (`200`) and returns `groups: [{source, hits[...]}]`. Add compact (~15 LOC) support in `KnowledgeHits.from_wire` to flatten `groups` when `objects` is empty or when `per_source` grouped output is requested, with an offline test.
3. **Tighten `operad/platform/service.py` (First-Principles Code Diet):**
   - Wave 11 noted `service.py` grew to `353 LOC`. Trim pure boilerplate (without losing a single OpenAPI type, header, idempotency guarantee, SSE resume behavior, or error code!) aiming for `<290 LOC`, and confirm all `test_service.py` + `operad openapi` invariants remain 100% green.

---

## Exit Gate
1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train"` passes (`fastapi` still NOT imported by `import operad`).
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` passes (100% green, lean invariant tests only).
3. `ruff check --select F` on all engine/CLI/Studio files = `0` findings.
4. `operad openapi` produces deterministic OpenAPI 3.1.0 JSON with updated `envelope` fields.
5. Update `README.md`, `operad/README.md`, and `apps/dashboard/README.md` (ASD-STE100) for `ConfidenceCascade`, Foundry mesh nodes (`PredictNode`, `SolveNode`, `OfficeNode`), and static execution envelopes.
6. Clean `git status`, zero throwaway scripts left behind.
7. Write high-signal completion report to `.conductor/foundry-workflows/reports/orch-engine-wave12.md` and commit cleanly on `feature/workflows-engine`.
