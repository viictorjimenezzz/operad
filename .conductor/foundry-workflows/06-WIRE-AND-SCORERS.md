# Live Loopback Bridge & `"Benchmark"` Scorer Wire Reference (`06-WIRE-AND-SCORERS.md`)

> Verified live against `127.0.0.1:18443` (`gateways-ai-live-bridge`) and `127.0.0.1:18500` (`knowledge-storage-live-bridge`). Zero secrets on disk; tokens minted in memory by `/Users/viictorjimenezzz/Documents/uthereal/plans/foundry/benchmarks/harness/bridgectl.sh`.

---

## 1. Gateway Shim (`http://127.0.0.1:18443`)

- **Headers:** `Authorization: Bearer local-benchmark-token`, `Content-Type: application/json`, `x-uth-attribution: tenant=722917c9-4a07-8cea-8136-a856c1e7254c;operation=<op_name>`.
- **Exact Cost & Cache Accounting:** Non-streaming responses carry header `x-uth-cost-microusd` AND JSON body `uth`:
  - `uth.cost_microusd.total` (int micro-USD), `uth.usage.{input, cache_read, cache_write, output, reasoning}`.
  - Streaming SSE injects `uth` into the terminal `response.completed` / final chunk before `[DONE]`.
- **Live Pricing Lattice on `:18443` (`GlobalStandard`, always trust live `uth.cost_microusd.total`!):**
  - `s1-decision` (`decision-1-1-prod`): **`$0.042` / `$0.00`** per 1M in/out, 15k RPM / 15M TPM, **up to 64 questions per `/v1/decisions` call**!
  - `gpt-6-luna` (`gpt-6-luna-prod`): **`$0.10` / `$0.50`** (`$0.01` cached), supports `/v1/responses` & `/v1/chat/completions`. **GOTCHA:** `gpt-6-luna` rejects `temperature=0` with HTTP `400` — omit `temperature` on Luna (and handle 400 fallback gracefully)!
  - `gpt-5.4-nano`: `$0.20` / `$1.25` | `gpt-5.4-mini`: `$0.75` / `$4.50` | `gpt-6.1-terra`: `$1.00` / `$5.00` | `gpt-6.1-sol`: `$2.00` / `$10.00`.
- **`POST /v1/decisions` Contract:**
  - Req: `{"model": "s1-decision", "state": {...}, "questions": {"q1": {"type": "choice", "instructions": "...", "criteria": {"a": "...", "b": "..."}}, "q2": {"type": "noul", "instructions": "..."}}}`.
  - Res: `{"model": "decision-1-1-prod", "answers": {"q1": {"choice": "a", "probabilities": {"a": 0.91, "b": 0.09}}, "q2": {"noul": 0.98}}, "usage": {...}, "uth": {...}}`.
- **`POST /v1/responses` & `POST /v1/chat/completions`:** Pass content-addressed `prompt_cache_key` (`f"operad:{node_class}:{sha256(static_prefix)[:16]}"`) to maximize `uth.usage.cache_read`.

---

## 2. Knowledge + Harness Shim (`http://127.0.0.1:18500`)

- **Headers:** `Authorization: Bearer local-benchmark-token`, `X-Uthereal-Tenant: 722917c9-4a07-8cea-8136-a856c1e7254c` (plus optional `X-Knowledge-User`).
- **Database ID Resolution:** Bridge accepts **slug** (`legalbench-rag`, `t2-ragbench`, `enterpriserag`, `graphrag-medical`, `bright`, `frames`, `graphrag-novel`), **Native UUID**, or **Cloud UUID** and echoes back what was sent.
- **Core Routes:**
  - `GET /knowledge/databases/{db}/head` $\to$ immutable publication pin (`publication_id`, `revision`, `source_snapshot_sha256`).
  - `POST /knowledge/search` $\to$ `{database_id, publication_id?, query, mode: "hybrid"|"lexical"|"dense", model?, source?, attributes?, per_source?, limit: 1..100}` $\to$ `{id_tenant, revision, source_snapshot_sha256, objects: [{reference, record_kind, content, serialized}], groups, source_contexts, truncated, warnings}`.
  - `POST /knowledge/read` $\to$ `{database_id, publication_id?, request: {operation: "search_objects"|"object"|"provenance"|"relationships"|"hierarchy"|"source_excerpt"|"list_objects"|"aggregate", ...}}`.
  - `POST /knowledge/read-objects` $\to$ `{database_id, publication_id?, references: [ref_dict, ...]}` (LRU cached, batched).
  - `POST /knowledge/read-source` $\to$ `{database_id, publication_id?, source: {id_database, id_datasource}, start_order: 0, limit: 1..50}`.
  - `GET /knowledge/tabular/{overview,schema}?database_id=...` & `POST /knowledge/tabular/query` (`{database_id, sql: "SELECT ...", parameters: [], max_rows: 1..1000}` over `t2_ragbench_financials`, `enterpriserag_operations`, `graphrag_medical_regimens`, `frames_multihop_entities`).
  - `POST /harness/sessions` (`201`) $\to$ `POST /harness/runs` (`202` with `{run_id, session_id, text, grounded: true}`) $\to$ poll `GET /harness/runs/{id}` or SSE `GET /harness/runs/{id}/events/stream` $\to$ `GET /harness/runs/{id}/result` (`{text, citations: {resolutions: [{marker, status, binding: {handle, revision, source_snapshot_sha256, reference}, source: {title, excerpt}}]}}`).
- **Canonical Citation Handle Formula:**
  `knowledge-cite-` + `sha256(json.dumps({"version": "knowledge-citations.v1", "revision": rev, "source_snapshot_sha256": snap, "reference": ref}, sort_keys=True, separators=(",", ":")))[:24]`.

---

## 3. Critical Doc-ID Alignment & Disjoint Splits (`U = /Users/viictorjimenezzz/Documents/uthereal`)

- **Doc-ID Map:** Map `id_datasource -> filename.removesuffix(".md")` using `$U/bench-import/prod/<corpus>-single/source-descriptions.json`:
  - `legalbench-rag` (`714` docs), `frames` (`2,523` docs), `graphrag-medical`, `enterpriserag` (`docmap.json` / `dsid_*`): **100% aligned** with `bench-hub/exports`!
  - `t2-ragbench`: Live Cloud has `t2full_*`/`t2p2doc_*` (use `$U/bench-import/analysis/t2-ragbench/wave12-full23088q/questions_23088.jsonl` + `full300/questions.jsonl` for retrieval+accuracy; `export90` works for `numerical_accuracy_tol`).
  - `bright`: Live Cloud has Phase-2 `bright2_*` (use `bright_p2_dev32.json` & `wave11-192q`).
- **Verified Disjoint Splits:**
  - **LegalBench-RAG:** `val = legalbench-rag_dev24.json` (24 Qs); `holdout = export96 - dev24` (72 Qs, all in live Cloud!); `train =` stratified slice from `official_legalbench_rag_mini_776.json` (`mini776 - exp96 = 747` disjoint Qs, joining `answers.scored.jsonl` + `$U/bench-import/evals/legalbench-rag/dataset/benchmarks/*.json`).
  - **T2-RAGBench:** `val = t2-ragbench_dev24.json` (24 Qs) or 24-Q slice of `full300` joined with `questions_23088.jsonl`; `holdout = export90 - dev24` (66 Qs) + disjoint `full300` holdout; `train =` disjoint stratified slice from `questions_23088.jsonl` (>22,900 disjoint Qs with `gold_answer` + `t2full_*` doc IDs!).
  - **EnterpriseRAG:** `dev100` (`100` unique `qst_*` IDs in `$U/bench-research/archive/eng232v2-terra-solo-8f4383f2a1/dev100/ENG232V2-STOCK-terra-solo/answers.jsonl`) split into `train (70)` + `val (30)`, with **`holdout400 = full/questions.jsonl - dev100` (`400` Qs)** strictly untouched!

---

## 4. Exact `bench-hub/scorers/*.py` Call Contracts & macOS Gotchas

- **`legalbench-rag_scorer.py`** (pure stdlib, sync): `score(q_row, record, corpus_dir)` $\to$ **`union_char_f1`**, `cited_char_f1`, `doc_recall`. `record` needs `{answer, cited_doc_ids, retrieved_doc_ids, cited_excerpts: [{doc_id, excerpt, start?, end?, spans?}]}`.
- **`t2-ragbench_scorer.py`** (pure stdlib, sync): `score(q_row, record, corpus=None)` $\to$ **`numerical_accuracy_tol`** (0/1), `alt_gold_match`, `retrieval_r10`, `failure_tags`.
- **`bright_scorer.py`** (pure stdlib, sync): `score(q_row, record)` $\to$ **`ndcg10`**, `cited_ndcg10`, `all_support10`.
- **`frames_scorer.py`** (async, LLM judge): **MUST set BEFORE import:** `FRAMES_JUDGE_URL=http://127.0.0.1:18443/v1/chat/completions` and `FRAMES_JUDGE_CA=/etc/ssl/cert.pem` (macOS has no `/etc/ssl/certs/ca-certificates.crt`!). Returns `judge_correct`, `all_support_cited`.
- **`enterpriserag`:** Fact-coverage rubric over `answer_facts: list[str]` + abstention check on `question_type == "info_not_found"` + `cited_recall` / `zero_extra` over `expected_doc_ids`.
- **Dependencies already in `operad/uv.lock`:** `httpx`, `openai`, `pydantic`, `pyyaml`, `ruamel-yaml`, `pytest`, `pytest-asyncio`, `respx`, `numpy` — zero extra packages needed!
