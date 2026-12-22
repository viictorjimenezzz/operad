"""Topological causal `Blamer` (04-SOTA-DESIGN §2.1, C4.3).

Conventions (shared with `pullback`, `rewrite`, `bootstrap`):

- Parameter path is `f"{node_path}.{field}"` (`planner.task`, `planner.rules`,
  `planner.config`, `search.top_k`); a node owns the params under `node_path + "."`.
- `node_kind`: `cognitive` (prompt params), `platform` (Knowledge*/ToolNode: only
  declared hyperparams), `transform` (Select/Fn/auditors: 0 params), `composite`
  (Sequential/Parallel/Router/Map/Loop: 0 params). A Router's selector is the
  cognitive child frame `f"{router_path}.selector"`.
- Map/Loop items are several frames sharing `node_path` with distinct
  `iteration_or_item_index`.
- Frames are in execution order, which is a topological order of the DAG.
- Control flow: a frame with `composite_kind == "loop"` whose `output_dump` has
  `converged: False`, or any frame whose `output_dump["stopped_by"]` is `"guard"`
  or `"budget"` (proposed fields). External: `frame.error` matching
  503/429/timeout/connection.
- `failure_tag` vocabulary consumed downstream: `"hyperparameter"` keeps blame on a
  platform node's declared knobs; `"capacity"` / `"reasoning_depth"` credit
  `.config` (see `pullback.CAPACITY_TAGS`); anything else is descriptive.

Decision (deterministic first, LLM second):
1. passing outcome -> `no_fault`; `error` frame -> `external_service`; loop or
   guard stop -> `control_flow`; gold key content (numbers, else salient tokens)
   < 50% covered by all platform outputs -> `data_gap` unless the LLM disagrees.
2. LLM names the earliest defective node (or `no_fault` for purely stylistic
   critiques); the answer is validated against the trace, routers/unfired branches
   credit the selector, transforms credit their upstream producer, and platform
   nodes credit the upstream cognitive producer of their query. Without an LLM
   (or on an invalid answer) the earliest leaf the critique names wins, else the
   last cognitive frame.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from operad.core.agent import Agent
from operad.eval.seam import EvalContext, EvalOutcome, Leaf, TraceFrame, WorkflowTrace
from operad.optim.losses.grounding import all_text

VerdictKind = Literal["node", "data_gap", "control_flow", "external_service", "no_fault"]
HYPERPARAM_TAG = "hyperparameter"
STOPWORDS = frozenset(
    "a an the is are was were be been in on of for to by and or if not no at as it its "
    "under what which who how when where why do does did according per that this with "
    "from have has there their they these those will would should shall into than then "
    "about also only such each any all".split()
)
_EXTERNAL = re.compile(r"\b(?:503|429)\b|time[d ]?\s?out|connection", re.I)
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_WORD = re.compile(r"[a-z][a-z0-9-]*")
_CLIP = 400


class BlameVerdict(BaseModel):
    kind: VerdictKind
    target_paths: list[str] = Field(default_factory=list)
    targeted_critiques: dict[str, str] = Field(default_factory=dict)
    failure_tag: str = ""
    rationale: str = ""
    severity: float = 0.0


class NodeView(BaseModel):
    path: str
    kind: str = Field(description="node_kind[/composite_kind], or `unfired` for a branch that did not run.")
    frames: int = Field(description="Executions of this node (>1 for Map/Loop items).")
    input: str = ""
    output: str = ""
    contract: str = ""


class BlameInput(BaseModel):
    input: str
    predicted: str
    expected: str
    critique: str
    evidence_lacks_gold: bool = Field(
        description="True when retrieved evidence does not contain the expected answer's key content."
    )
    nodes: list[NodeView] = Field(description="Executed nodes in topological order, unfired branches after their router.")


class BlameDecision(BaseModel):
    kind: Literal["node", "data_gap", "no_fault"]
    node_path: str = ""
    critique: str = Field(default="", description="What the blamed node must change, phrased generally.")
    failure_tag: str = ""
    rationale: str = ""


class BlamerAgent(Agent[BlameInput, BlameDecision]):
    """Default LLM blamer; build it with a `Configuration` and pass it as `Blamer(llm=...)`."""

    input = BlameInput
    output = BlameDecision
    role = "You localize the root cause of a failing multi-node workflow run."
    task = "Walk the nodes in order and name the earliest node whose output was defective given its input."
    rules = (
        "Return `no_fault` when the critique is purely stylistic or subjective.",
        "Return `data_gap` only when `evidence_lacks_gold` is true and no better query could have found the answer.",
        "Blame a router (or its unfired branch) when the wrong branch fired.",
        "Blame a retrieval node only for its knobs (top_k, mode) and then set failure_tag `hyperparameter`.",
        "Use failure_tag `capacity` when the node reasoned too shallowly for the task.",
        "`node_path` must be copied exactly from `nodes`.",
    )


def passed(outcome: EvalOutcome, threshold: float = 1.0) -> bool:
    return not outcome.veto and outcome.score >= threshold


def as_text(x: Any) -> str:
    if isinstance(x, str):
        return x
    if isinstance(x, BaseModel):
        x = x.model_dump(mode="json")
    return json.dumps(x, default=str, sort_keys=True, ensure_ascii=False)


def numbers(text: str) -> set[str]:
    return {format(Decimal(m.replace(",", "")).normalize(), "f") for m in _NUMBER.findall(text)}


def upstream(path: str, trace: WorkflowTrace, kinds: Iterable[str]) -> str | None:
    """Nearest executed ancestor of `path` (via `edges`) whose node_kind is in `kinds`."""
    kind_of = {f.node_path: f.node_kind for f in trace.frames}
    wanted, queue, seen = set(kinds), [path], {path}
    while queue:
        cur = queue.pop(0)
        for up, down in trace.edges:
            if down == cur and up not in seen:
                if kind_of.get(up) in wanted:
                    return up
                seen.add(up)
                queue.append(up)
    return None


def _clip(text: str, limit: int = _CLIP) -> str:
    if len(text) <= limit:
        return text
    half = (limit - 5) // 2
    return f"{text[:half]} ... {text[-half:]}"


def credit_path(path: str, trace: WorkflowTrace) -> str | None:
    """Map a blamed path to the executed node that owns the fix, or None if invalid."""
    first = _first_frames(trace)
    router = next((r for r, bs in trace.unfired.items() if path in bs), None)
    if router is None and path in first and first[path].composite_kind == "router":
        router = path
    if router is not None:
        path = f"{router}.selector" if router else "selector"
    frame = first.get(path)
    if frame is None or frame.node_kind == "composite":
        return None
    if frame.node_kind == "transform":
        return upstream(path, trace, ("cognitive", "platform"))
    return path


@dataclass(frozen=True)
class Blamer:
    llm: Leaf | None = None

    async def blame(self, ctx: EvalContext, outcome: EvalOutcome, *, critique: str | None = None) -> BlameVerdict:
        trace, critique = ctx.trace, critique or outcome.gradient.message
        severity = 1.0 if outcome.veto else min(1.0, max(0.0, 1.0 - outcome.score))
        frames = list(trace.frames)

        def abstain(kind: VerdictKind, paths: Iterable[str] = (), why: str = "") -> BlameVerdict:
            sev = 0.0 if kind == "no_fault" else severity
            return BlameVerdict(kind=kind, target_paths=list(dict.fromkeys(paths)), failure_tag=kind, rationale=why, severity=sev)

        if passed(outcome):
            return abstain("no_fault", why="outcome passed")
        if math.isnan(outcome.score) and not outcome.veto:
            return abstain("no_fault", why="unrated outcome: no rating, no blame")
        for f in frames:
            if f.error and _EXTERNAL.search(f.error):
                return abstain("external_service", [f.node_path], f.error)
        for f in frames:
            if _stopped(f):
                return abstain("control_flow", [f.node_path], as_text(f.output_dump))

        platform = [f for f in frames if f.node_kind == "platform"]
        gap = _evidence_lacks(ctx.expected, platform)
        decision = None
        if self.llm is not None:
            x = BlameInput(
                input=as_text(ctx.input),
                predicted=as_text(ctx.predicted),
                expected=as_text(ctx.expected),
                critique=critique,
                evidence_lacks_gold=gap,
                nodes=_cone(trace),
            )
            decision = BlameDecision.model_validate((await self.llm(x)).response)
            if decision.kind == "no_fault":
                return abstain("no_fault", why=decision.rationale)
        if gap and (decision is None or decision.kind == "data_gap"):
            why = decision.rationale if decision else "gold key content absent from all retrieved evidence"
            return abstain("data_gap", [f.node_path for f in platform], why)

        tag = (decision.failure_tag if decision else "") or (outcome.tags[0] if outcome.tags else "")
        target = _resolve(decision.node_path, trace, tag) if decision else None
        why = decision.rationale if target else "heuristic: earliest named leaf, else last cognitive node"
        if target is None:
            target = _resolve(_named_or_last(frames, " ".join([critique, *outcome.tags])), trace, tag)
        if target is None:
            return abstain("no_fault", why="no blameable node in trace")
        note = (decision.critique if decision else "") or critique or why
        return BlameVerdict(
            kind="node",
            target_paths=[target],
            targeted_critiques={target: note},
            failure_tag=tag,
            rationale=why,
            severity=severity,
        )


def _first_frames(trace: WorkflowTrace) -> dict[str, TraceFrame]:
    first: dict[str, TraceFrame] = {}
    for f in trace.frames:
        first.setdefault(f.node_path, f)
    return first


def _resolve(path: str | None, trace: WorkflowTrace, tag: str) -> str | None:
    path = credit_path(path, trace) if path else None
    if path is not None and tag != HYPERPARAM_TAG and any(
        f.node_path == path and f.node_kind == "platform" for f in trace.frames
    ):
        path = upstream(path, trace, ("cognitive",)) or path
    return path


def _stopped(f: TraceFrame) -> bool:
    out = f.output_dump if isinstance(f.output_dump, dict) else {}
    return (
        getattr(f, "converged", None) is False
        or (f.composite_kind == "loop" and out.get("converged") is False)
        or out.get("stopped_by") in ("guard", "budget")
        or bool(f.error and "BudgetExceeded" in f.error)
    )


def _evidence_lacks(expected: Any, platform: list[TraceFrame]) -> bool:
    if expected is None or not platform:
        return False
    key = numbers(as_text(expected)) or {
        w for w in _WORD.findall(all_text(expected).lower()) if len(w) > 3 and w not in STOPWORDS
    }
    if not key:
        return False
    have = {n for f in platform for n in numbers(as_text(f.output_dump))}
    have |= set(_WORD.findall(" ".join(all_text(f.output_dump) for f in platform).lower()))
    return len(key & have) / len(key) < 0.5


def _named_or_last(frames: list[TraceFrame], text: str) -> str | None:
    leaves = [f for f in frames if f.node_kind != "composite"]
    for f in leaves:
        name = f.node_path.rsplit(".", 1)[-1].lower()
        if name and re.search(rf"\b{re.escape(name)}\b", text.lower()):
            return f.node_path
    cognitive = [f.node_path for f in leaves if f.node_kind == "cognitive"]
    return cognitive[-1] if cognitive else None


def _cone(trace: WorkflowTrace) -> list[NodeView]:
    counts = Counter(f.node_path for f in trace.frames)
    contracts = getattr(trace, "contracts", {})  # proposed seam field: node_path -> contract summary
    views: list[NodeView] = []
    for f in _first_frames(trace).values():
        kind = f"{f.node_kind}/{f.composite_kind}" if f.composite_kind else f.node_kind
        views.append(
            NodeView(
                path=f.node_path,
                kind=kind,
                frames=counts[f.node_path],
                input=_clip(as_text(f.input_dump)),
                output=_clip(as_text(f.output_dump)),
            )
        )
        views += [
            NodeView(path=b, kind="unfired", frames=0, contract=contracts.get(b, ""))
            for b in trace.unfired.get(f.node_path, ())
        ]
    return views


__all__ = [
    "BlameDecision",
    "BlameInput",
    "BlameVerdict",
    "Blamer",
    "BlamerAgent",
    "NodeView",
    "credit_path",
    "passed",
]
