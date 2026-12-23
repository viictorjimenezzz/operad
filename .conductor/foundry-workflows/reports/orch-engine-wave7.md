# orch-engine — Wave 7 Completion Report

Branch `feature/workflows-engine`, based on `3b19a6b`.

| Commit | Content |
| --- | --- |
| `b49cd29` | E2/E6/E7/E9/E10 seam items + cost cuts |
| `d8b5f51` | review fixes + hygiene |
| `43c5761` | ASD-STE100 docs |
| (this report) | Wave 7 report |

## 1. Exit gate

| Check | Result |
| --- | --- |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **317 passed in 3.6 s** |
| `pnpm typecheck && pnpm lint && pnpm build` | clean (no frontend change this wave) |
| `uv run --no-sync python -c "import operad"` | ok |
| `ruff check --select F` (engine packages, `cli.py`, `apps/dashboard`, `tests/engine`) | **0 findings** |
| README code blocks | quickstart and SDK snippet run offline on the final code |
| Live bright cost cut | **accuracy up (ndcg10 0.685), cost −34%** (target −45..−55% missed) |
| Live frames cost cut | **cost −51%** (target met); accuracy 0.20 on n=5 (inconclusive) |
| Stray files | none in the repo; the session scratchpad was not touched |

Temp outputs of my doc-snippet check (`calc.jsonl`, `qa.json` in the repo root) were deleted by literal path before the commit.

## 2. Seam items (orch-optim Wave 2 §7)

| Item | Change (file) | Semantics |
| --- | --- | --- |
| **E2** | `runtime/effects.py`, `utils/cassette.py` | A failed `GatewayError`/`KnowledgeError` effect records `{"__error__": <base class>, "message", "status"}`. In `replay`, the same exception type is raised again, with `str` and `status` unchanged. In `record_missing`, a recorded error is retried live and a later success wins. Failures are never charged to the budget or cached. Tool failures were already recorded as `__tool_error__` responses. |
| **E6** | `platform/knowledge.py` | Every Knowledge node takes `fail_soft=False`. A service error (status 0/408/429/5xx) sets the frame to `status="error"`, `error="external_service: KnowledgeError: knowledge 503: …"` and returns the empty output; `TableOut.error` gets the same text. Client errors (other 4xx) always raise. `fail_soft` is written to the spec only when True, so existing digests do not change. |
| **E7** | `knowledge.py`, `agents/patterns.py` | `KnowledgeSearch(source=(id_database, id_datasource), kinds=(model, …))` runs one search per kind. Results are interleaved rank by rank, then cut to `top_k`. `source` is checked to be a pair (the live bridge rejects a datasource-only filter: verified). `SearchScreenRead` passes both through. `approve` ranks on `primary_axis` (default `transferable_mechanism` if present, else `relevance`), validated at build. Receipt titles fall back to `metadata.title`. |
| **E9** | `core/config.py`, `core/agent.py` | One `REASONING_EFFORTS` table, matched by model family (see below). `Configuration` raises `ValueError`; `Agent.build` raises `BuildError("invalid_spec")`. `"minimal"` is removed. |
| **E10** | `tools/__init__.py` | The tool cassette key is name + sha256(args/output schema, description, `fn.__qualname__`) + input. There is no module path, so replay is the same under `python script.py` and `python -m pkg.script`. A docstring edit changes the key (documented). |

E9 live probe on `:18443`, 12 tiny calls:

| Model family | Accepted `reasoning_effort` | `none` | `minimal` |
| --- | --- | --- | --- |
| luna, terra | none, low, medium, high, xhigh, max | 200 | 400 |
| mini, nano | none, low, medium, high, xhigh | 200 | 400 |
| sol | low, medium, high, xhigh, max | 400 | 400 |

**Action for orch-optim:** the Blamer still misses 500, 502 and the 504 poll timeout. One-line change at `operad/optim/blamer.py:75`:

```
_EXTERNAL = re.compile(r"^external_service:|\b(?:503|429)\b|time[d ]?\s?out|connection", re.I)
```

## 3. Cost cuts: live verification (same 8 ids as Wave 6, re-runs, cold caches)

Setup:
- Run on HEAD `b49cd29`, before the review fixes.
- Empty `OPERAD_KNOWLEDGE_CACHE_DIR` and `record_missing` cassettes.
- Concurrency 3; the bridge was not restarted.
- Goals: the Wave 6 generic texts.

**bright**: `SearchScreenRead(reasoning=True)` → `VerifiedSynthesizer`. QueryPlanner on luna/low. 8 of 8 samples scored.

| Metric | Wave 7 | Wave 6 | Δ |
| --- | --- | --- | --- |
| ndcg10 (target ≥ 0.50) | **0.685** | 0.553 | +0.132 |
| cited_ndcg10 / recall10 | 0.432 / 0.887 | 0.393 / 0.75 | up |
| Grounding (markers / auditor) | 1.00 / 8 of 8 | 1.00 / 8 of 8 | = |
| µ$/q | **901** | 1,357 | **−33.6%** (target −45..−55%) |
| QueryPlanner µ$/q | 137 | 723 | **−81%** |
| Screen + writer µ$/q | 380 + 384 | 634 (all non-planner) | now the cost floor |
| p50 / p95 s | 7.9 / 16.0 | 5.8 / 9.6 | cold run |

- The planner cut worked. The screen (s1-decision over 3–4 queries × hits) and the luna writer now dominate cost.
- One outlier (165, writer 1,085 µ$) sets the max latency.
- Next levers: screen fewer items (`top_k`), and cap the writer's output length.

**frames**: `IterativeRetrieve(tabular_mode="fallback")` → `VerifiedSynthesizer`. HopAuditor luna/none. Scored 5 of 8; 035, 049 and 051 were excluded after Cloud Compass 503 on the first run and the one retry.

| Metric | Wave 7 (n=5) | Wave 6 | Δ |
| --- | --- | --- | --- |
| judge_correct (target ≥ 0.40) | 0.20 (1 of 5) | 0.40 (n=5) / 0.33 (n=6) | inconclusive at n=5 |
| all_support_r10 | 0.40 | 0.60 / 0.33 | — |
| µ$/q | **906** | 1,851–2,205 | **−51% to −59%** (target met) |
| HopAuditor µ$/q | 258 | 645–670 | −61% |
| SQLPlanner µ$/q | 204 (fired 1 of 5) | 547–878 (fired 5 of 6) | −63% to −77% |
| p50 / p95 s | 93.8 / 174.1 | 98.8–102.4 / 137.5–141.8 | — |

frames failure modes:
- **016:** wrong bridge entity despite full retrieval.
- **021:** fallback SQL returned 0 rows and the writer answered "no rows". The hop-1 confidence gate added in `d8b5f51` targets this case. It is not re-measured.
- **037, 079:** retrieval misses.
- Accuracy is unresolved at this sample size. It needs a larger frames slice with `wf.fit()` on train ids, not more hand-tuning on dev ids.

## 4. Review (12 findings, all fixed in `d8b5f51`)

| Severity | Finding | Fix |
| --- | --- | --- |
| HIGH | Fallback SQL skipped on numeric goals; gated on "any window" | `compile_plan` keeps `routed` when `numeric(plan, goal)`. The fallback gate reads hop 1's confident screen (`HopState.relevant`). |
| HIGH | Pre-Wave-7 `IterativeRetrieve` specs crashed with KeyError | A missing `tabular_mode` is inferred from the children. |
| MED-HIGH | `kinds` dropped later kinds when the first filled `top_k` | Rank-by-rank interleave. |
| MED | Tool key collision between same-name/same-schema tools | Hash adds description + qualname. |
| MED | Blamer missed most service errors; `fail_soft` swallowed 4xx | `external_service:` marker; `fail_soft` only covers service errors; regex handed to orch-optim (§2). |
| MED | Fail-soft empty table looked like a real 0-row table | `TableOut.error` set. |
| MED | `approve` axis depended on dict order after `canonical_json` | Explicit default + build-time check. |
| LOW | Envelope replay failed for exception subclasses or a missing `status` | Base class name stored; `status` optional. |
| LOW | `source="ab"` was split into characters | Checked to be a pair. |
| LOW | Effort table matched version prefixes; build raised `ValueError` | Family match; `BuildError` at build. |
| LOW | Docstring edits change tool keys | Documented. |
| DRY | Duplicate empty-table / source-filter builders | `empty_table()`, `source_filter()`. |

Caveat: the hop-1 gate adds `HopState.relevant` and removes `loop.finalize`. Real Wave 6 bundles that contain `IterativeRetrieve` now fail with `BuildError("schema_drift")` instead of loading. This follows the zero-backwards-compatibility mandate. Rebuild them with `from_intent` or re-save them.

## 5. Docs (ASD-STE100) and hygiene

| File | Lines | Content |
| --- | --- | --- |
| `README.md` | 141 | Purpose, install, a verified 40-line offline quickstart (`Workflow` + `Agent` subclass, `build`, `save`/`load`, `summary`), concept/CLI/env-var (all 15)/layout/test tables |
| `operad/README.md` (new) | 287 | SDK reference in 15 table-first sections: Module API, Agent fields, parameters + constraints, `Configuration` + reasoning table, operators, tracing rules, leaves, patterns + knobs, Knowledge nodes (`fail_soft`/`source`/`kinds`), sidecar, `from_intent`, runtime (budgets, cassettes incl. error envelopes, `prompt_registry`, slots, hedged search), tools, bundles + trusted imports, CLI |
| `apps/dashboard/README.md` | 107 | Run commands, data-directory layout, env vars, 5 rails, all 25 endpoints (method/path/purpose), status codes, frontend commands, tests |

The docs writer checked:
- every code block run offline;
- every symbol grepped;
- 25/25 routes against `app.py`;
- every env-var default read from code.

I re-ran both blocks after the fix commit. Code mismatches the writer reported, now fixed:
- `KnowledgeExpand`, `QueryPlanner`, `MechanismQueries` and `SCREEN_AXES` were not exported.
- `KNOWLEDGE_TIMEOUT_S` crashed the import on a bad value; it now goes through `_env_seconds`.
- `operad-dashboard --data-dir` ignored `OPERAD_DATA_DIR`.
- The `spec.py` docstring wrongly said already-imported classes load without trust.
- `BuildReason "not_built"` was never raised.
- The `cassettes-refresh` Makefile target set an env var that nothing reads.
- Stale "501" text remained in the Studio contract doc and in a test docstring.

Not changed:
- `OPERAD_INTEGRATION` / `tests/integration/` are named by `AGENTS.md`; that file is outside my boundary.
- `operad/{benchmark,metrics}/` contain only untracked `__pycache__`.

Engine LOC: 7,282 → 7,458. tests/engine: 2,884 → 3,081. Dashboard backend: 1,037 (unchanged).

## 6. Open items (Wave 8)
1. **bright cost floor:** the screen (380 µ$/q) and the writer (384 µ$/q). Cut screen items, cap writer output, and use `wf.fit(mode="pareto")`.
2. **frames accuracy:** needs a larger slice and `wf.fit()` on train ids (auditor sufficiency, writer no-hedge rules, hop-1 gate).
3. **Blamer:** the regex change in §2 (orch-optim).
4. **Bridge:** Cloud Compass 503s excluded 3 of 8 frames samples again. Bridge-side retry, cancellation and caching are needed for stable live numbers.
