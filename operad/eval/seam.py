"""Structural seam between `orch-engine` producers and `orch-optim` consumers.

Everything `operad.eval` / `operad.optim` / `operad.train` needs from the
engine (`01-CONTRACTS.md` C1-C4) is expressed here as a `Protocol`, so this
stack runs offline today and binds to the engine's concrete `WorkflowTrace`,
`WorkflowOutput`, `Parameter` and `Module` types at merge without changes.

Fields marked `# proposed` are not yet in C4 and are surfaced to the
Coordinator in the Wave 1 report.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from operad.optim.gradient import TextualGradient

NodeKind = Literal["cognitive", "platform", "transform", "composite"]
CompositeKind = Literal["sequential", "parallel", "router", "map", "loop", "pattern", "graph"]

In_co = TypeVar("In_co", contravariant=True)
Out_co = TypeVar("Out_co", covariant=True)


@runtime_checkable
class TraceFrame(Protocol):
    """One node execution (C4.2)."""

    node_path: str
    node_kind: NodeKind
    composite_kind: CompositeKind | None
    iteration_or_item_index: int | None
    input_dump: Any
    output_dump: Any
    rendered_prompt: str | None
    tool_calls: Sequence[Mapping[str, Any]]
    minted_citations: Sequence[str]
    cost_microusd: int
    replayed_cost_microusd: int  # the part of `cost_microusd` served from a cassette ($0 live)
    latency_ms: float
    error: str | None  # proposed: exception text when the node raised (503/timeout/...)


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
    """Persistent `Parameter` handle (C1.2)."""

    path: str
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
    def all_pinned_rules(self) -> Mapping[str, tuple[str, ...]]: ...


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
    cost_microusd: int = 0
    latency_ms: float = 0.0
    error: str | None = None  # the workflow raised: `trace` holds the frames recorded before it, `predicted` is None


class EvalOutcome(BaseModel):
    score: float
    gradient: TextualGradient = Field(default_factory=TextualGradient.null_gradient)
    veto: bool = False
    tags: list[str] = Field(default_factory=list)


__all__ = [
    "Citation",
    "CompositeKind",
    "EvalContext",
    "EvalOutcome",
    "Leaf",
    "NodeKind",
    "Param",
    "Sample",
    "TextualGradient",
    "TraceFrame",
    "Workflow",
    "WorkflowOutput",
    "WorkflowTrace",
]
