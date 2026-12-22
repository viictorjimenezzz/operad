"""`GET /api/benchmarks`: result JSONs under `{baselines,results}/` as suite x arm rows, optimizer runs, Vision Gates.

Arm files: Baseline A per-suite summaries (`day0_monolithic.json` -> `baseline_a`), harness summaries
(`<name>.<suite>.<split>[.limitN].json`: `b_seed`, `baseline_c`, `pareto_front0`, ...) and raw `Scorecard` dumps.
Optimizer runs: `fit_quality.<suite>.json` / `pareto_fit.<suite>.json`. Gate 3 evidence: `gate3_report.json`.
Sidecars/inputs (`*.traces.json`, other `gate3_*`, `holdout_gate*`, `replay_*`) are skipped; anything else -> `errors`.
"""

from __future__ import annotations

import json
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from operad_dashboard.store import jsonable

# arm row field -> its name in a Baseline A / harness summary, then in a Scorecard
_FIELDS = {
    "n": ("n",),
    "primary_mean": ("primary_mean", "mean"),
    "by_stratum": ("by_stratum", "per_stratum"),
    "secondary": ("secondary",),
    "citation_grounding_rate": ("citation_grounding_rate",),
    "mean_cost_microusd": ("mean_cost_microusd", "cost_microusd_mean"),
    "p50_latency_ms": ("p50_latency_ms", "latency_p50_ms"),
    "p95_latency_ms": ("p95_latency_ms", "latency_p95_ms"),
    "errors": ("errors",),  # errored samples: secondary means cover only the rest
}
GATE_METRIC = {"t2-ragbench": "verified_acc"}  # 09-WAVE3-FORENSICS §1: t2 accuracy gate; raw primary shown alongside
SKIP = ("*.traces.json", "gate3_*", "holdout_gate*", "replay_*")
GATES = {
    1: "Beat Baseline A (monolithic gpt-6-luna) on the gate metric at lower mean cost and p50 latency",
    2: "100% build() rejection of invalid graphs, 0% fabricated [C#], 100% clean abstention, bounded termination",
    3: ">= 40 failing traces: >= 85% top-1 node, >= 90% DATA_GAP/CONTROL_FLOW/NO_FAULT abstention precision, 0 collateral",
    4: "Significant locked-holdout gain over Day-0 and blind rewriting, 0 leaks, 0 grounding regressions",
    5: ">= 45% cost cut + p95 latency cut at >= -1.0 pp holdout quality, byte-identical cassette replay",
}
Row = tuple[str, str, str | None, dict[str, Any]]  # suite, split, primary_metric, arm


def _arm(doc: dict[str, Any], arm: str, source: str) -> dict[str, Any]:
    row = {k: next((doc[a] for a in names if a in doc), None) for k, names in _FIELDS.items()}
    return {"arm": arm, **row, "by_stratum": row["by_stratum"] or {}, "secondary": row["secondary"] or {}, "source": source}


def _rows(path: Path, doc: dict[str, Any], source: str) -> list[Row]:
    parts = path.stem.split(".")
    if "suite" in doc and "primary_mean" in doc:  # harness summary (orch-optim `harness.summary`)
        return [(doc["suite"], str(doc.get("split") or "val"), doc.get("primary_metric"), _arm(doc, parts[0], source))]
    if {"n", "mean", "per_stratum"} <= doc.keys():  # one Scorecard: `<arm>.<suite>.<split>.json` or explicit fields
        arm, suite, split = (doc.get(k) or (parts[i] if i < len(parts) else None) for i, k in enumerate(("arm", "suite", "split")))
        if not suite:
            raise ValueError("Scorecard without a suite: name it <arm>.<suite>.<split>.json or set `suite`")
        return [(str(suite), str(split or "val"), doc.get("primary_metric") or "mean", _arm(doc, arm, source))]
    suites = {k: v for k, v in doc.items() if isinstance(v, dict) and "primary_mean" in v}
    if not suites:
        raise ValueError("unknown shape: neither a Scorecard nor a per-suite summary")
    arm = doc.get("arm") or ("baseline_a" if path.stem == "day0_monolithic" else path.stem)
    return [(s, str(v.get("split") or "val"), v.get("primary_metric"), _arm(v, arm, source)) for s, v in suites.items()]


def _fit(doc: dict[str, Any], source: str) -> dict[str, Any]:
    """`fit_runs.quality` / `fit_runs.pareto` output: bootstrap verdicts vs its reference arm(s), spend, leaks."""
    if doc["mode"] == "pareto":
        front, chosen = doc["front"], doc.get("chosen")
        vs, extra = {"teacher": doc.get("chosen_vs_teacher_val")}, {"chosen": f"pareto_front{front.index(chosen)}" if chosen in front else None}
    else:
        vs, extra = {"seed": doc["val"].get("fit_vs_seed"), "baseline_a": doc["val"].get("fit_vs_a")}, {"diffs": [d["path"] for d in doc["diffs"]]}
    return {
        "mode": doc["mode"], "steps": doc.get("steps"), "source": source, "val_history": doc.get("val_history", []), "vs": vs,
        "live_spend_microusd": (doc.get("live_spend") or {}).get("microusd"),
        "leaks": sum(map(len, doc["leak_check"].values())) if "leak_check" in doc else None, **extra,
    }  # fmt: skip


def _check(label: str, value: Any, ok: bool | None) -> dict[str, Any]:
    return {"label": label, "value": value, "ok": ok}


_n = lambda x: "–" if x is None else f"{x:,.0f}"  # noqa: E731
_lt = lambda a, b: None if a is None or b is None else a < b  # noqa: E731


def _gate1(suites: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per suite with a `baseline_a` arm: its best complete (same n, 0 errors) non-baseline arm vs A, preferring
    arms that win on all three of gate metric, mean cost and p50 latency."""
    checks = []
    for s in suites:
        base = next((a for a in s["arms"] if a["arm"] == "baseline_a"), None)
        if base is None:
            continue
        m = s["gate_metric"]
        score = lambda a: a["primary_mean"] if m == s["primary_metric"] else a["secondary"].get(m)  # noqa: E731
        trio = lambda a: [  # noqa: E731
            _check(f"{s['suite']} {m} ({a['arm']})", f"{score(a):.3f} vs A {score(base):.3f}", _lt(score(base), score(a))),
            *(_check(f"{s['suite']} {label}", f"{_n(a[k])} vs A {_n(base[k])}", _lt(a[k], base[k]))
              for label, k in (("cost µUSD", "mean_cost_microusd"), ("p50 ms", "p50_latency_ms"))),
        ]  # fmt: skip
        arms = [a for a in s["arms"] if not a["arm"].startswith("baseline") and a["n"] == base["n"] and not a["errors"] and score(a) is not None]
        if not arms:
            checks.append(_check(f"{s['suite']} {m}", "no complete comparable arm yet", None))
            continue
        checks += trio(max(arms, key=lambda a: (all(c["ok"] for c in trio(a)), score(a), -(a["mean_cost_microusd"] or 0))))
    return checks


def _gate3(r: dict[str, Any]) -> list[dict[str, Any]]:
    """`gate3_blamer.report` output (`all` metrics over blamed failing traces + `repair` summary)."""
    a, rep = r["all"], r.get("repair") or {}
    ge = lambda v, t: None if v is None else v >= t  # noqa: E731
    kept, total = (int(x) for x in str(rep.get("pinned_intact", "0/0")).split("/"))
    return [
        _check("failing traces", a["n"], a["n"] >= 40),
        _check("top-1 localization %", a["top1_pct"], ge(a["top1_pct"], 85)),
        _check("DG/CF/NF abstention precision %", a["gate_kinds_dg_cf_nf"]["precision_pct"], ge(a["gate_kinds_dg_cf_nf"]["precision_pct"], 90)),
        _check("collateral edits", rep.get("collateral_edits"), rep.get("collateral_edits") == 0 if rep.get("n") else None),
        _check("pinned_rules intact", f"{kept}/{total}", kept == total if total else None),
    ]  # fmt: skip


def gates(suites: list[dict[str, Any]], gate3: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for g, target in GATES.items():
        checks = {1: _gate1(suites), 3: gate3}.get(g, [])
        oks = [c["ok"] for c in checks]
        status = "fail" if False in oks else "pass" if oks and all(oks) else "pending"
        out.append({"gate": g, "target": target, "status": status, "checks": checks})
    return out


def benchmarks(root: Path) -> dict[str, Any]:
    suites: dict[tuple[str, str], dict[str, Any]] = {}
    fits: dict[str, list[dict[str, Any]]] = {}
    gate3: list[dict[str, Any]] = []
    errors = []
    for path in sorted(p for sub in ("baselines", "results") for p in (root / sub).glob("*.json")):
        source, kind = str(path.relative_to(root)), path.name.split(".")[0]
        if kind != "gate3_report" and any(fnmatch(path.name, pat) for pat in SKIP):
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(doc, dict):
                raise ValueError("not a JSON object")
            if kind == "gate3_report":
                gate3 = _gate3(doc)
                continue
            if doc.get("mode") in ("quality", "pareto"):
                fits.setdefault(doc["suite"], []).append(_fit(doc, source))
                continue
            rows = _rows(path, doc, source)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as e:  # one bad file never fails the listing
            errors.append({"file": source, "error": f"{type(e).__name__}: {e}"})
            continue
        for suite, split, metric, arm in rows:
            row = suites.setdefault((suite, split), {"suite": suite, "split": split, "primary_metric": metric, "arms": []})
            row["primary_metric"] = row["primary_metric"] or metric
            row["arms"].append(arm)
    for row in suites.values():
        row["gate_metric"] = GATE_METRIC.get(row["suite"], row["primary_metric"])
        row["fits"] = fits.get(row["suite"], []) if row["split"] == "val" else []
    out = list(suites.values())
    return jsonable({"suites": out, "gates": gates(out, gate3), "errors": errors})
