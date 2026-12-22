"""Sparse reverse-DAG `pullback`: one `BlameVerdict` -> per-parameter gradients (C4.3).

Only the parameters of the blamed nodes receive a gradient (`requires_grad=True`
only; path conventions in `operad.optim.blamer`). Each target is re-credited via
`credit_path`: a Router or its unfired branch -> the selector, a 0-LLM transform ->
its upstream producer along `edges`. Map/Loop items of one node merge into a
single gradient: `targeted_critiques` may key a node (`"extract"`) or one item
(`"extract[2]"`); messages are de-duplicated and joined, severity is the mean over
the node's frames (verdict severity where critiqued, 0 elsewhere).
`ConfigurationParameter`s (`kind == "configuration"`) are credited only when
`failure_tag` is in `CAPACITY_TAGS`. Abstaining verdict kinds yield `{}`.
"""

from __future__ import annotations

from collections.abc import Mapping

from operad.eval.seam import Param, WorkflowTrace
from operad.optim.blamer import BlameVerdict, credit_path
from operad.optim.gradient import TextualGradient

CAPACITY_TAGS = frozenset({"capacity", "reasoning_depth"})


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
        grad = TextualGradient(
            message="\n".join(merged),
            severity=verdict.severity * sum(map(bool, notes)) / len(notes),
            target_paths=[node],
        )
        for path, p in params.items():
            owner = path.rpartition(".")[0]
            if (
                p.requires_grad
                and owner == node
                and (p.kind != "config" or verdict.failure_tag in CAPACITY_TAGS)
            ):
                grads[path] = grad
    return grads


__all__ = ["CAPACITY_TAGS", "pullback"]
