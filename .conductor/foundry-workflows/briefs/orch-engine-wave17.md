# Brief — `orch-engine` Wave 17 (Live Prefix KV-Cache Forensics & Fix, Studio Observability Polish, 5-Corpus `from_intent()` Showcase, & Adversarial Security/Leak Audit)

**Base:** trunk `feature/foundry-workflows-trunk` (Wave 16 merged — **439/439 tests green**, Engine `8,040 LOC`, Studio Gate 5 = **PASS** on real Wave 4 data!). Fast-forward `feature/workflows-engine` from trunk before starting.

## Ownership Boundary (Strict — Zero Merge Conflicts)
- **You own:** `operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/__init__.py`, `operad/cli.py`, `operad/README.md`, `README.md`, `pyproject.toml`, `apps/dashboard/`, `tests/engine/`.
- **Do NOT touch:** `operad/{eval,optim,train}/`, `apps/uthereal/`, `benchmarks/`, `tests/optim/` (owned by `orch-optim` Wave 5).

## Discipline & Resource Rules
- Keep Engine LOC **`<= 8,100`** and `import operad` **`< 60 ms`**.
- Keep code DRY, minimal LOC, first-principles, zero backwards-compatibility shims, zero legacy leftovers.
- Always use `uv run --no-sync`. Never rebuild deps, Rust, Docker, or `node_modules`.
- Never restart shared `live_bridge` (`:18443` / `:18500`).
- Clean up throwaway scripts by explicit literal file path only (never `rm -rf $VAR/...`).

---

## Track A — Live Prefix KV-Cache Forensics & Fix (`VerifiedSynthesizer` / `Agent` Repair / Multi-Turn Loops)

Wave 16 §4 surfaced a huge cost-saving mystery on `:18443`:
- Byte-identical draft re-send hit **`4,836 / 4,839` cached tokens (99.9%)**,
- Yet the live `VerifiedSynthesizer` patch turn hit **`0 / ~4,930` cached tokens (0%)** despite sharing `22.9k / 23.3k` chars (98%)!

Run a surgical, wire-level investigation and fix:
1. **Controlled Wire-Level Prefix Probe on `:18443`:**
   - First, diff the EXACT raw HTTP JSON payload sent for `draft` vs `patch` from byte 0 (`instructions`/`system`, `tools`, `text.format` / `response_format`, `input`/`messages`, `prompt_cache_key`)! Check whether `draft` and `patch` diverge BEFORE token 1,024 (e.g., different `instructions` between `writer` and `patcher`, or JSON keys in `PatchIn` reordered before `evidence`)!
   - Second, send a controlled 2-call prefix test directly to `:18443` (on `/v1/responses` AND `/v1/chat/completions`): Call 1 = `system + shared_prefix (2,500 tokens) + suffix_A`, Call 2 = **byte-identical** `system + shared_prefix (2,500 tokens) + suffix_B` (only last ~100 tokens differ!).
2. **Act Strictly on Empirical Wire Proof:**
   - **If `:18443` caches shared prefixes (`cached_tokens >= 2,000` on Call 2):**
     - Align `VerifiedSynthesizer` (and `Agent` schema-repair / `ReAct` multi-turn loops!) so `instructions`, `schema`, and `evidence` are **byte-for-byte identical from byte 0**, appending draft + audit issues strictly at the tail (or as a trailing assistant+user turn)!
     - Verify LIVE on 5–6 real non-replayed draft→patch runs that `cached_tokens / input_tokens` jumps from **`0%` → `>= 80–95%`**, reporting exact µ$/call and latency savings!
   - **If `:18443` genuinely caches exact full-prompt matches only** (Call 2 returns `0` cached tokens even with 2,500 byte-identical prefix tokens): document the exact wire evidence cleanly and make zero speculative changes!

---

## Track B — Studio Observability Polish + 5-Corpus `from_intent()` & Multi-Tool E2E Showcase

1. **Close Wave 16 Open Items #2 & #3 in Studio (`apps/dashboard/`):**
   - Surface `.blocked.json` fit records cleanly on `/benchmarks` (show a concise `"blocked"` status pill instead of hiding them under skipped records so engineers immediately see zero-proposal / blocked optimization runs).
   - Surface a subtle warning pill/badge on `ok` trace frames in the Runs rail that carry a non-empty `error` note (e.g. `hop audit unparsable (fallback: stop)` or `external_service: trimmed stragglers: N`) so degraded-but-ok runs are immediately observable!
   - Verify with `pnpm typecheck && pnpm lint && pnpm build` + headless Chrome across all 5 rails on REAL merged `benchmarks/foundry_workflows/` (`0` console errors, Gate 5 still **PASS**!).
2. **5-Corpus `Workflow.from_intent()` Live Showcase & Contract Verification (via `:18443` / `:18500`):**
   - Run `Workflow.from_intent()` across all **5 healthy live Foundry corpora** (`t2-ragbench`, `enterpriserag`, `frames`, `bright`, `graphrag-medical`), verifying for every corpus:
     - Clean plan compilation + `wf.envelope()` (`max_llm_calls`, `max_knowledge_calls`, `models`, `bound_databases`, `pinned_rules_digest`),
     - `wf.save()` → `Workflow.load()` digest equality,
     - `POST /workflows/v1/import` + `operad inspect` + 1 real live query through `/workflows/v1/{digest}/invoke` (with tenant + caller scope + traceparent) + `/otel` (`uthereal.*` spans) + `$0` byte-identical `operad replay`!
   - Report a crisp 5-row production showcase table (corpus, compiled archetype, node count, envelope bounds, live µ$, wall ms, grounding %, replay parity).
3. **Multi-Tool + Schema-Repair + OTel + Replay Invariant Check (`tests/engine/`):**
   - Ensure an `Agent` with multiple tools (e.g., `NumericCalcTool` + a second typed tool) exercises Wave 16's tool-aware schema repair, `WorkflowTrace.to_otel_spans()`, `BudgetMeter` cap, and `$0` cassette replay cleanly (add 1 lean invariant test if any gap exists).

---

## Track C — Adversarial Security, Multi-Tenant & Resource-Leak Audit of Engine + Studio + CLI

Spawn a dedicated adversarial read-only reviewer sub-agent over ALL engine + Studio + CLI files (`operad/{core,ir,runtime,platform,tools,agents,utils}/`, `operad/cli.py`, `apps/dashboard/`) targeting:
1. **Security & Isolation:** header/CRLF injection, path traversal, cross-tenant / cross-caller-scope leakage across caches/idempotency/SSE/OTel/cassettes, `allow_imports()` sandbox bypasses, token host scoping, body size caps, NaN/Inf JSON edge cases.
2. **Concurrency & Resource Leaks:** unclosed httpx pools, orphaned tasks on SSE disconnect or cancellation, unbounded in-memory maps/caches (`Store`, `Idempotency`, `KnowledgeClient`, `GatewaysAI`).
3. **Code Hygiene:** zero `pickle`, zero legacy deps, `import operad` `< 60 ms`, Engine LOC `<= 8,100`, `ruff check --select F` = `0`.
4. Fix every HIGH and MEDIUM finding cleanly in Wave 17 and verify with lean regression tests!

---

## Exit Gate
1. `uv run --no-sync python -c "import operad, operad.eval, operad.optim, operad.train"` passes (`import operad` `< 60 ms`, `fastapi` NOT loaded).
2. `uv run --no-sync pytest tests/ apps/dashboard/tests -q` passes (100% green, lean invariant tests only).
3. `ruff check --select F` on all engine/CLI/Studio files = `0` findings.
4. `pnpm typecheck && pnpm lint && pnpm build` clean + headless Chrome 5 rails on REAL merged `benchmarks/foundry_workflows/` = `0` console errors (Gate 5 = PASS, blocked fit & degraded-frame badges verified).
5. `operad openapi` deterministic OpenAPI 3.1.0 JSON clean.
6. Engine LOC `<= 8,100`.
7. Update `README.md`, `operad/README.md`, and `apps/dashboard/README.md` (ASD-STE100) if behavior changed.
8. Clean `git status`, zero throwaway scripts left behind.
9. Write high-signal completion report to `.conductor/foundry-workflows/reports/orch-engine-wave17.md` and commit cleanly on `feature/workflows-engine`.
