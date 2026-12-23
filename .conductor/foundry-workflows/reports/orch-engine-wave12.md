# orch-engine — Wave 12 Completion Report

Branch `feature/workflows-engine`, base `6ff9394`.

| Commit | Content |
| --- | --- |
| `e1586b8` | Tracks A + C1/C2: `ConfidenceCascade`, `straggler_grace_s`, `per_source` groups |
| `e411f37` | Track B + C3: Foundry mesh nodes, `KnowledgeTableRef` fields, `execution_envelope`, `service.py` diet |
| `730bae6` | Lossless table refs: tabular `snapshot_sha256` carried; Foundry nodes accept `[T#]` aliases |
| `bebfcba` | Review fixes (9 findings + 4 low-severity) |
| `c0d2960` | ASD-STE100 docs (3 READMEs) |
| (this report) | — |

## 1. Exit gate

| Check | Result |
| --- | --- |
| `import operad, operad.eval, operad.optim, operad.train` | ok; `import operad` does not load `fastapi` |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **390 passed** (`tests/optim`: 79 passed) |
| `ruff check --select F` (engine packages, cli, `apps/dashboard`, `tests/engine`) | **0 findings** |
| `operad openapi` | OpenAPI 3.1.0; byte-identical over 2 runs; typed `Envelope` on list and import responses |
| `pnpm typecheck / lint / build` | not run: frontend not touched |
| Headless Chrome, 5 rails (seeded Studio, final code) | **pass, 0 console errors**; `/workflows/v1` rows carry `envelope`; `/healthz` 200, `/readyz` 200 |
| README Python blocks | all 6 run offline (the async tool fragment runs inside `asyncio.run`) |
| Throwaway files | removed by literal path; `/private/tmp/claude-501/{l12a,l12a2,l12b,d12,d12v}` no longer exist; `git status` clean |

## 2. Track A — `ConfidenceCascade`

**Graph.** `fast` → `check` ($0) → `escalate` (Guard).
- **`check`** reports unknown markers, non-verbatim quotes, the count of valid markers, and a normalized `confidence` (-1 for a missing, None or NaN value).
- **`escalate.then`** runs `frontier` on the original input model, with no prose re-rendering. **`escalate.otherwise`** returns fast's answer unchanged.
- **Escalation rule** (traced predicate, visible in `to_spec()`): grounding hit (if `audit_grounding`) OR `confidence < threshold` (only if `Out.confidence` is `float` or `float | None`; an `int` field is a `BuildError`) OR `cited < min_citations`.
- **Trace:** `trace.unfired["escalate"]` names the bypassed branch, and `frontier` is at `escalate.then.frontier`.
- **`threshold`:** a root hyper Parameter limited to [0, 1]. A write rebuilds the predicate. It round-trips through `save`/`load` and `from_spec`.
- **Discovery:** `named_parameters()` + `mark_trainable("threshold")`. No `parameters(trainable_only=True)` API exists; the existing `requires_grad` mechanism is what orch-optim reads.
- **Shared check:** `DraftAuditor` and the cascade use one `_grounding()` check. The cascade drops only the auditor's "no citation while evidence exists" rule. Set `min_citations=1` for cited outputs.

**Live proof.** 10 t2-ragbench holdout questions, chosen deterministically: sorted by id, verified-manifest exclusions dropped, round-robin across strata (FinQA 001/003/004/005, TAT-DQA 033/034/036, ConvFinQA 065/068/069).
- **Workflow:** the shipped `T2FinancialWorkflow`, with only the answering step swapped (`solve` and `deepen.otherwise.solve`).
- **Retrieval:** identical on both arms (warmed shared knowledge cache).
- **Comparison:** T is always-frontier `VerifiedSynthesizer`; C is `ConfidenceCascade(fast, T step, threshold=0.8)`.

**Measured per-call prices on `:18443`** (same 69-token prompt):

| Model | µ$ |
| --- | --- |
| `gpt-6-luna` (none) | 20 |
| `gpt-6-terra` / `gpt-6-sol` (low) | 20 (priced like luna: probably aliases) |
| `gpt-5.4-nano` (none) | 66 |
| `gpt-6.1-terra` (low) | 189 |
| `gpt-6.1-sol` (low) | 398 |

| Run | Pair | verified_acc T / C | Cost T → C | Escalated | e2e p50 / p95 T → C |
| --- | --- | --- | --- | --- | --- |
| 1 (brief's pair) | nano(none) → `gpt-6-terra` | 10/10 / 10/10 | 3,785 → 6,423 µ$ (**+70%**) | 2/10 questions (3/11 decisions) | 2.48 / 6.74 → 2.28 / 8.44 s |
| 2 (cost-ordered pair) | luna(none) → `gpt-6.1-terra`(low) | 7/10 / **9/10** | 29,141 → 5,441 µ$ (**−81.3%**) | 1/10 (1/11) | 2.70 / 3.13 → 2.43 / 5.50 s (−10% / **+76%**) |

**Verdict.**
- The mechanism, trace visibility and $0 byte-identical cassette replay work. Replay was checked for one escalated and one bypassed run, with the network unreachable.
- **The brief's pair cannot cut cost on this bridge.** `gpt-5.4-nano` costs more than `gpt-6-terra`. A cascade pays only when `frontier` costs well above `fast`.
- **With a cost-ordered pair:** −81% cost at accuracy parity or better. An extra teacher run scored 8/10, so the teacher is noisy; n = 10 is within noise.
- **The gate is weak.** The −81% comes mostly from luna(none) being accurate here, not from the gate catching errors. luna reported confidence 0.98–1.0 on every first answer, including a wrong one at 0.99. The only escalation came on a deepen pass at confidence 0.42.
- **Latency:** p95 is worse, because an escalation runs serially after `fast` (and here after a deepen pass). Median latency improves.
- **Next step:** a calibrated gate is the open work. Use a s1-decision verifier or the `DraftAuditor` no-citation rule, and tune `threshold` with `fit(mode="pareto")`; that needs orch-optim (§7).

## 3. Track B — Foundry mesh nodes and static envelope

**`KnowledgeTableRef`** gains `source_mode: Literal["verified_tabular", "ko_projection"] = "verified_tabular"` and `snapshot_sha256: str | None = None`. `KnowledgeTabular` now fills `snapshot_sha256` from the tabular answer.

**Mesh nodes** (`operad/platform/foundry.py`, 200 LOC).

| Node | Route | In → Out |
| --- | --- | --- |
| `PredictNode(endpoint_id)` | `POST /predict/endpoints/{id}/predict` | `PredictIn(inputs, table_ref)` → `PredictOut(predictions, model_version, cost_microusd, error)` |
| `SolveNode(snapshot_id)` | `POST /solve/snapshots/{id}/runs` | `SolveIn(payload, table_refs)` → `SolveOut(status, objective, solution, run_id, cost_microusd, error)` |
| `OfficeNode()` | `POST /office/v1/deliverables` | `OfficeIn(title, kind, sections, citations, table_refs)` → `OfficeOut(deliverable_id, download_url, citation_count, cost_microusd, error)` |

| Rule | Detail |
| --- | --- |
| Node kind | `platform` (the existing kind for service-backed nodes). The brief's `"tool"` is not in the closed `NodeKind` literal, which orch-optim's `operad/eval/seam.py` also defines. |
| Transport | One `foundry_call` over the shared `_http` pool; tenant, attribution (`operation=predict\|solve\|office`), caller and trace headers |
| Cost / budget | Priced effect kinds `predict`, `solve`, `office`. `x-uth-cost-microusd` is charged to the frame and the budget. A missing or invalid header counts as a missing cost. |
| Cassette | Key: route + body hash + tenant (when set). Token and trace headers are never in the key. $0 replay. |
| Safety | `Idempotency-Key: <effect digest>` on every POST. Retry only on connect errors and 429. The gateway token goes only to the gateway host (`FOUNDRY_URL` / `FOUNDRY_TOKEN`). |
| Tables by reference | A table input is a `KnowledgeTableRef` or a `[T#]` alias / handle. Each ref must resolve by handle to the identical ref bound in the run's sidecar, else `ValueError`. No CSV prose. |
| Office citations | Omitted: the `[C#]` markers in `sections`, resolved to full bindings. Unknown markers or aliases: `ValueError` before any paid call. |
| `fail_soft` | As Knowledge: a terminal service error gives a typed empty output with `error`, and the frame is noted `external_service: ...` |

**Live probe:** `:18443` serves no Predict, Solve or Office route; all 6 GET/OPTIONS probes returned 404. The nodes are proven offline only: respx, cassette and header-propagation tests. The `OfficeIn` shape follows the brief. The architecture doc describes a different contract (word/sheet/slides, `brief`/`evidence`/`tables`, async 202), which needs reconciling when the route ships.

**`execution_envelope(spec) -> Envelope`** (`operad/ir/views.py`). It is $0 and reads the spec only. It is shown in `operad inspect`, in `GET /workflows/v1` rows, in the `POST /workflows/v1/import` response and in the OpenAPI schema. Studio caches it per digest.

| Rule | Count |
| --- | --- |
| LLM leaf | (1 + `max_tool_rounds`), ×2 when `max_output_tokens` is set (the truncation retry) |
| `DecisionBatchScorer` | ceil(axes / 64) per item; the path goes in `per_item` |
| Knowledge search | 1 per `kinds` entry (else 1); `KnowledgeExpand` 2 × `max_docs`; `KnowledgeAsk` 2; +1 head pin per pinned database |
| Foundry node | 1 service call |
| Loop / Guard / Router / Map | body × `max_iter` / costliest branch / multi-label: all routes + merge / body once, path in `per_item` |
| Bound | `per_item` empty ⇒ every `max_*_calls` is a hard upper bound |

Example: `IterativeRetrieve("db1")` (3 hops) gives `max_llm_calls` 6, `max_knowledge_calls` 22 and `per_item ["loop.body.screen"]`. `pinned_rules_digest` equals `Module.pinned_rules_digest()`, proven by a test.

## 4. Track C — straggler-bounded fan-out, `per_source`, diet

**Mechanism** (`operad/runtime/fanout.py`: `grace(s)` scope + `bounded(aw, hit)`).
- **Trim rule:** a call still running `s` seconds after a sibling's first ≥1-hit result is cancelled and awaited, and returns None. The timer starts only for calls already running at that hit.
- **Placement:** the timer wraps only the network call, before the in-order sidecar bind (`BindTicket.turn`). A trimmed ticket still releases its turn.
- **Coverage:** `SearchScreenRead(straggler_grace_s=)` bounds the question search and the planned searches as one fan-out, and its deep reads in their own scope. `IterativeRetrieve(straggler_grace_s=)` bounds the hop's parallel document reads (`KnowledgeExpand.grace_s`); each hop has only one search.
- **Trace:** the frame stays `ok` with `error="external_service: trimmed stragglers: N"`.
- **Cassette:** a trim records a `{"__trimmed__": true}` tombstone. Replay maps it to a trim, and a real `CassetteMiss` always raises.
- **Shared fetches:** the last cancelled waiter of a shared Knowledge fetch cancels it, so no slot stays held.
- **Default:** `None` leaves behaviour and spec digests unchanged.

**Live proof.** 6 enterpriserag holdout questions, `SearchScreenRead(expand=True)` → `VerifiedSynthesizer`, one plan compiled once.
- **Isolation:** a fresh process per run and a separate empty knowledge cache per arm.
- **Order:** ABBA per question, because bridge-side caching favours the second arm.

| Arm | Wall p50 / p95 (s) | Retrieved / cited recall | Cost | Trimmed |
| --- | --- | --- | --- | --- |
| None | 32.5 / 37.7 | 1.000 / 0.528 | 4,944 µ$ | 0 |
| 5.0 | 13.9 / 32.4 | 0.972 / 0.611 | 4,703 µ$ | 7 searches |
| Δ | **−57% / −14%** | parity | −4.9% (writer variance) | |

- **Direction:** grace was faster on all 6 questions. This includes the 3 pairs where it ran first and the bridge cache favoured the None arm (−14%, −53%, −9%).
- **Recall:** all 7 trimmed runs kept retrieved recall 1.00. The one drop (0.83) was an untrimmed run: planner variance.
- **Limit:** when every search is slow (cold bridge), the timer never starts, so p95 barely moves. With n = 6 the result is not statistically significant.
- **Snapshot caveat:** the live proof ran on `730bae6`, before the review fixes (tombstones, per-batch timer start, shared-fetch cancel). Those fixes are covered offline.

**`per_source`:** `KnowledgeHits.from_wire` appends `groups[].hits` that are not already in `objects` (deduplicated by reference). It takes only hits with `excerpt_complete` and a non-null excerpt, so only verbatim content binds.

**`service.py` diet:** 353 → 326 → **333 LOC** after the review fixes. That misses the < 290 target.
- **Cut:** constants, `OrderedDict`, duplicate models, `found()`, and an `errs()` helper. No contract was lost; the review checked this.
- **Partly cosmetic:** lines over 120 characters rose from 10 to 18.
- **What remains:** typed OpenAPI models, the `WorkflowStore` Protocol and route docstrings (which become the OpenAPI descriptions).
- **Fix that added lines:** idempotent replay again caches `(status, body, headers)` and builds a fresh `Response` per send. Re-sending a stored `Response` broke gzip replay.

## 5. Review (R12: 9 findings + 4 low-severity, all fixed in `bebfcba`)

| Severity | Finding | Fix |
| --- | --- | --- |
| HIGH | Idempotent replay re-sent one stored `Response`; middleware mutated its headers (gzip replay undecodable) | cache immutable parts, fresh `Response` per send; GZip regression test |
| HIGH | Under grace, any `CassetteMiss` counted as a trim, so stale cassettes replayed silently with no evidence | trim tombstones; strict misses |
| HIGH | `confidence: float \| None` disabled the confidence rule; NaN never escalated | normalized confidence in `check`; None/NaN escalate; `int` is a `BuildError` |
| MED | `FOUNDRY_URL` without `FOUNDRY_TOKEN` sent the gateway token to another host | gateway token only for the gateway host |
| MED | POST retry on 503 could duplicate Solve runs and deliverables; a bad cost header raised after the paid call | `Idempotency-Key`; retry on connect errors and 429 only; tolerant cost parse |
| MED | Envelope `max_*` was not an upper bound (batch scorer, `KnowledgeExpand`, kinds, truncation retry) | counts from node attrs |
| MED | Table refs and Office citations were not verified against the sidecar | verify by handle; reject unknown citations |
| MED | `per_source` excerpts were bound as verbatim content | complete excerpts only |
| LOW | Trimmed shared fetch kept a Knowledge slot; run-wide grace flag; trims invisible to the Blamer; Studio recomputed envelopes on every list | waiter refcount cancel; timer per running call; `external_service:` note; per-digest cache |

## 6. LOC

| Area | Wave 12 start | Now |
| --- | --- | --- |
| Engine (`core, ir, runtime, platform, tools, agents, utils`, `__init__`, `cli`) | 7,734 | 8,277 (+543; `foundry.py` 200) |
| Dashboard backend | 1,278 | 1,282 |
| Tests (`tests/engine`, `apps/dashboard/tests`) | — | +386 / −7 |
| READMEs | 150 / 478 / 133 | 150 / 570 / 135 |

## 7. Open items

| # | Item | Owner |
| --- | --- | --- |
| 1 | **Cascade gate calibration.** Self-reported confidence is uncalibrated (luna(none) gives 0.98–1.0 even when wrong). Options: a s1-decision verifier as the gate, `min_citations=1`, or the `DraftAuditor` no-citation rule. | engine (next wave) |
| 2 | **Optimizer reach for `threshold`.** `pareto.py` calibrates only params named `confidence_threshold`, from decision frames. The blamer `credit_path` gives a selector-less Guard no owner, so no gradient reaches `threshold`. | orch-optim |
| 3 | Blamer treats Predict/Solve outputs as retrieval evidence (`node_kind="platform"`). A trim note now classifies a failing run with trims as external_service. | orch-optim |
| 4 | Budget: the first call of each new priced kind (`predict`/`solve`/`office`) reserves 0 and can overshoot `max_cost_microusd` by one call. | engine / orch-optim |
| 5 | **Model lattice:** `gpt-6-terra` / `gpt-6-sol` are priced like `gpt-6-luna` on `:18443` (probably aliases). Cost-tier experiments must use `gpt-6.1-terra` / `gpt-6.1-sol`. | program |
| 6 | **Foundry routes are not live.** Reconcile the `OfficeIn` shape with the architecture doc (async 202) and prove the nodes live when the routes ship. | Foundry / engine |
| 7 | `service.py` is 333 LOC (target < 290); further cuts would remove OpenAPI types or docstrings. | engine |
| 8 | Carried forward: idempotency store per process; auth in front of `/workflows/v1`; orch-optim `input_dump` image rebuilds; Blamer `external_service` regex; tenant in LLM effect keys; Gates 1/2 evidence. | as before |
