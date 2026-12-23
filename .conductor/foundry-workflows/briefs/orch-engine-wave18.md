# Brief — `orch-engine` Wave 18 (Multi-Tenant Registry Isolation, Graceful Shutdown & Bounded Caches, `ReAct` Message-Boundary KV Cache + Surgical Patch Fidelity, & `ImagePart` SSRF Guard)

**Base:** trunk `feature/foundry-workflows-trunk` (Wave 17 merged — **446/446 tests green**, Engine `8,085 LOC`, message-boundary KV-cache cutting live patch cost **`-69%` to `-88.5%`**, and all HIGH/MED security audit findings fixed!). Fast-forward `feature/workflows-engine` from trunk before starting.

## Ownership Boundary (Strict — Zero Merge Conflicts)
- **You own:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`.
- **Do NOT touch:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/` (owned by `orch-optim` Wave 5).

## Discipline & Resource Rules
- Keep Engine LOC **`<= 8,100`** and `import operad` **`< 60 ms`** (`fastapi` NOT imported by `import operad`).
- Keep code DRY, minimal LOC, first-principles, zero backwards-compatibility shims, zero legacy leftovers.
- Always use `uv run --no-sync`. Never rebuild deps, Rust, Docker, or `node_modules`.
- Never restart shared `live_bridge` (`:18443` / `:18500`).
- Clean up throwaway scripts by explicit literal file path only (never `rm -rf $VAR/...`).

---

## Track A — Multi-Tenant Registry Isolation, Graceful Shutdown Drain, Bounded Production Caches, & `ImagePart` SSRF Guard

Close every remaining open security & operational item from Wave 17 §6 (#3, #4, #5):
1. **Tenant-Isolated Workflow Registry & Clean `from_intent()` Imports (`operad/platform/registry.py`, `operad/platform/service.py`, `operad/ir/intent.py`, `apps/dashboard/operad_dashboard/store.py`):**
   - Scope registry aliases/names by tenant when `X-Uthereal-Tenant` is present (e.g., tenant-partitioned alias directory or key) so Tenant A's `POST /workflows/v1/import?name=foo` can NEVER overwrite, read, or conflict with Tenant B's `foo` or `@draft`!
   - Eliminate the `from_intent()` 409 collision on second import without `?name=`: give `from_intent()` compiled roots a deterministic name or digest-suffixed default (e.g., `planned_<short_digest>` or distinct spec name) so importing multiple `from_intent()` bundles works cleanly without `?name=`!
   - Add lean invariant tests proving cross-tenant registry isolation (`t-a` vs `t-b`) and multi-bundle `from_intent()` import without 409.
2. **Graceful Lifespan Shutdown Drain & Bounded In-Memory Caches (`operad/platform/_http.py`, `operad/utils/cassette.py`, `apps/dashboard/operad_dashboard/{app,store}.py`, `operad/platform/knowledge.py`):**
   - Add a clean FastAPI `lifespan` handler that:
     - Cancels and drains in-flight background run/job tasks with a bounded timeout on shutdown (zero orphaned tasks!),
     - Closes pooled `httpx.AsyncClient` connections cleanly (`_http.aclose_all()`).
   - Bound every long-lived in-memory structure against unbounded growth under 24/7 Foundry traffic:
     - `CassetteSession` per-path lock table → `WeakValueDictionary` (locks GC automatically once no session holds the path!).
     - `Store._specs` and `Store._index` → bounded LRU cap (e.g. `512` specs / `4,096` run index entries).
     - `KnowledgeClient` per-base client pool / LRU cache → bounded cleanly.
   - Verify with lean offline tests (lifespan shutdown drains active run task cleanly + cache eviction respects bounds).
3. **`ImagePart` URL SSRF Guard (`operad/core/llm.py`):**
   - Reject unsafe `ImagePart.url` schemes/hosts at model validation time: allow `data:image/...;base64,...` and public `https://` URLs ONLY; reject `http://`, `file://`, `ftp://`, `localhost`, and private/link-local/loopback IP literals (`127.*`, `10.*`, `172.16-31.*`, `192.168.*`, `169.254.*`, `::1`, `fc00::/7`, `fe80::/10`) using stdlib `ipaddress` + `urllib.parse`!
   - Add lean offline tests verifying `data:` and public `https://` pass while `http://`, `file://`, `localhost`, `127.0.0.1`, `169.254.169.254`, `[::1]` fail cleanly with `ValidationError`.

---

## Track B — Expand Message-Boundary KV-Caching to `ReAct` Multi-Turn Loops + Surgical Patch Fidelity

1. **Multi-Turn `ReAct` Message-Boundary KV-Cache (`operad/agents/patterns.py`):**
   - Wave 17 proved `:18443` caches at message boundaries (`98.4%` cached tokens, `-88.5%` cost on patch turns via `render_last` → trailing `<update>`).
   - Declare `render_last = ("steps",)` on `ReAct`'s internal `Turn` input model (or render prior steps as trailing `<update>` / assistant+user turns) so multi-turn `ReAct` loops hit the gateway's prefix cache on turns 2..N automatically!
   - **Live proof (via `:18443`):** run a 3-turn `ReAct` workflow with `NumericCalcTool` (and a large `~2,000+` token shared context/problem spec) comparing Turn 1 vs Turn 2 vs Turn 3 `cached_tokens / input_tokens` and cost (µ$), verifying real live KV-cache hits on multi-turn `ReAct`!
2. **Surgical Patch Fidelity (`operad/agents/patterns.py`):**
   - Wave 17 noticed 9/20 patches rewrote unflagged sentences despite `PATCH_RULE`.
   - Tighten `PATCH_RULE` (explicitly instructing: *"Copy every unflagged sentence verbatim; modify ONLY the exact citation/quote flagged in issues"*) and run a quick 6-question live check (on the same hard `enterpriserag` slice with injected unknown citation) measuring:
     - non-flagged sentence preservation / similarity (did it rise from `11/20`?),
     - `cached_tokens` ratio (must remain **`>= 90%`**!),
     - audit ok rate (`100%`) and `0` grounding vetoes!

---

## Track C — Production Operability: End-to-End 24/7 Soak & Contract Sign-Off (`--service-only` + `operad` CLI)

1. **Short Production Soak Test (in-process `uvicorn` `--service-only`, offline fakes, deleted by literal path after):**
   - Run a rapid 100-run mixed workload across 4 tenants (`import` of distinct `from_intent`-style bundles without `?name=`, sync `/invoke`, `Prefer: respond-async` + SSE resume, `ApprovalGate` pause/resume/reject, `/otel` with `traceparent`, `/healthz`, `/readyz`, followed by clean server shutdown):
     - Verify `0` cross-tenant registry/run leaks, `0` leaked tasks after lifespan shutdown, bounded memory (`tracemalloc` flat), and `0` unexpected non-2xx responses!
2. **Final LOC & Speed Check:**
   - Keep Engine LOC **`<= 8,100`** (trim any redundant lines if Tracks A+B nudge over `8,100`!), `import operad` **`< 60 ms`**, `fastapi` NOT imported by `import operad`, `operad openapi` deterministic OpenAPI 3.1.0 JSON clean.

---

## Exit Gate
1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train"` passes (`import operad` `< 60 ms`, `fastapi` NOT loaded).
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` passes (100% green, lean invariant tests only).
3. `ruff check --select F` on all engine/CLI/Studio files = `0` findings.
4. `pnpm typecheck && pnpm lint && pnpm build` clean (if frontend touched) + headless Chrome 5 rails on REAL merged benchmarks = `0` console errors.
5. `operad openapi` deterministic OpenAPI 3.1.0 JSON clean.
6. Engine LOC `<= 8,100`.
7. Update `README.md`, `operad/README.md`, and `apps/dashboard/README.md` (ASD-STE100) for tenant-isolated registry, `ImagePart` URL policy, graceful shutdown, and `ReAct` prompt-cache layout.
8. Clean `git status`, zero throwaway scripts left behind.
9. Write high-signal completion report to `.conductor/foundry-workflows/reports/orch-engine-wave18.md` and commit cleanly on `feature/workflows-engine`.
