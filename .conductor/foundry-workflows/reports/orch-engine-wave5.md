# orch-engine — Wave 5 Completion Report

Branch `feature/workflows-engine`, based on `6c20cd9`. Commits:

| Commit | Contents |
| --- | --- |
| `9f5da54` | `IterativeRetrieve`, routed/fallback tabular gating, CLI |
| `c2b6a88` | Studio loop/hop/routing views |
| `4a6d971` | review fixes |
| `7cc1780` | rejected-SQL crash fix |
| (this report) | — |

## 1. Exit gate

| Check | Result |
| --- | --- |
| `uv run --no-sync pytest tests/ apps/dashboard/tests -q` | **273 passed in 3.5 s** |
| `pnpm typecheck && pnpm lint && pnpm build` | clean, 0 new npm deps |
| Headless Chrome: 5 rails + loop/hop/routing views | **pass, 0 console errors** (§5) |
| `uv run --no-sync python -c "import operad"` | ok |
| `uv run --no-sync operad inspect <bundle> --mermaid` | ok on a stock `IterativeRetrieve` bundle (§4); tampered copy → exit 1 `schema_drift` |
| Live `from_intent()` v5 on 4 corpora | **t2-ragbench: Gate 1 met on accuracy + cost** (p95 missed); frames still 0/6; graphrag-medical and bright ran cleanly (§2) |
| Throwaway files | deleted by literal path; session scratchpad untouched, per your instruction |

## 2. Live `from_intent()` v5

**Setup**
- Bridges `:18443` / `:18500`, never restarted. `record_missing` cassettes and `OPERAD_KNOWLEDGE_CACHE_DIR` were used.
- Goals are generic and suite-level.
- **Pairing:** t2-ragbench uses the **full paired val set** (24 ids). All of them were used in earlier waves, so it is not a fresh slice. frames, graphrag-medical and bright use **fresh** dev ids. No Baseline A exists for those three.
- **Code version:** the main t2 pass ran on `c2b6a88`. frames, medical, bright and a second t2 pass ("t2-cur") ran on the tree that became `4a6d971`.

| Corpus (n used / excl.) | Primary | Secondary | W/T/L vs A | Grounding (markers / auditor) | µUSD/sample: workflow / incl. architect / A | p50 / p95 s (v5 vs A) |
| --- | --- | --- | --- | --- | --- | --- |
| **t2-ragbench** (24 / 0) | **verified_acc 1.000 vs 0.957** | numerical_accuracy_tol 0.750 vs 0.708; retrieval_r10 0.958 | **1 / 22 / 0** | 1.00 / 23 of 24 | **346** / 460 / 653 (**−47%**) | 21.6 / 85.0 vs 30.3 / 43.8 |
| t2-cur (24 / 0, warm search cache) | verified_acc 1.000 | numerical_accuracy_tol 0.750 | 1 / 22 / 0 | 1.00 / 23 of 24 | 475 / 579 / 653 | 3.0 / 25.4 (search cache warm; not comparable) |
| frames (6 / 2, upstream 503 ×2) | judge_correct **0 / 6** | all_support_r10 0.33 (Wave 4: 0.00); gold_recall_r10 0.68 | no A | 0.83 / 5 of 6 | 1,858 / 2,111 / – | 68.7 / 108.8 |
| graphrag-medical (6 / 0) | answer_correctness 0.454; coverage 0.470 | **faithfulness 0.943**; gold_doc_cited_recall 0.389; retrieval_r10 0.806 | no A | 1.00 / 6 of 6 | 741 / 1,229 / – | 5.0 / 9.6 |
| bright (6 / 0) | ndcg10 0.113 | cited_ndcg10 0.102; recall10 0.259 | no A | 0.83 / 4 of 6 | 1,394 / 1,814 / – | 17.1 / 37.8 |

**Topologies.** Every architect run made one call (1.5–2.9k µ$, 3.3–4.7 s), passed lint with no repair, and gave an identical digest after `save`/`load`.

| Corpus | Synthesized topology |
| --- | --- |
| t2-ragbench | `HybridTabularRetrieve(routed)` → `VerifiedSynthesizer(calculate)` (not `IterativeRetrieve`) |
| frames | `IterativeRetrieve(max_hops=3, routed table)` → `VerifiedSynthesizer(calculate)` |
| graphrag-medical | `SearchScreenRead(deep)` → `VerifiedSynthesizer` |
| bright | `IterativeRetrieve` → `VerifiedSynthesizer`, chosen by the architect |

**Reading the results**
- **t2-ragbench: Gate 1 met on accuracy and cost, across both corpora now that enterpriserag passed in Wave 4.**
  - The router sent 0 of 24 samples to the SQL branch, so SQLPlanner made 0 calls.
  - The p50 beats A. The p95 tail comes from 7 of 31 hybrid searches hitting the 60 s deadline and falling back to lexical on the contended bridge. The `< 10 s` target was therefore missed.
  - With a warm search cache the workflow itself runs at 3.0 / 25.4 s. Under `4a6d971`'s "uncertain → tabular" rule, 7 of 24 samples took the tabular route (+129 µ$), still under the 550 µ$ target.
- **graphrag-medical:** the Wave 4 doc-id gap is fixed. 47 of 77 live sources map to `med_*` ids; every cited marker maps, and the 30 unmapped sources are uncited paraphrase objects. faithfulness is now 0.943.
- **frames is not solved.** All-supporting-doc recall rose from 0 to 0.33, but every hop loop ran all 3 hops without converging. The remaining failures:
  1. frames_007 crashed on SQL with an unescaped apostrophe (DuckDB 422). Fixed in `7cc1780`: rejected SQL now yields an empty `TableOut(error=…)`.
  2. Even when every gold doc was retrieved (026, 086), the narrow hop windows missed the bridge facts and the writer hedged.
  3. The HopAuditor never declared sufficiency, and on 061 its third hop re-asked an earlier query. `4a6d971` now stops repeated queries.
  - Cost is dominated by HopAuditor (703 µ$) and SQLPlanner (679 µ$) per sample.
- **bright:** retrieval is weak (ndcg10 0.113). The architect chose `IterativeRetrieve` on its own for a reasoning goal, and every sample ran all 3 hops.

## 3. Engine (what landed)

**`IterativeRetrieve(database, *, max_hops=3, top_k=8, per_hop_keep=4, tabular=None)`** → `HybridEvidence`
- Built as `_HopLoop(_Hop, until=state.sufficient, max_iter=max_hops)`, with the routed table branch running concurrently.
- One hop:
  1. `KnowledgeSearch(next_query)`.
  2. Skip handles that were already screened or read.
  3. s1-decision relevance screen.
  4. Approve relevant hits only, with no fallback reads.
  5. `KnowledgeRead`.
  6. Merge, capped at `TOTAL_CHARS = 18k` in hop order.
  7. `HopAuditor` (luna, low effort) returns `{sufficient, missing_bridge, next_query}`.
  8. A $0 `next_hop` step stops the loop on a repeated query.
- The auditor digests windows from their head when the offset is 0.
- Trainable knobs: `max_hops` (shared with `loop.max_iter`), `loop.body.search.top_k`, `loop.body.approve.keep_k`, and the auditor's task/rules.

**`HybridTabularRetrieve(tabular_mode="always" | "routed" | "fallback")`**
- `routed` (the `from_intent` default for corpora with tables): an s1-decision `Router` picks tabular vs text. Uncertain decisions (`needs_escalation`) run both branches. Criteria keys are validated against the Router labels at `build()`, so only the descriptions are trainable.
- `fallback`: a `Guard` runs SQL only when no *confident* relevant text hit exists.

**`from_intent`**
- Selects `IterativeRetrieve` only for explicit multi-hop / bridge-entity / chained / cross-article / multiple-Wikipedia-articles wording. The review narrowed an over-broad regex that captured "multiple documents" and "10-K tables and text".
- Lint rejects fixed retrieval chains for multi-hop goals.

**Platform:** a rejected SQL query (4xx) produces `TableOut(error=…)` instead of crashing the run.

**Review:** 9 findings (3 high, 5 medium, 1 low), all fixed:
- the over-broad multi-hop regex;
- the coupling between router labels and trainable criteria;
- routing ignoring the confidence/escalation flag;
- hops making junk fallback reads;
- re-screening hits already rejected;
- repeated queries not stopping the loop;
- no evidence budget across hops;
- the middle-clip digest;
- CLI tracebacks.

One accepted trade-off: a loop stopped by a repeated query reports `converged=True`.

## 4. CLI (`operad/cli.py`, 101 LOC, stdlib argparse, lazy imports)

Registered as `[project.scripts] operad = "operad.cli:main"`; one `uv sync --inexact` re-registered the package.

- **`operad inspect <bundle> [--mermaid] [--trust PREFIX]`:** loads the bundle with the digest verified, then prints `summary()`, `spec_digest`, a pinned-rules SHA-256 and, with `--mermaid`, a Mermaid diagram.
  - Live check on a stock `IterativeRetrieve("frames")` bundle: 12 nodes, 0/11 trainable, pinned `3fcd66…`, exit 0.
  - A tampered copy gives `operad: [schema_drift] spec_digest does not match content` and exit 1.
- **`operad replay <bundle> <cassette> --input '{...}' [--json]`:** a $0 deterministic replay under `cassette_context(..., "replay")`.
  - A cassette miss names the effect kind (`no recorded llm effect <hash>`).
  - Bad JSON, a missing file or invalid input exits 2 with a clean message.
- **`operad studio [--host] [--port] [--data-dir]`:** delegates to the dashboard launcher, passing only flags the user set; the default port is the dashboard's own 7860.

## 5. Studio Wave 5

**Graph projection.** `to_io_graph` `trace_stats` gains three fields, documented in the contract doc:
- `iterations` and `converged` on Loop nodes;
- `verdicts` on leaves inside a Loop body whose output produces a boolean `sufficient`/`ok`: one `[{iteration, ok, next_query?, missing_bridge?}]` entry per run.

**Graph view**
- The Loop container shows `≤K`, `n/K iter`, and a converged or amber "max_iter hit" badge.
- Hop-auditor leaves show 1-based `#i ✓/✗` chips, with the missing bridge and next query in the tooltip.
- A Router shows its selector's calibrated probability bar. Fired edges are solid; unfired edges are dashed at 35% opacity.
- A merge node is no longer wrongly dimmed when one of its inputs comes from a branch that didn't run.

**Run inspector**
- Frames are grouped by their innermost Map/Loop body.
- Iteration buttons carry ✓/✗, with a verdict list beside them.

**Headless Chrome results**
- **Seeded loop/router run (ST5):** the converged and max_iter variants each show the loop badge, chips, iteration filtering (timeline 13 → 4 rows), the decision bar, and the solid vs dashed edges.
- **Final 5-rail check at `7cc1780`:**
  - All markers present: knowledge chips, decision and entropy bars, item selector filtering, citation chip and evidence drawer, repair drawer, Pareto SVG, the benchmarks suites, and cassettes.
  - `console_errors: []`.

## 6. LOC

| Area | Wave 5 start | Now |
| --- | --- | --- |
| Engine (incl. `cli.py`) | 6,568 | 7,028 |
| tests/engine | 2,426 | 2,693 |
| Dashboard backend | 977 | 977 |
| Frontend TS/TSX | 3,200 | 3,327 |

## 7. New symbols for orch-optim / users

- **Patterns:**
  - `IterativeRetrieve` with its `HopState`, `HopAuditor`, `HopAuditIn` and `HopAudit` models.
  - `HybridTabularRetrieve(tabular_mode=...)` with `TABLE_ROUTES` and `TableRoute`.
  - `approve(..., fallback=True)`.
- **Platform:** `TableOut.error`.
- **CLI:** `operad.cli.main`.
- **Trainable surfaces:**
  - `loop.body.auditor.{task,rules}`;
  - `table.selector.decide.{criteria values, task, confidence_threshold}`;
  - `max_hops`, `loop.body.search.top_k`, `loop.body.approve.keep_k`.

## 8. Open items (Wave 6)

1. **frames / multi-hop:**
   - Hop windows are too narrow: use `KnowledgeExpand` around approved hits inside a hop.
   - The auditor is over-strict: add a sufficiency rubric and bring auditor cost down.
   - The writer hedges when facts are partial.
   - Train `loop.body.auditor` via `wf.fit()` on frames train ids.
2. **t2 p95:** the tail comes from hybrid-search deadline fallbacks on the contended bridge. Options: lower `HYBRID_DEADLINE_S` for warm pins, or go lexical-first on numeric goals. Re-measure once the bridge is uncontended.
3. **bright:** reasoning-intensive retrieval (ndcg10 0.113). Needs query rewriting toward solution concepts, not surface terms.
4. **Upstream 503s:** Cloud Compass outages and 503s cost 2 frames samples.
