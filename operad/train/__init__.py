"""Self-improvement: `repair()` one failing run, `fit()` a workflow on a dataset (C4.3).

Studio hooks: `blame(wf, output, **kw) -> dict`, and `on_event` on `repair`/`fit` (event shapes in
`operad.train.repair`).
"""

from __future__ import annotations

from .fit import FitReport, ParetoCandidate, fit
from .pareto import TIER_LATTICE, calibrate, default_downshift
from .repair import RepairReport, blame, repair

__all__ = [
    "TIER_LATTICE",
    "FitReport",
    "ParetoCandidate",
    "RepairReport",
    "blame",
    "calibrate",
    "default_downshift",
    "fit",
    "repair",
]
