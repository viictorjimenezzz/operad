"""Sparse reverse-DAG `pullback`: one `BlameVerdict` -> per-parameter gradients (C4.3).

Only the parameters of the blamed nodes receive a gradient (`requires_grad=True`
only; path conventions in `operad.optim.blamer`). Each target is re-credited via
`credit_path`: a Router or its unfired branch -> the selector, a 0-LLM transform ->
its upstream producer along `edges`. Map/Loop items of one node merge into a
single gradient: `targeted_critiques` may key a node (`"extract"`) or one item
(`"extract[2]"`); messages are de-duplicated and joined, severity is the mean over
the node's frames (verdict severity where critiqued, 0 elsewhere).

`failure_tag` picks the param kinds (`TAG_KINDS`, default `PROMPT_KINDS`):
`retrieval_miss` -> platform `hyper` knobs (`top_k`, `mode`), `decision_boundary` ->
`criteria` (incl. axes) + `float` (`confidence_threshold`), `capacity` -> `config`.
Tag-matched params are kept only if `rewrite.proposable` (so `config`, which `propose`
never rewrites, and unconstrained knobs never absorb a gradient). When the node has no
such trainable param, the prompt params get the gradient instead, and a platform node
hands it to its upstream cognitive producer.
Abstaining verdict kinds yield `{}`.
"""

from __future__ import annotations

from collections.abc import Mapping

from operad.eval.seam import Param, WorkflowTrace
from operad.optim.blamer import BlameVerdict, credit_path, upstream
from operad.optim.gradient import TextualGradient
from operad.optim.rewrite import proposable

PROMPT_KINDS = frozenset({"text", "rules", "examples"})
TAG_KINDS = {
    "retrieval_miss": frozenset({"hyper"}),
    "decision_boundary": frozenset({"criteria", "float"}),
    "capacity": frozenset({"config"}),
}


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
            crit.get(f"{target}[{f.iteration_or_item_index}]") or crit.get(target, "")
            for f in trace.frames
            if f.node_path == node
        ]
        merged = list(dict.fromkeys(n for n in notes if n))
        if not merged:
            continue
        severity = verdict.severity * sum(map(bool, notes)) / len(notes)
        kinds = TAG_KINDS.get(verdict.failure_tag, PROMPT_KINDS)
        paths = [p for p in _owned(params, node, kinds) if kinds is PROMPT_KINDS or proposable(params[p])]
        if not paths and any(f.node_path == node and f.node_kind == "platform" for f in trace.frames):
            node = upstream(node, trace, ("cognitive",)) or node
        paths = paths or _owned(params, node, PROMPT_KINDS)
        grad = TextualGradient(message="\n".join(merged), severity=severity, target_paths=[node])
        grads.update(dict.fromkeys(paths, grad))
    return grads


__all__ = ["PROMPT_KINDS", "TAG_KINDS", "pullback"]
