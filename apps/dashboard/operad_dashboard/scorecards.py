"""`GET /api/benchmarks`: Baseline A per-suite summaries and `operad.eval.Scorecard` JSONs as suite x arm rows."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from operad_dashboard.store import jsonable

# arm row field -> its name in a Baseline A summary, then in a Scorecard
_FIELDS = {
    "n": ("n",),
    "primary_mean": ("primary_mean", "mean"),
    "by_stratum": ("by_stratum", "per_stratum"),
    "citation_grounding_rate": ("citation_grounding_rate",),
    "mean_cost_microusd": ("mean_cost_microusd", "cost_microusd_mean"),
    "p50_latency_ms": ("p50_latency_ms", "latency_p50_ms"),
    "p95_latency_ms": ("p95_latency_ms", "latency_p95_ms"),
}
Row = tuple[str, str, str | None, dict[str, Any]]  # suite, split, primary_metric, arm


def _arm(doc: dict[str, Any], arm: str, source: str) -> dict[str, Any]:
    row = {k: next((doc[a] for a in names if a in doc), None) for k, names in _FIELDS.items()}
    return {"arm": arm, **row, "by_stratum": row["by_stratum"] or {}, "source": source}


def _rows(path: Path, source: str) -> list[Row]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("not a JSON object")
    if {"n", "mean", "per_stratum"} <= doc.keys():  # one Scorecard: `<arm>.<suite>.<split>.json` or explicit fields
        parts = path.stem.split(".")
        arm, suite, split = (doc.get(k) or (parts[i] if i < len(parts) else None) for i, k in enumerate(("arm", "suite", "split")))
        if not suite:
            raise ValueError("Scorecard without a suite: name it <arm>.<suite>.<split>.json or set `suite`")
        return [(str(suite), str(split or "val"), doc.get("primary_metric") or "mean", _arm(doc, arm, source))]
    suites = {k: v for k, v in doc.items() if isinstance(v, dict) and "primary_mean" in v}
    if not suites:
        raise ValueError("unknown shape: neither a Scorecard nor a per-suite summary")
    arm = doc.get("arm") or ("baseline_a" if path.stem == "day0_monolithic" else path.stem)
    return [(s, str(v.get("split") or "val"), v.get("primary_metric"), _arm(v, arm, source)) for s, v in suites.items()]


def benchmarks(root: Path) -> dict[str, Any]:
    suites: dict[tuple[str, str], dict[str, Any]] = {}
    errors = []
    for path in sorted(p for sub in ("baselines", "results") for p in (root / sub).glob("*.json")):
        source = str(path.relative_to(root))
        try:
            rows = _rows(path, source)
        except (OSError, ValueError, TypeError) as e:  # one bad file never fails the listing
            errors.append({"file": source, "error": f"{type(e).__name__}: {e}"})
            continue
        for suite, split, metric, arm in rows:
            row = suites.setdefault((suite, split), {"suite": suite, "split": split, "primary_metric": metric, "arms": []})
            row["primary_metric"] = row["primary_metric"] or metric
            row["arms"].append(arm)
    return jsonable({"suites": list(suites.values()), "errors": errors})
