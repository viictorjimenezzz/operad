# orch-engine — Wave 9 Completion Report

Branch `feature/workflows-engine`, base `4341a02`.

| Commit | Content |
| --- | --- |
| `5a38208` | `ImagePart` + tenant + `/invoke`, diet phase 1 |
| `70faca5` | Diet phase 2 |
| `6177edf` | Review fixes |
| `ca96186` | ASD-STE100 docs |
| this report | Wave 9 report |

## 1. Exit gate

| Check | Result |
| --- | --- |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **335 passed in 3.7 s**. Other teams' suites: `tests/optim` 73 passed, `apps/uthereal` 13 passed. |
| `pnpm typecheck && pnpm lint && pnpm build` | clean, 0 new npm deps |
| `import operad, operad.eval, operad.optim, operad.train` | ok |
| `ruff check --select F`: engine packages, cli, `apps/dashboard`, `tests/engine` | **0 findings** |
| Headless Chrome, 5 rails (seeded offline run) | **pass, 0 console errors** |
| Live `ImagePart` smoke on the final code | **pass on both APIs** (§2) |
| `/invoke` + tenant probes on the real server | 200 with `X-Uth-Cost-Microusd` / `X-Operad-Run-Id`; run persisted with `tenant=tenant-a`; forged tenant `a;operation=x` → 422; invalid input → 422 |
| README code blocks | all 3 SDK blocks and the quickstart run offline from a temp dir, then deleted by literal path |

## 2. Multi-modal `ImagePart` (C3.2)

**Model.** `ImagePart(url | data_base64, media_type="image/png", detail="low|high|auto")`.
- Exactly one of `url` / `data_base64` must be set.
- `data_base64` must be valid base64. A `sha256:` ref is rejected, so a redacted dump fails if someone feeds it back as input.
- `.src` gives the URL or a `data:` URL.

**Where it is allowed.**
- Input fields typed `ImagePart`, `ImagePart | None` or `list[ImagePart]`, top level only.
- Any other image shape in an input, or any image in an output, raises `BuildError("port_mismatch")` at build.
- Detection is by type, not by schema name.

**Rendering.**
- The text JSON keeps a `"<image n>"` placeholder for each image.
- Images travel as neutral parts `{"type": "image", "url", "detail"}`.
- `/v1/responses` sends them as `input_text` + `input_image`. `/v1/chat/completions` sends them as `text` + `image_url`.

**Keys and traces.**
- One `redact_src()` helper replaces every `data:` URL with `sha256:<hex>` (`blob_ref`). It covers effect keys, `input_dump` and `output_dump`.
- No base64 lands in cassettes or traces. A ~45 KB image gives a cassette under 2 KB.
- Studio re-runs use the stored raw input, never the redacted dump.

**Live smoke** (final code, 16×16 solid-red PNG built with stdlib, `gpt-6-luna`, `reasoning_effort=low`):

| API | Answer | Latency | Cost µ$ | `input_dump` redacted |
| --- | --- | --- | --- | --- |
| `/v1/responses` | `red` | 1,816 ms | 41 | yes |
| `/v1/chat/completions` | `red` | 1,789 ms | 31 | yes |

## 3. Multi-tenant Foundry contract

**Tenant in the run context.** `ExecutionContext.tenant`, `run_context(tenant=...)` and `current_tenant()` hold the tenant for a run.
- A nested run inherits the tenant, and `stream()` passes it through.
- Tenants are validated: `""` becomes `None`, and `;` `,` `=`, whitespace and control characters are rejected. This blocks forged `x-uth-attribution` fields.

**Headers.** GatewaysAI and Knowledge send `X-Uthereal-Tenant` and `x-uth-attribution: tenant=<t>;operation=<op>` on every request.
- The tenant comes from the active context, else from the client default.
- One shared `_http.headers()` builds them, so no per-tenant clients are needed.

**Cache isolation.**
- **Bug found and fixed:** Knowledge coalescing, LRU and disk-cache keys used the client's *default* tenant. They now use the request tenant, and a test checks it.
- Knowledge effect keys include the tenant when a run sets one, because answers are tenant-scoped.
- LLM keys stay tenant-free: the answer depends only on the prompt, and there is no LLM response cache, so nothing leaks across tenants.

**Studio.**
- `X-Uthereal-Tenant` is honoured on `/runs`, `/invoke` and `from_intent`.
- The run stores its tenant, and blame, repair and fit re-run under it. A repair or fit that spans more than one tenant returns 400.
- **`POST /api/workflows/{digest}/invoke`** runs synchronously. It persists the run (visible in `/runs` and `/otel`) and returns the `WorkflowOutput` JSON.
  - Every response carries `X-Uth-Cost-Microusd` and `X-Operad-Run-Id`, errors included.
  - The run is shielded from client disconnects.

| Status | Cause |
| --- | --- |
| 422 | invalid input (checked before any run starts) |
| 402 | `BudgetExceeded` |
| 502 | `GatewayError`, `KnowledgeError` or `OutputTruncated` |
| 500 | any other run error |

## 4. Code diet

Engine LOC: **7,641 → 7,190, net −451**. This includes about +270 LOC of new features, review fixes and tests' helpers. The diet passes cut 529 LOC on their own; about 217 of those are only shorter export lists.

| File | Wave 9 start → now |
| --- | --- |
| `agents/patterns.py` → `patterns.py` + new `agents/retrieval.py` | 1,177 → 427 + 714 |
| `platform/knowledge.py` | 870 → 792 |
| `platform/gateways.py` | 386 → 322 |
| `ir/intent.py` | 520 → 489 |
| `core/operators.py` | 445 → 422 |
| `core/module.py` | 434 → 413 |
| `platform/sidecar.py` | 311 → 267 |
| `runtime/trace.py` | 183 → 155 |
| six `__init__.py` files | 379 → about 120 (formatting) |
| `core/llm.py` / `core/render.py` / `platform/_http.py` | grew: `ImagePart`, image rendering, shared `send` / `headers` |
| `apps/dashboard/operad_dashboard` | 1,041 → 1,104 (`/invoke`, tenant, raw-input runs) |

**Removed or merged:**
- One `_http.send` now handles slots, the pool, transport errors and backoff for both GatewaysAI and Knowledge. The retry, backoff and error-message semantics are the same, as the review checked; the Blamer-visible texts `knowledge 503:` and `gateways_ai N:` are unchanged.
- One `_http.headers`. Shared tool, schema and `_usage` builders in gateways.
- `Module._spec_paths` plus `Leaf._from_spec` replace 8 `_from_spec` overrides.
- Shared graph-edge helpers.
- `WorkflowBundle.stamped()` is shared by `save` and the Studio export.
- KnowledgeRead and KnowledgeExpand share `_approved`.
- Helpers `current_tenant`, `error_text`, `trace_dump` and `redact_src`.
- The dead `normalize_text` is deleted.
- About 30 verbose docstrings are compressed.

**Zero-backwards-compatibility removals:**
- The pre-Wave-7 `IterativeRetrieve` spec inference is gone.
- `to_otel_spans` no longer guesses a parent for frames without `seq`; they become root spans. All frames since Wave 8 carry `seq`.

**Kept on purpose:** `operad.agents.patterns` forwards the moved retrieval names. Without that forward, every saved spec or registry entry that points at `operad.agents.patterns:SearchScreenRead` (and its internal nodes) would fail to load. Bad import paths now raise `BuildError("invalid_spec")`, which Studio returns as 422, never 500.

**Spec digests:** retrieval archetypes now serialize as `operad.agents.retrieval:*`. Their digests change, so re-save published registry entries to get the new paths.

**Microbenchmark parity.** Medians of 5 or more, against a HEAD snapshot; both are well within noise.

| Benchmark | Wave 9 start | Now |
| --- | --- | --- |
| `Sequential(20)`, µs/node | 7.36 | 7.09 |
| Traced `Workflow(20)`, µs/step | 11.37 | 11.69 |
| `Map(5000)`, µs/item | 12.38 | 12.08 |
| `CassetteSession` load, 5,000 lines, ms | 3.33 | 3.39 |
| `import operad`, ms | 155 | 156 |
| `stream()` overhead, µs/node | 8.96 | 8.33 |
| `to_otel_spans`, µs/span | 8.71 | 8.25 |

## 5. Review (10 findings: 9 fixed, 1 accepted)

| Severity | Finding | Resolution |
| --- | --- | --- |
| HIGH | Moved retrieval classes broke loading of saved specs (500 in Studio) | Forward from `patterns`; `load` raises `BuildError` |
| HIGH | Redacted `input_dump` corrupted re-runs: Studio optimize, and orch-optim repair/bootstrap | Raw input stored and used by Studio; `ImagePart` rejects `sha256:` refs |
| MED | `output_dump` was not redacted | One `trace_dump` helper |
| MED | Nested, dict, tuple or mixed image shapes leaked base64 or crashed | Build-time shape check |
| MED | `/invoke` mapped model faults to 422 | Input validated up front; run errors 500/502/402 |
| MED | Tenant was not persisted; jobs re-ran under the default tenant | Tenant stored on the run; jobs re-run under it |
| LOW | Empty or forged tenant headers | `check_tenant` |
| LOW | `/invoke` client disconnect cancelled the run | `asyncio.shield` |
| LOW | `data:` URL in `url` not redacted; two redaction schemes | One `redact_src` |
| LOW | Removed backward-compatibility paths | **Accepted** under the zero-BC mandate |

## 6. Actions for orch-optim
1. **`operad/optim/bootstrap.py:112`** builds `Demo` objects from `f.input_dump`. On image workflows this now raises a `ValidationError`, because the dump holds a `sha256:` ref. Fix: skip frames whose node input type has image fields (`operad.core.render.image_fields(type)`).
2. **`operad/train/repair.py:130`** puts `input_dump` into `EvalContext.input`. Any re-invoke from that value fails on image workflows. Fix: re-run from the `Sample.input` passed to `repair()`.
3. **Blamer:** the Wave 7 §2 `external_service` regex change is still pending.

## 7. Notes
- `/api/runs` lists the runs of every tenant. This is fine for the local Studio. A Foundry deployment needs authentication and per-tenant filtering, and the tenant header is spoofable without auth.
- `/private/tmp/diet9-base` is a HEAD snapshot that DIET9 created for the benchmarks. It is outside the repo and the scratchpad, and I did not delete it; your rules forbid recursive deletes.
- The DIET9 agent briefly wrote a benchmark script into the session scratchpad, which broke the rule, and deleted it by literal path. Nothing else touched the scratchpad.
