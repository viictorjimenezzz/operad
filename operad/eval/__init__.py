"""Full-context evaluation: `EvalContext`, criteria, `evaluate()` -> `Scorecard`."""

from __future__ import annotations

from .evaluate import Scorecard, evaluate
from .grounding import matches_quote
from .seam import EvalContext, EvalOutcome, Sample
from .stats import Bootstrap, SplitIntegrityError, Verdict, assert_disjoint, paired_bootstrap
from operad.optim.losses.judge import draft_loss

__all__ = [
    "Bootstrap",
    "EvalContext",
    "EvalOutcome",
    "Sample",
    "Scorecard",
    "SplitIntegrityError",
    "Verdict",
    "assert_disjoint",
    "draft_loss",
    "evaluate",
    "matches_quote",
    "paired_bootstrap",
]
