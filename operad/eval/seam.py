"""What `operad.eval` / `operad.optim` / `operad.train` read from an engine run.

The `Protocol`s list the fields this stack uses of the engine's `WorkflowTrace`, `TraceFrame`,
`WorkflowOutput`, `Parameter` and `Module`, so offline doubles (`tests/optim/fakes.py`) satisfy them too.
`as_text` / `all_text` are the text views every prompt and screen here uses (`ImagePart` data redacted).
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field
from pydantic_core import to_jsonable_python

from operad.optim.gradient import TextualGradient
from operad.utils.hashing import REDACT
from operad.utils.text import extract_strings

NodeKind = Literal["cognitive", "platform", "transform", "composite"]
CompositeKind = Literal["sequential", "parallel", "router", "map", "loop", "pattern", "graph"]

In_co = TypeVar("In_co", contravariant=True)
Out_co = TypeVar("Out_co", covariant=True)
PAUSED = "workflow paused at "  # `EvalContext.error` prefix of a run paused at an `ApprovalGate` (`run_samples`)


@runtime_checkable
class TraceFrame(Protocol):
    """One node execution (C4.2)."""

    node_path: str
    node_kind: NodeKind
    composite_kind: CompositeKind | None
    node_class: str
    iteration_or_item_index: int | None
    input_dump: Any
    output_dump: Any
    rendered_prompt: str | None
    tool_calls: Sequence[Mapping[str, Any]]
    minted_citations: Sequence[str]
    cost_microusd: int
    replayed_cost_microusd: int  # the part of `cost_microusd` served from a cassette ($0 live)
    latency_ms: float
    error: str | None  # `error_text` of what the node raised, or a fail-soft `external_service: ...` stamp


@runtime_checkable
class WorkflowTrace(Protocol):
    """Ordered frames plus static graph structure (C4.2)."""

    run_id: str
    frames: Sequence[TraceFrame]
    # (upstream_path, downstream_path) FieldMap dependencies.
    edges: Sequence[tuple[str, str]]
    # router_path -> branch node paths that did not fire.
    unfired: Mapping[str, Sequence[str]]
    replayed_cost_microusd: int  # summed over leaf frames


@runtime_checkable
class Citation(Protocol):
    """`VerifiedCitationBinding` as seen by graders (C3.4)."""

    alias: str  # compact alias, e.g. "C1"
    handle: str  # "knowledge-cite-<24hex>"
    text: str  # verbatim source text the binding resolves to


@runtime_checkable
class WorkflowOutput(Protocol[Out_co]):
    response: Out_co
    run_id: str
    latency_ms: float
    cost_microusd: int
    citations: Sequence[Citation]
    trace: WorkflowTrace


@runtime_checkable
class Param(Protocol):
    """Persistent `Parameter` handle (C1.2); its path is its `named_parameters()` key."""

    name: str  # the field name on its node (`rules`), not the path (`planner.rules`)
    kind: str
    requires_grad: bool
    grad: TextualGradient | None
    constraint: Any

    def read(self) -> Any: ...
    def write(self, new: Any) -> None: ...


@runtime_checkable
class Workflow(Protocol[In_co, Out_co]):
    """Any built `Module[In, Out]` (C1.1)."""

    async def __call__(self, x: In_co) -> WorkflowOutput[Out_co]: ...
    def named_parameters(self) -> Iterable[tuple[str, Param]]: ...
    def pinned_rules_digest(self) -> str: ...


class Leaf(Protocol[In_co, Out_co]):
    """An LLM-backed helper (judge, blamer, rewriter): any `Agent[In, Out]`."""

    async def __call__(self, x: In_co) -> Any: ...  # returns an object with `.response: Out`


class Sample(BaseModel):
    """One dataset row; `id` is the split-integrity and pairing key."""

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    id: str
    input: Any
    expected: Any = None
    stratum: str = "all"
    tags: tuple[str, ...] = ()


class EvalContext(BaseModel):
    """Everything a criterion may look at (C4.1)."""

    model_config = ConfigDict(arbitrary_types_allowed=True, frozen=True)

    sample_id: str
    input: Any
    predicted: Any
    expected: Any = None
    trace: Any = None  # WorkflowTrace
    citations: tuple[Any, ...] = ()  # Citation
    # `[T#]` tables bound in the run (`alias`, `rows`: `WorkflowOutput.artifacts["tables"]`); None: not recorded
    tables: tuple[Any, ...] | None = None
    cost_microusd: int = 0
    latency_ms: float = 0.0
    error: str | None = None  # the workflow raised: `trace` holds the frames recorded before it, `predicted` is None


class EvalOutcome(BaseModel):
    score: float
    gradient: TextualGradient = Field(default_factory=TextualGradient.null_gradient)
    veto: bool = False
    tags: list[str] = Field(default_factory=list)


def as_text(x: Any) -> str:
    """`x` as prompt text: a str as is, else sorted JSON (`", "` / `": "` separators, which helper prompts and their
    cassette keys hold) with `ImagePart` data redacted: no base64 in prompts."""
    if isinstance(x, str):
        return x
    return json.dumps(to_jsonable_python(x, by_alias=False, fallback=str, context=REDACT), sort_keys=True, ensure_ascii=False)


def all_text(x: Any) -> str:
    """Every string leaf of `x`, newline-joined, `ImagePart` data redacted; values that are not JSON are skipped."""
    return "\n".join(extract_strings(to_jsonable_python(x, by_alias=False, fallback=lambda _: None, context=REDACT)))


__all__ = [
    "Citation",
    "CompositeKind",
    "EvalContext",
    "EvalOutcome",
    "Leaf",
    "NodeKind",
    "PAUSED",
    "Param",
    "Sample",
    "TextualGradient",
    "TraceFrame",
    "Workflow",
    "WorkflowOutput",
    "WorkflowTrace",
    "all_text",
    "as_text",
]
