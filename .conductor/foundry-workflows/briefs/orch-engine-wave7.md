# Wave 7 Brief — `orch-engine` (`feature/workflows-engine`)

> **Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-engine` (synced to trunk `feature/foundry-workflows-trunk` including merged Wave 6 — **320/320 repo tests green**, `BRIGHT` `ndcg10 0.553` (5× jump!), `frames` `0.40`, Studio Bundle Export/Import verified!).
> **Model discipline:** Delegate coding, live verification, and adversarial review to `opus-5.5` and `sonnet-5.5 (medium)` sub-agents.
> **Mandates:** Zero backwards compatibility; delete all superseded code & leftovers; keep tests lean (invariants only); **never** rebuild unnecessary deps/Rust/Docker/`node_modules`; keep disk clean (`uv run --no-sync`). **NEVER** restart the shared `live_bridge`.

---

## Wave 6 Feedback (MASSIVE BRIGHT BREAKTHROUGH!)
Wave 6 merged cleanly onto trunk with **0 conflicts** and **320/320 repo tests passing**: `TransferableMechanism` sent `bright` `ndcg10` sky-high from **`0.113 -> 0.553` (5× jump!! `recall10=0.75`, `100%` grounding, `5.8s` p50)**, `frames` jumped `0.00 -> 0.40`, Studio Bundle Export/Import passed headless Chrome with 0 console errors, and `ruff check --select F` returned **0 findings**!

Now Wave 7 closes the remaining **Engine-Optim Seam Polish Items (E2, E6, E7, E9, E10 from `orch-optim-wave2.md` §7)**, cuts `bright`/`frames` cost by **-40% to -50%**, and delivers **ASD-STE100 technical documentation** across the engine, CLI, and Studio!

---

## Wave 7 Mission (Disjoint Engine + Studio Scope)

### 1. Close Remaining Engine-Optim Seam Items (E2, E6, E7, E9, E10)
From `orch-optim-wave2.md` §7 (so every user workflow and `Blamer`/`replay` run is 100% airtight):
1. **E2 — Record Failed Effects in Cassettes (`operad/runtime/effects.py`, `operad/utils/cassette.py`):**
   - When an effect `call()` raises a retryable/service error (`GatewayError`, `KnowledgeError`, `RuntimeError` from `ToolNode`), optionally record a structured error envelope (`{"__error__": type_name, "message": str, "status": status_code}`) in the cassette and re-raise deterministically on `replay` (instead of going live on replay when a workflow catches and degrades gracefully!).
   - Keep `record_missing` retrying live on recorded errors (only `replay` replays recorded errors, or configurable) — test carefully!
2. **E6 — Built-In `fail_soft` Option on `KnowledgeSearch` / `KnowledgeTabular` / `KnowledgeRead` (`operad/platform/knowledge.py`):**
   - Add `fail_soft: bool = False` on `KnowledgeSearch`, `KnowledgeTabular`, and `KnowledgeRead`: on terminal `KnowledgeError` (503/429/timeout/4xx), stamp `frame.error = f"{type(e).__name__}: {e}"` and `frame.status = "error"` while returning an empty `EvidenceSet`/`TableOut`/`VerbatimSet` instead of crashing the whole workflow!
   - This eliminates custom `SafeSearch`/`SafeTabular` wrappers AND guarantees `Blamer` sees `external_service` 100% of the time!
3. **E7 — Generalize `SearchScreenRead` (`operad/agents/patterns.py`):**
   - Support optional `source: str | None = None` / `kinds: tuple[str, ...] | None = None` pass-through to `KnowledgeSearch`.
   - Allow `approve()` to score using the configured axes on `DecisionBatchScorer` (not hardcoded `"relevance"` only — e.g. pick the primary relevance-like axis or configured `primary_axis`), and ensure `KnowledgeSearch` receipts include `title` whenever present in the hit metadata!
4. **E9 — Model-Aware `Configuration` Validation (`operad/core/config.py`):**
   - Reject invalid `reasoning_effort` values per model at `Configuration` / `Agent.build()` time (e.g., `"minimal"` is rejected by `gpt-6-luna*` on `:18443` with HTTP 400 — fail fast with a clear `ValueError` instead of wasting a round trip!).
5. **E10 — Stable `@tool` Cassette Keys Under `__main__` (`operad/tools/__init__.py`):**
   - When a `@tool` function lives in `__main__` (e.g. `python -m ...`), key its cassette identity on `(tool.name, canonical_schema_hash)` instead of `fn.__module__ == "__main__"` so replay works identically across script vs module invocations!

### 2. Cut `bright` & `frames` Workflow Cost by -40% to -50% (`operad/agents/patterns.py`, `operad/ir/intent.py`)
Look at the two concrete Wave 6 cost drivers (`orch-engine-wave6.md` §2 & §6):
1. **`bright` (`QueryPlanner` `723 µ$/q` on `gpt-5.4-mini`):**
   - Switch `MechanismQueries` `QueryPlanner` default from `gpt-5.4-mini` to `gpt-6-luna` (`reasoning_effort="low"`).
   - Verify live on the same 8 fresh `bright` IDs (using `OPERAD_KNOWLEDGE_CACHE_DIR` + `record_missing`): confirm `ndcg10` stays **`>= 0.50+`** while cutting total cost **`-45%` to `-55%`** (`1,357 -> ~650 µ$/q`)!
2. **`frames` (`SQLPlanner` `878 µ$/q` on 5/6 text-shaped multi-hop questions):**
   - Default `IterativeRetrieve`'s tabular branch to `tabular_mode="fallback"` (only invoke `SQLPlanner` if hop-1 text retrieval fails to produce confident relevant hits!) instead of running SQL on every multi-hop question!
   - Also allow `HopAuditor` to run at `reasoning_effort="none"` (or compact single-line sufficiency prompt) to cut auditor cost & latency further!
   - Verify live on the 8 fresh `frames` IDs: confirm cost drops **`-40%` to `-55%`** (`2,205 -> ~1,000 µ$/q`) at equal or higher accuracy (`>= 0.40–0.50+`)!

### 3. ASD-STE100 Engine, CLI & Studio Documentation + Code Cleanliness (`README.md`, `operad/`, `apps/dashboard/README.md`)
Remember the user's explicit mandate: *"Update the documentation at the end. Make sure it's information-dense, high-signal, organized with tables when possible, and conveying all the information needed in a non-verbose way. Use standard technical english (ste-100) to write it."*
1. Upgrade root `README.md` and `apps/dashboard/README.md` (and concise package `README.md`s only where high-value, e.g. `operad/README.md` covering the full SDK API table: `Module`, `Agent`, `Workflow`, operators, `DecisionAgent`/`DecisionBatchScorer`, `Knowledge*`, `ArtifactSidecar`, `IterativeRetrieve`/`SearchScreenRead`/`HybridTabularRetrieve`/`VerifiedSynthesizer`, `save`/`load`/`summary`, `cli`) in crisp, table-first **ASD-STE100** technical English (short active sentences, consistent nouns, zero marketing fluff, accurate copy-pasteable code snippets verified against current imports!).
2. Delete the stray scratchpad `.bak` only if inside the repo (leave `/private/tmp` scratchpad untouched!), run `ruff check` across engine + dashboard + tests, ensure zero dead code.

---

## Strict File Ownership Boundaries (Wave 7)
- **YOU OWN:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`, `scripts/verify.sh`, `Makefile`.
- **DO NOT TOUCH:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/`.

---

## Exit Gate & Report
1. Run `uv run --no-sync pytest tests/ apps/dashboard/tests -q`, `pnpm typecheck && pnpm lint && pnpm build`, `uv run --no-sync python -c "import operad"`, and `ruff check --select F`.
2. Verify live `bright` & `frames` cost cuts (`record_missing` cassettes), delete any throwaway scripts by literal path.
3. Commit cleanly on `feature/workflows-engine` and write `.conductor/foundry-workflows/reports/orch-engine-wave7.md`.
