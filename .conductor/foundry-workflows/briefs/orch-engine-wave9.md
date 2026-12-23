# Wave 9 Brief — `orch-engine` (`feature/workflows-engine`)

> **Worktree:** `/Users/viictorjimenezzz/.cache/uthereal-wt/operad-engine` (synced to trunk `feature/foundry-workflows-trunk` including merged Wave 8 — **341/341 repo tests passing in 5.4s**, `Module.stream()`, zero-dep OTLP spans + `/otel`, `rrf_fuse` `-60%` BRIGHT cost, `import operad` `178ms`, `7.5 µs/node` `Sequential`!).
> **Model discipline:** Delegate coding, refactoring, profiling, and adversarial review to `opus-5.5` and `sonnet-5.5 (medium)` sub-agents.
> **Mandates:** Zero backwards compatibility; delete all superseded code & leftovers; keep tests lean (invariants only); **never** rebuild unnecessary deps/Rust/Docker/`node_modules`; keep disk clean (`uv run --no-sync`). **NEVER** restart the shared `live_bridge`.

---

## Wave 8 Feedback (Razor-Sharp Execution!)
`Module.stream()`, zero-dep OTLP spans (`8 µs/span`), Studio `/api/runs/{id}/otel`, `rrf_fuse` (`-68%` screen cost, `-60%` BRIGHT cost at `0.661` fresh `ndcg10` / `0.917` `recall10`), and `OutputTruncated` automatic 2× retry all landed cleanly with **0 conflicts** and **341/341 tests green**!

Now Wave 9 makes `operad` **100% Uthereal Foundry Cloud-Ready** (closing the final `01-CONTRACTS.md` C3.2 multi-modal gap + multi-tenant Foundry HTTP/SSE contract) AND runs a dedicated **First-Principles Code Diet & DRY Simplification Pass**!

---

## Wave 9 Mission (Disjoint Engine + Studio Scope)

### 1. Multi-Modal `ImagePart` Support in `GatewaysAI` & Cassettes (`01-CONTRACTS.md` C3.2)
Complete the final remaining item of C3.2 with zero new deps:
1. **`ImagePart` & Multi-Modal Inputs (`operad/core/llm.py`, `operad/core/render.py`, `operad/platform/gateways.py`):**
   - Add a clean `ImagePart(url: str | None = None, data_base64: str | None = None, media_type: str = "image/png", detail: Literal["low", "high", "auto"] = "auto")` Pydantic model (validated: exactly one of `url` or `data_base64` set!).
   - When an `Agent` input model contains `ImagePart` (or `list[ImagePart]`) fields, `render.py` extracts them cleanly into multi-modal user content blocks (`input_text` + `input_image` for `/v1/responses`; `text` + `image_url` for `/v1/chat/completions`) while keeping text JSON canonical!
   - **Content-addressed cassette keys (CRITICAL):** Hash raw `data_base64` via `sha256` inside `input_hash` so huge base64 blobs NEVER bloat cassette keys or logs, and verify cassette record/replay parity offline!
   - Smoke-verify 1 tiny synthetic PNG (`1×1` or tiny text image via `ImagePart(data_base64=...)`) live against `:18443/v1/responses` (`gpt-6-luna`) to confirm wire format acceptance!

### 2. Multi-Tenant Foundry Service Contract (`apps/dashboard/operad_dashboard/`, `operad/runtime/context.py`)
Prepare `foundry/workflows` to drop cleanly into `uthereal-src/services/foundry/workflows` with zero future rewiring:
1. **Per-Request Tenant Propagation (`ExecutionContext.tenant`):**
   - Add optional `tenant: str | None = None` on `ExecutionContext` / `run_context(..., tenant=...)` so `GatewaysAI` and `KnowledgeClient` forward `X-Uthereal-Tenant` and `x-uth-attribution: tenant=<tenant>;operation=<op>` from the active run context (falling back to client/env default when unset)!
   - Ensure tenant enters `OPERAD_KNOWLEDGE_CACHE_DIR` keys cleanly (already does!) so tenants can NEVER cross-contaminate cached searches!
2. **Foundry Cloud HTTP/SSE Headers & Sync Invoke in `apps/dashboard/operad_dashboard/app.py`:**
   - Honor `X-Uthereal-Tenant` header on workflow run/from-intent endpoints (propagated into `run_context(tenant=...)`, defaulting cleanly for local Studio use).
   - Add `POST /api/workflows/{digest}/invoke` (synchronous JSON invoke for short/medium SDK/Cortex RPC callers) returning the `WorkflowOutput` JSON + **`X-Uth-Cost-Microusd`** and **`X-Operad-Run-Id`** response headers!
   - Keep `apps/dashboard/README.md` + `studio-api-wave2.md` updated cleanly with the new endpoint and headers.

### 3. First-Principles Code Diet & DRY Simplification Pass (`operad/`, `apps/dashboard/`)
Across Waves 1–8, engine LOC grew from `5,050 -> 7,641 LOC` (especially `operad/agents/patterns.py`!).
1. Launch a dedicated **DRY & Simplification Reviewer** sub-agent to audit every file over 250 LOC in `operad/{core,ir,runtime,platform,agents,tools,utils}/` and `apps/dashboard/operad_dashboard/`:
   - Collapse duplicated boilerplate, dead helpers, overly clever indirection, or verbose pattern plumbing.
   - If `operad/agents/patterns.py` is >500 LOC, split cleanly by cohesion (e.g., `operad/agents/patterns.py` + `operad/agents/retrieval.py`, keeping every public import from `operad.agents` and `operad` unchanged!).
   - Target a **net reduction of `-300 to -600 LOC`** in engine code while preserving **100% of functionality, microbenchmark speed, and tests**!
2. Run a full verification pass:
   - Microbenchmark parity check (`Sequential`, `Workflow`, `Map(5000)`, `CassetteSession`, `import operad`, `stream()`, `to_otel_spans()`).
   - `ruff check --select F` = 0 findings.
   - Update ASD-STE100 `operad/README.md` and `apps/dashboard/README.md` with `ImagePart`, `tenant`, and `/invoke` (verify all code snippets run offline!).

---

## Strict File Ownership Boundaries (Wave 9)
- **YOU OWN:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`, `scripts/verify.sh`, `Makefile`.
- **DO NOT TOUCH:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/`.

---

## Exit Gate & Report
1. Run `uv run --no-sync pytest tests/ apps/dashboard/tests -q`, `pnpm typecheck && pnpm lint && pnpm build`, `uv run --no-sync python -c "import operad"`, `ruff check --select F`, and headless Chrome 5-rail check.
2. Run 1 tiny live `ImagePart` smoke call against `:18443` (delete any throwaway script by literal path).
3. Commit cleanly on `feature/workflows-engine` and write `.conductor/foundry-workflows/reports/orch-engine-wave9.md` with before/after LOC from the code diet, `ImagePart` live result, tenant propagation + `/invoke` verification, and microbenchmark table.
