# Brief — `orch-engine` Wave 21 (Close Wave 5 Engine Requests, Real Wave 5 Studio Verification, `WorkflowClient.export_otlp`, & CI Pre-Flight `operad check`)

**Base:** trunk `feature/foundry-workflows-trunk` (Engine Wave 20 + Optim Wave 5 BOTH merged cleanly — **505/505 tests green**, Engine `8,049 LOC`, `import operad` `2.3 ms` cumulative, full-stack live TCP proof 100% green!). Fast-forward `feature/workflows-engine` from trunk before starting.

## Ownership Boundary (Strict — Zero Merge Conflicts)
- **You own:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`.
- **Do NOT touch:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/` (owned by `orch-optim` Wave 6).

## Discipline & Resource Rules
- Keep Engine LOC **`<= 8,080`** (no line-packing!) and `import operad` **`<= 5 ms` cumulative** (`fastapi` and `httpx` NOT loaded by `import operad`).
- Keep code DRY, first-principles, zero backwards-compatibility shims, zero legacy leftovers.
- Always use `uv run --no-sync`. Never rebuild deps, Rust, Docker, or `node_modules`.
- Never restart shared `live_bridge` (`:18443` / `:18500`).
- Clean up throwaway scripts by explicit literal file path only (never `rm -rf $VAR/...`).

---

## Track A — Close ALL `orch-optim` Wave 5 Engine Requests & Wave 20 Open Items

1. **Public Prompt-Priming Helper (`operad/runtime/` or `operad/core/operators.py`):**
   - `orch-optim` Wave 5 (`operad/eval/evaluate.py`) currently imports `Map`'s private `_WARM` set for 1-leader cold-prompt priming.
   - Expose a clean, tiny public helper `prime_once(key: str, *, window_ms: int | None = None) -> bool` (or `PromptPrimer` / `is_warm` / `mark_warm` in `operad/runtime/context.py`, exported from `operad.runtime`) used by `Map` (keeping `Map._WARM` alias ONLY until `orch-optim` switches to the public helper so `tests/optim/test_eval.py` stays 100% green!).
2. **Consistent `BuildError` for Invalid Loop Construction (`operad/core/operators.py`):**
   - Wave 5 Gate 2 noted `Loop(max_iter=0)` raised raw `ValueError` instead of `BuildError("invalid_spec")` (unlike the other 20 Gate 2 invalid-graph cases). Raise `BuildError("invalid_spec", ...)` cleanly (check `tests/engine/` and `tests/optim/` so all tests stay green!).
3. **Structured Upstream Error Classification (`operad/utils/errors.py`):**
   - Add a compact canonical `is_external_error(exc: BaseException) -> bool` helper (checking `GatewayError`/`KnowledgeError`/`FoundryError` status `429`/`5xx`, `TimeoutError`, `httpx.TransportError`, etc.) so engine `fail_soft` nodes and `orch-optim`'s `Blamer` share one exact truth instead of duplicating regexes!
4. **Close Wave 20 Open Items #1 & #2:**
   - **#1:** Investigate why gated `SearchScreenRead(expand=True)` issued 1 Knowledge search instead of 3–5 in Wave 20's live TCP E2E (planner output vs dedupe vs bug); fix if a real bug, otherwise document clearly in the report.
   - **#2:** Add `async def export_otlp(self, run_id: str, endpoint: str | None = None, *, headers: dict[str, str] | None = None, timeout_s: float = 5.0, **who) -> bool` (~10 LOC) on `WorkflowClient` (`operad/platform/client.py`) reusing the OTLP push helper in `operad/runtime/trace.py` so SDK users can forward remote `/workflows/v1` run spans to any OTLP collector in 1 call! Add 1 lean test in `apps/dashboard/tests/test_client.py`.

---

## Track B — Real Merged Wave 5 Studio Verification (`apps/dashboard/`)

Trunk now contains ALL of `orch-optim` Wave 5's real files (`benchmarks/foundry_workflows/evidence/w5_gate1_*`, `evidence/w5_gate2_*`, `results/w5_gate3_report.json`, `results/w5_fit_quality.*`, `results/w5a_fit_quality.graphrag-medical.json`, `results/w5_baseline_c.*`, `baselines/day0_monolithic.holdout.json`)!
1. Run `scorecards.py` against the **REAL merged trunk** `benchmarks/foundry_workflows/` directory and verify:
   - **0 parse errors** across EVERY file (`baselines/`, `results/`, `evidence/`)!
   - **`w5a_` prefix** (`w5a_fit_quality.graphrag-medical.json`) parses and attaches cleanly to `graphrag-medical`!
   - **Gate 1** renders all 5 real `w5_gate1_seed_vs_a` rows cleanly!
   - **Gate 2** renders real `abstention 22/22`, `bounded_termination 10/10`, `baseline_c PASS`, and `build_rejection 20/21` (ready to flip to **PASS** the instant Wave 6's `w6_gate2_build_rejection.json` merges — verify with a synthetic `w6` test too!).
   - **Gate 3** renders real Wave 5 `n=76` (`86.1%` top-1, `18/18` pinned intact) **PASS**!
   - **Gate 5** renders real Wave 4 `t2-ragbench` (`-77.1%` cost, `-16.1%` model p95, `66/66 × 2` cross-seed replay) **PASS**!
2. Fix any parser, ranking, or frontend rendering issue surfaced on the real Wave 5 files, and verify ALL 5 Studio rails + expandable Gate 1–5 criteria tables in **headless Chrome (`0` console errors!)**.

---

## Track C — CI Pre-Flight `operad check` CLI Command & Engine Hygiene Sign-Off

1. **Add `operad check <bundle.json>` (`operad/cli.py`, ~20 LOC):**
   - Loads a workflow bundle strictly under `allow_imports()` (`Workflow.load`), runs `build()`, checks `execution_envelope(spec)` and `pinned_rules_digest()`, prints a concise JSON summary (`{ok, name, digest, nodes, pinned_rules_digest, envelope}`), and exits `0` on valid bundles or non-zero with a crisp diagnostic on invalid/cyclic/untrusted bundles — zero network, `< 100 ms`!
   - Ideal for `uthereal-src` CI gating of committed Foundry workflow bundles! Add 2 lean tests in `tests/engine/test_cli.py` (valid bundle → exit 0, cyclic/untrusted bundle → non-zero exit).
2. **Engine Hygiene Sign-Off:**
   - Verify Engine LOC **`<= 8,080`**, `import operad` **`<= 5 ms` cumulative** (`fastapi` and `httpx` NOT loaded), Python 3.12 AST portability test green, `operad openapi` deterministic OpenAPI 3.1.0, `ruff check --select F` = `0`.

---

## Exit Gate
1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train, operad.train.pareto; assert callable(operad.optim.pullback)"` passes (`fastapi` and `httpx` NOT loaded by `import operad`).
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` passes (100% green, lean invariant tests only).
3. `ruff check --select F` on all engine/CLI/Studio files = `0` findings.
4. `pnpm typecheck && pnpm lint && pnpm build` clean (if frontend touched) + headless Chrome 5 rails on REAL merged Wave 5 benchmarks + expandable Gate 1–5 tables = `0` console errors.
5. `operad openapi` deterministic OpenAPI 3.1.0 JSON clean.
6. Engine LOC `<= 8,080`.
7. Update `README.md`, `operad/README.md`, and `apps/dashboard/README.md` (ASD-STE100) for `operad check`, `WorkflowClient.export_otlp()`, `is_external_error()`, and `prime_once()`.
8. Clean `git status`, zero throwaway scripts left behind.
9. Write high-signal completion report to `.conductor/foundry-workflows/reports/orch-engine-wave21.md` and commit cleanly on `feature/workflows-engine`.
