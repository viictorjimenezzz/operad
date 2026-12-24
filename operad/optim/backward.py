"""Sparse reverse-DAG `pullback`: one `BlameVerdict` -> per-parameter gradients (C4.3).

Only `requires_grad` params of the blamed nodes (re-credited via `credit_path`) receive a gradient; abstaining verdict
kinds yield `{}`. Map/Loop items of one node merge into a single gradient: `targeted_critiques` may key a node
(`"extract"`) or one item (`"extract[2]"`); messages are de-duplicated and joined, severity is the verdict's times the
share of the node's frames that were critiqued.

`failure_tag` picks the param kinds (`TAG_KINDS`, default `PROMPT_KINDS`); tag-matched params count only if
`rewrite.proposable`, so `config` and unconstrained knobs never absorb a gradient. A node with no such param hands the
gradient to its prompt params, and a platform node to its upstream cognitive producer.
"""

from __future__ import annotations

from collections.abc import Mapping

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
        if not paths:
            node = query_writer(node, trace)
        paths = paths or _owned(params, node, PROMPT_KINDS)
        grad = TextualGradient(message="\n".join(merged), severity=severity, target_paths=[node])
        grads.update(dict.fromkeys(paths, grad))
    return grads


__all__ = ["PROMPT_KINDS", "TAG_KINDS", "pullback"]
