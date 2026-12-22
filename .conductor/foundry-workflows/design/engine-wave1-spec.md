# orch-engine Wave 1 — Kernel Spec (authoritative for all engine sub-agents)

Clean slate. Zero backwards compatibility. Zero `pickle`. No `strands`, no `openai` SDK, no vendor adapters.
Python >= 3.12, pydantic v2, httpx (already locked). Keep every file small and obvious.

## 0. Package layout (new; everything else under operad/ owned by engine is deleted)

```
operad/__init__.py                 public exports (orchestrator writes last)
operad/utils/errors.py             BuildError(reason, message, path=None), BudgetExceeded, CassetteMiss, GatewayError, KnowledgeError
operad/utils/hashing.py            canonical_json(obj)->str, sha256_hex(obj|str)->str
operad/utils/cassette.py           CassetteSession, cassette_context
operad/core/parameters.py          Parameter + kinds + constraints + Example + param field declarations
operad/core/config.py              Configuration, TIERS, resolve_model
operad/core/llm.py                 LLMRequest, LLMResponse, ToolCall, DecisionResponse, ModelClient Protocol
operad/core/module.py              Module, NodeKind, CompositeKind, WorkflowOutput (OperadOutput alias)
operad/core/render.py              static-prefix prompt rendering + prompt_cache_key
operad/core/agent.py               Agent (cognitive leaf; LLM call; bounded tool loop)
operad/core/build.py               PortProxy tracing, Workflow (traced graph composite), build checks
operad/core/operators.py           Select, Fn, Sequential, Parallel, Router, Guard, Map, Loop
operad/ir/expr.py                  RefExpr, FieldMap, PredicateExpr (+ eval)
operad/ir/spec.py                  NodeSpec, EdgeSpec, TypeSpec, WorkflowSpec, WorkflowBundle, to_spec, from_spec
operad/ir/views.py                 to_mermaid(spec), to_io_graph(spec)
operad/ir/intent.py                Workflow.from_intent compiler (phase 2)
operad/runtime/context.py          ExecutionContext, run_context, current_context, node_frame, BudgetMeter, ObserverBus
operad/runtime/trace.py            TraceFrame, WorkflowTrace
operad/runtime/effects.py          effect(kind, request, call, key=None)
operad/runtime/slots.py            SlotRegistry (model-lane keyed), SLOTS (process-global)
operad/platform/gateways.py        GatewaysAI (ModelClient), client_for(config), shared http pool
operad/platform/sidecar.py         ArtifactSidecar, VerifiedCitationBinding, CompactReceipt, FocusedVerbatimWindow, KnowledgeTableRef, citation_handle, matches_quote
operad/platform/knowledge.py       KnowledgeClient + KnowledgeSearch/Read/Retrieve/Tabular/Ask modules
operad/platform/registry.py        WorkflowRegistry (@draft/@stable aliases on disk, JSON only)
operad/tools/__init__.py           Tool, tool decorator, ToolNode
operad/agents/leaves.py            Reasoner, Extractor, Classifier, RouteClassifier, FactFilter, EvidencePlanner, Critic, Safeguard, DecisionAgent, DecisionBatchScorer
operad/agents/patterns.py          SelfRefine, BestOfN, Verifier, Debate, ReAct
tests/engine/                      lean invariant tests (FakeLeaf), sub-second
```

## 1. Parameters (`operad/core/parameters.py`)

```python
ParamKind = Literal["text", "rules", "examples", "config", "float", "hyper", "criteria"]

class Example(BaseModel, Generic[In, Out]): input: In; output: Out

class TextConstraint(BaseModel): max_length: int | None = None
class ListConstraint(BaseModel): max_count: int | None = None; item: TextConstraint | None = None
class NumericConstraint(BaseModel): min: float | None = None; max: float | None = None
class ChoiceConstraint(BaseModel): choices: tuple[Any, ...]
ParameterConstraint = TextConstraint | ListConstraint | NumericConstraint | ChoiceConstraint

class Parameter(Generic[T]):                 # plain class, PERSISTENT identity per module instance
    kind: ClassVar[ParamKind]
    name: str                                # local attribute name on owner
    value: T
    requires_grad: bool = False              # DEFAULT FALSE everywhere
    grad: Any = None                         # opaque slot for orch-optim (TextualGradient etc.)
    momentum_state: dict[str, Any]           # opaque slot for orch-optim
    constraint: ParameterConstraint | None
    def set(self, value: T) -> None          # validate constraint, assign, bump global epoch, notify owner (owner._on_param_write(name))
    def to_json(self) -> Any                 # JSON value (examples -> list of {input, output} dumps; config -> model_dump)
    def spec(self) -> dict                   # {"kind","value","requires_grad","constraint"}
class TextParameter(Parameter[str]); RuleListParameter(Parameter[list[str]]); ExampleListParameter(Parameter[list[Example]])
class ConfigurationParameter(Parameter[Configuration]); FloatParameter(Parameter[float]); HyperParameter(Parameter[Any]); CriteriaParameter(Parameter[dict[str, str]])

def param_epoch() -> int                     # global counter bumped on every Parameter.set (cache key for render/spec)

class ParamField:                            # class-level descriptor declaring a trainable field
    def __init__(self, cls: type[Parameter], default: Any, constraint=None): ...
    __get__(obj) -> obj._params[name].value (class access -> default)
    __set__(obj, v) -> obj._params[name].set(v)
def text(default="", **c); rules(default=(), **c); examples(default=()); config(default=None); floating(default, **c); hyper(default, choices=None); criteria(default=None)
```
- `Module.__init_subclass__`: when a subclass assigns a PLAIN value to a name that a base class declared as `ParamField` (e.g. `task = "Summarize."`, `rules = ["..."]`), re-wrap it as a `ParamField` of the same kind with the new default. This keeps the AGENTS.md style (`task = "..."` on class attributes).
- `Module.__init__` instantiates one Parameter per ParamField in the MRO into `self._params: dict[str, Parameter]` (the persistent ParameterStore). Constructor kwargs override defaults. Defaults are deep-copied.
- Non-cognitive nodes declare NO text/rules/examples/config params. Platform nodes declare only `hyper(...)` fields.

## 2. Configuration (`operad/core/config.py`)

```python
class Configuration(BaseModel, frozen=True, extra="forbid"):
    backend: Literal["gateways_ai"] = "gateways_ai"
    model: str = "gpt-6-luna"                # tier alias or concrete id
    host: str | None = None                  # default env GATEWAYS_AI_URL or http://127.0.0.1:18443
    api: Literal["responses", "chat"] = "responses"
    reasoning_effort: Literal["none", "minimal", "low", "medium", "high"] | None = None
    temperature: float | None = None         # NEVER sent for gpt-6-luna
    max_output_tokens: int | None = None
    timeout_s: float = 120.0
TIERS = {"decision": "s1-decision", "nano": "gpt-5.4-nano", "fast": "gpt-5.4-mini", "mini": "gpt-5.4-mini",
         "balanced": "gpt-6-luna", "luna": "gpt-6-luna", "thinking_low": "gpt-6-luna",
         "thinking_high": "gpt-6.1-terra", "terra": "gpt-6.1-terra", "frontier": "gpt-6.1-sol", "sol": "gpt-6.1-sol"}
def resolve_model(name: str) -> str
```
Writing an Agent's `config` parameter sets `agent._client = None` (auto-rebind; client re-resolved lazily via `operad.platform.gateways.client_for(config)`).

## 3. LLM wire types (`operad/core/llm.py`)

```python
class ToolCall(BaseModel): id: str; name: str; arguments: dict[str, Any]
class LLMRequest(BaseModel):
    model: str; messages: list[dict[str, Any]]           # [{"role": "system"|"user"|"assistant"|"tool", "content": str, ...}]
    json_schema: dict | None = None; schema_name: str = "Output"
    tools: list[dict] = []                               # [{"name","description","parameters": json_schema}]
    prompt_cache_key: str | None = None
    reasoning_effort: str | None = None; temperature: float | None = None; max_output_tokens: int | None = None
    operation: str = "operad"                            # x-uth-attribution operation
class LLMResponse(BaseModel):
    text: str; tool_calls: list[ToolCall] = []; model: str
    input_tokens: int = 0; cached_input_tokens: int = 0; output_tokens: int = 0
    cost_microusd: int = 0; latency_ms: float = 0.0
class DecisionResponse(BaseModel):
    answers: dict[str, dict[str, Any]]                   # q_id -> {"type","choice","confidence","probabilities"} | {"type":"noul","noul": float}
    model: str; input_tokens: int = 0; cost_microusd: int = 0; latency_ms: float = 0.0
class ModelClient(Protocol):
    async def generate(self, req: LLMRequest) -> LLMResponse: ...
    async def decide(self, state: dict, questions: dict, *, model: str = "s1-decision", operation: str = "operad") -> DecisionResponse: ...
```
Live `/v1/decisions` response (verified): `{"model":"microsoft-decision-1.1","answers":{"q1":{"type":"choice","choice":"yes","confidence":0.94,"probabilities":{...}},"q2":{"type":"noul","noul":0.998}},"usage":{"input_tokens":79,"output_tokens":2},"uth":{"cost_microusd":{"total":4},"usage":{"input":79,"cache_read":0,...},"timing_ms":{...}}}`.

## 4. Runtime (`operad/runtime/`)

```python
# trace.py
class TraceFrame(BaseModel):
    node_path: str; node_kind: NodeKind; composite_kind: CompositeKind | None = None; node_class: str
    iteration_or_item_index: int | None = None
    input_dump: Any = None; output_dump: Any = None
    rendered_prompt: str | None = None; prompt_cache_key: str | None = None; model: str | None = None
    tool_calls: list[dict] = []; minted_citations: list[str] = []        # handles
    effect_keys: list[str] = []                                           # cassette keys hit by this frame ($0 replay for repair)
    cost_microusd: int = 0; input_tokens: int = 0; cached_input_tokens: int = 0; output_tokens: int = 0
    latency_ms: float = 0.0; started_at: float; status: Literal["ok", "error"] = "ok"; error: str | None = None
    fired_branches: list[str] = []; unfired_branches: list[str] = []      # Router/Guard frames only
class WorkflowTrace(BaseModel):
    run_id: str; spec_digest: str | None = None; frames: list[TraceFrame] = []
    def by_path(self, path: str) -> list[TraceFrame]
    @property cost_microusd / input_tokens / cached_input_tokens / output_tokens (sums over leaf frames, not composites)

# context.py
class BudgetMeter:  max_cost_microusd: int | None; spent_microusd: int
    def check(self) -> None   # raise BudgetExceeded if max is set and spent >= max (fail-closed, called BEFORE every effect)
    def charge(self, microusd: int) -> None
class ObserverBus:  observers: list[Callable[[dict], Any]]; active -> bool; emit(event: dict) (only call when active)
@dataclass class ExecutionContext:
    run_id: str (uuid4().hex, 32 hex == OTel trace_id); trace: WorkflowTrace; budget: BudgetMeter; bus: ObserverBus
    slots: SlotRegistry (= process-global SLOTS); cassette: CassetteSession | None
    sidecar: ArtifactSidecar  (lazy property; import from operad.platform.sidecar inside the property)
def current_context() -> ExecutionContext | None
@asynccontextmanager async def run_context(*, run_id=None, max_cost_microusd=None, observers=(), cassette=None) -> ExecutionContext
    # cassette defaults to the cassette_context() session active in the ContextVar, if any
@contextmanager def node_frame(path: str, module: Module, x: BaseModel | None, *, index: int | None = None) -> TraceFrame
    # creates frame (input_dump = x.model_dump(mode="json")), sets current-frame ContextVar, on exit stamps latency/status, appends to ctx.trace.frames
    # emits {"type": "node_start"/"node_end", ...} only if ctx.bus.active. No-op-cheap otherwise.
def current_frame() -> TraceFrame | None

# effects.py
EffectKind = Literal["llm", "decision", "knowledge_query", "knowledge_ask", "tool"]
async def effect(kind: EffectKind, request: dict, call: Callable[[], Awaitable[dict]], *, key: dict | None = None) -> dict
    # key = sha256(canonical_json({"kind": kind, **(key or request)}))  -- callers pass key material
    #   (target_or_model, snapshot_or_config_hash, prompt_hash, input_hash). NEVER include secrets.
    # ctx.budget.check(); cassette replay/record/record_missing; response dicts are JSON; response["cost_microusd"] (int, default 0) is charged to budget
    # and added to current_frame().cost_microusd; key appended to current_frame().effect_keys.
    # Works with no active context (no budget, no cassette, no frame).

# slots.py
class SlotRegistry: def acquire(self, backend: str, host: str, lane: str) -> AsyncContextManager  # semaphore per (backend, host, lane)
DEFAULT_LIMITS = {"s1-decision": 32, "gpt-6-luna": 16, "gpt-5.4-mini": 16, "gpt-5.4-nano": 16, "gpt-6.1-terra": 8, "gpt-6.1-sol": 8, "knowledge": 4}
SLOTS = SlotRegistry()

# utils/cassette.py
class CassetteSession: path; mode: Literal["record", "replay", "record_missing"]; get(key)->dict|None; put(key, kind, response) (append JSONL, flush)
@contextmanager def cassette_context(path, mode="record_missing") -> CassetteSession   # sets ContextVar
```

## 5. Module (`operad/core/module.py`)

```python
NodeKind = Literal["cognitive", "platform", "transform", "composite"]
CompositeKind = Literal["sequential", "parallel", "router", "map", "loop", "pattern", "graph"]   # "graph" = traced Workflow (contract addendum)

class Module(Generic[In, Out]):
    input: type[BaseModel]; output: type[BaseModel]          # class attrs; instance may override in __init__
    node_kind: ClassVar[NodeKind]; composite_kind: ClassVar[CompositeKind | None] = None
    def __init__(self, **param_overrides)                      # NEVER touches providers/network
    # child registry: assigning a Module to an attribute registers it (ordered) in self._children
    def named_children(self) -> Iterator[tuple[str, Module]]
    def named_modules(self, prefix: str = "") -> Iterator[tuple[str, Module]]   # root path "" ; children "a", "a.b"
    def named_parameters(self, prefix: str = "") -> Iterator[tuple[str, Parameter]]   # "planner.task", "map.body.rules"; persistent objects
    def parameters(self) -> list[Parameter]
    def mark_trainable(self, *patterns: str) -> Self           # fnmatch on full param path; no patterns = all
    def freeze_parameters(self, *patterns: str) -> Self
    def build(self) -> Self; async def abuild(self) -> Self   # recursive; traces graphs; verifies ports; idempotent; resets on structural change
    def __call__(self, x=None, /, **fields)                    # SYNC def: while tracing -> PortProxy; else -> coroutine of invoke(x)
    async def invoke(self, x: In) -> WorkflowOutput[Out]       # root: opens run_context if none; builds if needed; returns envelope
    async def forward(self, x: In) -> Out                      # leaves implement; composites implement their semantics
    async def _run(self, x: In, path: str, index: int | None = None) -> Out   # internal: node_frame + forward; used by composites for children
    def to_spec(self) -> WorkflowSpec                          # cached by param_epoch(); requires built
    @property spec_digest -> str
    def to_mermaid(self) -> str; def to_io_graph(self) -> dict
    def __rshift__(self, other) -> Sequential
    # Lazy optimizer seam (C1). Zero imports of operad.eval/train at module import time:
    async def evaluate(self, *a, **kw): from operad.eval import evaluate; return await evaluate(self, *a, **kw)
    async def repair(self, *a, **kw):   from operad.train import repair;  return await repair(self, *a, **kw)
    async def fit(self, *a, **kw):      from operad.train import fit;     return await fit(self, *a, **kw)
    # spec hooks (override per class):
    def _spec_attrs(self) -> dict                              # JSON constructor state (NOT params, NOT children)
    @classmethod def _from_spec(cls, attrs: dict, children: dict[str, Module]) -> Self   # default: cls(**attrs) then attach children

class WorkflowOutput(BaseModel, Generic[Out]):
    response: Out; run_id: str; spec_digest: str; hash_content: str          # hash_content = sha256 of response JSON
    latency_ms: float; input_tokens: int; cached_input_tokens: int; output_tokens: int; cost_microusd: int
    citations: list[VerifiedCitationBinding] = []; artifacts: dict[str, Any] = {}; trace: WorkflowTrace
    @property output -> Out
OperadOutput = WorkflowOutput
```

## 6. Tracing & IR (`operad/core/build.py`, `operad/ir/`)

- `Workflow(Module)` (`node_kind="composite"`, `composite_kind="graph"`): user subclass writes a **sync** `def forward(self, x)` using children:
  ```python
  class Audit(Workflow[Question, Answer]):
      def __init__(self):
          super().__init__()
          self.plan = Planner(); self.search = KnowledgeSearch(database="legalbench-rag"); self.answer = Synth()
      def forward(self, x):
          p = self.plan(x)                                  # whole-port edge (type must equal/subclass child.input)
          hits = self.search(query=p.query)                 # kwargs => FieldMap onto self.search.input
          return self.answer(question=x.question, evidence=hits.items)   # multi-ancestor FieldMap
  ```
  `build()` traces `forward` ONCE with `PortProxy(RefExpr("input"), type=self.input)`. Each child call records a `Step(id, child_name, binding: RefExpr | FieldMap)`; step ids = child attr name, `name#2` on reuse. Return value: a PortProxy or a `dict[str, PortProxy | const]` (FieldMap onto `self.output`). Types are verified statically (field existence, annotation compatibility, required fields present) -> `BuildError("port_mismatch")`.
  `PortProxy.__bool__/__iter__/__len__/__index__` raise `BuildError("payload_branch")`. Comparisons (`== != < <= > >=`) return `PredicateExpr`; `&`, `|`, `~` combine predicates. `.field` and `[int]` extend the path.
  Execution interprets the recorded graph (NOT Python forward): every step is an asyncio task awaiting its dependencies -> automatic max parallelism. Materialize FieldMap via `child.input.model_validate(dict)`.
- `ir/expr.py`: `RefExpr(source: Literal["input","step","item","state"], step: str | None, path: tuple[str | int, ...])`, `FieldMap(fields: dict[str, RefExpr | Const])`, `Const(value: JSON)`, `PredicateExpr(op: Literal["eq","ne","lt","le","gt","ge","and","or","not","truthy"], args: list[RefExpr | Const | PredicateExpr])`. All pydantic, JSON round-trippable; `resolve(ref, env)`, `evaluate(pred, env)`.
- `ir/spec.py`:
  ```python
  class TypeSpec(BaseModel): name: str; import_path: str | None; json_schema: dict       # draft 2020-12 via model_json_schema()
  class NodeSpec(BaseModel): path: str; parent: str | None; name: str; class_path: str ("module:Qualname")
      node_kind; composite_kind; input_type: str; output_type: str; attrs: dict; params: dict[str, dict]; pinned_rules: list[str] = []
      predicate: PredicateExpr | None = None; is_back_edge: bool = False
  class EdgeSpec(BaseModel): parent: str; step: str; binding: RefExpr | FieldMap; depends_on: list[str]   # graph composites (+ output binding with step="__output__")
  class WorkflowSpec(BaseModel): version: Literal["operad.workflow.v1"]; root: str (class path); types: dict[str, TypeSpec]; nodes: list[NodeSpec]; edges: list[EdgeSpec]; spec_digest: str
  class WorkflowBundle(BaseModel): spec: WorkflowSpec; metadata: dict = {}; def save(path); @classmethod load(path)
  def to_spec(module) -> WorkflowSpec; def from_spec(spec) -> Module    # spec_digest = sha256(canonical_json(spec without spec_digest))
  ```
  `from_spec` imports `class_path`, calls `_from_spec(attrs, children)`; graph composites get their graph from `edges` (forward is NOT re-run); params restored by value; schema digests checked against `types` -> `BuildError("schema_drift")`. Non-importable callables (lambdas, locals) -> `BuildError("not_serializable")` at `to_spec`.
- `Workflow.from_spec = staticmethod(from_spec)`; `Workflow.from_intent` (phase 2).

## 7. Operators (`operad/core/operators.py`) — all `node_kind="composite"` except Select/Fn (`"transform"`)

- `Select(input, output, **paths)` e.g. `Select(QA, SearchIn, query="question")`: zero-LLM projection.
- `Fn(func, *, input, output)`: deterministic transform; `func` sync or async; serialized by import path.
- `Sequential(*modules)` (`>>`): chain type check.
- `Parallel(merge=None, **branches)`: same input to all branches concurrently; output = cached dynamic model `{branch: branch.output}`; optional `merge` Module maps that to final output.
- `Router(selector, routes: dict[str, Module], merge=None)`: selector output has `label: Literal[...]` (single) or `labels: list[Literal[...]]` (multi-label; output = dynamic `{label: Optional[route.output]}` then optional merge). Build verifies Literal values == route keys (exhaustive) and all routes share input/output types. Frame records fired/unfired branches.
- `Guard(when, then, otherwise)`: `when` is a lambda over the input PortProxy traced at build to `PredicateExpr`; routes `"then"`/`"otherwise"`.
- `Map(body, concurrency=None)`: input `MapIn[body.input]` (`items: list[I]`), output `MapOut[body.output]`; runs `self.body` directly per item (ZERO `.clone()`), frames carry item index. 1-leader `PromptCachePrimer`: when body contains a cognitive leaf whose `(model, prompt_cache_key)` has not been seen this process, item 0 starts ~0.4 s ahead (`OPERAD_PRIMER_MS`, 0 disables).
- `Loop(body, *, until, max_iter, init=None, finalize=None)`: `body: Module[S, S]`; `until` lambda over state proxy -> `PredicateExpr` (source "state"); do-while, bounded by `max_iter` (required, >=1); `init: Module[In, S] | None`, `finalize: Module[S, Out] | None`. Body traced once; spec marks it `is_back_edge=True`.

## 8. Agent (`operad/core/agent.py`, `operad/core/render.py`)

```python
class Agent(Module[In, Out]):
    node_kind = "cognitive"
    role: str = ""; style: str = ""; context: str = ""          # static, NOT params
    pinned_rules: tuple[str, ...] = ()                          # immutable: reassigning on an instance after __init__ raises AttributeError; never a Parameter
    task = text(""); rules = rules(()); examples = examples(()); config = config(None)   # trainable ParamFields
    tools: Sequence[Tool] = (); max_tool_rounds: int = 4
    def __init__(self, *, input=None, output=None, role=None, style=None, context=None, pinned_rules=None,
                 task=None, rules=None, examples=None, config=None, tools=None, max_tool_rounds=None)
    async def forward(self, x: In) -> Out                      # render -> client.generate (json_schema=output schema) -> output.model_validate_json
```
Render order (prefix-stable, static -> mutable): `<role>`, `<pinned_rules>`, `<output_schema>`, `<style>`, `<task>`, `<rules>`, `<examples>` = STATIC system prefix (cached per (id(agent), param_epoch())); then `<context>` + user message (input JSON). `prompt_cache_key = f"operad:{type(agent).__name__}:{sha256(static_prefix)[:16]}"`. Frame gets `rendered_prompt`, `prompt_cache_key`, `model`, tokens.

## 9. Invariants every sub-agent must preserve
- Constructors never touch providers/network. `build()` before invocation (invoke auto-builds).
- Composites route; payload decisions live in leaves/routers/predicates.
- `0` pickle, `0` `.clone()` in operators, `0` global mutable run state (only ContextVars + process-wide pools/semaphores).
- Offline tests use FakeLeaf (subclass Agent, override `forward`) or cassettes; live tests only under `tests/integration` gated by `OPERAD_INTEGRATION`.
- Never write tokens/keys anywhere. Header token comes from env (`GATEWAYS_AI_TOKEN`, `KNOWLEDGE_TOKEN`) defaulting to the loopback placeholder `local-benchmark-token`.
