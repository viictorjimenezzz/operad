# Midpoint Audits — Homogenization, Speed & Foundry Contract Alignment

Generated `2026-12-23 04:15 CET` on trunk `3dc9397` (pre-Engine Wave 10 merge) by two parallel read-only Coordinator sub-agents (`3604a1ee` Codebase Homogenization Auditor, `5ce720d6` Foundry Alignment Researcher).

## 1. Engine-Owned Action Items (Wave 11 — `orch-engine`)

### 1.1 High-Leverage Speed & Cost Breakthroughs
| Target | File | Bottleneck & Fix |
| --- | --- | --- |
| Skip final-hop `HopAuditor` | `operad/agents/retrieval.py` | On final hop (`i == max_iter - 1`), `IterativeRetrieve` still calls `HopAuditor` LLM whose `sufficient`/`next_query` is discarded when `Loop` exits. Skip auditor on the last hop -> saves 1 LLM call + 1 RTT on every max-hop run. |
| Overlap baseline search with `QueryPlanner` | `operad/agents/retrieval.py` | `SearchScreenRead(expand=True, reasoning=False)` always searches original `x.query` alongside planner queries, yet waits for `QueryPlanner` first. Launch `KnowledgeSearch(x.query)` concurrently with `QueryPlanner(x)`. |
| Memoize `_prompt_hash` with tools | `operad/platform/gateways.py` | `_prompt_hash` bypasses `_PROMPT_HASH` whenever `req.tools` is non-empty, re-hashing on every tool round. Key on cached tool schema hash too; move `resolve_model` import to top-level. |
| Avoid unredacted `ImagePart` dump in `user_parts()` | `operad/core/render.py` | `user_parts()` dumps `x.model_dump(mode="json")` unredacted only to overwrite images with `"<image n>"`. Dump with `context=REDACT`. |
| Remove double `json.loads` & duplicate atomic write | `operad/platform/knowledge.py` | `_disk_read` parses JSON then `_shared` parses again; `_disk_write` duplicates `operad.utils.files.atomic_write`. Unify on `atomic_write(..., mkdir=True)` and single parse. |

### 1.2 Correctness, Security & Seam Fixes
| Area | File | Fix |
| --- | --- | --- |
| `ImagePart` typing & base64 | `operad/core/render.py`, `operad/core/llm.py` | Support `list[ImagePart] \| None` and `Sequence[ImagePart]` in `image_fields()`; accept whitespace-wrapped base64 and validate `data:` URLs cleanly. |
| `CassetteSession` + `OutputTruncated` | `operad/utils/cassette.py`, `operad/runtime/effects.py` | Record/replay `OutputTruncated` distinctly (not collapsed into `GatewayError`); handle unknown `"__error__"` names gracefully; prevent shared mutable dict corruption on `get`/`put`; skip loading JSONL in `mode="record"`. |
| `Module.stream` & `__deepcopy__` | `operad/core/module.py` | Forward `outer.slots` and `outer.cassette` in `stream()`; shield `await asyncio.wait([task])` in `finally:`; reset `_client = None` in `__deepcopy__`; add canonical `Module.pinned_rules_digest()`. |
| `to_otel_spans` & `node_frame` | `operad/runtime/trace.py`, `operad/runtime/context.py` | Check `isinstance(value, bool)` before `int` in `_attr()`; 2-pass `parent_seq` lookup; assign `seq` safely on append; emit Uthereal standard `uthereal.*` attributes alongside `operad.*`. |
| `Router` & `_ApproveDocuments` | `operad/core/operators.py`, `operad/agents/retrieval.py` | Reject `merge != None` on single-label `Router` at `build()`; guard `current_context() is None` in `_ApproveDocuments.forward`. |
| Path traversal & duplicate events | `operad/platform/registry.py`, `apps/dashboard/operad_dashboard/store.py` | Call `_check("name", name)` in `WorkflowRegistry.versions(name)`; reject `"."`/`".."` in `Store._run_path`; stop duplicating job events in both `job["events"]` and `self._events[job_id]`. |

### 1.3 DRY Homogenization (Engine Side)
- Add `extract_strings(x, *, include_numbers=False)` and `dump_json(x, *, redact=False)` in `operad/utils/` and adopt across engine + Studio.
- Replace inline `f"{type(e).__name__}: {e}"` with `operad.utils.errors.error_text(e)` across `context.py`, `tools/__init__.py`, `knowledge.py`, `scorecards.py`, `app.py`.
- Prune confirmed-dead engine exports (`OperadOutput`, `abuild`, unused `Source` `"item"`, Wave-9 `patterns.py` `__getattr__` shim if zero callers, internal `.conductor/` wave-doc links in public docstrings).

### 1.4 Uthereal Foundry Contract Alignment (`/workflows/v1`)
From `uthereal-src/services/foundry/{predict,solve,research,shared}` and `plans/foundry/`:
- Mount `/workflows/v1/*` router (`operad/platform/service.py`) with `operation_id="workflows_<noun>_<verb>"`, `Idempotency-Key`, `Prefer: respond-async` (`202` + `Location`), `X-Uth-Cost-Microusd` on sync `/invoke` AND `GET /runs/{id}`, and typed `citations` + `tables` handles for Cortex.
- Add `GET /healthz` (`200 {"status":"ok"}`) and `GET /readyz` (`200`/`503`).
- Use closed `ErrorResponse{code: snake_case, message: str, details?: dict}` on `/workflows/v1/*`.
- Upgrade SSE (`/workflows/v1/runs/{id}/events/stream`) to resumable frames (`id: <seq>`, `Last-Event-ID` / `?after=`, `: keepalive\n\n`, `Cache-Control: no-store`, `X-Accel-Buffering: no`).
- Forward `X-Uthereal-Caller-Scope`, `x-uthereal-caller`, and W3C `traceparent`/`tracestate` through `run_context` and `operad/platform/_http.py`.
- Add `operad openapi` CLI command exporting deterministic OpenAPI 3.1 JSON for `/workflows/v1/*`.
- Probe `:18500` for native Stage-2 KnowledgeQuery params (`per_source`, `exclude_sources`, `attributes`, `DescribeKnowledgeRead`); adopt only what the live bridge accepts cleanly.

---

## 2. Optim-Owned Action Items (Wave 5 — `orch-optim`)

### 2.1 High-Leverage Speed, Cost & Breakthroughs
| Target | File | Bottleneck & Fix |
| --- | --- | --- |
| **ConfidenceCascade Pareto routing** | `operad/train/pareto.py` | Beyond static model downshifting (`TIER_LATTICE`), compile a calibrated `ConfidenceCascade(fast_leaf, frontier_leaf, threshold)` (or `DraftAuditor`-triggered escalation) to hit 70–85% cost & p50 cuts at ~0.0 pp holdout loss on hard strata. |
| **1-leader KV-cache priming** | `operad/eval/evaluate.py` | `run_samples` launches all `concurrency=8` samples simultaneously on cold prompts, wasting 7× prefill. Add 1-leader warm-up delay (`OPERAD_PRIMER_MS`) matching `Map`. |
| **Parallel blame & rewrite proposals** | `operad/train/pareto.py`, `operad/train/fit.py`, `operad/train/repair.py` | Parallelize `blamer.blame()` in `pareto.py` and multi-param `propose()` in `fit.py`/`repair.py` via `asyncio.gather`. |
| **Lazy canary baseline in `repair()`** | `operad/train/repair.py` | Evaluate `base_sc` on `canary` only after confirming `proposable()` grads exist and the failing sample actually `improved` (saves up to 16 wasted runs per no-op repair). |

### 2.2 Correctness, Seam & DRY Fixes
| Area | File | Fix |
| --- | --- | --- |
| `ImagePart` redaction & skip | `operad/optim/bootstrap.py`, `operad/optim/losses/judge.py`, `operad/optim/blamer.py`, `operad/optim/rewrite.py`, `operad/train/repair.py` | Skip `ImagePart`-input frames in `bootstrap.py` (`image_fields()`); use `Sample.input` on re-invoke in `repair.py`; dump inputs with `context=REDACT` (`dump_json(..., redact=True)`) in `judge.py`, `blamer.py`, and `LeakageGuard.from_samples`. |
| `fail_soft` `external_service:` classification | `operad/optim/blamer.py` | Match `external_service:` prefix directly plus `500\|502\|504\|ReadError` (not just `503\|429\|timeout\|connection`). Remove unpopulated `stopped_by` / `trace.contracts` / unused `written` param. |
| `Budget.meter` replay & judge accounting | `operad/train/fit.py` | Subtract `out.trace.replayed_cost_microusd` when charging `Budget.meter(leaf)`; meter `RubricJudgeLoss` spend too. |
| `apply_rewrite` validation safety | `operad/optim/rewrite.py` | Catch `ValidationError`/`ValueError` on `param.write` and raise `RewriteRejected` instead of crashing `fit()`; use `Module.pinned_rules_digest()` instead of `json.dumps` with spaces. |
| `[T#]` table grounding + DRY | `operad/eval/grounding.py`, `operad/optim/losses/grounding.py`, `operad/eval/seam.py`, `apps/uthereal/` | Unify `[C#]`/`[T#]` marker/quote parser in `eval/grounding.py`; clean stale pre-merge `seam.py` docstrings & `Param.name`/`.path` mismatch; reuse `httpx.AsyncClient` pool in `apps_uthereal/retrieval.py`; adopt `extract_strings`, `dump_json`, `error_text`, `atomic_write`. |
