"""Sparse reverse-DAG `pullback`: one `BlameVerdict` -> per-parameter gradients (C4.3).

Only `requires_grad` params of the blamed nodes (re-credited via `credit_path`) receive a gradient; abstaining verdict
kinds yield `{}`. Map/Loop items of one node merge into a single gradient: `targeted_critiques` may key a node
(`"extract"`) or one item (`"extract[2]"`); messages are de-duplicated and joined, severity is the verdict's times the
share of the node's frames that were critiqued. Multiple targets crediting the same node merge cleanly.

`failure_tag` picks the param kinds (`TAG_KINDS`, default `PROMPT_KINDS`): `capacity` targets a trainable `.config`
param (for tier/effort step-up via `step_up_config`); other tag-matched params count only if `rewrite.proposable`. A
node with no matching param hands the gradient to its prompt params, and a platform node to its upstream cognitive
producer.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from operad.core.config import reasoning_efforts, resolve_model
from operad.eval.seam import Param, WorkflowTrace
from operad.optim.blamer import BlameVerdict, credit_path, query_writer
from operad.optim.gradient import TextualGradient
from operad.optim.rewrite import proposable

PROMPT_KINDS = frozenset({"text", "rules", "examples"})
TAG_KINDS = {
    "retrieval_miss": frozenset({"hyper"}),
    "decision_boundary": frozenset({"criteria", "float"}),
    "capacity": frozenset({"config"}),
}
_EFFORT_UP = {None: "high", "none": "low", "low": "medium", "medium": "high"}
_TIER_UP = {
    "gpt-6-luna": "gpt-6.1-terra",
    "gpt-5.4-nano": "gpt-6.1-terra",
    "gpt-6.1-terra": "gpt-6.1-sol",
    "gpt-5.4-mini": "gpt-6.1-sol",
}


def step_up_config(value: Any) -> Any | None:
    """One-step-up effort or tier move for a `capacity`-blamed `.config` value, or None if already at ceiling."""
    model = resolve_model(value.model) if getattr(value, "model", None) else None
    if not model:
        return None
    has_effort = "reasoning_effort" in type(value).model_fields
    effort = getattr(value, "reasoning_effort", None) if has_effort else None
    efforts = reasoning_efforts(model) if has_effort else None
    if efforts and (nxt := _EFFORT_UP.get(effort)) in efforts:
        return value.model_copy(update={"reasoning_effort": nxt})
    if nxt_model := _TIER_UP.get(model):
        upd: dict[str, Any] = {"model": nxt_model}
        if has_effort and (nxt_efforts := reasoning_efforts(nxt_model)) and effort not in (None, *nxt_efforts):
            upd["reasoning_effort"] = "low" if "low" in nxt_efforts else nxt_efforts[0]
        return value.model_copy(update=upd)
    return None


def _owned(params: Mapping[str, Param], node: str, kinds: frozenset[str]) -> list[str]:
    return [p for p, q in params.items() if q.requires_grad and q.kind in kinds and p.rpartition(".")[0] == node]


def pullback(verdict: BlameVerdict, trace: WorkflowTrace, params: Mapping[str, Param]) -> dict[str, TextualGradient]:
    if verdict.kind != "node":
        return {}
    crit = verdict.targeted_critiques
    grads: dict[str, TextualGradient] = {}
    for target in verdict.target_paths:
        node = credit_path(target, trace)
        if node is None:
            continue
        notes = [
            crit.get(f"{target}[{f.iteration_or_item_index}]")
            or crit.get(f"{node}[{f.iteration_or_item_index}]")
            or crit.get(target)
            or crit.get(node)
            or verdict.rationale
            or ""
            for f in trace.frames
            if f.node_path == node
        ]
        merged = list(dict.fromkeys(n for n in notes if n))
        if not merged:
            continue
        severity = verdict.severity * sum(map(bool, notes)) / len(notes)
        kinds = TAG_KINDS.get(verdict.failure_tag, PROMPT_KINDS)
        paths = [
            p for p in _owned(params, node, kinds)
            if kinds is PROMPT_KINDS or params[p].kind == "config" or proposable(params[p])
        ]
        if not paths:
            node = query_writer(node, trace)
        paths = paths or _owned(params, node, PROMPT_KINDS)
        for p in paths:
            if p in grads:
                prev = grads[p]
                msg = "\n".join(dict.fromkeys([*prev.message.splitlines(), *merged]))
                grads[p] = TextualGradient(
                    message=msg,
                    severity=max(prev.severity, severity),
                    target_paths=list(dict.fromkeys([*prev.target_paths, node])),
                )
            else:
                grads[p] = TextualGradient(message="\n".join(merged), severity=severity, target_paths=[node])
    return grads


__all__ = ["PROMPT_KINDS", "TAG_KINDS", "pullback", "step_up_config"]
