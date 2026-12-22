# Wave 5 Brief — `orch-engine` (`feature/workflows-engine`)

> **Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-engine` (synced to trunk `feature/foundry-workflows-trunk`, **257/257 tests passing in 2.78s**).
> **Model discipline:** Delegate implementation, live validation, and adversarial review to `opus-5.5` and `sonnet-5.5 (medium)` sub-agents.
> **Mandates:** Zero backwards compatibility; delete all superseded code & leftovers; keep tests lean (invariants only); **never** rebuild unnecessary deps/Rust/Docker/`node_modules`; keep disk clean (`uv run --no-sync`). **NEVER** restart the shared `live_bridge`.

---

## Wave 4 Feedback (BREAKTHROUGH!)
`Workflow.from_intent()` v4 **SMASHED Gate 1 on `enterpriserag` out-of-the-box** (`+8.7 pp` accuracy, `+25.0 pp` `all_facts`, **`-49.3%` cost**, `-29%` p50, `-41%` p95, `100%` grounding — zero training!), `CassetteSession` load got **87% faster** (`53.1 -> 6.7 ms`), `PatchIn.render_last` increased shared draft↔patch KV prefix **10.6×**, and Studio's SSE optimizer diff drawer + Vision Gates 1–5 panel passed headless Chrome with 0 console errors!

Now Wave 5 delivers the **next two engine breakthroughs** to achieve Gate 1 out-of-the-box wins on `t2-ragbench` AND unlock real multi-hop `frames` + `graphrag-medical` + `bright`!

---

## Wave 5 Mission (Disjoint Engine + Studio Scope)

### 1. Bounded Multi-Hop Iterative Retrieval Archetype (`IterativeRetrieve`) for `frames` & Multi-Hop Reasoning (`operad/agents/patterns.py`, `operad/ir/intent.py`)
In Wave 4, `frames` scored `0/4` solely because a fixed 2-hop chain never filled missing bridge entities (`all_support_r10 = 0`). Build a clean, composable **bounded `Loop`** macro-archetype:
1. **`IterativeRetrieve(database, *, max_hops=3, top_k=10, per_hop_keep=4)` (`composite_kind="pattern"`):**
   - Built purely from `Loop(body=..., until=lambda s: s.sufficient, max_iter=max_hops)`!
   - Each hop:
     - `KnowledgeSearch` (or `HybridTabularRetrieve` on hop 0 if tabular panel exists) using `state.next_query` -> `DecisionBatchScorer(s1-decision)` -> `KnowledgeRead` (merges new distinct verified `[C#]` windows into `state.evidence`, deduplicating by handle so nothing is re-read!).
     - Compact `HopAuditor` (`gpt-6-luna`, `reasoning_effort="low"`) inspects `(question, accumulated_evidence_summary)` and outputs `{sufficient: bool, missing_bridge: str, next_query: str}` — stopping early (`sufficient=True` -> 1 hop!) when all bridge facts are present, or formulating the exact next bridge-entity query on hops 2–3!
   - Exposes trainable `next_query` / `HopAuditor` rules + `max_hops` / `top_k` cleanly for `wf.fit()`, and serializes cleanly via `to_spec()` / `from_spec()` / `save()` / `load()` with identical `spec_digest`!
2. **Lift `IterativeRetrieve` into `IntentArchitect` (`operad/ir/intent.py`):**
   - Auto-select `IterativeRetrieve` whenever the intent describes multi-hop / chained-fact / bridge-entity / cross-article reasoning (like `frames`!), wired into `VerifiedSynthesizer(calculate)`.
   - Verify live on `frames` (fresh 8-sample slice using `OPERAD_KNOWLEDGE_CACHE_DIR` + `record_missing` cassette): flip `frames` from Wave 4's `0%` (`all_support_r10 = 0`) to a strong live pass (`>=50%+` `judge_correct`, `100%` marker grounding)!

### 2. `s1-decision` / Fallback-Gated Tabular Routing for `t2-ragbench` (`from_intent()` v5 Gate 1 Win!)
In Wave 4, `t2-ragbench` ran `2.9×` faster (`p50 8.9s vs 25.9s`, `p95 10.8s vs 43.8s`) but `SQLPlanner` still burned `42%` of total workflow cost (`757 µ$` vs Baseline A `645 µ$`) with 50% zero-row queries, and lost 1 sample (`084`) to the `%` unit bug already fixed in `8a88fe1`!
1. **Smart Gated `HybridTabularRetrieve` (`operad/agents/patterns.py`, `operad/ir/intent.py`):**
   - Add a `tabular_mode: Literal["always", "routed", "fallback"]` option (default `"routed"` in `from_intent` when a corpus has tabular panels alongside rich text!).
   - In `"routed"` mode, a cheap **`$0.042/1M` `DecisionAgent` (`s1-decision`, `~0.35s`)** checks `(question, table_schema_summary)` and routes to `Parallel(text, SQL)` ONLY when the question asks for cross-entity aggregation / filtering / ranking / schema lookup — while single-document lookup/calculation questions take the fast text-only branch (`0` wasted `SQLPlanner` LLM calls -> **`-40%` cost cut immediately!!**).
   - Also keep `"fallback"` mode (run `SQLPlanner` only if text search returns empty / low-confidence `s1-decision` scores) available as a clean `Guard` pattern!
2. **Live Confirmation Run on `t2-ragbench` + `graphrag-medical` + `bright`:**
   - Re-verify `Workflow.from_intent()` v5 on `t2-ragbench` (all paired `val` IDs or fresh slice, with `8a88fe1` unit fix + `"routed"` tabular): **beat Baseline A on `verified_acc`, cost (`<550 µ$` vs `645 µ$`), AND p50/p95 (`<10s` vs `25.9s / 43.8s`)** — sealing Gate 1 across BOTH `enterpriserag` AND `t2-ragbench` out-of-the-box!
   - Also verify `Workflow.from_intent()` v5 on `graphrag-medical` (6 samples, mapping live source doc IDs cleanly in the verification script so faithfulness/doc-recall score properly!) and `bright` (6 samples, testing reasoning-intensive retrieval!).

### 3. Lean SDK CLI (`operad/cli.py`, `pyproject.toml`) & Documentation / Code Hygiene
1. **Minimal Zero-Bloat CLI (`operad/cli.py`, `<=120 LOC`, zero new deps — stdlib `argparse` only):**
   - `operad inspect <bundle.json>` — prints `wf.summary()` + `spec_digest` + `pinned_rules` hash + Mermaid option (`--mermaid`).
   - `operad replay <bundle.json> <cassette.jsonl> --input '{...}'` — deterministic `$0` replay via `Workflow.load` + `cassette_context(..., "replay")`.
   - `operad studio [--port 8420] [--data-dir ...]` — launches unified Studio cleanly.
   - Register `[project.scripts] operad = "operad.cli:main"` in `pyproject.toml`.
2. **Studio Polish (`apps/dashboard/`):**
   - Ensure `IterativeRetrieve` (`Loop` with `is_back_edge`) renders crisply in the Studio Graph & Run inspector with per-hop iteration filtering and hop-auditor status badges!
   - Ensure `DecisionAgent` routing decisions (`tabular_mode="routed"`) display their calibrated probability bar & fired/unfired branch highlighting cleanly!
   - Verify `pnpm typecheck && pnpm lint && pnpm build` + headless Chrome with 0 console errors.

---

## Strict File Ownership Boundaries (Wave 5)
- **YOU OWN:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`, `scripts/verify.sh`, `Makefile`.
- **DO NOT TOUCH:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/`.

---

## Exit Gate & Report
1. Run `uv run --no-sync pytest tests/ apps/dashboard/tests -q`, `pnpm typecheck && pnpm lint && pnpm build`, and headless Chrome verification.
2. Verify `uv run --no-sync operad inspect ...` and `uv run --no-sync python -c "import operad"`.
3. Delete all throwaway scripts by literal path; commit cleanly on `feature/workflows-engine`.
4. Write `.conductor/foundry-workflows/reports/orch-engine-wave5.md` with exact live paired tables across `t2-ragbench`, `frames`, `graphrag-medical`, and `bright`, CLI verification, and Studio check.
