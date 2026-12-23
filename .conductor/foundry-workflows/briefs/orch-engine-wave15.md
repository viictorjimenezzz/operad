# Brief — `orch-engine` Wave 15 (Facet-Completeness `VerifiedSynthesizer` Breakthrough, F4 Cassette Error-Parity Mode, Over-Fetched `per_source` Live Check, & `ApprovalGate` Stress + CDP Sign-off)

**Base:** trunk `feature/foundry-workflows-trunk` (Wave 14 merged — 424/424 tests green, `import operad` ~30–53 ms, `ApprovalGate` live E2E 11/11 with `6.2 ms` `$0` prefix replay!). Fast-forward `feature/workflows-engine` from trunk before starting.

## Ownership Boundary (Strict — Zero Merge Conflicts)
- **You own:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`.
- **Do NOT touch:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/` (owned by `orch-optim`).

## Discipline & Resource Rules
- Keep code DRY, minimal LOC, first-principles, zero backwards-compatibility shims, zero legacy leftovers.
- Always use `uv run --no-sync`. Never rebuild deps, Rust, Docker, or `node_modules`.
- Never restart shared `live_bridge` (`:18443` / `:18500`).
- Clean up throwaway scripts by explicit literal file path only (never `rm -rf $VAR/...`).

---

## Track A — Synthesis Fact-Coverage Breakthrough (`VerifiedSynthesizer` Completeness Audit)

Wave 14 delivered a crystal-clear empirical diagnosis on the 10 hardest `enterpriserag` questions (`4 constrained + 3 project_related + 3 semantic`):
- `retrieved_recall` was **1.00 across all 30/30 runs** and `cited_recall` was **0.82–0.87**,
- YET `fact_score` stalled at **0.564** because `DraftAuditor` checks **precision only** (valid `[C#]` + verbatim quotes) and fast-finalizes partial answers that omit sub-questions, exceptions, conditions, or thresholds sitting right inside the retrieved evidence!

Build and prove a surgical, low-cost completeness audit inside `VerifiedSynthesizer`:
1. **Opt-in `check_completeness: bool = False` (and optional `completeness_criteria: tuple[str, ...]`) on `VerifiedSynthesizer` (`operad/agents/patterns.py`):**
   - Default `False` (leaves default spec digests and fast-path `$0` behavior unchanged).
   - When `check_completeness=True`:
     - After `DraftAuditor` runs, run a single **1-call `s1-decision` completeness check** (~`3–5 µ$`, `<200 ms`, recorded as a normal `decision` frame in `WorkflowTrace` so `operad.train.pareto` can calibrate its threshold!) scoring universal coverage criteria against `(question, draft_answer, unused/cited evidence receipts)`:
       1. Does the draft answer every sub-question, entity, and constraint asked in the question?
       2. Does the draft include all relevant exceptions, conditions, dates, or numeric thresholds present in the evidence?
       3. Does the draft avoid unnecessary abstention when relevant evidence is present?
     - If any criterion scores below `completeness_threshold` (default `0.75`, exposed as a trainable `Parameter`!), append concise, specific missing-coverage issues into `DraftAudit.issues` so the existing shared-prefix `PatchIn` (`10.6×` KV-cache hit!) runs ONE targeted completion patch instead of fast-finalizing an incomplete draft!
     - Make sure the patch input still preserves the `10.6×` shared KV-cache prefix with the draft turn!
2. **Live Paired Proof (via `:18443` / `:18500`):**
   - Run an **identical-retrieval paired comparison** on the **EXACT same 10 hardest `enterpriserag` questions** from Wave 14 (`4 constrained + 3 project_related + 3 semantic`), recording retrieval ONCE so 100% of the measured delta is pure synthesis (`VerifiedSynthesizer(check_completeness=False)` vs `VerifiedSynthesizer(check_completeness=True)`):
   - Report: `fact_score` (overall & per-stratum), `cited_recall`, `grounding_vetoes`, patch fire rate (`%/10`), total cost delta (µ$/q), and wall p50/p95!
   - Also test if a lightweight **coverage checklist prompt / structured claim-list patch** or tuning `completeness_threshold` (`0.70` vs `0.85` offline/live) gives an even bigger lift! Be brutally honest — if `s1-decision` completeness audit doesn't lift `fact_score` meaningfully, diagnose WHY from the actual missed facts on those 10 questions and test ONE first-principles improvement!

---

## Track B — Close Wave 4/14 Cross-Seam Engine Items + Over-Fetched `per_source` Re-Measure

1. **Close `orch-optim` Wave 4 Finding F4 (`operad/runtime/effects.py` + `operad/utils/cassette.py`):**
   - In `orch-optim` Wave 4, `record_missing` retried recorded `__error__` envelopes and overwrote the earlier cassette line, breaking cross-seed parity on runs with transient errors (`56/60` instead of `60/60`).
   - Add an explicit `replay_errors: bool = False` option on `CassetteSession` (or `record_errors_once=True` mode — choose the cleanest 1-flag API!):
     - When `replay_errors=True` under `record_missing`, a recorded `"__error__"` envelope replays deterministically instead of re-calling upstream and overwriting the cassette; when `False` (default), `record_missing` continues retrying transient errors as before.
   - Add lean offline invariant tests covering both `replay_errors=False` (retries & updates) and `replay_errors=True` (deterministic error replay, `$0`, zero upstream calls, byte-identical parity).
2. **Re-Measure `frames` `per_source=2` with Wave 14's Over-Fetch Fix (`min(3*top_k, 100)`):**
   - Wave 14 §2 noted that its live `frames` `per_source=2` run happened BEFORE the over-fetch fix (`1c54819`). Run a clean paired ABBA comparison on the same 10 `frames` questions (`BASE` vs `per_source=2` alone, WITHOUT `dual_search`'s +48% calls!) so we know definitively whether over-fetched `per_source=2` lifts multi-hop recall or should remain opt-in.
3. **Probe `:18500` for `DescribeKnowledgeRead` / Corpus Metadata Endpoint (report-only unless clean 200):**
   - Run 1 quick read-only probe against `:18500` to verify whether `/compass/describe` or equivalent exists on the live bridge; wire into `from_intent()` Stage 0 ONLY if it returns a clean, structured 200.

---

## Track C — `ApprovalGate` Multi-Tenant Stress + Final Studio CDP Sign-off + Unused Pattern Audit

1. **20-Way Concurrent Multi-Tenant `ApprovalGate` Pause/Resume/Reject Stress Test (`uvicorn` + offline fakes):**
   - Stress `POST /workflows/v1/{digest}/invoke` + `POST /workflows/v1/runs/{id}/resume` + `GET /workflows/v1/runs/{id}/events/stream` across 3 tenants, mixed approvals/rejections/overrides/bad-overrides/idempotency retries:
     - Verify `0` cross-tenant or cross-caller-scope leaks, `0` leaked SSE/background tasks, `0` non-2xx unexpected errors, `0` prefix re-executions on resume, and exact `X-Uth-Cost-Microusd` (live) vs `replayed_cost_microusd` accounting!
   - Delete throwaway stress script by literal path after verification.
2. **Final Headless Chrome CDP Verification of Studio Approve/Reject UI (`1c54819` + `d50ad66`):**
   - Re-run headless Chrome CDP on the finalized code across all 5 rails AND click real **Approve** (`→ ok`) and **Reject** (`→ rejected`) buttons on paused runs (verifying tenant header, `Idempotency-Key`, collapsible payload view, and `0` console errors!).
3. **Zero-BC Dead-Feature Audit (`operad/agents/patterns.py` + `operad/platform/knowledge.py`):**
   - Grep the entire repo (`operad/`, `apps/`, `benchmarks/`, `tests/`) for `Debate`, `BestOfN`, `SelfRefine`, and `KnowledgeClient.read_source`:
     - Any symbol that has **zero** callers outside its own unit test AND is not part of `00-VISION.md` or `from_intent()` (e.g., `Debate` if unused!) — **delete it cleanly** (code, exports, tests, README mentions) per our zero-BC / zero-leftovers guideline, bringing Engine LOC cleanly under **`8,100 LOC`**!
     - Keep `VerifiedSynthesizer`, `DraftAuditor`, `ConfidenceCascade`, `ApprovalGate`, `ReAct`, `DecisionBatchScorer`, `SearchScreenRead`, `HybridTabularRetrieve`, `IterativeRetrieve`, `TransferableMechanism`, and any pattern actively used by `benchmarks/` or `apps/uthereal/`.

---

## Exit Gate
1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train"` passes (`import operad` still `< 80 ms`, `fastapi` NOT loaded).
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` passes (100% green, lean invariant tests only).
3. `ruff check --select F` on all engine/CLI/Studio files = `0` findings.
4. `pnpm typecheck && pnpm lint && pnpm build` clean + headless Chrome 5 rails + Approve/Reject CDP = `0` console errors.
5. `operad openapi` deterministic OpenAPI 3.1.0 JSON clean.
6. Update `README.md`, `operad/README.md`, and `apps/dashboard/README.md` (ASD-STE100) for `check_completeness`, `replay_errors`, and any pruned symbols.
7. Clean `git status`, zero throwaway scripts left behind.
8. Write high-signal completion report to `.conductor/foundry-workflows/reports/orch-engine-wave15.md` and commit cleanly on `feature/workflows-engine`.
