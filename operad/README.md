# `operad` SDK reference

Install and quickstart: [root README](../README.md). Optimizer: [`optim/README.md`](optim/README.md).
Terms: a **module** is a `Module[In, Out]` instance; a **node** is one module in a workflow tree; a **port** is the
`input` or `output` pydantic model of a module; a **run** is one `run_context`.
`import operad` takes about 2 ms (cumulative, `python -X importtime`): names re-export lazily (PEP 562, `operad.utils.lazy.lazy_exports`). The first real use loads the kernel.

## 1. `Module` API (all nodes inherit it)

| Member | Behavior |
| --- | --- |
| `build() -> Self` | Recursive and idempotent. Does zero-token checks: port types, router labels, strict output schemas, reasoning effort. A `Workflow` traces its `forward` here. |
| `await invoke(x)` | Calls `build()`, validates `x` (model or dict), runs in the current `run_context` (else opens one). Returns `WorkflowOutput`. Any exception out of `invoke` (budget, upstream, rejected approval, pause) carries `.partial`: the run so far, as `WorkflowPaused.partial`. |
| `async for ev in m.stream(x, **ctx_kw)` | `invoke(x)` in its own `run_context(**ctx_kw)`; yields events as nodes run. See section 12. |
| `await m(x)` / `await m(**fields)` | Outside a trace: same as `invoke`. Inside `Workflow.forward`: records a step and returns a `PortProxy`. |
| `to_spec()` / `spec_digest` | Pure-JSON `WorkflowSpec`, SHA-256 `spec_digest`. Cached per change version. |
| `Workflow.from_spec(spec)`, `operad.from_spec` | Rebuild from a spec, dict or JSON string. Checks a present digest and each port JSON schema (`schema_drift`). |
| `save(path, **metadata) -> Path` | Atomic zero-pickle `WorkflowBundle` (spec + `operad_version`, `created_at`). |
| `Module.load(path)`, `operad.load` | Rebuild a saved bundle. A missing or wrong digest raises `BuildError("schema_drift")`. |
| `summary()` | Markdown table: path, class, kind, resolved model, trainable/total parameters, pinned rule count. |
| `to_mermaid()` / `to_io_graph()` | Mermaid flowchart / Studio graph (`operad.ir.views`). |
| `named_parameters()`, `parameters()` | Dotted paths (`loop.body.search.top_k`) to `Parameter` objects. |
| `mark_trainable(*globs)` / `freeze_parameters(*globs)` | Set `requires_grad` on paths that match an `fnmatch` glob (no glob: all). Return `self`. |
| `all_pinned_rules()` | `{path: pinned_rules}` for nodes that have pinned rules. |
| `pinned_rules_digest()` | SHA-256 (`sha256_hex`) of `all_pinned_rules()`: one fingerprint that proves no pinned rule moved. `operad inspect` prints it. |
| `await evaluate(...)`, `await repair(...)`, `await fit(...)` | Lazy calls to `operad.eval.evaluate`, `operad.train.repair`, `operad.train.fit`. |
| `a >> b` | `Sequential(a, b)`. |

`WorkflowOutput` fields: `response` (also `.output`), `run_id`, `spec_digest`,
`hash_content`, `latency_ms`, `input_tokens`, `cached_input_tokens`, `output_tokens`, `cost_microusd`,
`citations` (`VerifiedCitationBinding` list), `artifacts` (`{"tables": [...], "files": [...]}` when tables or files exist), `trace`.

## 2. `Agent` (cognitive leaf)

One structured LLM call per invocation. Set fields as class attributes or as constructor keywords.

| Field | Default | Trainable | Notes |
| --- | --- | --- | --- |
| `input`, `output` | from `Agent[In, Out]` | no | Pydantic models. Open dicts or `Any` in `output` fail `build()` (strict output). |
| `role`, `style`, `context` | `""` | no | Static prompt sections. |
| `task` | `""` | `text` | Static prompt section. |
| `rules` | `()` | `rules` | Bullet list. |
| `examples` | `()` | `examples` | `Example(input, output, sample_id, tags)`. |
| `pinned_rules` | `()` | never | Copied to a tuple at construction. A later write raises `AttributeError`. |
| `config` | `Configuration()` | `config` | A write drops the bound model client. |
| `tools` | `()` | no | `Tool` objects. See section 13. |
| `max_tool_rounds` | `4` | no | Tool rounds, then one tool-free call. |

Prompt layout: the system prefix holds `role`, `pinned_rules`, `output_schema`, `style`, `context`, `task`,
`rules`, `examples` in this order. Its hash gives `prompt_cache_key` (`operad:<Class>:<sha16>`). The user
message is `<input>{sorted JSON}</input>`. Fields that the input model lists in `render_last` go last; when set off
their default (a `PatchIn` patch turn) they render at the default there and in one trailing `<update>{JSON}</update>`
user message, so the request extends the first turn's prompt whole (the bridge KV cache reuses nothing less).
To run offline, override `async def forward(self, x)`; the root README quickstart does this.
Output parsing: the first JSON object, decoded from the first `{` that decodes (a non-JSON brace in a preamble is skipped); markdown fences, preamble and trailing text are ignored. A reply that fails schema validation gets ONE repair turn through `_generate`. The repair request has the last request sent (tool history, tools, a raised cap), the bad reply and its error `loc: type` list (no pydantic message text). It has a new effect key, is charged and is recorded in cassettes. With tools the repair may run its own tool rounds. A second failure raises `ValidationError`. A truncation retry (section 11) happens at most once per invocation and later calls keep the raised cap. Max LLM calls per `Agent` invocation: `2 x (1 + max_tool_rounds)`, + 1 when `config` sets `max_output_tokens` (section 16).

### Images (`ImagePart`)

| Item | Rule |
| --- | --- |
| Fields | `url`, `data_base64`, `media_type="image/png"`, `detail` (`low`, `high`, `auto`). `media_type` must be `image/<subtype>`. Exactly one of `url` / `data_base64`, else `ValueError`. `src`: `url` or the `data:` URL. |
| URL | `url` is a `data:` URL or an `https://` URL (no DNS lookup). A `data:` URL must be `data:image/<subtype>[;param=value]*;base64,<data>`; other media types (for example `data:text/html`) are rejected. An `https://` URL has no userinfo. Its host is a global IP literal (not NAT64 `64:ff9b::/96`; IPv4-mapped addresses are checked as IPv4), or a dotted name whose last label is letters only. So `127.1`, `0177.0.0.1`, `0x7f.0.0.1` and `169.254.43518` are rejected. A name that ends in `.localhost`, `.local` or `.internal` is rejected. `ValidationError`: http, file, ftp or other schemes. |
| Base64 | `data_base64` and the payload of a `data:` URL must be valid base64. Whitespace or newlines inside it are removed (stored unwrapped). A `sha256:` ref is rejected (re-run from the raw input). A `data:` URL that is not `data:image/<subtype>;base64,<data>`: `ValueError`. |
| Where | Top-level input fields typed `ImagePart`, `list[ImagePart]` or `Sequence[ImagePart]`, each also `\| None`. Any other input shape with an image, or any image in `output`: `BuildError("port_mismatch")` at build. |
| Rendering | The prompt dump redacts images (`context=REDACT`): no base64 is serialized for the text. The text JSON holds `"<image n>"` (1-based, render order). `agent.request(x)` gives the user content as `[{"type": "text"}, {"type": "image", "url", "detail"}, ...]`. `/v1/responses` sends `input_text` + `input_image`; `/v1/chat/completions` sends `text` + `image_url`. |
| Keys | Effect keys and trace dumps hash each `data:` URL (from `url` or `data_base64`) as `sha256:<hex>` (`blob_ref`): no base64 in keys, cassettes or traces. |
| Trace | `TraceFrame.input_dump` and `output_dump` hold the `blob_ref` (`model_dump(context=REDACT)`). Do not rebuild inputs from them: use the raw input. |

```python
from pydantic import BaseModel
from operad import Agent, ImagePart

class Look(BaseModel):
    question: str
    pages: list[ImagePart]

class Seen(BaseModel):
    text: str

class Reader(Agent[Look, Seen]):
    role = "You read page images."
    task = "Answer from the images."

reader = Reader().build()
x = Look(question="Total?", pages=[ImagePart(data_base64="iVBORw0KGgo=", detail="low")])
print(reader.request(x).messages[1]["content"])  # no network
# [{'type': 'text', 'text': '<input>\n{"pages":["<image 1>"],"question":"Total?"}\n</input>'},
#  {'type': 'image', 'url': 'data:image/png;base64,iVBORw0KGgo=', 'detail': 'low'}]
```

Image and tool chain: the first agent reads the figures from the image. The second agent calls `calculate`
for each value. A cassette line holds a `sha256:` ref for the image, not the base64.

```python
from pydantic import BaseModel
from operad import Agent, ImagePart
from operad.tools.calc import calculate

class Table(BaseModel):
    image: ImagePart
class Figures(BaseModel):
    revenue_2023: float
    revenue_2024: float
class Growth(BaseModel):
    revenue_yoy_pct: float

read = Agent(input=Table, output=Figures, task="Copy each figure exactly as printed.")
calc = Agent(input=Figures, output=Growth, task="Use calculate: round(pct_change(old, new), 2).", tools=[calculate])
flow = (read >> calc).build()  # no network. Live: await flow.invoke(Table(image=ImagePart(data_base64=b64)))
```

## 3. Parameters

| Factory | Parameter class | `kind` | Constraint keywords |
| --- | --- | --- | --- |
| `text(default)` | `TextParameter` | `text` | `max_length` (`TextConstraint`) |
| `rules(default)` | `RuleListParameter` (tuple) | `rules` | `max_count`, `item` (`ListConstraint`) |
| `examples(default)` | `ExampleListParameter` | `examples` | - |
| `config(default)` | `ConfigurationParameter` | `config` | - |
| `floating(default)` | `FloatParameter` | `float` | `min`, `max` (`NumericConstraint`) |
| `hyper(default, choices)` | `HyperParameter` | `hyper` | `choices` (`ChoiceConstraint`) |
| `criteria(default)` | `CriteriaParameter` | `criteria` | - |

Declare a parameter as a class attribute (`top_k = hyper(8, (4, 8, 16))`). A plain subclass value
(`task = "..."`) changes the default. Write with `p.set(v)`; a constraint violation raises `ValueError`.
`requires_grad` is `False` by default and is not part of `spec_digest`.

## 4. `Configuration`

Frozen pydantic model, `extra="forbid"`. Fields (default): `backend` (`"gateways_ai"`), `model` (`"gpt-6-luna"`;
name or tier alias), `host` (`None`: `GATEWAYS_AI_URL`; see `OPERAD_ALLOWED_GATEWAY_HOSTS` below), `api` (`"responses"` or `"chat"`), `reasoning_effort`
(`None`), `temperature` (`None`; ignored for `gpt-6-luna*`), `max_output_tokens` (`None`), `timeout_s` (`120.0`).

| Tier alias (`TIERS`) | Model | Accepted `reasoning_effort` |
| --- | --- | --- |
| `decision` | `s1-decision` | none accepted: the client drops the field |
| `nano` | `gpt-5.4-nano` | `none` to `xhigh` |
| `fast`, `mini` | `gpt-5.4-mini` | `none` to `xhigh` |
| `balanced`, `luna`, `thinking_low` | `gpt-6-luna` | `none` to `max` |
| `thinking_high`, `terra` | `gpt-6.1-terra` | `none` to `max` |
| `frontier`, `sol` | `gpt-6.1-sol` | `low` to `max` (no `none`) |

An effort that the model does not accept raises `ValueError` at construction and at `build()`.

| Env var | Default | Rule |
| --- | --- | --- |
| `OPERAD_ALLOWED_GATEWAY_HOSTS` | empty | Comma-separated host names (`gw.example.com`) or origins (`https://gw.example.com:8443`). A `Configuration.host` is valid only if its origin (scheme://host:port) is the gateway origin (`GATEWAYS_AI_URL`, default `http://127.0.0.1:18443`), or its origin or host name is in this list. The comparison ignores case. Any other host: `Configuration` raises `ValueError`. A bundle with such a host fails `POST /workflows/v1/import` with `422 invalid_request` and makes 0 HTTP calls. The model client checks the host again when it resolves it. A tenant bundle cannot send model calls, tenant headers or caller headers to an internal URL (SSRF). It cannot reflect upstream error bodies from it. |

## 5. Operators

| Operator | Signature | Semantics |
| --- | --- | --- |
| `Select` | `Select(In, Out, **paths)` | $0 projection. `paths` are dotted paths into the input (`"a.0.b"`). |
| `Fn` | `Fn(func, *, input, output)` | $0 sync or async function. Serialized by import path. |
| `Sequential` | `Sequential(*modules)`, `a >> b` | Runs in order. `build()` checks each output against the next input. |
| `Parallel` | `Parallel(merge=None, **branches)` | Same input to all branches, concurrent. Output `{branch: out}` or `merge` of it. |
| `Router` | `Router(selector, routes, merge=None)` | Selector output `label: Literal[...]` runs one route; `labels: list[Literal[...]]` runs several (then `merge`). Labels must equal route names (`router_miss`). |
| `Guard` | `Guard(when, then, otherwise)` | `when` is a lambda traced to a `PredicateExpr`. Both branches share ports. |
| `Map` | `Map(body, *, concurrency=None)` | `MapIn{items}` to `MapOut{items}`. Same body, no clones. Item 0 warms the prompt cache (`OPERAD_PRIMER_MS`) when a `(model, prompt_cache_key)` is cold (`prime_once`, section 12). |
| `Loop` | `Loop(body, *, until, max_iter)` | Do-while over `body: S -> S` until `until(state)`. A loop that hits `max_iter` sets `converged=False` on its frame. `max_iter < 1`: `BuildError("invalid_spec")`. |
| `ApprovalGate` | `ApprovalGate(input, *, prompt="Approve to continue.")` | `In -> In` human checkpoint. See below. |

A failing branch cancels its siblings; the first error propagates unwrapped.

### `ApprovalGate`

A run passes the gate only with a decision for its `node_path`: `run_context(approvals={node_path: decision})`.

| Item | Rule |
| --- | --- |
| Decision | `{approved, comment?, override?, checkpoint_id?}`. `approved: True` passes `In` on. `override` replaces `In` fields only (extra keys: `ValidationError`). Any other `approved`: `ApprovalRejected`. |
| No decision | `WorkflowPaused(checkpoint_id, node_path, payload, prompt)`. `checkpoint_id` = sha256(`node_path`, `payload`). A decision whose `checkpoint_id` differs (payload changed) also pauses; an absent one matches any payload. |
| `WorkflowPaused` | `BaseException`: no `except Exception` (fail-soft, tool wrappers) swallows it. `.partial`: the run so far as `WorkflowOutput` (`response` `None`; trace, cost, citations, tables). |
| `ApprovalRejected` | `RuntimeError`; service error code `conflict`. Nothing after the gate runs. |
| Trace, stream | The gate frame has `status="paused"`. `Module.stream` ends with `run_paused` (`output`, `checkpoint`) instead of `run_end`. Inside an outer run it re-raises `WorkflowPaused`. |
| Resume | Invoke the same workflow on the same input under the paused run's cassette (`record_missing`) with the decision. The prefix replays at $0 with identical `[C#]` / `[T#]`; only later nodes run live. |
| Limits | A gate inside `Map` / `Loop`, or in a graph child called twice: `BuildError("invalid_spec")`. A nested run does not inherit `approvals`. |
| Envelope | `Envelope.has_checkpoints` is true when the spec holds a gate. |

```python
import asyncio
from pydantic import BaseModel
from operad import ApprovalGate, Fn, WorkflowPaused, run_context

class Doc(BaseModel):
    text: str

gate = ApprovalGate(Doc, prompt="Send it?")
flow = (Fn(lambda d: {"text": d.text.upper()}, input=Doc, output=Doc) >> gate).build()

async def main():
    try:
        await flow.invoke(Doc(text="hi"))
    except WorkflowPaused as p:  # BaseException; p.partial holds the run so far
        print(p.node_path, p.prompt, p.payload)  # 1 Send it? {'text': 'HI'}
    decision = {"approved": True, "override": {"text": "OK"}}
    async with run_context(approvals={"1": decision}):
        print((await flow.invoke(Doc(text="hi"))).response)  # text='OK'

asyncio.run(main())
```

## 6. `Workflow` tracing rules

Write a sync `def forward(self, x)`. `build()` calls it once with a `PortProxy`. Later calls do not run it.

| Rule | Detail |
| --- | --- |
| Ports | `class W(Workflow[In, Out])` sets `input` and `output`. |
| Children | Assign modules as attributes. A call to an unregistered module raises `trace_failed`. |
| Whole port | `self.a(x)` binds a `RefExpr`; types must be compatible. |
| Keywords | `self.a(q=x.question, k=5)` builds a `FieldMap`; constants must be plain JSON valid for the field. Do not mix both forms. |
| Proxy access | `.field` and `[i]` extend the reference; a missing field raises `port_mismatch`. |
| Output | Return a proxy, or a dict that maps output fields to proxies or constants. |
| Control flow | `if`, `for`, `len`, `str`, `in` on a proxy raise `payload_branch`. Use `Router`, `Guard`, `Map` or `Loop`. |
| Predicates | `==`, `<`, `>=` ... on proxies build `PredicateExpr`; combine with `&`, `\|`, `~`. |
| Reuse | A second call of one child is step `name#2`. |
| Graph check | `from_spec` and `build` reject a graph in these cases: its steps form a cycle, or a step is unknown or repeated. They also reject a reused child numbered out of order (`a#3` needs `a`, `a#2` before it), a step that reads `state`, and `depends_on` that differs from the bindings (or names a later step). The error is `BuildError("invalid_spec", path=<step>)`. `from_spec` also rejects edges whose `parent` is no node (`invalid_spec`). Every binding (loaded ones too) passes the tracer's port checks: a missing field, an incompatible type or an invalid constant is `port_mismatch`. All before any provider call. `Loop` back-edges are legal. |
| Execution | Independent steps run concurrently; a step with one producer that feeds only it runs in the same task. |

`BuildError.reason` values: `payload_branch`, `port_mismatch`, `router_miss`, `not_serializable`,
`schema_drift`, `invalid_spec`, `trace_failed`.

## 7. Leaves (`operad.agents`)

| Leaf | Ports | Notes |
| --- | --- | --- |
| `Reasoner`, `Extractor` | caller sets `input`/`output` | Generic reasoning / faithful extraction. |
| `Classifier(labels)`, `RouteClassifier(routes)` | `TextIn` -> `{rationale, label: Literal}` | `RouteClassifier` is a `Router` selector. |
| `FactFilter` | `FilterIn{query, facts}` -> `FilterOut{rationale, keep}` | `keep`: 0-based indices. |
| `EvidencePlanner` | `QuestionIn` -> `EvidencePlan{rationale, queries}` | - |
| `Critic` | `CritiqueIn{question, candidate}` -> `Critique{critique, score}` | `score` in [0, 1]. |
| `HopAuditor` | `HopAuditIn{question, evidence, searched}` -> `HopAudit{missing_bridge, sufficient, next_query}` | `luna`, `reasoning_effort="none"`. A reply unparsable after the repair turn returns `sufficient=True` (the loop stops and keeps its evidence) and stamps the frame `hop audit unparsable (fallback: stop)` (status ok; a node fault for blame, not `external_service:`). A flagged truncation (`OutputTruncated`) does the same. |
| `Safeguard` | `TextIn` -> `SafetyVerdict{reason, category, allowed}` | - |
| `DecisionAgent` | `TextIn` (or `input=`) -> `DecisionOut` | One `/v1/decisions` choice. Parameters: `task`, `rules`, `criteria` (label -> description), `confidence_threshold` (0.70), `config` (`decision`). |
| `DecisionBatchScorer` | `BatchIn{items, context}` -> `ScoredBatchOut` | Items x `axes` (`{axis: {instructions, criteria}}`), <= 64 questions per call, chunks concurrent. |

`DecisionOut`: `choice`, `confidence`, `probabilities`, `entropy` (nats), `needs_escalation`
(`confidence < confidence_threshold`).

## 8. Patterns (`operad.agents`)

Each pattern is a traced graph (`composite_kind="pattern"`) of plain operators. Leaves are never cloned.
Import every name from `operad.agents`. Retrieval patterns (`ParallelMultiHopRetrieve` included), `QueryPlanner`, `SQLPlanner` and `rrf_fuse` live in `operad.agents.retrieval`.

| Pattern | Constructor | Behavior and knobs |
| --- | --- | --- |
| `SelfRefine` | `(generator, critic, refiner, *, stop_score=0.85, max_iter=3)` | Generate, then Loop(critique -> Guard(score >= `stop_score`)). A passing first draft costs 0 refiner calls. |
| `BestOfN` | `(generator, judge, *, n=3)` | Map(generate -> judge) over one generator; argmax `score`, first max wins. |
| `VerifiedSynthesizer` | `(draft_agent, patch_agent=None, *, max_iter=2)` | Loop(write -> `DraftAuditor`) until `audit.ok`. The writer input subclasses `PatchIn[Out]` (`draft`, `audit`). The output is the draft that the audit checked: each bound range or list marker is one tag per alias (`ArtifactSidecar.expand`). This step is $0 and adds no graph node, so the spec digest does not change. The writer frame keeps the text that the writer wrote. |
| `DraftAuditor` | `()` | $0. It audits `ArtifactSidecar.expand(draft)`, so a bound range or list (`[C33–C36, C27]`) is not an error and uses no patch turn. Errors: unknown `[C#]`/`[T#]`, a range or list marker that stays after the expansion (`[C1-C99]` with `C99` unbound; not in inline code), no citation while evidence exists, quote (>= 20 chars) not verbatim. One error lists all range and list markers; the patch turn writes one tag per alias. Warnings: typed conflicts. |
| `Debate` | `(proposers, critic, synthesizer, *, rounds=1)` | Loop(Parallel proposers -> critic) -> synthesizer. Proposer input declares `feedback: str`. |
| `ReAct` | `(reasoner, tools, *, max_steps=4)` | Reasoner output: `label: Literal[<tools>, "finish"]`, `args_json: str`. Returns the last decision. A reasoner input can subclass `Scratchpad` (`from operad import Scratchpad`; also `operad.agents`; default field `steps`). It sends turn 1's exact prompt + one trailing `<update>` with the steps. Turns 2..N then reuse turn 1's cached prefix (live 3-turn: turns 2-3 cached 97.6% / 95.9%, 1,188 -> 543 µ$). |
| `SearchScreenRead` | `(database, *, top_k=16, keep_k=8, exceptions=False, expand=False, deep=False, reasoning=False, source=None, kinds=None, primary_axis=None, straggler_grace_s=None, per_source=None, min_keep=0)` | Search -> 1 `DecisionBatchScorer` screen -> approve <= `keep_k` -> read. See flags below. |
| `HybridTabularRetrieve` | `(database, *, catalog="", tabular_mode="always")` | `KnowledgeRetrieve` windows `[C#]` + `SQLPlanner` -> `KnowledgeTabular` rows `[T#]`. Output `HybridEvidence{evidence, table}`. |
| `IterativeRetrieve` | `(database, *, max_hops=3, top_k=8, per_hop_keep=4, tabular=None, tabular_mode="fallback", straggler_grace_s=None, dual_search=False, per_source=None, parallel_queries=False, snippet_first=False, digest_chars=None, selective_expand=False)` | Loop(search -> drop seen -> screen -> read -> merge -> auditor) until sufficient or a repeated query. The final hop skips the auditor (`max_hops - 1` audits). `parallel_queries=True` adds `QuestionDecomposer` and `MultiHopAuditor` with concurrent `Map` search; `snippet_first=True` uses $0 `KnowledgeRead` (default `digest_chars=1200`); `selective_expand=True` runs one final `KnowledgeExpand(max_docs=2)` only on flagged aliases. Output `HybridEvidence`. |
| `ParallelMultiHopRetrieve` | `(database, *, max_hops=3, top_k=8, per_hop_keep=4, tabular=None, tabular_mode="fallback", straggler_grace_s=None, dual_search=False, per_source=None, digest_chars=1200)` | `IterativeRetrieve` preset with `parallel_queries=True`, `snippet_first=True`, `digest_chars=1200`, and `selective_expand=True`. |
| `ConfidenceCascade` | `(fast, frontier, *, confidence_threshold=0.8, verify_criteria=(), audit_grounding=True, require_citation_when_evidence=False, min_citations=0)` | `fast` -> [`verify`] -> $0 `check` -> `Guard` `escalate`. Escalates to `frontier` (on the original input) or keeps `fast`'s answer. See the cascade table below. |
| `QueryPlanner` | `(*, reasoning=False)` | `fast` model. `Queries{lexical, conceptual}`; with `reasoning`: `MechanismQueries{mechanisms, lexical}` on `luna`/`low`. |
| `SQLPlanner` | `()` | One DuckDB `SELECT` over the catalog in `context`. |

| `SearchScreenRead` flag | Effect |
| --- | --- |
| `exceptions` | Adds the `authority_or_exception` screen axis. Exceptions rank first. |
| `expand` | Searches the question + 2 `QueryPlanner` queries (`Map`), merges hits. Without `reasoning`, the question search runs concurrently with the planner (no duplicate search when the planner repeats the question). |
| `reasoning` | Implies `expand`. Mechanism queries; screens on `transferable_mechanism`. |
| `merge.screen_k` | Knob (`hyper`, default 16; choices 8, 12, 16, 24, 32). With `expand`: the screen reads only the top `screen_k` fused hits. |
| `deep` | Reads with `KnowledgeExpand` around approved hits; approval ranks source documents (`approve.min_docs`). |
| `straggler_grace_s` | See "Straggler grace" below. `None` (default): no trim. |
| `per_source` | Keep <= N hits per source document (also `IterativeRetrieve`, `KnowledgeSearch`). Sent to the bridge; enforced locally after fusion, on an over-fetch of `min(3 * top_k, 100)`. Default `None`: off. |
| `min_keep` | `approve.min_keep`: when fewer hits pass the screen, backfill by the approve score, never past `keep_k` (`min_keep > keep_k`: `BuildError`). Default 0: off. |
| fail-soft (`SearchScreenRead`, `IterativeRetrieve`) | Their Knowledge search nodes (and `deep` / hop reads) are built with `fail_soft=True` (section 9). A `503` on one query keeps the sibling citations; if all fail, the writer abstains. A client `4xx` still raises. Part of the spec: it is in `spec_digest`. |
| `dual_search` (`IterativeRetrieve`, `KnowledgeSearch`) | Each search also runs `lexical`; lists fuse with `rrf_fuse`, cut to `top_k`. Default off. |

| Live result (all three knobs stay off) | Arms | Outcome |
| --- | --- | --- |
| `frames`, 10 questions | base vs `dual_search` + `per_source=2` | `gold_recall_r10` 0.619 -> 0.589; judge 3/10 -> 2/10; Knowledge calls +48%. |
| `enterpriserag`, 10 hard questions | base / `min_keep` / `min_keep` + `per_source` | `retrieved_recall` 1.00 on every arm; `min_keep` backfilled once in 20 runs; `fact_score` 0.564 / 0.573 / 0.491. |
| `frames`, 10 questions (after the over-fetch fix) | base vs `per_source` | `gold_recall_r10` 0.617 -> 0.622; `all_support_r10` 0.40 -> 0.20; judge 4/10 -> 3/10. |

| `tabular_mode` (node `table_gate`) | SQL branch runs when |
| --- | --- |
| `always` | Always, concurrent with the text search. |
| `routed` | A `DecisionAgent` labels the query `tabular`, or is uncertain. |
| `fallback` | No text window is confidently relevant (`IterativeRetrieve`: hop 1's screen has no confidently relevant hit; SQL runs after the hops). |

`rrf_fuse(ranked_lists, *, k=60, key=identity) -> list` ($0, `operad.agents`) fuses ranked lists (Reciprocal Rank Fusion).

| Item | Rule |
| --- | --- |
| Score | `sum(1 / (k + rank))` over the lists that rank the item. `rank` starts at 1. |
| Duplicates | `key` identifies an item; the first occurrence stays. A repeat inside one list counts once. |
| Order | Descending score. A tie keeps first-appearance order, read rank by rank across the lists. |

| `ConfidenceCascade` item | Rule |
| --- | --- |
| Paths | `fast`, `check`, `escalate`, `escalate.then.frontier`. `fast` and `frontier` need the same ports (`BuildError` otherwise). |
| Escalate when | Any of: `check` finds an unknown `[C#]`/`[T#]` marker or a non-verbatim quote (`audit_grounding`); `check.uncited` (`require_citation_when_evidence`: evidence exists, no citation); cited markers < `min_citations` (only when > 0); the confidence gate below. |
| Confidence gate | With `verify_criteria`: `verify.needs_escalation` (`confidence < confidence_threshold`). Else, when `Out.confidence` is `float` or `float \| None`: `check.needs_escalation` (`None` and NaN escalate). `int` without `verify_criteria`: `BuildError`. No `confidence` field and no `verify_criteria`: no gate. |
| `confidence_threshold` | Hyper in [0, 1] on the gate node: `verify.confidence_threshold` with `verify_criteria`, else `check.confidence_threshold`. Find it with `named_parameters()`; train it with `mark_trainable("<path>")`. A write rewires the predicate. `threshold` is not a constructor argument. |
| `verify_criteria` | 1..64 criteria (`BuildError` otherwise): one s1-decision pass/fail call (`/v1/decisions`) over bounded state: `question` (string leaves, <= 2000 chars), `answer` (no `confidence`), `evidence` (cited markers only: <= 8 x 1200 chars). `VerifyOut`: `confidence` = min P(pass); `criteria` = P(pass) per `c0..cN`; a missing answer is P(pass) 0. |
| Calibration | `fit(mode="pareto")` calibrates `<path>.verify.confidence_threshold` from the `verify` decision frames. The self-confidence gate (`check.confidence_threshold`) is not calibratable. |
| Cost | Fast path: 1 call. `trace.unfired == {"escalate": ["escalate.then"]}` shows the bypassed `frontier`. |
| Pitfall | A fast answer with no citation passes the grounding rule. Set `min_citations=1` for cited outputs. |

Live (22 hard questions, `t2-ragbench` + `enterpriserag`, 5 wrong fast answers): the `verify` gate at 0.75 caught 2 (precision 0.29, recall 0.40); self-confidence < 0.75 caught 0. Its ranking was weak (AUROC 0.48 vs 0.87). Calibrate with `fit(mode="pareto")` on your own data before you rely on it.

| Live result (`VerifiedSynthesizer`, writer) | Outcome |
| --- | --- |
| Patch-turn prompt cache | The gateway reuses a cached prefix only at message boundaries: an earlier prompt + appended messages hits about 99%; a prompt that differs inside a message gets 0, even with a 6.6k-token identical prefix. Patch turns therefore send the exact draft prompt + one trailing `<update>` message. First-send cache went 0% -> 93% and cost went 836 -> 262 µ$ per patch on the 10 hardest enterpriserag questions. Patch success went 19/20 -> 20/20. fact_score is unchanged within noise. |
| `PATCH_RULE` | Copy every unflagged draft sentence verbatim; change only the citation, quote or claim the audit errors name. Live (6 hard enterpriserag questions, 2 runs): exact preservation 9/12 -> 11/12, audit ok 12/12, 0 vetoes, patch cache ~93%; fact_score neutral; patches ~20% costlier (longer drafts). |
| Evidence distillation before the writer (10 hardest `enterpriserag` questions, replayed retrieval) | 0.687 vs 0.662 (noise band ±0.05) at +29% cost. No lift; not shipped. |

```python
import asyncio
from pydantic import BaseModel
from operad import ConfidenceCascade, Fn


class Q(BaseModel):
    text: str


class A(BaseModel):
    text: str
    confidence: float


fast = Fn(lambda q: {"text": q.text, "confidence": 0.5 if "?" in q.text else 0.9}, input=Q, output=A)
frontier = Fn(lambda q: {"text": "frontier answer", "confidence": 1.0}, input=Q, output=A)
cc = ConfidenceCascade(fast, frontier, confidence_threshold=0.8).mark_trainable("check.confidence_threshold").build()
for text in ("sure", "unsure?"):
    out = asyncio.run(cc.invoke(Q(text=text)))
    print(out.response.text, out.trace.unfired)  # sure {'escalate': ['escalate.then']} / frontier answer {'escalate': ['escalate.otherwise']}
```

### Straggler grace

`straggler_grace_s` bounds a fan-out (`operad.runtime.fanout.grace` / `bounded`). Default `None`: no trim.

| Rule | Detail |
| --- | --- |
| Trim | A call still running `s` seconds after the first hit of a sibling that ran alongside it is cancelled and adds no hits. A hit before the call started never counts. |
| `SearchScreenRead` | Trims the question search and planned searches (with `expand`). `deep` reads use `read.grace_s` in their own scope. |
| `IterativeRetrieve` | Sets `KnowledgeExpand(grace_s=)` on each hop's document reads (`loop.body.read.grace_s`). A hop's single search has no sibling. |
| Trace | The enclosing frame keeps `status="ok"` and gets `error="degraded: trimmed stragglers: N"`. This is not an outage: the OTLP span status is OK and has no `uthereal.error.code`. |
| Cassette | A recording keeps a tombstone per trimmed effect. Replay trims exactly those calls (`Trimmed`); any other miss raises `CassetteMiss`. A tombstone counts only inside a grace scope (also under `record_missing`). |
| Live (6 enterpriserag questions, `straggler_grace_s=5.0`) | Wall p50 32.5 -> 13.9 s, p95 37.7 -> 32.4 s; retrieved recall 1.000 -> 0.972; 7 searches trimmed. |

Trainable knob paths (examples): `search.top_k`, `approve.keep_k`, `max_hops`, `loop.body.read.max_docs`, `loop.body.audit.otherwise.auditor` (the `HopAuditor`; `audit.then` is the final-hop pass-through).
Use `named_parameters()` for the full list.

## 9. Platform nodes (`operad.platform`)

All take `database` (slug or UUID) and `fail_soft=False`. With `fail_soft`, a terminal service error (`operad.utils.is_external_error`:
status 0, 408, 429 or 5xx, a timeout or an httpx transport error; not a client 4xx, `OutputTruncated` or `CassetteMiss`) sets the frame `status="error"` and `error="external_service: ..."` and returns the empty output
(`TableOut.error` carries the same text). Client errors (other 4xx) always raise. A run fetches each database head
pin once.

| Node | Ports | Hyper knobs (default, choices) | Notes |
| --- | --- | --- | --- |
| `KnowledgeSearch` | `KnowledgeQuery{query}` -> `EvidenceSet{items, receipts}` | `top_k` (8; 4/8/16/32), `mode` (`hybrid`; `lexical`, `dense`) | Tier 1: receipts only. `source=(id_database, id_datasource)`, `kinds=(model, ...)` filters; `dual_search=False`, `per_source=None` (see section 8). |
| `KnowledgeRetrieve` | `KnowledgeQuery` -> `VerbatimSet{windows}` | `top_k` (4), `mode` | Tier 2 windows of the top hits in one call. |
| `KnowledgeRead` | `ReadRequest{aliases, focus}` -> `VerbatimSet` | - | No network. Drops unknown aliases. |
| `KnowledgeExpand` | `ReadRequest` -> `VerbatimSet` | `per_doc` (12), `max_docs` (6), `window_chars` (2400) | Import from `operad.platform.knowledge`. One source-scoped search per document: the first `max_docs` documents (`source_of`) each get a focus-ranked `DocumentElement` search (a record-type source, `FEW_ELEMENTS`, also an unfiltered one). Hits bind as new `[C#]`s; each document returns <= `DOC_CHARS` (all <= `TOTAL_CHARS`) of `window_chars` windows, approved first, then by rank, in reading order. Other approved aliases, and those of reads `grace_s` trimmed (`fanout.grace`), get their plain focused window (as `KnowledgeRead`). |
| `KnowledgeTabular` | `TabularQuery{sql}` -> `TableOut{alias, columns, rows, truncated, error}` | `max_rows` (200; 50/200/1000) | Rejected SQL (a client 4xx) returns `error`, not an exception; 408 / 429 raise (external). |
| `KnowledgeAsk` | `AskQuery{question}` -> `AskOut{text, aliases}` | `depth` (`quick`; `standard`) | Harness answer; markers remap to `[C#]`. |

`KnowledgeSearch` / `KnowledgeRetrieve` read a `per_source` answer too: `objects`, then each `groups[].hits` entry not already in `objects` (same `reference`) whose `excerpt_complete` is true and `excerpt` is set. Its `excerpt` is the verbatim `content`. A partial or missing excerpt never binds.

Foundry mesh nodes (`from operad import PredictNode, SolveNode, OfficeNode`; also in `operad.platform`). `node_kind="platform"`. Each call is one priced effect (`predict` / `solve` / `office`).

| Node | Ports | Endpoint | Notes |
| --- | --- | --- | --- |
| `PredictNode(endpoint_id, *, workspace="account", fail_soft=False)` | `PredictIn{inputs, as_of, version, explain, max_cost_microusd, tier}` -> `PredictOut{endpoint_id, version, predictions, spent_microusd, cost_microusd, error}` | `POST /predict/endpoints/{endpoint_id}/predict` | Sends `X-Uthereal-Workspace` when no caller scope; reads JSON `spent_microusd` or header. |
| `SolveNode(snapshot_id, *, fail_soft=False)` | `SolveIn{inputs, id, time_limit, async_run}` -> `SolveOut{status, objective, solution, run_id, state, cost_microusd, error}` | `POST /solve/snapshots/{snapshot_id}/runs` | Polls `202` on `GET /solve/jobs/{run_id}`; unmetered (`uses_gateways=False`). |
| `OfficeNode(*, fail_soft=False)` | `OfficeIn{kind, brief, title, evidence, tables, files, max_cost_microusd}` -> `OfficeOut{build_id, state, doc_id, provenance, spent_microusd, cost_microusd, error}` | `POST /office/v1/deliverables` | `kind`: `word`, `sheet`, `slides`; polls `202` on `GET /office/v1/deliverables/{build_id}`; sends `.to_wire()` handles. |

| Foundry rule | Detail |
| --- | --- |
| Base URL | `FOUNDRY_URL`, else `GATEWAYS_AI_URL`, else the gateway default. |
| Token | `FOUNDRY_TOKEN`. Unset: `GATEWAYS_AI_TOKEN` only when the base is the gateway's; else the local placeholder. Never another service's secret. |
| Cost | `x-uth-cost-microusd` (a non-negative integer) is charged to the frame and `BudgetMeter`; a `cost_microusd` in the response body is ignored. Missing: the call is charged its reservation and fails closed under a cap. A cassette replays it at $0. |
| Keys | Route + body hash (+ tenant when set). Never the token or caller/trace headers. |
| Idempotency | Each POST sends `Idempotency-Key: <effect digest>`. |
| Retry | 3 attempts (0.5 s, 1 s), only unsent requests: connect error, 429. |
| `fail_soft` | As Knowledge nodes: a terminal error (not a client 4xx other than 408/429) sets `error="external_service: ..."` and returns the empty output. |
| Table refs | A `KnowledgeTableRef` (must equal the bound one) or a `[T#]` alias / handle, verified against the sidecar. Unknown or changed: `ValueError` before any call. |
| Office citations | `citations=None`: the `[C#]` markers in `sections`. A list: bound aliases or handles. Unbound: `ValueError`. The request carries the full bindings. |

`KnowledgeTableRef` (`operad.platform.sidecar`): `handle`, `alias`, `pin`, `sql`, `columns`, `rows`, `source_mode` (`verified_tabular` or `ko_projection`), `snapshot_sha256` (carried from the tabular answer; `None` when absent). `StorageFileVersionRef`: `handle` (`storage-file-<24 hex>`), `alias` (`F#`), `file_id`, `version_id`, `sha256`, `filename`, `content_type`, `size_bytes`, `metadata`. `ArtifactSidecar.is_bound(alias_or_handle)` tests a citation; `is_file_bound` tests a file.

`configure_transport(kind, factory)` (`operad.platform`, `operad.platform._http`): registers (or clears with `None`) a custom `httpx.AsyncClient` factory `(base_url) -> AsyncClient` for `kind` in `("gateways", "knowledge", "foundry")` (`"gateways_ai"` aliases `"gateways"`). Host apps inject Entra-signed or pinned-CA transports here without forking clients.

| Client | Timeouts and retries | Sharing and caches |
| --- | --- | --- |
| `knowledge_client()` | Lanes: `knowledge` (search), `knowledge-hedge`, `knowledge-read` (read, harness), `knowledge-local` (head, tabular); limits in section 12 (Slots). Search `KNOWLEDGE_TIMEOUT_S`, read 30 s, head/tabular 15 s. A 503 retries after 2, 5, 10, 10 ... s, for <= 60 s. Hybrid/dense: `OPERAD_HYBRID_DEADLINE_S`; a lexical hedge starts after `OPERAD_HEDGE_AFTER_S`, only when a `knowledge` slot is free (a full search lane is not hedged). A lexical answer sets `fallback_mode="lexical"`. | Identical concurrent requests share one call. Pinned answers: LRU (256); release memo (`_releases`): LRU (1,024); disk cache with `OPERAD_KNOWLEDGE_CACHE_DIR`. |
| `client_for(config)` (GatewaysAI) | `timeout_s`; 429, 5xx and connect errors retry after 0.5 s and 1 s (3 attempts). `GATEWAYS_AI_TOKEN` goes only to the env/default gateway; any other `config.host` gets the local placeholder token. A reported cost below 0 counts as 0. | One client per (host, api, timeout, tenant, token fingerprint), at most 1024; at most 32 pooled base URLs per event loop (the oldest is dropped and closed 300 s later). |

## 10. `ArtifactSidecar` (per-run evidence ledger)

`ctx.sidecar` holds every binding of a run. Aliases `C1..` (passages), `T1..` (tables), and `F1..` (storage files) follow call-start
order, so live runs and replays mint the same aliases.

| Member | Behavior |
| --- | --- |
| `bind(pin, reference, *, text, title, section_path, metadata)` | Mint or return a `VerifiedCitationBinding`. Handle: `knowledge-cite-` + 24 hex (`citation_handle`). |
| `receipt(alias)` | <= 250 chars, alias-free (decision keys never depend on bind order): `title \| section \| authority/date \| "quote"`. `receipts()`: `[C#] \| receipt` lines. |
| `window(alias, focus=None, max_chars=1200)` | `FocusedVerbatimWindow` on the exact phrase, else the densest token hit, else the head. |
| `add_table(pin, sql, rows, columns)` | `KnowledgeTableRef`, alias `T#`. |
| `add_file(file_id, version_id, sha256, *, filename="", content_type="", size_bytes=None, metadata=None)` | Mint or return `StorageFileVersionRef`, alias `F#`. Also `file`, `verify_file` (fail-closed check), `files`, `is_file_bound`. |
| `markers`, `resolve_markers`, `unknown_markers` | Parse `[C1]`, `[C1, T2]`, `[F1]`; list known bindings / fabricated markers. A range or `;` list (`[C1-C3]`) binds no alias: it is one unknown marker. |
| `expand(draft)` | Returns a copy of the model `draft`. Each range or list marker outside inline code becomes one tag per alias (`[C33–C36, C27]` -> `[C33] [C34] [C35] [C36] [C27]`, `[C1; C2]` -> `[C1] [C2]`). It does this only when all aliases (`C#`, `T#`, `F#`) are bound in this run and each range has one prefix, goes up, and has at most 11 aliases. Other markers stay as they are (`[C1-C99]`, `[C5-C2]`, `[C1-C50]`, `[C1-T3]`, `[C1-3]`), so the audit flags them. It never makes a citation. |
| `matches_quote(quote, source)` | Verbatim test modulo case, whitespace, quote chars; `...` elides; numbers match whole. |

## 11. `Workflow.from_intent`

`await Workflow.from_intent(goal, *, knowledge=(), tools=(), approval=False, cascade=False, foundry=(), config=None, straggler_grace_s=None)` returns a built workflow. `straggler_grace_s` is a caller latency policy passed to `compile_plan(..., straggler_grace_s=)`; the architect never plans it (see "Straggler grace"). `knowledge` accepts database names or one `str` (`knowledge="t2-ragbench"`); blank `str` gives none. `tools` attaches tools to the final synthesis step. `approval=True` appends a `PlannedApprovalGate`, and `cascade=True` wraps the synthesizer in `ConfidenceCascade`. `foundry` accepts `"office[:kind]"`, `"predict:<id>"`, `"solve:<id>"`, or node instances (`OfficeNode` auto-wires `PlannedOfficeAdapter`).

| Stage | Cost | Detail |
| --- | --- | --- |
| 0. Catalog | $0 LLM | Head pin, tables and top enum values of each database (`catalog_digest`). |
| 1. Architect | 1 call (+ <= 1 parse repair, section 2) | `IntentArchitect` (`thinking_high`) returns a `WorkflowPlanSpec`. |
| 2. Lint + compile | $0 | `lint_plan`, `compile_plan` to `PlannedWorkflow`. |
| 3. Repair | <= 1 call (+ <= 1 parse repair) | Errors go back verbatim. The repaired plan wins only if it compiles and lints no worse. |

Archetypes: `SearchScreenRead`, `HybridTabularRetrieve`, `IterativeRetrieve`, `KnowledgeSearch`,
`KnowledgeRetrieve`, `KnowledgeRead`, `KnowledgeTabular`, `KnowledgeAsk`, `DecisionBatchScorer`, `Agent`,
`VerifiedSynthesizer`. A Knowledge-backed plan ends in one `VerifiedSynthesizer` (`SYNTHESIS_CONFIG`: `reasoning_effort="low"`, `max_output_tokens=3072`);
it gets the `calculate` tool when the goal or plan needs arithmetic, or the plan uses `IterativeRetrieve`.
Lint errors: empty task; task > 300 chars or > 3 procedure lines; no retrieval over given databases;
final step not a synthesizer; numeric goal on a database with tables but no SQL step; multi-document goal
with one unscreened step; multi-hop goal without one `IterativeRetrieve`; reasoning goal with `IterativeRetrieve`.

Reasoning tokens count against `max_output_tokens`. The cap only clips runaway replies (live maximum: 894 tokens). A truncated reply (`LLMResponse.truncated`) is retried once at twice the cap; a second truncation raises `OutputTruncated`.

## 12. Runtime (`operad.runtime`)

`async with run_context(*, run_id=None, max_cost_microusd=None, budget=None, observers=(), cassette=None,
slots=None, approvals=None, tenant=None, caller_scope=None, caller=None, traceparent=None, tracestate=None) as ctx:` opens one run. Context variables isolate concurrent runs.

| Concept | Detail |
| --- | --- |
| Effects | `effect(kind, request, call, key=)` is the only side-effect boundary. Kinds: `llm`, `decision`, `knowledge_query`, `knowledge_ask`, `tool`, `predict`, `solve`, `office`. Key: `sha256(sha256({kind, **key}) + ":" + n)`; `n` counts earlier identical effects in the run. |
| Tenant | `tenant` (`ctx.tenant`): the Uthereal tenant of this run. `GatewaysAI` and the Knowledge client send `X-Uthereal-Tenant: <t>` and `x-uth-attribution: tenant=<t>;operation=<op>`. `None`: the client's `tenant=` / `UTHEREAL_TENANT` / default. A nested `run_context` without `tenant` inherits the outer one. Knowledge coalescing, LRU and disk-cache keys hold the effective tenant; `knowledge_*` effect keys hold it only when `ctx.tenant` is set; `llm` keys never do. |
| Caller context | `caller_scope`, `caller`, `traceparent`, `tracestate` (all `None` by default; control characters: `ValueError`; a nested run inherits them). Clients send them as `X-Uthereal-Caller-Scope`, `x-uthereal-caller`, `traceparent`, `tracestate` (`outbound_headers()`), only when set. They never enter effect or cassette keys. `caller_scope` keys the in-process Knowledge caches (coalescing, LRU, disk): two scopes never share an answer. |
| Budget | `BudgetMeter` reserves before a priced call (`operad.runtime.effects.PRICED`: `llm`, `decision`, `predict`, `solve`, `office`) and settles after. Over the cap: `BudgetExceeded`. A priced call without a reported cost under a cap fails closed: it is charged its reservation. Each paid effect reserves the largest cost seen for its kind. Until a kind has settled once, its first call runs alone and reserves `FIRST_RESERVE_MICROUSD` (`predict` 10 000, `solve` 50 000, `office` 50 000 micro-USD; `llm`, `decision` 0). A cap below that reserve fails before the call. |
| Cassettes | `cassette_context(path, mode, *, replay_errors=False)`, JSONL `{key, kind, response}`. See the mode table. Entries stay JSONL lines, parsed on every `get` (a caller mutating a response never changes the cassette). On reload later lines win; a torn line (crash mid-write) falls back to that key's previous line, else a miss. Lines split on `\n` only: raw U+2028/U+0085 inside JSON strings are data. |
| Trace | `WorkflowTrace{run_id, spec_digest, tenant, frames, edges, prompt_registry}`. `full_prompt(frame)` = registered prefix + `"\n\n"` + `rendered_prompt`. Also `by_path`, `unfired`, cost and token totals. |
| `TraceFrame` | `node_path`, `node_kind`, `iteration_or_item_index`, `input_dump`, `output_dump`, `model`, `tool_calls`, `minted_citations`, `effect_keys`, usage, `status`, `error`, `fired_branches`, `converged`, `seq`, `parent_seq`. `seq` is the start order of the frame in its run. `parent_seq` is the `seq` of the enclosing frame (`None` at the root); it is exact for concurrent `Map` items and `Loop` iterations. |
| Stream | `Module.stream`. See the next table. |
| OTLP export | `WorkflowTrace.to_otel_spans()`, `WorkflowTrace.to_otlp()`. See the tables below. |
| Approvals | `approvals`: `ApprovalGate` `node_path` -> decision (section 5). A nested `run_context` does not inherit it. |
| Priming | `prime_once(key) -> bool`: `True` the first time `key` is seen in this process (the caller primes it), then `False`. |
| Observers | Callables that receive `{"type": "node_start" \| "node_end", "run_id", "frame"}`. |
| Slots | One semaphore per (backend, host, lane) per event loop. `DEFAULT_LIMITS`: `s1-decision` 32; `gpt-6-luna`, `gpt-5.4-mini`, `gpt-5.4-nano` 16; `gpt-6.1-terra`, `gpt-6.1-sol` 8; `knowledge` 8 (`OPERAD_KNOWLEDGE_SLOTS`: an integer >= 1; other values keep 8); other lanes 16 (`knowledge-hedge` too). |

| `stream()` event | Fields |
| --- | --- |
| `node_start` | `type`, `run_id`, `node_path`, `node_kind`, `composite_kind`, `iteration_or_item_index`, `status`, `latency_ms`, `cost_microusd` |
| `node_end` | The `node_start` fields + `model`, `error` |
| `run_end` (last) | `type`, `run_id`, `status` (`ok` or `error`), `output` (`WorkflowOutput`; on `error` the partial one; `None` if no node started), `error` (`"Type: message"`, else `None`) |
| `run_paused` (last, instead of `run_end`) | `type`, `run_id`, `status="paused"`, `output` (partial `WorkflowOutput`), `checkpoint` (`checkpoint_id`, `node_path`, `prompt`, `payload`) |

`stream(x, **ctx_kw)` passes `ctx_kw` (`run_id`, `observers`, `max_cost_microusd`, ...) to `run_context`. A bad keyword raises `TypeError` before the run starts. Inside an active run, with no budget keyword, the stream shares the outer `BudgetMeter`. The stream run never adds frames to the outer trace. Events are copies.

| `stream()` end | Result |
| --- | --- |
| Run fails | `run_end` with `status="error"`, then the generator re-raises the exception. |
| Consumer stops early (`break`, `aclose()`, `contextlib.aclosing`, task cancel) | The run task is cancelled and awaited. No `run_end`. |
| Run task cancelled from outside | `CancelledError` propagates. No `run_end`. |

| Span field | Rule |
| --- | --- |
| `traceId` | The caller's W3C `traceparent` trace id when the run has one; else `run_id` if it is 32 hex characters, else `sha256(run_id)[:32]`. |
| `spanId` | `sha256([run_id, seq])[:16]` (a frame without `seq`: `sha256([run_id, "#<frame index>"])`). Same trace, same ids. |
| `parentSpanId` | Span of the frame whose `seq` equals `parent_seq`. A root frame takes the caller's `traceparent` span id; without one it has none. |
| `name`, `kind` | `node_path` (else `node_class`); `1` (internal). |
| Time, `status` | Start = `started_at`, end = start + `latency_ms` (ns strings). `{"code": 1}` ok; `{"code": 2, "message": error}` error. |

| Span attribute (`operad.` prefix) | Type |
| --- | --- |
| `node_kind`, `composite_kind`, `node_class`, `model`, `spec_digest` | string |
| `cost_microusd`, `replayed_cost_microusd`, `input_tokens`, `cached_input_tokens`, `output_tokens`, `minted_citations_count`, `iteration_or_item_index` | int (JSON string, per proto3) |

| Span attribute (`uthereal.` prefix) | Value |
| --- | --- |
| `service` | `"workflows"` |
| `operation` | `node_path` (else `node_class`) |
| `model` | Frame model |
| `outcome` | Frame `status` |
| `duration_ms` | `round(latency_ms)` |
| `error.code` | Text of the error before the first `:` (error frames only) |
| `account` | `WorkflowTrace.tenant` (set when the run has a tenant) |

A `None` value drops the attribute. `to_otlp(service_name=None)` wraps the spans in an `ExportTraceServiceRequest`
(`service.name` = `service_name` or `OTEL_SERVICE_NAME` or `"operad"`). `await trace.export_otlp(endpoint=None, *, headers=None, timeout_s=5.0) -> bool` posts it.

| `export_otlp` rule | Detail |
| --- | --- |
| Endpoint | The `endpoint` argument, else `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT`, else `OTEL_EXPORTER_OTLP_ENDPOINT` + `/v1/traces`. |
| Result | `True` on a 2xx. `False` with no endpoint or on any failure; it never raises. |
| Headers | `headers`, over `OTEL_EXPORTER_OTLP_TRACES_HEADERS`, else `OTEL_EXPORTER_OTLP_HEADERS` (`k=v,k2=v2`, URL-encoded). No platform token is sent. |

```python
import asyncio
from pydantic import BaseModel
from operad import Agent

class Q(BaseModel):
    question: str

class A(BaseModel):
    text: str

class Echo(Agent[Q, A]):
    role = "You echo the question."
    task = "Echo the question."

    async def forward(self, x: Q) -> A:  # offline: replaces the LLM call
        return A(text=x.question)

async def main():
    echo = Echo().build()
    async for ev in echo.stream(Q(question="hi")):
        print(ev["type"], ev.get("status"))  # node_start ok, node_end ok, run_end ok
    out = await echo.invoke(Q(question="hi"))
    print(len(out.trace.to_otel_spans()), list(out.trace.to_otlp()))  # 1 ['resourceSpans']

asyncio.run(main())
```

| Cassette mode | Hit | Miss | Recorded error envelope `{"__error__", "message", "status"}` |
| --- | --- | --- | --- |
| `record` | not read | live call, append | not read |
| `replay` | replayed, $0 | `CassetteMiss` | re-raises the recorded `GatewayError` / `KnowledgeError` (a subclass under its base name); an unknown name replays as `GatewayError` |
| `record_missing` (default) | replayed, $0 | live call, append | retried live; a success overwrites it. `replay_errors=True`: replayed like `replay` (no upstream call, no write) |

In every mode, a live `GatewayError` or `KnowledgeError` is recorded (base class name) as an envelope and then raised. `OutputTruncated` is raised by the agent after its effects return, so it is never recorded.
A failing tool body is recorded as `{"__tool_error__": msg}`, so replay reproduces the failure.

## 13. Tools (`operad.tools`)

| Symbol | Behavior |
| --- | --- |
| `@tool`, `@tool(name=, description=)` | `Tool`: `args` model from the signature, `output` model from the return type (non-models wrap as `result`). Google-style `Args:` give field descriptions. |
| `Tool.run(args)` | Graph call. A failing body raises `RuntimeError`, also on replay. |
| `Tool.respond(arguments)` | Model call. Errors return `{"error": "<Type>: <msg>"}`. |
| `ToolNode(tool)` | A tool as a platform node; serialized by the tool import path. |
| `operad.tools.calc.calculate` (`NumericCalcTool`) | $0 Decimal (34 digits) `ast`-whitelist evaluator: `+ - * / **`, `abs`, `round(x, d)` (half-up), `min`, `max`, `sum`, `pct_change(old, new)`, `cagr(begin, end, years)`, `ratio(a, b)`. Returns a decimal string. |
| `operad.tools.mcp.MCPClient` | Zero-extra-dep HTTP JSON-RPC 2.0 MCP client (`list_tools`, `call_tool`, `tools`). Records calls under `effect("mcp", ...)`. |
| `operad.tools.mcp.MCPTool`, `tools_from_mcp_definitions` | Compiles MCP JSON Schema `inputSchema` into a typed Pydantic `Tool` usable in `Agent`, `ToolNode`, `ReAct`, and `from_intent`. |

Every tool call is one `tool` effect, so cassettes record and replay it:

```python
from operad import ToolNode, cassette_context
from operad.tools.calc import calculate
node = ToolNode(calculate)
with cassette_context("calc.jsonl", mode="record"):
    (await node.invoke({"expression": "pct_change(80, 100)"})).response  # result='25' (inside async code)
with cassette_context("calc.jsonl", mode="replay"):
    (await node.invoke({"expression": "pct_change(80, 100)"})).response  # $0, no tool body call
```

## 14. Specs, bundles, registry (`operad.ir`, `operad.platform`)

| Item | Detail |
| --- | --- |
| `WorkflowSpec` | `version="operad.workflow.v1"`, `root`, `types` (JSON schemas), `nodes` (`NodeSpec`), `edges` (`EdgeSpec` with `RefExpr`/`FieldMap`), `spec_digest`. |
| `spec_digest` | SHA-256 of canonical JSON without `requires_grad`. It is an integrity check, not authentication. The digest covers every node option, such as the `fail_soft` flag of the `SearchScreenRead` and `IterativeRetrieve` search and read nodes. A bundle saved from an older spec has a different digest: re-save it. Effect keys (cassettes) do not depend on it. |
| `WorkflowBundle` | `{spec, metadata}`; `save` is atomic. |
| Trusted imports | `from_spec` imports each `class_path`. It loads only `operad.*`, `allow_imports(*prefixes)` and `OPERAD_TRUSTED_IMPORTS` (comma-separated). Other paths raise `invalid_spec`, and so does a path that reaches past them: a dunder segment, a segment that is a module, or a class / function defined outside the trusted prefixes (`operad.x:os.sys.exit`). A `SystemExit` raised in a node is a `RuntimeError` node error. |
| `WorkflowRegistry(root)` | `publish(name, module_or_spec, alias="draft")`, `promote(name, ref="draft", to="stable")`, `resolve`, `load(name, ref="stable")`, `versions`. Layout `<root>/<name>/<digest>.json` + `@<alias>` files. |

## 15. CLI

| Command | Behavior | Exit codes |
| --- | --- | --- |
| `operad inspect BUNDLE [--mermaid] [--trust PREFIX]` | Summary, `spec_digest`, pinned-rules SHA-256, `envelope` (JSON), optional Mermaid graph. | 0; 1 `BuildError`; 2 file or JSON error |
| `operad check BUNDLE [--trust PREFIX]` | CI pre-flight: loads and builds the bundle (no network, no provider). Prints one JSON line `{ok, name, digest, nodes, pinned_rules_digest, envelope}`. | 0; 1 `BuildError` (`schema_drift`, cyclic graph or other `invalid_spec`, untrusted import); 2 file or JSON error |
| `operad replay BUNDLE CASSETTE --input JSON [--json] [--trust PREFIX]` | $0 replay in `replay` mode. Prints response, digest, recorded cost, `replayed_cost_microusd` (the share served at $0), latency, tokens. | 0; 1 cassette miss or `BuildError`; 2 file or input error |
| `operad run BUNDLE --input JSON [--cassette PATH] [--mode replay\|record\|record_missing] [--json] [--trust PREFIX]` | Invoke a bundle live or under an optional cassette (default `record_missing`). Adds cwd to `sys.path` when `--trust` is set. | 0; 1 cassette miss or `BuildError`; 2 file or input error |
| `operad from-intent GOAL [--knowledge DB] [--approval] [--cascade] [--out FILE] [--json]` | Compile a workflow from `GOAL` via `Workflow.from_intent`, save to `--out` if given, and print `{ok, name, digest, nodes, out, envelope}`. | 0; 1 `BuildError`; 2 input error |
| `operad studio [--host] [--port] [--data-dir] [--service-only]` | Starts the Studio. `--service-only` serves only `/workflows/v1`, `/healthz`, `/readyz` (`create_app(studio=False)`): the mode Foundry deploys. Studio's `/api/*` is a local developer view without ownership checks. Needs `operad[dashboard]`. | 2 when Studio is not installed |
| `operad openapi [--out FILE]` | Prints the OpenAPI 3.1 JSON of the `/workflows/v1` router (sorted keys; no network, no provider). Needs `operad[dashboard]`. | 0; 2 FastAPI missing |

Example (no network): `operad openapi --out workflows-v1.json`.

## 16. Foundry service (`operad.platform.service`)

`workflows_router(store, *, include_health=True, require_positive_budget=False)` returns a FastAPI `APIRouter` over a `WorkflowStore` (`ready`, `workflows`, `import_bundle`, `new_run`, `spawn`, `run`, `events`, `erase`, `erasure`; contract below). `include_health=False` leaves out `/healthz` and `/readyz` (the host app owns its probes). `require_positive_budget=True` answers invoke without a `max_cost_microusd` > 0 with `422 invalid_request`, before any run (Foundry's positive escrow). Studio: `create_app(..., include_health=, require_positive_budget=)`, `operad-dashboard --no-health --require-positive-budget`. Studio mounts it with its `Store`; Foundry mounts it with its own. `import operad` never imports FastAPI. `openapi()` returns the OpenAPI 3.1 document of the router. Contract: [`studio-api-wave2.md`](../.conductor/foundry-workflows/design/studio-api-wave2.md).

| Method | Path | `operation_id` | Purpose |
| --- | --- | --- | --- |
| GET | `/healthz` | `workflows_health_get` | `200 {"status": "ok"}`. |
| GET | `/readyz` | `workflows_readiness_get` | `200 {"status": "ready"}`; `503` `ErrorResponse` when the registry or runs directory is not writable. |
| GET | `/workflows/v1` | `workflows_workflows_list` | `[{name, digest, aliases, root, nodes, created_at, envelope}]`; header `X-Uthereal-Tenant`: own rows first, then shared. |
| GET | `/workflows/v1/{digest}` | `workflows_get` | Return `{spec, io_graph, mermaid, envelope}` for a visible digest (`404` if unknown or another tenant's). |
| POST | `/workflows/v1/import[?name=]` | `workflows_workflows_import` | Body `WorkflowBundle` -> `{name, digest, envelope}`. |
| POST | `/workflows/v1/from_intent` | `workflows_from_intent` | Body `{goal, knowledge, tools, name?, approval, cascade, foundry}` -> `{digest, name, spec, io_graph}`. Supports `Idempotency-Key`. |
| POST | `/workflows/v1/{digest}/invoke` | `workflows_runs_invoke` | Body `{input, max_cost_microusd?, cassette?, cassette_mode?}` -> `RunResult` (`200`) or `202` with `Prefer: respond-async`. |
| GET | `/workflows/v1/runs[?limit=100]` | `workflows_runs_list` | List runs owned by the caller's `(tenant, caller_scope)`, newest first (`1 <= limit <= 1000`). |
| POST | `/workflows/v1/runs/{run_id}/cancel` | `workflows_runs_cancel` | Cancel an active or paused run owned by the caller (`404` if unknown or not owned). |
| POST | `/workflows/v1/runs/{run_id}/resume` | `workflows_runs_resume` | Body `{approved, comment?, override?}` -> `RunResult` (`200`) or `202` with `Prefer: respond-async`. Decides the paused run's checkpoint; see "Pause and resume". |
| GET | `/workflows/v1/runs/{run_id}` | `workflows_runs_get` | `RunResult` (`output: null` while running). |
| GET | `/workflows/v1/runs/{run_id}/events/stream` | `workflows_runs_events_stream` | Resumable SSE. |
| GET | `/workflows/v1/runs/{run_id}/otel` | `workflows_runs_otel` | `WorkflowTrace.to_otlp()`. |
| POST | `/workflows/v1/erasures` | `workflows_erasures_create` | Erase the `X-Uthereal-Tenant` (required, else `422`) -> `200 Erasure`; see "Tenant erasure". |
| GET | `/workflows/v1/erasures/{erasure_id}` | `workflows_erasures_get` | The `Erasure` receipt; unknown or another tenant's: `404`. |

`GET /workflows/v1` rows and the import response carry `envelope` (`operad.ir.views.Envelope`, from `execution_envelope(spec)`; offline: `Module.envelope()`). A replayed import (same `Idempotency-Key`) returns the same envelope.

| `Envelope` field | Meaning |
| --- | --- |
| `node_count` | Nodes in the spec. |
| `max_llm_calls`, `max_knowledge_calls`, `max_service_calls` | Upper bounds of effects per run. `max_<kind>_calls` is a hard bound when `per_item` has no `<kind>` key. |
| `max_hops` | Most times a loop body can run (nested bounds multiply; 0 without loops). |
| `per_item` | Call kind (`llm`, `knowledge`, `service`) -> paths whose calls of that kind repeat per input item: each `Map` (per kind its body makes), each `DecisionBatchScorer` (`llm`). The counts include them once. |
| `models`, `bound_databases` | Sorted model names; sorted knowledge databases. |
| `has_tools`, `has_images`, `has_loops`, `has_cascades`, `has_checkpoints` | Booleans from the spec (`has_checkpoints`: an `ApprovalGate`). |
| `pinned_rules_digest` | Equals `pinned_rules_digest()` of the loaded module. |

| Counting rule | Calls |
| --- | --- |
| Cognitive leaf | `Agent`: `2 x (1 + max_tool_rounds)` LLM (draft + repair, section 2), + 1 when `config` sets `max_output_tokens` (one truncation retry per invocation). Decision leaves: 1. |
| `DecisionBatchScorer` | `ceil(axes / 64)` LLM requests per item. |
| Knowledge node | 1; a `kinds` search: 1 per kind; x 2 when `dual_search` (and `mode` is not `lexical`); `KnowledgeExpand`: 2 x `max_docs`; `KnowledgeAsk`: 2; `KnowledgeRead`: 0. Plus 1 head pin per database (once per run). |
| `PredictNode`, `SolveNode`, `OfficeNode` | 1 service call. |
| `Loop` | `max_iter` x body. |
| `Guard`, single-label `Router` | Selector + costliest branch. A multi-label `Router`: all routes. |

`RunResult`: `{run_id, digest, status, output, citations, tables, cost_microusd, replayed_cost_microusd, duration_ms, error, checkpoint}`.

| `status` | Meaning |
| --- | --- |
| `running`, `ok`, `error`, `cancelled` | As named. |
| `paused` | The run waits at an `ApprovalGate`. `checkpoint` = `{checkpoint_id, node_path, prompt, payload, citations, tables}`. |
| `rejected` | A resume with `approved: false`. Not an error: `error` holds the rejection text. |

`replayed_cost_microusd` is the part of `cost_microusd` replayed from the cassette at $0 (a resumed prefix).

### Registry namespaces

| Rule | Detail |
| --- | --- |
| Namespace | A request with a tenant imports into `tenants/<sha256(tenant)>/<name>`. A request without a tenant uses the shared namespace (`registry/`, the operator catalog). |
| Visibility | A tenant sees its own namespace + the shared one. Never another tenant's. Invoke of a digest the caller cannot see: the unknown-digest `404`. |
| Studio `/api/*` | Developer view of every namespace. Its import, publish and promote write to the shared namespace. |
| Plan roots | A `PlannedWorkflow` root (from `from_intent`) imports as `planned_<12 hex of spec digest>` without `?name=`: no `409`; the same bundle is idempotent. |

### Store contract (`WorkflowStore`)

| Member | Contract |
| --- | --- |
| `workflows(tenant)` | Rows of the tenant's namespace, then the shared one (`None`: shared only). |
| `import_bundle(bundle, name, tenant)` | Publish `draft` in the tenant's namespace -> `(name, digest)`. |
| `new_run(digest, x, cap, cassette, tenant, run_id=None, *, namespace=, **context)` | `(run_id, execute)`. `ValueError` before any run exists: input or `approvals` override rejected. Loads (registry, spec, `from_spec`, validation) run off the event loop. `run_id` set: resume that paused run, budget = its cap less its live spend; no longer paused: `409`. |
| `spawn(coro, *, name=None)`, `events(run_id, after)` | Start a task tracked for shutdown (a run: `name=run_id`, so an erasure cancels it before it starts); replay then follow the SSE log. |
| `run(id)` | `{summary, output, ...}`. `output`: `WorkflowOutput` JSON (paused, `error`, `rejected`: the run so far); `None` while running or `cancelled`. Summary: `run_id`, `status`, `digest`, `tenant`, `caller_scope`, `budget_cap_microusd`, `cost_microusd`, `replayed_cost_microusd`, `latency_ms`, `error`, `cassette`, `approvals`, `checkpoint` (while paused), `last_seq`. |
| `async erase(tenant)`, `erasure(erasure_id)` | Erase a tenant -> its receipt dict; read a receipt (`KeyError` if unknown). See "Tenant erasure". |
| Optional cloud hooks (`get_idempotency`, `set_idempotency`, `is_erasing`, `list_runs`, `cancel_run`, `get_workflow`) | Sync or async methods detected by `workflows_router`. `get_idempotency`/`set_idempotency` back multi-replica `Idempotency-Key` storage; `is_erasing(tenant)` fences writes (`409 erasure_in_progress`) during erasure; `list_runs`, `cancel_run`, and `get_workflow` serve the corresponding `/workflows/v1` routes. |
| Conformance | A host store passes `apps/dashboard/tests/test_store_contract.py`: add its factory (`data_dir -> WorkflowStore`) to `FACTORIES`. The `WorkflowStore` docstring states exception -> status and dict shapes. |

### Tenant erasure

| Rule | Detail |
| --- | --- |
| Scope | The request tenant only. Its live run tasks are cancelled (awaited up to `DRAIN_S`); all its runs are deleted (run files, per-run cassettes `runs/<id>.jsonl`, run-index entries, SSE logs) and its registry namespace `tenants/<sha256(tenant)>/`. Its cached `Idempotency-Key` answers are dropped. The shared namespace and other tenants' data are never touched. A run that starts concurrently with the erasure is not fenced. |
| Receipt | `Erasure{erasure_id, tenant, status: "completed", deleted_runs, deleted_workflows, completed_at}` (counts only), persisted by Studio's `Store` as `erasures/<erasure_id>.json`. |
| Idempotency | `Idempotency-Key`, scope (erase, tenant): the same receipt; nothing is erased again. |
| `uthereal-src` | Operation ids match `build_erasure_router(operation_prefix="workflows")`. The erasure runs synchronously (`200` receipt, not a `202` job run) and the tenant comes from `X-Uthereal-Tenant`, not a body `account`. |

### Shutdown and bounds

| Rule | Detail |
| --- | --- |
| Auto OTLP | Studio `Store`: with `OPERAD_OTLP_AUTO_EXPORT=1` and an OTLP endpoint env var (section 12), each finished run with an output fires `trace.export_otlp()` in a tracked background task. Output states are `ok`, `error` and `rejected` (the partial trace). A `cancelled` run has no trace, as `/otel`. Collector errors are swallowed; the run never waits. Default off. |
| Lifespan | Studio and `--service-only` (FastAPI lifespan): it cancels run and job tasks, awaits them, then awaits pending auto OTLP exports (cancelled past the bound), up to `DRAIN_S = 10 s` in all. It persists still-live runs as `cancelled` (`error` "server shutdown"), so a `202` run id answers after a restart. It closes pooled HTTP clients (`operad.platform._http.aclose_all()`). Open SSE streams never end on their own: the launcher sets uvicorn `timeout_graceful_shutdown=GRACE_S` (5 s), so connections are cut and the drain runs (worst case about 15 s). A Foundry host that runs its own ASGI server must set the same bound. |
| Bounded caches | Cassette locks: `WeakValueDictionary`. Studio specs: LRU 512. Run index: LRU 4,096. Knowledge clients: bounded memo (releases LRU 1,024). Studio `OPERAD_MAX_RUNS`: see the Studio README. |

### Pause and resume

| Rule | Detail |
| --- | --- |
| Cassette | A workflow with an `ApprovalGate` always records to its own `runs/<run_id>.jsonl` (`record_missing`). A request cassette is copied in, never written. |
| Pause | A run that reaches a gate answers `200 RunResult` with `status="paused"` (invoke, sync) and emits `run_paused`. The SSE log stays open for the resume. |
| Resume | `POST /workflows/v1/runs/{run_id}/resume`, body `{approved, comment?, override?}`. Same `run_id`, same digest and input. The prefix replays at $0; later nodes run live. The run ends `ok`, `rejected` or `paused` (next gate). Accepts `Idempotency-Key` and `Prefer: respond-async`. |
| Access | GET run, events stream, otel and resume: the run's tenant and caller scope must match the request (`X-Uthereal-Tenant`, `X-Uthereal-Caller-Scope`; absent matches absent). Any other tenant or scope gets the unknown-run `404`. |
| Budget | The cap continues across resumes: cap less earlier live spend. `X-Uth-Cost-Microusd` = live spend only. |
| Events | `run_paused`, then after a resume `run_resumed`, node events, `run_end` (or `run_paused`), on the same `seq` line. Re-open the stream from the cursor after you resume. |
| Not paused | `409`. |
| Bad `override` | `422`; the run stays paused. |
| `checkpoint_drift` | `409` (`details`: `run_id`, `reason`, `old`, `new`). The resume re-paused at a decided gate: its payload changed. The run is now paused at `new`. |
| Fit, repair | A workflow with a gate: `400` (Studio `/api/*`). |

| Header | Direction | Routes | Meaning |
| --- | --- | --- | --- |
| `X-Uthereal-Tenant` | in | import, invoke, resume | `run_context(tenant=)`. Printable ASCII without `;` `,` `=` or spaces, <= 256 chars; else `422`. |
| `X-Uthereal-Caller-Scope`, `x-uthereal-caller`, `traceparent`, `tracestate` | in | invoke, resume | `run_context(caller_scope=, caller=, traceparent=, tracestate=)`; forwarded on outbound calls. Printable ASCII only; `tracestate` <= 512, `X-Uthereal-Caller-Scope` <= 16384 (Foundry's cap), others <= 4096 chars; else `422`. |
| `Idempotency-Key` | in | import, invoke, resume | See the idempotency rules. |
| `Prefer: respond-async` | in | invoke, resume | Return `202` at once. |
| `Last-Event-ID` | in | events/stream | Resume after this `seq`. |
| `X-Uth-Cost-Microusd` | out | invoke, resume (sync, failed run too), runs get | Live run cost (cassette replays are $0). |
| `X-Operad-Run-Id` | out | invoke | Run id. |
| `Location: /workflows/v1/runs/{run_id}`, `Preference-Applied: respond-async` | out | invoke (`202`) | Poll or stream this run. |
| `Cache-Control: no-store`, `X-Accel-Buffering: no` | out | events/stream | No caching or proxy buffering. |

Each `/workflows/v1` error (request validation included) is `ErrorResponse{code, message, details: dict | null}`. `/api/*` keeps the Studio error shape.

| `code` | Status | Cause |
| --- | --- | --- |
| `invalid_request` | 400, 405, 413, 415, 422 | Validation, unsafe digest, bad tenant or caller header, input the workflow rejects; body over 5 MiB (import) or 64 MiB (other POSTs). |
| `not_found` | 404 | Unknown workflow or run. |
| `conflict` | 409 | `Idempotency-Key` reuse, import name clash, otel of a `running` or `cancelled` run, resume of a run that is not paused, `checkpoint_drift`. |
| `budget_exceeded` | 402 | `BudgetExceeded`. |
| `upstream_unavailable` | 502, 503 | `GatewayError` / `KnowledgeError`; readiness failure. |
| `internal_error` | 500 | Any other failure, including a failure after the run started (the response stays cached for its `Idempotency-Key`). |

A failed run answers `ErrorResponse` with `details.run_id`.

| Rule | Detail |
| --- | --- |
| Idempotency | `Idempotency-Key` on import and invoke; scope: (operation, tenant, caller scope); last 1024 keys, in memory. Same key + same request: replay of the first response; nothing runs or publishes again (a failed run included). Same key + different request: `409`. A request rejected before any work (`404`, `422`) forgets its key. A client disconnect never cancels the work. Kept as status, body bytes and headers, never a `Response` (middleware such as GZip or CORS rewrites the `Response` it sends). |
| Async | `Prefer: respond-async`: `202 {run_id, status: "running"}` + `Location`. Poll `runs_get` or stream the events. |
| SSE frames | `id: <seq>\nevent: node_start\|node_end\|run_paused\|run_resumed\|run_end\ndata: <json>\n\n`. `seq` starts at 1. |
| SSE resume | Only events with `seq > max(?after, Last-Event-ID)`. `: keepalive` every 15 s while quiet. The stream ends after `run_end` or `run_paused`. A finished or paused run with the cursor at or past its last `seq`: `204` (stops `EventSource` reconnects). A retired run whose log is gone: only `run_end`, with its original `seq`. |

### Client (`WorkflowClient`)

`from operad import WorkflowClient, FoundryServiceError` (also `operad.platform`). Async; one method per route above. It returns the service models (`Status`, `WorkflowInfo`, `Imported`, `RunResult`, `Accepted`, `Erasure`): `create_erasure(*, tenant, idempotency_key=None)`, `get_erasure(erasure_id, *, tenant)`.

`WorkflowClient(base_url, *, token=None, transport=None)`. `token` becomes `Authorization: Bearer`. `transport` (an `httpx.AsyncBaseTransport`) gives the client its own connection pool; tests use it; `await client.aclose()` or `async with` closes it. Without `transport`, it uses the loop's pooled client. Timeouts (`client.TIMEOUT`): connect 10 s, pool wait 30 s, read and write 300 s (a sync invoke can be long); event streams read and write 30 s.

| Method | Route | Returns |
| --- | --- | --- |
| `healthz()`, `readyz()` | `GET /healthz`, `/readyz` | `Status` |
| `list_workflows(**who)` | `GET /workflows/v1` | `list[WorkflowInfo]` |
| `get_workflow(digest, **who)` | `GET /workflows/v1/{digest}` | `dict` (`spec`, `io_graph`, `mermaid`, `envelope`) |
| `import_bundle(bundle, *, name=None, **who)` | `POST /workflows/v1/import` | `Imported` |
| `from_intent(goal, *, knowledge=(), tools=(), name=None, approval=False, cascade=False, foundry=(), **who)` | `POST /workflows/v1/from_intent` | `FromIntentResult` |
| `invoke(digest, input, *, max_cost_microusd=None, cassette=None, cassette_mode="replay", async_=False, **who)` | `POST /workflows/v1/{digest}/invoke` | `RunResult`; `Accepted` with `async_` |
| `list_runs(*, limit=100, **who)` | `GET /workflows/v1/runs` | `list[dict]` |
| `cancel_run(run_id, **who)` | `POST /workflows/v1/runs/{run_id}/cancel` | `dict` |
| `resume(run_id, *, approved, comment=None, override=None, async_=False, **who)` | `POST /workflows/v1/runs/{run_id}/resume` | `RunResult`; `Accepted` with `async_` |
| `get_run(run_id, **who)` | `GET /workflows/v1/runs/{run_id}` | `RunResult` |
| `get_otel(run_id, **who)` | `GET /workflows/v1/runs/{run_id}/otel` | OTLP/JSON `dict` |
| `export_otlp(run_id, endpoint=None, *, headers=None, timeout_s=5.0, **who)` | `get_otel`, then `POST` to the collector by the `WorkflowTrace.export_otlp` rules (section 12) | `True` on a 2xx. `False` with no endpoint or on a failure, also an unknown or other-tenant run (404). It never raises. |
| `stream_events(run_id, *, after=0, reconnect=True, **who)` | `GET /workflows/v1/runs/{run_id}/events/stream` | async iterator of `(seq, event, data)` |

| `**who` keyword | Header |
| --- | --- |
| `tenant` | `X-Uthereal-Tenant` |
| `caller_scope` | `X-Uthereal-Caller-Scope` |
| `caller` | `x-uthereal-caller` |
| `traceparent`, `tracestate` | same name |
| `idempotency_key` | `Idempotency-Key` |

A `None` or `""` value sends no header. Another keyword is a `TypeError`. A value that the service rejects (CR/LF or other non-printable ASCII, over its length cap, a tenant with `;` `,` `=` or spaces) is a `ValueError` before the request. `healthz` and `readyz` take no `**who`.

| Rule | Detail |
| --- | --- |
| `stream_events` end | Stops after `run_end` or `run_paused`, or on `204`. |
| `stream_events` reconnect | After a `200`, these cases re-open the stream: a read error, a remote protocol error, a read timeout (30 s: two keepalives), or an end without `run_end` / `run_paused`. The re-open sends `Last-Event-ID` = the last `seq`, after 0.5 s, doubling to 8 s. An event resets the wait. 5 re-opens in a row without an event raise `FoundryServiceError(0, "upstream_unavailable", ...)`. `reconnect=False` stops instead. Any error before the response headers (connect included) raises. |
| Error | A non-2xx answer raises `FoundryServiceError(status, code, message, details)`. A JSON body with `code` and `message` keeps them as sent (also a code that the client does not know). Another body gives the status's code (`401`, `403`: `invalid_request`; `429`: `upstream_unavailable`; unknown: `internal_error`) and the first 500 characters of the body. |

```python
import asyncio
import httpx
from operad import FoundryServiceError, WorkflowClient
from operad_dashboard.app import create_app  # needs operad[dashboard]

async def main():
    app = create_app("data", studio=False)  # service routes only, no network
    client = WorkflowClient("http://foundry", transport=httpx.ASGITransport(app=app))
    print((await client.healthz()).status)  # ok
    print(await client.list_workflows(tenant="acme"))  # []
    try:
        await client.get_run("missing", tenant="acme")
    except FoundryServiceError as e:
        print(e.status, e.code)  # 404 not_found

asyncio.run(main())
```
