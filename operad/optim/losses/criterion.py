"""`Criterion` protocol and lexicographic-veto `CompositeCriterion`.

Unrated convention: a criterion that has no signal for a sample returns
`score=nan` with tag `"unrated"`; every aggregator drops NaN scores from means.
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from operad.eval.seam import EvalContext, EvalOutcome, TextualGradient


@runtime_checkable
class Criterion(Protocol):
    name: str
    veto: bool  # True: a failing outcome rejects the sample regardless of score

    async def __call__(self, ctx: EvalContext) -> EvalOutcome: ...


def _merge_gradients(grads: Sequence[TextualGradient]) -> TextualGradient:
    live = [g for g in grads if g.severity > 0]
    if not live:
        return TextualGradient.null_gradient()
    return TextualGradient(
        message="\n".join(g.message for g in live if g.message),
        by_field={k: v for g in live for k, v in g.by_field.items()},
        severity=max(g.severity for g in live),
        target_paths=list(dict.fromkeys(p for g in live for p in g.target_paths)),
    )


class CompositeCriterion:
    """Vetoed if any veto criterion vetoes (score 0.0); else weighted mean of the rated non-veto scores.

    With only veto criteria, the mean runs over all of them. Non-veto criteria that are all unrated (NaN) give NaN:
    an item the suite scorer excludes stays unrated, never the veto criteria's pass score.
    """

    name = "composite"

    def __init__(self, criteria: Sequence[Criterion], weights: Sequence[float] | None = None) -> None:
        self.criteria = list(criteria)
        self.weights = [1.0] * len(self.criteria) if weights is None else list(weights)
        if len(self.weights) != len(self.criteria):
            raise ValueError("CompositeCriterion: one weight per criterion")
        self.veto = any(c.veto for c in self.criteria)

    async def __call__(self, ctx: EvalContext) -> EvalOutcome:
        outs = await asyncio.gather(*(c(ctx) for c in self.criteria))
        rows = list(zip(self.criteria, outs, self.weights))
        rated = lambda ps: [(s, w) for s, w in ps if not math.isnan(s)]  # noqa: E731
        non_veto = [(o.score, w) for c, o, w in rows if not c.veto]
        pool = rated(non_veto if non_veto else [(o.score, w) for _, o, w in rows])
        total = sum(w for _, w in pool)
        vetoed = any(o.veto for o in outs)
        return EvalOutcome(
            score=0.0 if vetoed else (sum(s * w for s, w in pool) / total if total else math.nan),
            gradient=_merge_gradients([o.gradient for o in outs]),
            veto=vetoed,
            tags=list(dict.fromkeys(t for o in outs for t in o.tags)),
        )


__all__ = ["CompositeCriterion", "Criterion"]
