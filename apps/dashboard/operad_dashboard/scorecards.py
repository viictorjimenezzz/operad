"""`GET /api/benchmarks`: result JSONs under `{baselines,results}/` as suite x arm rows, optimizer runs, Vision Gates.

A file name may carry a wave prefix (`w3_`): arm names keep it; gate evidence of the latest wave wins.
Arm files: Baseline A per-suite summaries (`day0_monolithic.json` -> `baseline_a`), harness summaries
(`<name>.<suite>.<split>[.limitN].json`: `b_seed`, `baseline_c`, `pareto_front0`, ...) and raw `Scorecard` dumps.
Optimizer runs: `fit_quality.<suite>.json` / `pareto_fit.<suite>.json`. Gate evidence: `gate3_report[.after_fix].json`,
`holdout_gate4.<suite>.json`, `holdout_gate5.<suite>.json`, `replay_parity.*.json`. Sidecars (`*.traces.json`, other
`gate3_*` Gate 3 inputs, other `replay_*` replayed scorecards) are skipped; anything else -> `errors`.
"""

from __future__ import annotations

import json
import re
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
SKIP = ("*.traces.json", "gate3_*", "replay_*")  # matched on the name without its wave prefix
EVIDENCE = ("gate3_report", "holdout_gate4", "holdout_gate5", "replay_parity")
B_ARM = re.compile(r"b\d*_seed")  # protocol arm B (seed workflows); fit/pareto arms re-score from cassettes (replay latency)
GATES = {
    1: "Beat Baseline A (monolithic gpt-6-luna) on the gate metric at lower mean cost and p50 latency",
    2: "100% build() rejection of invalid graphs, 0% fabricated [C#], 100% clean abstention, bounded termination",
    3: ">= 40 failing traces: >= 85% top-1 node, >= 90% DATA_GAP/CONTROL_FLOW/NO_FAULT abstention precision, 0 collateral",
    4: "Significant locked-holdout gain over Day-0 and blind rewriting, 0 leaks, 0 grounding regressions",
    5: ">= 45% cost cut + p95 latency cut at >= -1.0 pp holdout quality, byte-identical cassette replay",
}
Row = tuple[str, str, dict[str, Any]]  # suite, split, arm


def _stem(name: str) -> tuple[str, str]:
    """(wave prefix, bare name): `w3_gate3_report.after_fix.json` -> ("w3_", "gate3_report.after_fix.json")."""
    m = re.match(r"w\d+_", name)
    return (m[0], name[m.end() :]) if m else ("", name)


def _wave(name: str) -> int:
    return int(_stem(name)[0][1:-1] or 0)


def _arm(doc: dict[str, Any], arm: str, source: str, metric: str | None) -> dict[str, Any]:
    row = {k: next((doc[a] for a in names if a in doc), None) for k, names in _FIELDS.items()}
    by, sec = row["by_stratum"] or {}, row["secondary"] or {}
    return {"arm": arm, **row, "by_stratum": by, "secondary": sec, "metric": metric, "source": source}


def _rows(path: Path, doc: dict[str, Any], source: str) -> list[Row]:
    parts = path.stem.split(".")
    if "suite" in doc and "primary_mean" in doc:  # harness summary (orch-optim `harness.summary`)
        return [(doc["suite"], str(doc.get("split") or "val"), _arm(doc, parts[0], source, doc.get("primary_metric")))]
    if {"n", "mean", "per_stratum"} <= doc.keys():  # one Scorecard: `<arm>.<suite>.<split>.json` or explicit fields
        arm, suite, split = (doc.get(k) or (parts[i] if i < len(parts) else None) for i, k in enumerate(("arm", "suite", "split")))
        if not suite:
            raise ValueError("Scorecard without a suite: name it <arm>.<suite>.<split>.json or set `suite`")
        return [(str(suite), str(split or "val"), _arm(doc, arm, source, doc.get("primary_metric")))]  # None: the suite's
    suites = {k: v for k, v in doc.items() if isinstance(v, dict) and "primary_mean" in v}
    if not suites:
        raise ValueError("unknown shape: neither a Scorecard nor a per-suite summary")
    arm = doc.get("arm") or ("baseline_a" if path.stem == "day0_monolithic" else path.stem)
    return [(s, str(v.get("split") or "val"), _arm(v, arm, source, v.get("primary_metric"))) for s, v in suites.items()]


def _fit(doc: dict[str, Any], source: str) -> dict[str, Any]:
    """`fit_runs.quality` / `fit_runs.pareto` output: bootstrap verdicts vs its reference arm(s), spend, leaks."""
    if doc["mode"] == "pareto":  # chosen = the front member with its values (harness arm `<wave>pareto_front<i>`)
        chosen = doc.get("chosen")
        i = next((i for i, f in enumerate(doc["front"]) if chosen and f.get("values") == chosen.get("values")), None)
        prefix = _stem(Path(source).name)[0]
        vs, extra = {"teacher": doc.get("chosen_vs_teacher_val")}, {"chosen": None if i is None else f"{prefix}pareto_front{i}"}
    else:
        vs, extra = {"seed": doc["val"].get("fit_vs_seed"), "baseline_a": doc["val"].get("fit_vs_a")}, {"diffs": [d["path"] for d in doc["diffs"]]}
    leaks = doc.get("leak_check_edited", doc.get("leak_check"))  # Wave 3+: the edited values only (not the seed's own)
    return {
        "mode": doc["mode"], "steps": doc.get("steps"), "source": source, "val_history": doc.get("val_history", []), "vs": vs,
        "live_spend_microusd": (doc.get("live_spend") or {}).get("microusd"),
        "leaks": None if leaks is None else sum(map(len, leaks.values())), **extra,
    }  # fmt: skip


def _check(label: str, value: Any, ok: bool | None) -> dict[str, Any]:
    return {"label": label, "value": value, "ok": ok}


_n = lambda x: "–" if x is None else f"{x:,.0f}"  # noqa: E731
_lt = lambda a, b: None if a is None or b is None else a < b  # noqa: E731
_ge = lambda v, t: None if v is None else v >= t  # noqa: E731
_pp = lambda x: f"{x * 100:+.1f} pp"  # noqa: E731
_chg = lambda cut: f"{0.0 - cut * 100:+.1f}%"  # a cut (0.797) as a change (-79.7%)  # noqa: E731
_boot = lambda b: f"{_pp(b['mean_delta'])} [{_pp(b['ci_low'])}, {_pp(b['ci_high'])}] {b['verdict']}"  # noqa: E731


def _gate1(suites: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per suite with a `baseline_a` arm: its best complete (same n, 0 errors) B arm vs A, preferring arms that win
    on all three of gate metric, mean cost and p50 latency."""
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
        arms = [a for a in s["arms"] if B_ARM.fullmatch(a["arm"]) and a["n"] == base["n"] and not a["errors"] and score(a) is not None]
        if not arms:
            checks.append(_check(f"{s['suite']} {m}", "no complete comparable arm yet", None))
            continue
        checks += trio(max(arms, key=lambda a: (all(c["ok"] for c in trio(a)), score(a), -(a["mean_cost_microusd"] or 0))))
    return checks


def _gate2(suites: list[dict[str, Any]], runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Citation grounding of every val/holdout workflow arm + grounding vetoes of the holdout gate runs."""
    rates = [a["citation_grounding_rate"] for s in suites if s["split"] != "train" for a in s["arms"]
             if not a["arm"].startswith("baseline") and a["citation_grounding_rate"] is not None]  # fmt: skip
    vetoes = [r["grounding_vetoes"] for r in runs]
    return [
        _check(f"citation grounding rate (min of {len(rates)} val/holdout arms)", min(rates, default=None),
               min(rates) == 1.0 if rates else None),
        _check(f"grounding vetoes ({len(vetoes)} holdout gate runs)", sum(vetoes), sum(vetoes) == 0 if vetoes else None),
    ]  # fmt: skip


def _gate3(r: dict[str, Any]) -> list[dict[str, Any]]:
    """`gate3_blamer.report` output (`all` metrics over blamed failing traces + `repair` summary)."""
    a, rep = r["all"], r.get("repair") or {}
    if kinds := a.get("abstention_per_kind"):  # Wave 3: per-kind counts; Vision's DG/CF/NF precision pooled from them
        dg_cf_nf = [kinds[k] for k in ("data_gap", "control_flow", "no_fault")]
        pred = sum(k["predicted"] for k in dg_cf_nf)
        precision = round(100 * sum(k["tp"] for k in dg_cf_nf) / pred, 1) if pred else None
    else:
        precision = a["gate_kinds_dg_cf_nf"]["precision_pct"]
    kept, total = (int(x) for x in str(rep.get("pinned_intact", "0/0")).split("/"))
    pooled = a.get("abstention_pooled_4_kinds")
    return [
        _check("failing traces", a["n"], a["n"] >= 40),
        _check("top-1 localization %", a["top1_pct"], _ge(a["top1_pct"], 85)),
        _check("DG/CF/NF abstention precision %", precision, _ge(precision, 90)),
        *([_check("abstention P / R % (4 kinds pooled)", f"{pooled['precision_pct']} / {pooled['recall_pct']}",
                  _ge(pooled["precision_pct"], 90))] if pooled else []),
        _check("collateral edits", rep.get("collateral_edits"), rep.get("collateral_edits") == 0 if rep.get("n") else None),
        _check("pinned_rules intact", f"{kept}/{total}", kept == total if total else None),
    ]  # fmt: skip


def _gate4(d: dict[str, Any], fit: dict[str, Any] | None) -> list[dict[str, Any]]:
    """`holdout_gate4.<suite>` (seed vs fit(quality) on the locked holdout) + that wave's `fit_quality` run."""
    s, b, run, val = d["suite"], d["fit_vs_seed"], d["fit_quality"], (fit or {}).get("vs", {}).get("seed")
    leaks = (fit or {}).get("leaks")
    return [
        _check(f"{s} val fit vs seed", _boot(val) if val else "no fit run", val["verdict"] == "Green" if val else None),
        _check(f"{s} holdout fit vs seed", _boot(b), b["verdict"] == "Green"),
        _check(f"{s} holdout grounding vetoes", run["grounding_vetoes"], run["grounding_vetoes"] == 0),
        _check(f"{s} leaks (edited values)", leaks, None if leaks is None else leaks == 0),
    ]


def _parity(r: dict[str, Any]) -> tuple[int, int, bool]:
    """`replay_parity.*`: (identical traces, traces, byte-identical scorecard and traces)."""
    same = r["traces"] - len(r["trace_digest_mismatches"])
    return same, r["traces"], bool(r["scorecard_identical"]) and same == r["traces"] == r["traces_replayed"]


def _gate5(d: dict[str, Any], replays: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`holdout_gate5.<suite>` (pareto teacher vs candidate on the locked holdout) + that suite's replay parity runs."""
    s, b, t, c = d["suite"], d["candidate_vs_teacher"], d["teacher"], d["candidate"]
    p95 = d.get("model_latency_p95_cut", d["wall_p95_cut"])  # model time: replayed wall latency is not a cut
    par = [_parity(r) for r in replays]
    seen = ", ".join(sorted({f"{n}/{total}" for n, total, _ in par}))
    return [
        _check(f"{s} holdout cost", f"{_chg(d['cost_cut'])} ({_n(t['cost_microusd_mean'])} → {_n(c['cost_microusd_mean'])} µUSD)",
               d["cost_cut"] >= 0.45),
        _check(f"{s} holdout quality", f"{t['mean']:.3f} → {c['mean']:.3f} ({_pp(b['mean_delta'])})", b["mean_delta"] >= -0.01),
        _check(f"{s} p95 latency (model / wall)", f"{_chg(p95)} / {_chg(d['wall_p95_cut'])}", p95 > 0),
        _check(f"{s} replay parity", f"{seen} traces × {len(par)} replays" if par else "no replay",
               all(ok for *_, ok in par) if par else None),
    ]  # fmt: skip


def _latest(items: list[tuple[int, dict[str, Any]]]) -> tuple[int | None, list[dict[str, Any]]]:
    top = max((w for w, _ in items), default=None)
    return top, [d for w, d in items if w == top]


def gates(suites: list[dict[str, Any]], fits: dict[str, list[dict[str, Any]]], ev: dict[str, list[Any]]) -> list[dict[str, Any]]:
    """Gate 3 from the latest (after-fix) report; Gates 4/5 from the latest wave's holdout gate + replay parity files."""
    g3 = max(ev.get("gate3_report", []), key=lambda e: e[0], default=None)
    w4, g4 = _latest([(w, d) for (w, _), d in ev.get("holdout_gate4", [])])
    _, g5 = _latest([(w, d) for (w, _), d in ev.get("holdout_gate5", [])])
    _, replays = _latest([(w, d) for (w, _), d in ev.get("replay_parity", [])])
    quality = lambda s: next((f for f in reversed(fits.get(s, [])) if f["mode"] == "quality" and _wave(Path(f["source"]).name) == w4), None)  # noqa: E731
    runs = [v for d in (*g4, *g5) for v in d.values() if isinstance(v, dict) and "grounding_vetoes" in v]
    checks = {
        1: _gate1(suites),
        2: _gate2(suites, runs),
        3: _gate3(g3[1]) if g3 else [],
        4: [c for d in g4 for c in _gate4(d, quality(d["suite"]))],
        5: [c for d in g5 for c in _gate5(d, [r for r in replays if r["suite"] == d["suite"]])],
    }
    out = []
    for g, target in GATES.items():
        oks = [c["ok"] for c in checks[g]]
        status = "fail" if False in oks else "pass" if oks and all(oks) else "pending"
        out.append({"gate": g, "target": target, "status": status, "checks": checks[g]})
    return out


def benchmarks(root: Path) -> dict[str, Any]:
    suites: dict[tuple[str, str], dict[str, Any]] = {}
    fits: dict[str, list[dict[str, Any]]] = {}
    ev: dict[str, list[tuple[tuple[int, bool], dict[str, Any]]]] = {}
    validate = {"gate3_report": _gate3, "holdout_gate4": lambda d: _gate4(d, None), "holdout_gate5": lambda d: _gate5(d, []),
                "replay_parity": _parity}  # fmt: skip
    errors = []
    for path in sorted(p for sub in ("baselines", "results") for p in (root / sub).glob("*.json")):
        source, bare = str(path.relative_to(root)), _stem(path.name)[1]
        kind = bare.split(".")[0]
        if kind not in EVIDENCE and any(fnmatch(bare, pat) for pat in SKIP):
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(doc, dict):
                raise ValueError("not a JSON object")
            if kind in EVIDENCE:
                validate[kind](doc)  # a malformed evidence file is an error here, not a broken gate later
                ev.setdefault(kind, []).append(((_wave(path.name), ".after_fix." in bare), doc))
                continue
            if doc.get("mode") in ("quality", "pareto"):
                fits.setdefault(doc["suite"], []).append(_fit(doc, source))
                continue
            rows = _rows(path, doc, source)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, ZeroDivisionError) as e:  # one bad file never fails the listing
            errors.append({"file": source, "error": f"{type(e).__name__}: {e}"})
            continue
        for suite, split, arm in rows:
            row = suites.setdefault((suite, split), {"suite": suite, "split": split, "primary_metric": None, "arms": []})
            row["primary_metric"] = row["primary_metric"] or arm["metric"]
            row["arms"].append(arm)
    for row in suites.values():
        m = row["primary_metric"] = row["primary_metric"] or "mean"
        for a in row["arms"]:  # scored under another primary metric (t2 arms since Wave 3: verified_acc): re-key
            if a["metric"] and a["metric"] != m:
                a["secondary"] = {**a["secondary"], a["metric"]: a["primary_mean"]}
                a["primary_mean"] = a["secondary"].get(m)
        row["gate_metric"] = GATE_METRIC.get(row["suite"], m)
        row["fits"] = fits.get(row["suite"], []) if row["split"] == "val" else []
    out = list(suites.values())
    return jsonable({"suites": out, "gates": gates(out, fits, ev), "errors": errors})
