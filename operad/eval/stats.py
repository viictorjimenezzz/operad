"""Paired bootstrap promotion statistics and split-integrity checks."""

from __future__ import annotations

import random
from collections.abc import Iterable, Mapping
from itertools import combinations
from typing import Literal

from pydantic import BaseModel, ConfigDict, computed_field

Verdict = Literal["Green", "Yellow", "Red"]
GREEN_P = 0.85
RED_P = 0.15


class Bootstrap(BaseModel):
    """Paired bootstrap of `a - b` over shared sample ids."""

    model_config = ConfigDict(frozen=True)

    mean_delta: float
    ci_low: float  # 2.5% quantile of resampled mean deltas
    ci_high: float  # 97.5% quantile
    p_ge_zero: float  # fraction of resampled mean deltas >= 0
    n: int

    @computed_field  # type: ignore[prop-decorator]
    @property
    def verdict(self) -> Verdict:
        """Green: mean_delta > 0 and p_ge_zero >= 0.85; Red: mean_delta < 0 and p_ge_zero <= 0.15."""
        if self.mean_delta > 0 and self.p_ge_zero >= GREEN_P:
            return "Green"
        if self.mean_delta < 0 and self.p_ge_zero <= RED_P:
            return "Red"
        return "Yellow"


def quantile(xs: Iterable[float], q: float) -> float:
    """Linear-interpolation quantile (numpy's default)."""
    xs = sorted(xs)
    pos = q * (len(xs) - 1)
    lo = int(pos)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def paired_bootstrap(
    a: Mapping[str, float], b: Mapping[str, float], *, B: int = 2000, seed: int = 0
) -> Bootstrap:
    ids = sorted(a.keys() & b.keys())
    if not ids:
        raise ValueError("paired_bootstrap: no shared sample ids")
    d = [a[i] - b[i] for i in ids]
    rng, n = random.Random(seed), len(d)
    means = [sum(rng.choices(d, k=n)) / n for _ in range(B)]
    return Bootstrap(
        mean_delta=sum(d) / n,
        ci_low=quantile(means, 0.025),
        ci_high=quantile(means, 0.975),
        p_ge_zero=sum(m >= 0 for m in means) / B,
        n=n,
    )


class SplitIntegrityError(ValueError):
    pass


def assert_disjoint(**splits: Iterable[str]) -> None:
    """Raise `SplitIntegrityError` naming the first overlapping split pair and its shared ids."""
    sets = {name: set(ids) for name, ids in splits.items()}
    for (a, sa), (b, sb) in combinations(sets.items(), 2):
        if shared := sa & sb:
            raise SplitIntegrityError(f"splits {a!r} and {b!r} share {len(shared)} id(s): {sorted(shared)[:10]}")


__all__ = ["Bootstrap", "SplitIntegrityError", "Verdict", "assert_disjoint", "paired_bootstrap"]
