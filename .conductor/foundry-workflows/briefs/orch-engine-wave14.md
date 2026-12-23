# Brief — `orch-engine` Wave 14 (Retrieval Recall Breakthroughs, Deterministic `ApprovalGate` Pause/Resume, & `<120ms` Startup + Zero-BC Diet)

**Base:** trunk `feature/foundry-workflows-trunk` (Wave 13 merged — 411/411 tests green!). Fast-forward `feature/workflows-engine` from trunk before starting.

## Ownership Boundary (Strict — Zero Merge Conflicts)
- **You own:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`.
- **Do NOT touch:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/` (owned by `orch-optim`).

## Discipline & Resource Rules
- Zero backwards compatibility: you are explicitly authorized to simplify spec/node constructors and lazy imports freely to hit our speed and LOC targets (just keep all repo tests green and update engine docs!).
- Keep code DRY, minimal LOC, first-principles, zero legacy leftovers.
- Always use `uv run --no-sync`. Never rebuild deps, Rust, Docker, or `node_modules`.
- Never restart shared `live_bridge` (`:18443` / `:18500`).
- Clean up throwaway scripts by explicit literal file path only (never `rm -rf $VAR/...`).

---

## Track A — Retrieval Recall Breakthroughs (`operad/agents/retrieval.py`)

Wave 13 proved that on RAG workflows our synthesis (`gpt-6-luna(none)` + `ArtifactSidecar` + `NumericCalcTool`) already beats `gpt-6.1-terra(low)` at `-87.5%` cost — the remaining errors are **retrieval misses**! Attack retrieval recall directly on our two hardest corpora (`frames` multi-hop & `enterpriserag` hard strata):

1. **Multi-View Hop Search (`hybrid` + `lexical` RRF) + Source Diversity (`per_source`) in `IterativeRetrieve`:**
   - Currently each hop in `IterativeRetrieve` runs only a single `hybrid` search, missing exact proper-noun / date / title bridges on `frames` and letting one long Wikipedia article dominate `top_k`.
   - Add opt-in `dual_search: bool = False` (or `modes=("hybrid", "lexical")` with `$0` RRF fusion via `rrf_fuse`) and `per_source: int | None = None` on `IterativeRetrieve` (and `per_source: int | None = None` on `SearchScreenRead`).
   - Run a **live paired comparison (via `:18443` / `:18500`)** on **8–10 hard `frames` multi-hop questions** (comparing single-hybrid baseline vs dual `hybrid+lexical` RRF + `per_source=2`, isolated caches, deterministic IDs): report `gold_recall_r10`, `all_support_r10`, `cited_recall`, `judge_correct`, cost, and wall p50/p95!
2. **Screen Zero-Drop / Min-Evidence Safety Floor (`SearchScreenRead`):**
   - On `enterpriserag` `constrained` / `project_related` / `semantic` questions, `s1-decision` `screen` can drop a subtle proviso chunk or leave too few surviving hits when retrieval returned rich candidates.
   - Add `min_keep: int = 3` (or `min_keep: int = 0` default if safer — test empirically!) fallback inside `_ApproveDocuments` so whenever retrieval returned hits but `screen` approves fewer than `min_keep`, the highest-scoring screened candidates backfill up to `min_keep` (preserving calibrated order, never returning empty evidence when candidates exist!).
   - Verify offline AND measure live on the **8–10 hardest `enterpriserag` `constrained`/`project_related`/`semantic` questions** whether `min_keep` + `per_source` lifts `retrieved_recall` / `cited_recall` / `fact_score` without hurting cost!

---

## Track B — First-Class Deterministic `ApprovalGate` (Pause / Resume Checkpoint)

Directly fulfills `00-VISION.md` §1 & Cortex `interaction.opened` / `turn.paused` parity (`plans/foundry/`): enterprise workflows (`Knowledge → Predict → Solve → ApprovalGate → Office`) must be able to pause cleanly for human approval and resume from the exact checkpoint with **`$0` re-execution of prior paid steps** and full `ArtifactSidecar` preservation!

1. **Core Primitive (`operad/core/` + `operad/agents/patterns.py`):**
   - Add a clean, minimal **`ApprovalGate[In]`** module (pass-through `In -> In`, serialized in `WorkflowSpec` like any `Module`, flagged `has_checkpoints: true` in `execution_envelope(spec)`):
     - During normal execution, if no decision for its `node_path` exists in `run_context.approvals`, it raises a typed `WorkflowPaused(checkpoint_id, node_path, payload, prompt)` signal cleanly captured by `Module.__call__` / `Module.stream` / `service.py`!
     - If `approvals[node_path]` is `{"approved": True, ...}` (optionally carrying a `comment` or `override`), it passes `In` through (or applies the typed override if valid) and continues executing ONLY the downstream nodes!
     - If `approvals[node_path]` is `{"approved": False, ...}`, it fails closed with a typed `ApprovalRejected` error (never calling downstream `OfficeNode`/`SolveNode`!).
   - **Zero re-execution of completed prefix on resume:** resume replays the run's persisted `CassetteSession` (from the paused run's saved cassette JSONL!) + restored `approvals` map — so every already-completed LLM / Knowledge / Predict / Solve step replays in **`<2 ms` at `$0` live spend** while rebuilding the exact `ArtifactSidecar` bindings (`[C#]`, `[T#]`) deterministically, and ONLY the post-approval nodes execute live!!
   - Think how clean, DRY, and zero-magic that architecture is: **cassette-backed deterministic checkpoint resume** gives 100% lossless `ArtifactSidecar` + `WorkflowTrace` + `BudgetMeter` continuity in ~80 LOC instead of brittle pickle/coroutine serialization!!
2. **Foundry `/workflows/v1` + Studio Integration (`operad/platform/service.py`, `apps/dashboard/`):**
   - Update `POST /workflows/v1/{digest}/invoke`: when a workflow hits `ApprovalGate`, persist the paused run (`status: "paused"`, `checkpoint: {node_path, prompt, payload, citations, tables}`, plus its cassette) and return `200` (or `202` on async) with `status: "paused"`, emitting `run_paused` on `/workflows/v1/runs/{run_id}/events/stream`!
   - Add **`POST /workflows/v1/runs/{run_id}/resume`** (`operation_id="workflows_runs_resume"`, honors `Idempotency-Key`, `X-Uthereal-Tenant`, body `{approved: bool, comment?: str}`): resumes the paused run using its saved cassette (`$0` prefix replay!) + approval decision, persists the completed (or rejected) run, emits `run_resumed` + downstream events + `run_end` on SSE, and returns `{run_id, digest, status, output, citations, tables, cost_microusd, replayed_cost_microusd, duration_ms}` + `X-Uth-Cost-Microusd`!
   - Surface paused runs on Studio's Runs rail (`apps/dashboard/frontend/src/`) with compact **Approve / Reject** action buttons calling `/workflows/v1/runs/{run_id}/resume` (verified in headless Chrome with `0` console errors!).
   - Update `operad openapi` (deterministic OpenAPI 3.1.0 with `workflows_runs_resume` and `paused` status).
3. **Live + Offline E2E Proof:**
   - Offline tests: pause → inspect paused state → resume(approved=True) hits `$0` prefix replay (verify prefix LLM/Knowledge call count = 0 on resume!) and runs downstream node live with intact `[C#]`/`[T#]` sidecar bindings; resume(approved=False) aborts downstream cleanly; idempotent double-resume returns cached response (`409` on conflicting decision).
   - **Live E2E proof (via `:18443` / `:18500` + `uvicorn`):** run a real 2-stage workflow (`SearchScreenRead` → `ApprovalGate` → `VerifiedSynthesizer`) over `/workflows/v1/{digest}/invoke` → verify `status="paused"` with bound citations → `POST /workflows/v1/runs/{run_id}/resume` (`approved=True`) → verify `$0` retrieval replay (`replayed_cost_microusd > 0`, 0 Knowledge calls on resume!) and grounded live synthesis output!

---

## Track C — `<120 ms` `import operad` Startup & Zero-BC Engine Code Diet

1. **Profile and slash `import operad` from `~195 ms` to `< 120 ms`:**
   - Run `uv run --no-sync python -X importtime -c "import operad"` to pinpoint top import-time offenders (likely eager imports of `httpx`, `operad.platform.*`, `operad.ir.intent`, `operad.agents.*`, or heavy Pydantic models at package init).
   - Use clean PEP 562 module `__getattr__` lazy re-exports in `operad/__init__.py` (preserving exact public API and `dir(operad)`!) so `import operad` drops below **`120 ms`** (or report exact floor from Python + `pydantic` baseline!).
2. **Zero-BC Engine Code Diet (Target: net Engine LOC `<= 8,100` even WITH Tracks A + B!):**
   - You have explicit authorization to simplify internal `_from_spec` boilerplate (shared spec factory/registry helper) and merge redundant internal classes where clean and DRY! Keep all 400+ tests green and zero legacy shims.

---

## Exit Gate
1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train"` passes (`fastapi` NOT imported by `import operad`).
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` passes (100% green, lean invariant tests only).
3. `ruff check --select F` on all engine/CLI/Studio files = `0` findings.
4. `pnpm typecheck && pnpm lint && pnpm build` clean + headless Chrome 5 rails = `0` console errors (including Approve/Reject UI check on a paused run!).
5. `operad openapi` deterministic OpenAPI 3.1.0 JSON clean (`workflows_runs_resume` included).
6. Update `README.md`, `operad/README.md`, and `apps/dashboard/README.md` (ASD-STE100) for `ApprovalGate`, `/workflows/v1/runs/{id}/resume`, `dual_search`, `per_source`, and `min_keep`.
7. Clean `git status`, zero throwaway scripts left behind.
8. Write high-signal completion report to `.conductor/foundry-workflows/reports/orch-engine-wave14.md` and commit cleanly on `feature/workflows-engine`.
