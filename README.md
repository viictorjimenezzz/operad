# operad

`operad` is a Python library for typed, compiled cognitive workflows over Uthereal Knowledge.
You compose `Module[In, Out]` nodes as `torch.nn` composes layers. `build()` checks every port at zero
token cost, and each workflow compiles 1:1 to a pure-JSON, content-addressed `WorkflowSpec` (no `pickle`).

Reference: [`operad/README.md`](operad/README.md) (SDK) · [`apps/dashboard/README.md`](apps/dashboard/README.md)
(Studio) · [`operad/optim/README.md`](operad/optim/README.md) (optimizer).

## Install

| Step | Command |
| --- | --- |
| Engine (Python >= 3.12; runtime dependencies `pydantic` v2, `httpx`) | `uv sync` |
| Engine + Studio | `uv sync --extra dashboard` |
| Import check | `uv run python -c "import operad"` (about 50 ms: lazy PEP 562 re-exports; first real use loads the kernel) |

## Quickstart (offline)

This example runs with no provider. `Writer.forward` replaces the LLM call. Remove the override to call
GatewaysAI with the prompt that `role`, `task` and `pinned_rules` render.

```python
import asyncio
from pydantic import BaseModel
from operad import Agent, Fn, Workflow, load
from operad.ir.spec import allow_imports

class Question(BaseModel):
    question: str

class Draft(BaseModel):
    text: str

class Answer(BaseModel):
    answer: str
    words: int

class Writer(Agent[Question, Draft]):
    role = "You answer questions in one sentence."
    task = "Answer the question."
    pinned_rules = ("Never invent facts.",)  # immutable; never trained

    async def forward(self, x: Question) -> Draft:  # offline: replaces the LLM call
        return Draft(text=f"operad answers: {x.question}")

def count(d: Draft) -> Answer:
    return Answer(answer=d.text, words=len(d.text.split()))

class QA(Workflow[Question, Answer]):
    def __init__(self):
        super().__init__()
        self.writer = Writer()
        self.count = Fn(count, input=Draft, output=Answer)

    def forward(self, x):  # traced once at build(); x is a PortProxy
        return self.count(self.writer(question=x.question))

allow_imports("__main__")  # from_spec imports classes by path: trust this script
wf = QA().build()  # zero-token port checks
out = asyncio.run(wf.invoke(Question(question="What is operad?")))
print(out.response)  # answer='operad answers: What is operad?' words=5
wf.save("qa.json")  # zero-pickle WorkflowBundle
assert load("qa.json").spec_digest == wf.spec_digest  # BuildError("schema_drift") if edited
print(wf.summary())  # Markdown table: path, class, kind, model, trainable, pinned
```

## Concepts

| Concept | Symbols | Purpose |
| --- | --- | --- |
| Module | `Module[In, Out]` | Base node: child registry, parameters, `build`, `invoke`, `to_spec`, `save`/`load`, `summary`. |
| Agent | `Agent`, `DecisionAgent`, `DecisionBatchScorer` | Cognitive leaves: one structured LLM call, or one `/v1/decisions` call (`s1-decision`). |
| Workflow | `Workflow` | Graph composite. Its sync `forward` is traced once to a static dataflow graph. |
| Operators | `Select`, `Fn`, `Sequential` (`>>`), `Parallel`, `Router`, `Guard`, `Map`, `Loop`, `ApprovalGate` | Closed set of structural composites and $0 transforms. `ApprovalGate` pauses a run until a human decides; resume replays the prefix at $0. |
| Platform nodes | `KnowledgeSearch`, `KnowledgeRetrieve`, `KnowledgeRead`, `KnowledgeTabular`, `KnowledgeAsk`, `ToolNode`, `PredictNode`, `SolveNode`, `OfficeNode` | Knowledge, tool and Foundry mesh calls as typed nodes; citations bind in `ArtifactSidecar` (`[C#]`, `[T#]`); tables travel to Predict, Solve and Office by `KnowledgeTableRef`. |
| Patterns | `SelfRefine`, `BestOfN`, `VerifiedSynthesizer`, `Debate`, `ReAct`, `SearchScreenRead`, `HybridTabularRetrieve`, `IterativeRetrieve`, `ParallelMultiHopRetrieve`, `ConfidenceCascade`, `rrf_fuse` | Higher-order graphs made of operators and leaves. Import patterns from `operad.agents` (`ParallelMultiHopRetrieve` from `operad.agents.retrieval`); `ConfidenceCascade` is also in top-level `operad`. `ParallelMultiHopRetrieve` runs parallel Hop-1 query decomposition, $0 snippet-first reads, and selective deep expansion. `rrf_fuse` is the $0 rank-fusion function. |
| Tools & MCP | `Tool`, `@tool`, `ToolNode`, `MCPClient`, `MCPTool`, `tools_from_mcp_definitions` | Typed tools (`operad.tools`) and zero-extra-dep MCP JSON-RPC 2.0 adapters (`operad.tools.mcp`). Every call records as an effect. |
| Spec | `WorkflowSpec`, `WorkflowBundle`, `WorkflowRegistry`, `from_spec`, `load` | JSON IR, SHA-256 `spec_digest`, bundles, `@alias` registry. |
| Client | `WorkflowClient`, `FoundryServiceError` | Typed async client of `/workflows/v1`: one method per route, including `from_intent`, `get_workflow`, `list_runs`, `cancel_run`, and resumable event streams. `await client.export_otlp(run_id)` posts spans to an OTLP collector (`False` on failure, never raises). |
| Intent | `Workflow.from_intent(goal, knowledge=..., tools=(), approval=False, cascade=False, foundry=(), straggler_grace_s=None)` | Goal -> 1 architect call -> $0 lint + compile -> built workflow. Opt in to tools, `ApprovalGate`, `ConfidenceCascade`, or Foundry nodes. |
| Eval & Optim | `evaluate`, `draft_loss`, `repair`, `fit` | Paired bootstrap evaluation (`operad.eval`), rubric drafting (`draft_loss`), single-trace `repair`, and dataset `fit` (`quality` and `pareto`). |
| Runtime | `run_context` (`approvals=`), `cassette_context`, `WorkflowTrace`, `BudgetExceeded`, `CassetteMiss`, `WorkflowPaused`, `ApprovalRejected` | Run scope, spend cap, record/replay, per-node trace frames. `Module.stream` yields live node events; `WorkflowTrace.to_otlp` builds OTLP/JSON spans; `await trace.export_otlp()` posts them (False on failure, never raises). |

## CLI

| Command | Purpose |
| --- | --- |
| `operad inspect BUNDLE [--mermaid]` | Print summary, `spec_digest`, pinned-rules hash, static execution `envelope` (call bounds, `per_item` kind -> paths, models, databases; `Module.envelope()` offline), Mermaid graph. |
| `operad check BUNDLE [--trust PREFIX]` | CI pre-flight: load and build the bundle offline, then print one JSON line `{ok, name, digest, nodes, pinned_rules_digest, envelope}`. Exit 0 when valid, 1 on a `BuildError` (drift, cycle, untrusted import), 2 on a file or JSON error. |
| `operad replay BUNDLE CASSETTE --input '{...}' [--json]` | $0 deterministic replay from a cassette. |
| `operad run BUNDLE --input '{...}' [--cassette PATH] [--mode ...] [--json]` | Invoke a bundle live or with a cassette (`replay`, `record`, `record_missing`). |
| `operad from-intent GOAL [--knowledge DB] [--approval] [--cascade] [--out FILE] [--json]` | Compile a workflow from a goal and optional flags, then save the bundle. |
| `operad studio [--host] [--port] [--data-dir] [--service-only]` | Start the Studio (needs `operad[dashboard]`). Includes persisted `/fit` jobs, `NodePromptInspector`, schema-driven `RunForm`, `CheckpointBanner`, `RatingBar`, and cassette filters. `--service-only` serves only `/workflows/v1`, `/healthz`, `/readyz`. |
| `operad openapi [--out FILE]` | Print the OpenAPI 3.1 JSON of the `/workflows/v1` service (needs `operad[dashboard]`; no network). Example: `operad openapi --out workflows-v1.json`. |

Bundles with classes outside `operad.` need `--trust PREFIX` or `OPERAD_TRUSTED_IMPORTS`.

## Foundry service

The Studio mounts `/healthz`, `/readyz` and `/workflows/v1/*` (list, import, invoke, runs, resume, resumable SSE events, otel, tenant erasures) beside its `/api/*`. Foundry deploys `operad studio --service-only`: only the service routes, no `/api/*`.
A run that reaches an `ApprovalGate` answers `status: "paused"`; `POST /workflows/v1/runs/{run_id}/resume` decides it (same `run_id`, prefix replayed at $0).
Each route has an `operation_id` (`workflows_<noun>_<verb>`); each error is `ErrorResponse{code, message, details}`.
Routes, headers, error codes, idempotency rules and `WorkflowClient`: [`operad/README.md` section 16](operad/README.md#16-foundry-service-operadplatformservice).
A run sends `X-Uthereal-Tenant`, `X-Uthereal-Caller-Scope`, `x-uthereal-caller`, `traceparent` and `tracestate` to
GatewaysAI and Knowledge when `run_context` sets them. Spans carry `uthereal.*` attributes.

## Environment variables

| Variable | Default | Read by | Effect |
| --- | --- | --- | --- |
| `GATEWAYS_AI_URL` | `http://127.0.0.1:18443` | model client | GatewaysAI base URL. `Configuration.host` overrides it. |
| `GATEWAYS_AI_TOKEN` | `local-benchmark-token` | model client | Bearer token. Never in effect keys or cassettes. |
| `KNOWLEDGE_QUERY_URL` | `http://127.0.0.1:18500` | Knowledge client, Studio | Knowledge query bridge. |
| `KNOWLEDGE_HARNESS_URL` | `http://127.0.0.1:18500` | Knowledge client | Harness for `KnowledgeAsk`. |
| `KNOWLEDGE_TOKEN` | `local-benchmark-token` | Knowledge client | Bearer token. |
| `UTHEREAL_TENANT` | `722917c9-4a07-8cea-8136-a856c1e7254c` | both clients | Default tenant header. `run_context(tenant=...)` overrides it per run. |
| `KNOWLEDGE_TIMEOUT_S` | `90` | Knowledge client (import) | Timeout of one search attempt. |
| `OPERAD_HYBRID_DEADLINE_S` | `18` | Knowledge client (import) | Hybrid/dense attempt deadline; `0`: no deadline. Invalid value: default. |
| `OPERAD_HEDGE_AFTER_S` | `10` | Knowledge client (import) | Start a lexical hedge after this delay; `0`: no hedge. Invalid value: default. |
| `OPERAD_KNOWLEDGE_CACHE_DIR` | unset (off) | Knowledge client | Disk cache of pinned search, read-objects, tabular answers. |
| `OPERAD_TRUSTED_IMPORTS` | unset | `from_spec`, `load` | Comma-separated import prefixes to trust (`operad` is always trusted). |
| `OPERAD_PRIMER_MS` | `400` | `Map` | Wait of items 1..n for item 0 to warm the prompt cache; `0`: off. |
| `FOUNDRY_URL` | `GATEWAYS_AI_URL` | `PredictNode`, `SolveNode`, `OfficeNode` | Base URL of the Foundry mesh nodes. |
| `FOUNDRY_TOKEN` | `GATEWAYS_AI_TOKEN` if the base is the gateway, else the local placeholder | `PredictNode`, `SolveNode`, `OfficeNode` | Bearer token. |
| `OPERAD_KNOWLEDGE_SLOTS` | `8` | slot registry | Width of the `knowledge` lane per event loop. An integer >= 1; else the default. |
| `OPERAD_ALLOWED_GATEWAY_HOSTS` | empty | `Configuration` | Extra host names or origins that `Configuration.host` may use. Other hosts raise `ValueError`. See [`operad/README.md`](operad/README.md#4-configuration). |
| `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`, `OTEL_EXPORTER_OTLP_HEADERS`, `OTEL_EXPORTER_OTLP_TRACES_HEADERS` | unset | `export_otlp` | OTLP/HTTP JSON endpoint and headers. Details: [`operad/README.md` section 12](operad/README.md#12-runtime-operadruntime). |
| `OTEL_SERVICE_NAME` | `operad` | `WorkflowTrace.to_otlp` | Default OTLP resource `service.name` when no `service_name` argument is passed. |
| `OPERAD_OTLP_AUTO_EXPORT` | unset (off) | Studio `Store` | `1` with an OTLP endpoint: each finished run pushes its trace. |
| `OPERAD_MAX_RUNS` | unset (no cap) | Studio `Store` | Finished runs kept on disk. An integer >= 1; else a warning and no cap. |
| `OPERAD_STUDIO_HOSTS` | unset | Studio | Extra `Host` names that Studio answers. |
| `OPERAD_DATA_DIR` | `.operad-studio` | Studio `create_app()` | Studio data directory. |
| `OPERAD_BENCHMARKS_DIR` | `benchmarks/foundry_workflows` | Studio | Scorecard JSON root. |
| `OPERAD_CASSETTE_DIR` | `<data-dir>/cassettes` | Studio | Cassette root. |

"(import)" means: the value is read once, when `operad.platform.knowledge` is imported.

## Layout

| Path | Contents |
| --- | --- |
| `operad/core` | `Module`, `Agent`, parameters, `Configuration` + tiers, `Workflow` + `PortProxy`, operators, prompt rendering |
| `operad/ir` | `RefExpr`/`FieldMap`/`PredicateExpr`, `WorkflowSpec`/`WorkflowBundle`, views (`to_mermaid`, `to_io_graph`), `from_intent` |
| `operad/runtime` | `run_context`, `BudgetMeter`, effects, `WorkflowTrace`, model-lane slots |
| `operad/platform` | `GatewaysAI`, Knowledge client + nodes, `ArtifactSidecar`, `WorkflowRegistry`, Foundry service router (`service.py`), `WorkflowClient` (`client.py`) |
| `operad/agents` | Leaves (`leaves.py`), patterns (`patterns.py`), retrieval patterns (`retrieval.py`) |
| `operad/tools` | `Tool`, `@tool`, `ToolNode`, `calc.calculate`, `mcp` (`MCPClient`, `MCPTool`, `tools_from_mcp_definitions`) |
| `operad/utils` | Cassettes, errors, hashing, atomic files, `lazy_exports` (lazy package re-exports) |
| `operad/eval`, `operad/optim`, `operad/train` | Evaluation, textual-gradient optimizer, `repair`/`fit` |
| `apps/dashboard` | Studio: FastAPI backend + React SPA |
| `apps/uthereal` | Uthereal integration app (workspace member) |
| `benchmarks/foundry_workflows` | Benchmark harness, baselines, results |
| `tests/engine`, `tests/optim`, `tests/train` | Offline tests (`FakeLeaf`, cassettes) |

## Tests and verification

| Command | Scope |
| --- | --- |
| `uv run --no-sync pytest tests/engine -q` | Engine invariants, offline |
| `uv run --no-sync pytest apps/dashboard/tests -q` | Studio backend, offline (`make test-dashboard`) |
| `uv run pytest tests/ -q` | Full offline suite (`make test`) |
| `bash scripts/verify.sh` | Engine + Studio tests, then frontend typecheck and build when `pnpm` and `node_modules` exist (`make verify`) |

Offline tests use `FakeLeaf` (`tests/engine/conftest.py`). Keep live provider tests under `tests/integration`,
gated by `OPERAD_INTEGRATION`.
