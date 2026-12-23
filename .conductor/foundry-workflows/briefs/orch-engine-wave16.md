# Brief — `orch-engine` Wave 16 (`EvidenceDistiller` Synthesis-Omission Breakthrough, `HopAuditor` Schema Robustness, Delete Negative `check_completeness`, & Studio Live W4 Gate-5 Verification)

**Base:** trunk `feature/foundry-workflows-trunk` (Engine Wave 15 + Optim Wave 4 BOTH merged cleanly — **438/438 tests green**!). Fast-forward `feature/workflows-engine` from trunk before starting.

## Ownership Boundary (Strict — Zero Merge Conflicts)
- **You own:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`.
- **Do NOT touch:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/` (owned by `orch-optim` Wave 5).

## Discipline & Resource Rules
- Zero backwards compatibility; delete dead/negative-result features cleanly with zero leftovers.
- Always use `uv run --no-sync`. Never rebuild deps, Rust, Docker, or `node_modules`.
- Never restart shared `live_bridge` (`:18443` / `:18500`).
- Clean up throwaway scripts by explicit literal file path only (never `rm -rf $VAR/...`).

---

## Track A — Delete Negative `check_completeness` & Attack the REAL Class-(a) Synthesis Omission Bottleneck (`EvidenceDistiller`)

Wave 15 delivered an extraordinary forensic finding on the 10 hardest `enterpriserag` questions:
- Post-hoc `check_completeness` (`s1-decision` over 12 windows) measured **no lift (`0.703 → 0.682`)** at `+68%` cost.
- Meanwhile, **15 of 28 missed gold facts** were **already in the writer's own context** (median **43 windows**, 13–66 windows!) — defaults turned into targets, range endpoints, region qualifiers, secondary steps, causal links, conflicting records lost in ~50k chars of noisy context ("Lost in the Middle").

1. **Delete `check_completeness` completely (Zero-Leftovers Rule — saves ~75 Engine LOC!):**
   - Remove `check_completeness`, `completeness_criteria`, `completeness_threshold`, `DEFAULT_COMPLETENESS`, and its loop branch/tests/README mentions cleanly. (Leave zero trailing code!)
2. **Build & Prove a First-Principles Dense Context / Fact-Distillation Lever (`EvidenceDistiller` or `SearchScreenRead` dense-window compression / two-stage `ExtractSynthesize`):**
   - Design a lean, composable `Module` (`EvidenceDistiller` in `operad/agents/patterns.py` or `operad/agents/retrieval.py`, ~50–70 LOC, 100% JSON-IR-serializable!) that takes `(question, citations/windows)` and runs a fast, cheap (`gpt-6-luna(none)`) structured **question-scoped fact & constraint extractor** producing a compact list of cited atomic facts `(claim, qualifier_or_exception, citation_alias)` BEFORE `VerifiedSynthesizer` writes the final answer — OR tests a tight top-K evidence window cap (`max_windows` / dense rerank) vs `EvidenceDistiller`!
   - **CRITICAL:** Prove it LIVE on the **EXACT same 10 hardest `enterpriserag` questions** (`0384/0390/0399/0409 constrained`, `0341/0349/0360 project_related`, `0194/0195/0198 semantic`), using identical recorded retrieval (`replay_errors=True`), measuring `fact_score` (overall & per-stratum), `grounding_vetoes`, cost (µ$/q), and wall p50/p95!
   - **Rule of rigor:** ONLY keep the new primitive in the SDK if it achieves a **clear positive lift on the 10-Q class-(a) slice** (or clean pareto gain with `0` grounding vetoes)! If a candidate fails to beat `BASE`, diagnose honestly, try ONE sharper first-principles variant (e.g., dense evidence window capping + focused single-pass prompt vs two-stage extract), and NEVER ship bloat that doesn't move the needle!

---

## Track B — Schema-Robust `HopAuditor` (Closes `orch-optim` Wave 4 F6) + Engine LOC `<= 8,100`

1. **Eliminate `HopAuditor` Invalid-JSON Crashes (`operad/agents/retrieval.py` + `operad/core/agent.py`):**
   - In `orch-optim` Wave 4, `frames` lost **1–2 questions per val/holdout run** to `HopAuditor` invalid-JSON / schema errors (even after `raw_decode` for trailing text!).
   - Inspect `HopAuditor` schema and `Agent._parse` / retry path:
     - Make `HopAuditor` resilient: e.g., when structured JSON parsing fails on a response (malformed JSON, markdown fences, missing optional field, or truncated JSON), strip fences/extract first JSON object cleanly (`raw_decode` from first `{`) AND allow **1 clean schema-repair / retry** (or bounded safe fallback on `HopAuditor` so a malformed hop-auditor output never aborts an otherwise valid multi-hop retrieval run!).
     - Verify with lean offline tests covering: markdown-fenced JSON, preamble + JSON + trailing text, truncated/malformed JSON retry, and strict `OutputTruncated` handling.
2. **Hit Engine LOC `<= 8,100` Cleanly:**
   - Deleting `check_completeness` (`~75 LOC`) brings Engine to `~8,210 LOC`. Find `~110–150 LOC` of genuine, clean DRY simplification across `operad/{core,ir,runtime,platform,tools,agents,utils}/` (zero line-packing, zero feature deletion unless genuinely unused) to land cleanly at **`<= 8,100 LOC`** while keeping `import operad` at **`~30–55 ms`** and all microbenchmarks flat or faster!

---

## Track C — Live Studio Verification on REAL Merged Wave 4 Results + KV-Cache Reuse Verification

1. **Headless Chrome Verification of Studio on REAL Trunk `benchmarks/foundry_workflows/results/` (Now Containing Wave 4!):**
   - Boot Studio against the **real merged trunk** `benchmarks/foundry_workflows/` (which now contains Wave 4 `w4_*` and `w4b_*` results, including `t2-ragbench` Gate 5 PASS `-77.1%` cost / `-16.1%` model p95 / `66/66` cross-seed replay parity!).
   - Verify with `scorecards.py` + headless Chrome across all 5 rails (`0` console errors):
     - Zero parse errors across ALL real W1–W4 result files!
     - Confirm **Gate 5 badge renders PASS** on real `t2-ragbench` Wave 4 data!
     - Confirm `enterpriserag` `val60` (+17.4 pp) and `frames` (`w4b_axes_`) appear cleanly in `/benchmarks` tables & Pareto SVGs!
     - Fix any `scorecards.py` / frontend rendering glitch surfaced by real Wave 4 files.
2. **Verify Live Patch-Turn KV-Cache Reuse (Wave 15 Open Item #5):**
   - Run 1 small live check (3–4 live draft→patch runs, NOT replay-seeded!) verifying actual Azure Foundry `cached_tokens` / prefix hit rate on `VerifiedSynthesizer`'s `PatchIn` turn vs draft turn, and report exact cached token ratio & latency/cost savings.

---

## Exit Gate
1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train"` passes (`import operad` `< 60 ms`, `fastapi` NOT loaded).
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` passes (100% green, lean invariant tests only).
3. `ruff check --select F` on all engine/CLI/Studio files = `0` findings.
4. `pnpm typecheck && pnpm lint && pnpm build` clean (if frontend touched) + headless Chrome 5 rails against REAL merged Wave 4 benchmarks = `0` console errors, Gate 5 = PASS.
5. `operad openapi` deterministic OpenAPI 3.1.0 JSON clean.
6. Engine LOC `<= 8,100` (with zero line-packing).
7. Update `README.md`, `operad/README.md`, and `apps/dashboard/README.md` (ASD-STE100).
8. Clean `git status`, zero throwaway scripts left behind.
9. Write high-signal completion report to `.conductor/foundry-workflows/reports/orch-engine-wave16.md` and commit cleanly on `feature/workflows-engine`.
