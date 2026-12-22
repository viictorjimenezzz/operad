"""Self-improvement: `repair()` one failing run, `fit()` a workflow on a dataset (C4.3)."""

from __future__ import annotations

from .fit import FitReport, ParetoCandidate, fit
from .pareto import TIER_LATTICE, default_downshift
from .repair import RepairReport, repair

__all__ = ["TIER_LATTICE", "FitReport", "ParetoCandidate", "RepairReport", "default_downshift", "fit", "repair"]
