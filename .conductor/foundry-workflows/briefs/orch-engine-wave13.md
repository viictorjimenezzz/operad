# Brief — `orch-engine` Wave 13 (Calibrated `s1-decision` `ConfidenceCascade`, `from_intent()` v6 + Studio `w4_*`/Envelope UI, & Engine Code Diet)

**Base:** trunk `feature/foundry-workflows-trunk` (Wave 12 merged — 403/403 tests green!). Fast-forward `feature/workflows-engine` from trunk before starting.

## Ownership Boundary (Strict — Zero Merge Conflicts)
- **You own:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`.
- **Do NOT touch:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/` (owned by `orch-optim`).

## Discipline & Resource Rules
- Keep code DRY, minimal LOC, first-principles, zero backwards-compatibility shims, zero legacy leftovers.
- Always use `uv run --no-sync`. Never rebuild deps, Rust, Docker, or `node_modules`.
- Never restart shared `live_bridge` (`:18443` / `:18500`).
- Clean up throwaway scripts by explicit literal file path only (never `rm -rf $VAR/...`).

---

## Track A — Calibrated `s1-decision` Gate for `ConfidenceCascade` (`operad/agents/patterns.py`)

Wave 12 proved two critical empirical facts on `:18443`:
1. Self-reported LLM confidence is uncalibrated (`gpt-6-luna(none)` reports `0.98–1.0` even on wrong answers).
2. `gpt-6-luna(none)` (`20 µ$`) → `gpt-6.1-terra(low)` (`189 µ$`) is a genuine `9.5×` cost gap (`-81.3%` cost), whereas `gpt-5.4-nano` (`66 µ$`) is pricier than `gpt-6-luna` and `gpt-6-terra` is aliased to luna pricing.

Build the calibrated cascade breakthrough:
1. **Rename hyper param `"threshold"` → `"confidence_threshold"`** (zero-BC; update `tests/engine/` & docs) so `operad/train/pareto.py` discovers and sweeps it natively!
2. **Add optional `verify_criteria: tuple[str, ...] = ()` and `require_citation_when_evidence: bool = False` on `ConfidenceCascade`:**
   - When `verify_criteria` is non-empty, insert a single **1-call `s1-decision` verifier step (`verify`)** right after `fast` (via `GatewaysAI.decide` / `DecisionBatchScorer`, recording a real `decision` frame in `WorkflowTrace` so `pareto.py` can sweep `confidence_threshold` offline at `$0`!).
   - The verifier evaluates the `verify_criteria` against the question/input + `fast`'s output + the cited receipts from `ArtifactSidecar` (`sidecar.resolve_markers` / `sidecar.window`), producing calibrated probability `min(scores.values())` in `[0.0, 1.0]`.
   - `escalate` fires to `frontier` if: grounding fails (`audit_grounding=True`) OR (`require_citation_when_evidence=True` and sidecar has citations/tables while output cites 0) OR `cited < min_citations` OR (`verify_criteria` set and `p_verified < confidence_threshold`) OR (no `verify_criteria` and `Out.confidence < confidence_threshold`).
   - Remains 100% deterministic JSON `WorkflowSpec` IR (`save`/`load`/`to_spec`/`from_spec`/`operad replay` byte-identical at `$0`).
3. **Live Calibration Proof (via `:18443` / `:18500`):**
   - Run a **12–16 question mixed hard slice** (e.g. `t2-ragbench` ConvFinQA/FinQA + `enterpriserag` multi-part/constrained questions where `gpt-6-luna(none)` actually makes mistakes) comparing:
     - Always `gpt-6.1-terra(low)` (frontier teacher)
     - Always `gpt-6-luna(none)` (fast student)
     - `ConfidenceCascade(fast=gpt-6-luna(none), frontier=gpt-6.1-terra(low), verify_criteria=(...), confidence_threshold=0.75)`
   - Report:
     1. **Error-detection precision & recall** of the `s1-decision` gate vs self-reported confidence!
     2. **Escalation rate, accuracy, cost delta (%), and p50/p95 latency** across all 3 arms!
     3. **Offline `$0` threshold sweep** over the recorded `s1-decision` scores (`0.50, 0.65, 0.75, 0.85, 0.95`) showing the exact accuracy–cost Pareto curve!

---

## Track B — `from_intent()` v6 + Budget First-Call Safety + Studio `w4_*` & Envelope UI

1. **`Workflow.from_intent()` v6 (`operad/ir/intent.py`):**
   - Support optional `straggler_grace_s: float | None = None` passthrough in `from_intent()` / `compile_plan()` so latency-sensitive multi-query intents compile straggler-bounded retrieval cleanly.
   - Surface static `execution_envelope(wf.to_spec())` cleanly (e.g. `wf.envelope()` method on `Module`, ~3 lines calling `execution_envelope(self.to_spec())`!).
2. **BudgetMeter First-Call Reservation (`operad/runtime/context.py`):**
   - Fix Wave 12 Open Item #4: give `"predict"`, `"solve"`, `"office"` conservative nonzero initial reservation defaults (like `"llm"` / `"knowledge"`) so the very first call of a Foundry mesh node fails closed cleanly against a tight `max_cost_microusd` cap. Add 1 lean invariant test.
3. **Studio `w4_*` Scorecards Readiness & Envelope Badges (`apps/dashboard/`):**
   - Verify `apps/dashboard/operad_dashboard/scorecards.py` cleanly parses Wave 4 filenames & payloads (`w4_holdout_gate5.<suite>.json`, `w4_pareto_fit.<suite>.json`, `w4_replay_parity.*.json`, `val60` splits) so Gate 5 immediately reads **PASS** when `orch-optim` Wave 4 merges (add 1 lean test with a real-shaped `w4_holdout_gate5` fixture passing cost + CI + model p95 + cross-seed replay parity!).
   - Surface compact static `envelope` chips (`max_llm`, `max_know`, `models`, `cascades` / `loops`) on the Studio Workflows rail (`apps/dashboard/frontend/src/`), verified with `pnpm typecheck && pnpm lint && pnpm build` + headless Chrome (0 console errors)!

---

## Track C — First-Principles Engine Code Diet & Microbench Verification

Engine LOC rose from `7,203 → 8,277` across Waves 11–12. Keep the engine razor-sharp:
1. Deduplicate shared transport/header/error logic across `operad/platform/{_http,gateways,knowledge,foundry,service}.py` and graph walk logic across `operad/ir/views.py` & `operad/core/build.py` (target: **net LOC flat or negative** across Wave 13 even with Track A + B!).
2. Verify hot-path microbenchmarks remain lightning fast (`import operad`, `Sequential(20)`, traced `Workflow(20)`, `Map(5000)`, `CassetteSession` 5k load, `to_otel_spans`, `execution_envelope` on 104 nodes) and report numbers in your Wave 13 report.

---

## Exit Gate
1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train"` passes (`fastapi` NOT loaded by `import operad`).
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` passes (100% green, lean invariant tests only).
3. `ruff check --select F` on all engine/CLI/Studio files = `0` findings.
4. `pnpm typecheck && pnpm lint && pnpm build` clean + headless Chrome 5 rails = `0` console errors.
5. `operad openapi` deterministic OpenAPI 3.1.0 JSON clean.
6. Update `README.md`, `operad/README.md`, and `apps/dashboard/README.md` (ASD-STE100) for `confidence_threshold`, `verify_criteria` calibrated cascades, and `Module.envelope()`.
7. Clean `git status`, zero throwaway scripts left behind.
8. Write high-signal completion report to `.conductor/foundry-workflows/reports/orch-engine-wave13.md` and commit cleanly on `feature/workflows-engine`.
