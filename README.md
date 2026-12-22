# operad

**Typed, compiled, self-improving cognitive workflows over Uthereal Knowledge.**

`operad` composes `Module[In, Out]` nodes the way `torch.nn` composes layers: cognitive leaves
(`Agent`, `DecisionAgent`, `DecisionBatchScorer`), platform nodes (`KnowledgeSearch`, `KnowledgeRetrieve`,
`KnowledgeRead`, `KnowledgeTabular`, `KnowledgeAsk`, `ToolNode`), zero-LLM transforms (`Select`, `Fn`), and
closed structural operators (`Sequential`/`>>`, `Parallel`, `Router`, `Guard`, `Map`, `Loop`). `build()`
verifies every port statically at zero token cost, and any module compiles 1:1 to a pure-JSON,
content-addressed `WorkflowSpec` (zero `pickle`).

Program docs: [`.conductor/foundry-workflows/`](.conductor/foundry-workflows/) (vision, contracts, design spec).

## Install

```bash
uv sync
```

Python 3.12+. Runtime deps: `pydantic` v2 and `httpx`. Models are served by GatewaysAI
(`GATEWAYS_AI_URL`, default `http://127.0.0.1:18443`); Knowledge by `KNOWLEDGE_QUERY_URL`
(default `http://127.0.0.1:18500`).

## Tour

```python
from pydantic import BaseModel
from operad import Agent, KnowledgeSearch, Workflow, cassette_context
from operad.platform import Evidence

class Question(BaseModel):
    question: str

class Answer(BaseModel):
    answer: str

class SynthIn(BaseModel):
    question: str
    evidence: list[Evidence]

class Synth(Agent[SynthIn, Answer]):
    input, output = SynthIn, Answer
    role = "You answer contract questions from evidence receipts."
    task = "Answer in one sentence and cite receipts as [C#]."
    pinned_rules = ("Never cite a marker that is not in the evidence.",)  # immutable, never trained

class Audit(Workflow[Question, Answer]):
    def __init__(self):
        super().__init__()
        self.search = KnowledgeSearch("legalbench-rag", mode="lexical")
        self.answer = Synth()

    def forward(self, x):                     # traced once at build(); never re-run per call
        hits = self.search(query=x.question)  # kwargs build a typed FieldMap
        return self.answer(question=x.question, evidence=hits.items)

wf = Audit().build()                          # zero-token port verification
spec = wf.to_spec()                           # pure JSON, SHA-256 spec_digest
with cassette_context("audit.jsonl", mode="record_missing"):
    out = await wf(Question(question="Can either party terminate for convenience?"))
out.response, out.cost_microusd, out.cached_input_tokens, out.citations, out.trace
print(wf.summary())                           # Markdown table: kinds, models, trainable/pinned counts
wf.save("audit.json")                         # zero-pickle WorkflowBundle (spec + metadata), atomic
wf = Workflow.load("audit.json")              # or operad.load(); BuildError("schema_drift") if tampered
```

## CLI

```bash
operad inspect audit.json --mermaid                  # summary, spec_digest, pinned-rules hash, graph
operad replay audit.json run.jsonl --input '{...}'   # $0 deterministic replay from a cassette
operad studio --port 8420                            # Studio (needs `operad[dashboard]`)
```
Bundles with non-`operad.` classes need `--trust PREFIX` or `OPERAD_TRUSTED_IMPORTS`.

## Layout

| Package | Contents |
| --- | --- |
| `operad/core` | `Module`, `Agent`, parameters (`ParameterStore`), tracing (`Workflow`, `PortProxy`), operators |
| `operad/ir` | `RefExpr`/`FieldMap`/`PredicateExpr`, `WorkflowSpec`/`WorkflowBundle`, views, `from_intent` |
| `operad/runtime` | `ExecutionContext`, `WorkflowTrace`, effects + cassettes, model-lane slots, budgets |
| `operad/platform` | `GatewaysAI`, Knowledge client + nodes, `ArtifactSidecar` (`[C#]` citations), registry |
| `operad/agents` | Cognitive leaves and lifted patterns (`SelfRefine`, `BestOfN`, `VerifiedSynthesizer`, `Debate`, `ReAct`, `SearchScreenRead`, `HybridTabularRetrieve`, `IterativeRetrieve`) |
| `operad/tools` | `Tool`, `@tool`, `ToolNode`; `calc.NumericCalcTool` ($0 exact Decimal arithmetic) |

`wf.evaluate()`, `wf.repair()` and `wf.fit()` dispatch lazily to `operad.eval` / `operad.train`.

## Tests

```bash
uv run pytest tests/engine -q          # offline invariants (FakeLeaf + cassettes)
```
