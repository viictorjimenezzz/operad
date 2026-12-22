# Wave 6 Brief — `orch-engine` (`feature/workflows-engine`)

> **Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-engine` (synced to trunk `feature/foundry-workflows-trunk`, **273/273 tests in 3.46s**).
> **Model discipline:** Delegate implementation, live multi-corpus validation, and adversarial review to `opus-5.5` and `sonnet-5.5 (medium)` sub-agents.
> **Mandates:** Zero backwards compatibility; delete all superseded code & leftovers; keep tests lean (invariants only); **never** rebuild unnecessary deps/Rust/Docker/`node_modules`; keep disk clean (`uv run --no-sync`). **NEVER** restart the shared `live_bridge`.

---

## Wave 5 Feedback (MONUMENTAL GATE 1 WIN!)
`Workflow.from_intent()` v5 just achieved **`100.0%` `verified_acc` (`1.000` vs Baseline A `0.957`, ZERO losses!) at `-47%` cost (`346 µ$` vs `653 µ$`)** on the full 24-sample `t2-ragbench` val set — **sealing Gate 1 out-of-the-box on BOTH `enterpriserag` AND `t2-ragbench`!** Plus `graphrag-medical` hit `0.943` faithfulness (`100%` grounding, `5.0s` p50), `operad` CLI (`inspect`/`replay`/`studio`) works cleanly, and Studio's Loop/Hop/Router views passed headless Chrome with 0 console errors!

Now Wave 6 closes the remaining 3 open engine breakthroughs (`orch-engine-wave5.md` §8):

---

## Wave 6 Mission (Disjoint Engine + Studio Scope)

### 1. Solve `frames` Multi-Hop (`0/6 -> >=50%+`) & `bright` Reasoning-Intensive Retrieval (`0.113 -> >=0.30+`)
1. **Upgrade `IterativeRetrieve` (`operad/agents/patterns.py`):**
   - **Deep hop reading (`KnowledgeExpand`):** Replace narrow `KnowledgeRead` inside `_Hop` with `KnowledgeExpand(per_doc=6, max_docs=3, window_chars=2400)` around approved hits so multi-hop bridge facts (dates, infoboxes, relational links) are never clipped out!
   - **Compact `16:1` `HopAuditor` Digest & Calibrated Sufficiency Rubric (`-70%` auditor cost!):**
     - Feed `HopAuditor` compact per-source summaries (`<=300` chars per approved window + extracted bridge entities/dates) instead of dumping the entire 18k evidence blob on every hop (Wave 5 `HopAuditor` burned `703 µ$/q`!).
     - Tighten `HopAuditor` rules: set `sufficient=True` immediately when all entities/dates/facts needed to answer the question appear in accumulated evidence (stop burning hops 2–3 when hop 1 already has the answer!). When `sufficient=False`, formulate a crisp entity-specific bridge query targeting the missing link (never repeat a prior query!).
   - **Direct Multi-Hop Synthesis:** Ensure multi-hop synthesizer answers directly from accumulated bridge facts using `NumericCalcTool` for calendar/age/year calculations (no unnecessary abstention hedging when bridge facts are present).
2. **`TransferableMechanism` Query Expansion for Reasoning-Intensive Retrieval (`bright`) (`operad/agents/patterns.py`, `operad/ir/intent.py`):**
   - Remember Wave 8 `bench-research` breakthrough on `bright`: surface-keyword queries pull forum question restatements (`ndcg10=0.113`), whereas abstracting the problem into **underlying theorems, algorithms, data structures, scientific laws, or transferable solution mechanisms** (`TransferableMechanism`) lifted BRIGHT dramatically!
   - Add a `reasoning: bool = False` option on `QueryPlanner` / `SearchScreenRead` (auto-selected by `IntentArchitect` for problem-solving / theorem / algorithmic / coding / scientific reasoning retrieval goals like `bright`!) that generates 2–3 **mechanism-abstracted queries** (plus 1 lexical query) and scores candidates via `s1-decision` on `transferable_mechanism` relevance (penalizing surface question lures)!
3. **Live Verification on `frames` (8 fresh samples) & `bright` (8 fresh samples):**
   - Run live paired checks using `OPERAD_KNOWLEDGE_CACHE_DIR` + `record_missing` cassettes. Target: **`frames` `judge_correct >= 50%`** (up from `0%`) at `<1,100 µ$/q`, and **`bright` `ndcg10 >= 0.25–0.40+`** (2–3× jump over `0.113`)!

### 2. Crush Cold-Bridge `p95` Tail (`85s -> <25s`) via Hedged Hybrid/Lexical Fallback (`operad/platform/knowledge.py`)
In Wave 5, `t2-ragbench` beat Baseline A on accuracy (`1.000` vs `0.957`), cost (`-47%`), and p50 (`21.6s` vs `30.3s`), missing ONLY cold-bridge p95 (`85.0s` vs `43.8s`) because `HYBRID_DEADLINE_S = 60.0s` waited a full minute on contended hybrid calls before retrying lexical!
1. **Hedged Search & Tunable Deadline (`operad/platform/knowledge.py`):**
   - Lower default `HYBRID_DEADLINE_S` from `60.0s` to **`18.0s`** (overridable via `OPERAD_HYBRID_DEADLINE_S`).
   - Add optional **hedged lexical race (`OPERAD_HEDGE_AFTER_S`, default `10.0s`)**: if a `hybrid`/`dense` search has not responded within `10.0s`, fire a concurrent `lexical` backup and return whichever succeeds first (cancelling the slower task cleanly without leaking slots, and recording `fallback_mode="lexical"` only if the hedge won!).
   - Verify with offline unit tests (cancellation safety, no slot leak, cassette purity!) AND re-measure live `t2-ragbench` cold/warm p50 & p95 (confirming **`p95 < 40s`** beating Baseline A `43.8s` on ALL 4 dimensions: accuracy, cost, p50, AND p95!!).

### 3. Studio Bundle Export/Import & Code/Docs Hygiene (`apps/dashboard/`, `operad/`)
1. **Studio ↔ CLI Bundle Interop (`apps/dashboard/operad_dashboard/app.py`, `frontend/src/pages/workflows.tsx`):**
   - Add `GET /api/workflows/{digest}/bundle` (downloads a valid `WorkflowBundle` JSON compatible with `operad inspect` / `operad replay` / `Workflow.load`) and `POST /api/workflows/import` (imports a saved `WorkflowBundle` JSON with `spec_digest` + `allow_imports` verification!).
   - Add clean Export / Import buttons in the Studio **Workflows** rail and verify with offline tests + `pnpm typecheck && pnpm lint && pnpm build` + headless Chrome (0 console errors).
2. **Engine Cleanliness Check:** Run `ruff check operad/ apps/dashboard/ tests/engine/` (if ruff is installed, else pyflakes/compile check), ensure zero dead imports or unused helpers.

---

## Strict File Ownership Boundaries (Wave 6)
- **YOU OWN:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`, `scripts/verify.sh`, `Makefile`.
- **DO NOT TOUCH:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/`.

---

## Exit Gate & Report
1. Run `uv run --no-sync pytest tests/ apps/dashboard/tests -q`, `pnpm typecheck && pnpm lint && pnpm build`, and headless Chrome verification.
2. Delete all throwaway scripts by literal path; commit cleanly on `feature/workflows-engine`.
3. Write `.conductor/foundry-workflows/reports/orch-engine-wave6.md` with exact live tables for `frames`, `bright`, and `t2-ragbench` hedged p95, plus Studio Bundle Export/Import verification.
