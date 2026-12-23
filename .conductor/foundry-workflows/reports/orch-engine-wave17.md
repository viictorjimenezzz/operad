# orch-engine — Wave 17 Completion Report

Branch `feature/workflows-engine`, base `0f4f069`.

| Commit | Content |
| --- | --- |
| `0a27658` | Track B3: multi-tool invariant test (tool-aware repair, OTel, budget cap, $0 replay) |
| `1759df5` | Track B1: Studio `blocked` fit pill and `degraded` ok-frame pill |
| `cd458ac` | Track A: patch turns hit the gateway prompt cache: a trailing `<update>` message (−88.5% patch cost in the probe) |
| `3d1c4b7` | Track C: security audit fixes; OTel joins the caller's `traceparent` (showcase finding) |
| `474a9f9` | Docs |
| (this report) | — |

## 1. Exit gate

| Check | Result |
| --- | --- |
| `import operad, operad.eval, operad.optim, operad.train` | ok; `import operad` median **0.04 s** (9 fresh processes; `-X importtime` 2.4–4.3 ms); `fastapi` not loaded |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **433 passed** (`tests/optim`: 86 passed) |
| `ruff check --select F` (engine packages, cli, `apps/dashboard`, `tests/engine`) | **0 findings** (`operad/train/pareto.py:58` F401 is in orch-optim's file, outside this gate's scope) |
| `pnpm typecheck && pnpm lint && pnpm build` | clean, 0 new npm deps |
| Headless Chrome, 5 rails, **real merged `benchmarks/foundry_workflows/`** (final code) | **pass, 0 console errors**, 0 parse errors; Vision Gates pending / pending / pass / fail / **PASS**; blocked fit pill shown ("0 proposals in 8 steps"); degraded pill verified on a seeded run (§3) |
| `operad openapi` | OpenAPI 3.1.0, byte-identical over 2 runs (unchanged by the security fixes) |
| **Engine LOC** | **8,085 ≤ 8,100** |
| Throwaway files | removed by literal path: `/private/tmp/claude-501/{a17,b17a,b17b,l17q,f17}` and the auditor's six `/private/tmp/opd-audit-*` data dirs; no stray `.venv`; `git status` clean |

## 2. Track A — prefix KV-cache forensics and fix

**Step 1, wire diff** (real engine request bodies captured with respx; both APIs give the same result).

| Pair | First differing byte | Cause |
| --- | --- | --- |
| `VerifiedSynthesizer` draft → patch | 6,039 of 6,405 | Inside user message [1]: `"draft":null` vs `"draft":{…}`. System, schema (same name and bytes), `reasoning`, `max_output_tokens` and `prompt_cache_key` are all identical. |
| Schema repair, original → repair | 5,993 | Appends an assistant + a user message (2 → 4 messages) |
| ReAct turn 0 → 1 | 6,224 | Inside user message [1]: `"steps":[]` vs `"steps":[{…}]` |

**Step 2, controlled live probe** (`gpt-6-luna`, ~6.6k-token synthetic prefix; `/v1/responses` and `/v1/chat/completions` behave the same).

| Shape | Cached on the 2nd call |
| --- | --- |
| Same prefix, different suffix **inside one message** (with or without a cache key) | **0** |
| Exact re-send | 6,624 / 6,627 |
| Earlier prompt + appended assistant / user message(s) | **6,617–6,624** |
| Prefix as the system message, user message differs | 6,474 |
| Prefix split into 2 user messages or 2 content blocks, tail differs | 0 |

**Verdict:** the gateway caches at **message boundaries**. A request reuses a cache only if it contains an earlier prompt's messages in full and appends after them. That explains Wave 16's 0% patch hits.

**Fix (`cd458ac`, +10 LOC).** A `render_last` field holding a non-default value now renders as its default in the main user message, and its real value goes in one trailing user message `<update>{JSON}</update>`. A patch turn is therefore the exact draft prompt plus one message. Schema repair already appended, so it already hits. ReAct is unchanged: its turns are the user's own input type and would need `render_last = ("steps",)`.

| Live check | Before | After |
| --- | --- | --- |
| Probe, 6 random-text draft → patch runs (responses; 2 on chat) | patch cached 0 / ~3,898; **498 µ$**; p50 1,155 ms | **3,853–3,858 / 3,916–3,921 (98.4%)**; **57 µ$ (−88.5%)**; p50 1,176 ms |
| Quality check: 10 hardest enterpriserag questions, identical replayed retrieval and byte-identical draft requests, an injected unknown citation so every question patches, 2 runs per layout | old layout | new layout |
| Audit ok after the patch | 19/20 | **20/20** |
| Grounding vetoes | 1 | **0** |
| fact_score (run 1 / run 2) | .645 / .654 | .662 / .653 (the layout gap is under the run-to-run gap) |
| First-send cached input | 0% | **93.0%** |
| µ$ per patch (first send) | 836 | **262 (−69%; output tokens are the remainder)** |
| Patch latency p50 | 2.5 s | 2.7 s |

The new layout is quality-neutral and cuts patch cost by 69–89%.

One finding holds for both layouts: patches rewrite more than the flagged error. Only 11/20 kept the rest of the draft verbatim (similarity .95–.96), and this moves fact_score both ways.

## 3. Track B — Studio observability, 5-corpus showcase, multi-tool invariant

**Studio (`1759df5`):**
- **`/benchmarks`:** `*.blocked.json` fit records render as fit lines with a `blocked` pill and their reason. The real frames W4 fit shows "0 proposals in 8 steps". Blocked fits are not gate evidence: the gates are unchanged, and a test proves it.
- **Runs rail:** an ok frame with a non-empty error note (fallback, trimmed stragglers, fail-soft `external_service:`) gets a `degraded` pill in the timeline and the drawer, and the run header shows "N degraded". Verified on a seeded run with `external_service: trimmed stragglers: 2`.

**5-corpus `from_intent` showcase** (frozen `0f4f069`; live `:18443` / `:18500`; `--service-only` server).

| Corpus | Archetype | Nodes | max llm / know | Live µ$ | Wall ms | Citations | Grounding | OTel spans | Replay |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| t2-ragbench | HybridTabularRetrieve → VerifiedSynthesizer | 16 | 25 / 3 | 1,004 | 30,167 | 8 + 1 table | 100% | 15 | byte-identical, $0 |
| enterpriserag | HybridTabularRetrieve → VerifiedSynthesizer | 16 | 9 / 3 | 347 | 15,289 | 8 | 100% | 13 | byte-identical, $0 |
| frames | IterativeRetrieve → VerifiedSynthesizer | 26 | 33 / 23 | 481 | 87,441 | 18 | 100% | 33 | byte-identical, $0 |
| bright | SearchScreenRead → VerifiedSynthesizer | 15 | 25 / 14 | 713 | 13,235 | 59 | 100% | 18 | byte-identical, $0 |
| graphrag-medical | SearchScreenRead → VerifiedSynthesizer | 11 | 7 / 14 | 404 | 4,335 | 23 | 100% | 11 | byte-identical, $0 |

**Every corpus passed:**
- plan in 3.6–5.6 s;
- save → load with an equal digest;
- `operad inspect`;
- import twice with one key: identical bytes;
- invoke 200 with the cost header equal to the cost;
- `/otel` carries `uthereal.*` attributes, and the same request without owner headers gets 404;
- 0 unknown markers.

**Caveats:**
- **Replay:** it replays an in-process recording of the same loaded bundle, because the service does not accept a cassette.
- **Answer quality:** 3/5 answers abstained or stopped partway, while staying 100% grounded (retrieval misses on bright, graphrag-medical and frames hop 2).
- **Bridge errors:** t2 succeeded on its third invoke after two Cloud Compass 503s.

**Showcase findings:**
- **MED, fixed in `3d1c4b7`:** `/otel` ignored the inbound `traceparent`. `WorkflowTrace.traceparent` now makes spans use the caller's trace id, and root spans parent under the caller's span. Regression test added.
- **LOW, open:** a second `from_intent` bundle imported without `?name=` gets 409, because every plan root is `PlannedWorkflow`.

**Multi-tool invariant (`0a27658`).**
- **Run:** one Agent with `calculate` + a typed tool. Both tools run, a schema-invalid reply gets exactly one repair call carrying both tools and the full tool history, and frame cost sums all calls.
- **Observability and budget:** OTel parents are well formed, and a cap one below the total fails closed.
- **Replay:** byte-identical at $0 with no HTTP.
- **No engine defect.** One documented design caveat: `BudgetMeter` reserves the largest cost seen per kind, so with *rising* per-call costs the final call can overshoot the cap by the increase.

## 4. Track C — adversarial security, isolation and leak audit

**Fixed (`3d1c4b7`).**

| Severity | Finding (offline repro) | Fix |
| --- | --- | --- |
| **HIGH** | An imported bundle's config `host` made the gateway client send `GATEWAYS_AI_TOKEN` to any host (token theft and SSRF from inside the service). Client maps also grew per host, and negative upstream costs made spend negative. | The env token goes only to the env/default gateway base; other hosts get the placeholder. `_POOLS` holds ≤ 32 bases per loop and `_CLIENTS` is memo-bounded. Costs are clamped ≥ 0; Foundry charges the cost header only. |
| **HIGH** | `allow_imports` checked only the module prefix, then followed `getattr` into the stdlib. `Fn` → `operad.ir.spec:os.sys.exit` killed uvicorn. | A checked `load()` rejects dunder segments, module hops, and objects defined outside trusted prefixes (the repro is now a 422 at import). A node's `SystemExit` becomes a node error, and the Studio run loop re-raises only `CancelledError`. |
| MED | Studio had no Host / Origin check (DNS rebinding), and `/api/workflows/import` parsed `text/plain` (CSRF) | Unknown Host gets 400 (localhost / 127.0.0.1 / ::1 / bound host / `OPERAD_STUDIO_HOSTS`); a non-JSON POST gets 415. `--service-only` has no Host / Content-Type rule (Foundry fronts it). |
| MED | Studio POSTs had no body cap | One `read_capped` (5 MiB import / 64 MiB otherwise → 413) for service and Studio |
| MED | Registry scan, `from_spec` and validation ran on the event loop per invoke / resume | Moved to a worker thread; run state stays on the loop |
| LOW | Bad generic class path gave 500; spec path segments were not URL-encoded; a retired paused log never woke its followers; two runs on one cassette could tear lines; Studio sync invoke gave 422 on `inf` | 422; `quote(..., safe="")`; wake and re-read; one lock per cassette file; `jsonable` |

**Checked clean:**
- CR/LF on all inbound and outbound headers;
- path traversal (run ids, digests, registry names, cassettes, SPA);
- `operadevil:`-style prefixes;
- tenant and caller-scope keys on Knowledge LRU / disk / coalescing and idempotency;
- ownership 404s;
- httpx follows no redirects;
- NaN / inf on service routes;
- no `pickle` / `eval` / `exec` / `yaml` / shell use;
- dependencies are only `pydantic` + `httpx`.

**Report-only (open, §6):**
- L7 shared registry namespace (`?name=` alias moves across tenants);
- L8 no shutdown drain;
- L13 growth items (per-path cassette locks, `Store._specs` / `_index`, Knowledge clients, disk cache, run files);
- L14 `ImagePart` http(s) URLs are fetched by the gateway.

## 5. LOC

| Area | Wave 17 start | Now |
| --- | --- | --- |
| Engine | 8,040 | **8,085** (+45: security +33, cache layout +10, OTel join +2) |
| Dashboard backend | 1,343 | 1,412 |
| Tests (`tests/engine`, `apps/dashboard/tests`) | — | +218 / −12 |

## 6. Open items

| # | Item | Owner |
| --- | --- | --- |
| 1 | Patch fidelity: 9/20 patches rewrote more than the flagged error despite `PATCH_RULE`; this moves fact_score both ways | engine (prompt) / orch-optim |
| 2 | ReAct turns would hit the cache only if the user's input type declares `render_last = ("steps",)`; not probed live | engine |
| 3 | Registry namespace is shared across tenants (`?name=` can move another tenant's `@draft`); `from_intent` bundles need `?name=` on import (409 otherwise) | engine / Foundry |
| 4 | No shutdown drain (lifespan); unbounded growth of cassette locks, `Store._specs` / `_index`, disk cache, run files | engine |
| 5 | `ImagePart` http(s) URLs are fetched gateway-side (SSRF surface there); restrict to `data:` / https if required | Foundry gateway / engine |
| 6 | `BudgetMeter` can overshoot the cap by the cost increase when per-call costs rise | engine (documented) |
| 7 | `operad/train/pareto.py:58` F401 unused import | orch-optim |
| 8 | Carried forward: `replay_errors` in orch-optim fit/repair; `evaluate.py` must catch `WorkflowPaused`; class-(a) synthesis omissions; Gate 4 has no Green holdout; Foundry routes not live; per-process idempotency store; auth in front of `/workflows/v1` (deploy `--service-only`). | as before |
