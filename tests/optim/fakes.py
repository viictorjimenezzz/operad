"""Offline doubles satisfying `operad.eval.seam` Protocols (no engine needed)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from operad.optim.gradient import TextualGradient
from operad.utils.hashing import sha256_hex


@dataclass
class Frame:
    node_path: str
    node_kind: str = "cognitive"
    composite_kind: str | None = None
    node_class: str = ""
    iteration_or_item_index: int | None = None
    input_dump: dict[str, Any] = field(default_factory=dict)
    output_dump: dict[str, Any] = field(default_factory=dict)
    rendered_prompt: str | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    minted_citations: list[str] = field(default_factory=list)
    cost_microusd: int = 0
    replayed_cost_microusd: int = 0
    latency_ms: float = 0.0
    error: str | None = None


@dataclass
class Trace:
    frames: list[Frame]
    edges: list[tuple[str, str]] = field(default_factory=list)
    unfired: dict[str, list[str]] = field(default_factory=dict)
    run_id: str = "run"

    @property
    def replayed_cost_microusd(self) -> int:
        return sum(f.replayed_cost_microusd for f in self.frames)


@dataclass
class Cite:
    alias: str
    handle: str
    text: str


@dataclass
class Out:
    response: Any
    trace: Trace
    citations: list[Cite] = field(default_factory=list)
    run_id: str = "run"
    latency_ms: float = 1.0
    cost_microusd: int = 0


@dataclass
class Param:
    name: str
    kind: str
    value: Any
    requires_grad: bool = True
    grad: TextualGradient | None = None
    constraint: Any = None

    def read(self) -> Any:
        return self.value

    def write(self, new: Any) -> None:
        self.value = new


class FakeWorkflow:
    """`fn(x, values) -> Out` where `values` maps param path -> current value."""

    def __init__(
        self,
        params: dict[str, tuple[str, Any]],
        fn: Callable[[Any, dict[str, Any]], Out],
        pinned: dict[str, tuple[str, ...]] | None = None,
    ) -> None:
        self.params = {p: Param(p, k, v) for p, (k, v) in params.items()}
        self.fn = fn
        self.pinned = dict(pinned or {})
        self.calls = 0

    async def __call__(self, x: Any) -> Out:
        self.calls += 1
        return self.fn(x, {p: q.value for p, q in self.params.items()})

    def named_parameters(self):
        return iter(self.params.items())

    def pinned_rules_digest(self) -> str:
        return sha256_hex(self.pinned)


class ScriptedLeaf:
    """LLM-helper double: returns `responder(x)` wrapped like a `WorkflowOutput` (`.response`)."""

    def __init__(self, responder: Callable[[Any], Any]) -> None:
        self.responder = responder
        self.seen: list[Any] = []

    async def __call__(self, x: Any) -> Any:
        self.seen.append(x)

        class _O:
            response = self.responder(x)

        return _O()
