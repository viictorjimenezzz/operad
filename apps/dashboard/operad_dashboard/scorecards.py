"""`GET /api/benchmarks`: result JSONs under `{baselines,results}/` as suite x arm rows, optimizer runs, Vision Gates.

A file name may carry a wave prefix (`w3_`, `w4b_`, or with a run variant `w4b_axes_`, `w4b_axes_v2_`): arm names keep
it; per (evidence kind, suite) the latest wave wins (`w4_` < `w4b_`; run variants of one wave tie). Gate 4 pairs with the `fit_quality` run of its prefix, Gate 5 with the
replays of its prefix. Arm files: Baseline A per-suite summaries (`day0_monolithic.json` -> `baseline_a`), harness summaries
(`<name>.<suite>.<split>[.limitN].json`: `b_seed`, `baseline_c`, `pareto_front0`, ...) and raw `Scorecard` dumps.
Optimizer runs: `fit_quality.<suite>.json` / `pareto_fit.<suite>.json` (on their declared `split` / `val_split`, else the
chosen arm's lexicographically first holdout/val split, e.g. `val60`, else `val`). Gate evidence: `gate3_report[.after_fix].json`,
`holdout_gate4.<suite>.json`, `holdout_gate5.<suite>.json`, `replay_parity.*.json` (Gate 5: cross-seed replays of the
`holdout_pareto_candidate` run). Sidecars (`*.traces.json`, other `gate3_*` Gate 3 inputs, other `replay_*` replayed
scorecards) and `*_probe.json` service probes are skipped; a `*.blocked.json` fit run (no result) lists as a
`blocked` fit with its reason, never gate evidence; anything else -> `errors`.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from operad.utils.errors import error_text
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
SKIP = ("*.traces.json", "gate3_*", "replay_*", "*_probe.json")  # matched on the name without its wave prefix
_KIND = r"(?:fit|holdout|pareto|replay|gate3)_"
PREFIX = re.compile(rf"w\d+[a-z]?_(?:(?:(?!{_KIND})[a-z0-9]+_)+(?={_KIND}))?")  # `w3_`, `w4b_`, run variants `w4b_axes_v2_`
EVIDENCE = ("gate3_report", "holdout_gate4", "holdout_gate5", "replay_parity")
CANDIDATE = "holdout_pareto_candidate"  # `fit_runs.py`: the Gate 5 candidate's holdout run; its replays are the parity evidence
B_ARM = re.compile(r"b(\d*)_seed")  # protocol arm B (seed workflows); fit/pareto arms re-score from cassettes (replay latency)
GATES = {
    1: "Decisively beat Baseline A (monolithic gpt-6-luna) on the gate metric (paired bootstrap) at lower mean cost, p50 and p95 latency",
    2: "100% build() rejection of invalid graphs, 0% fabricated [C#], 100% clean abstention, bounded termination",
    3: ">= 40 failing traces: >= 85% top-1 node, >= 90% DATA_GAP/CONTROL_FLOW/NO_FAULT abstention precision, 0 collateral",
    4: "Significant locked-holdout gain over Day-0 and blind rewriting, 0 leaks, 0 grounding regressions",
    5: "Discovers (>= 1 suite meets all): >= 45% cost cut + p95 latency cut at non-inferior holdout quality (CI low >= -1.0 pp), "
       "byte-identical cassette replay",
}
Row = tuple[str, str, dict[str, Any]]  # suite, split, arm


def _stem(name: str) -> tuple[str, str]:
    """(wave prefix, bare name): `w3_gate3_report.after_fix.json` -> ("w3_", "gate3_report.after_fix.json")."""
    m = PREFIX.match(name)
    return (m[0], name[m.end() :]) if m else ("", name)


def _wave(name: str) -> tuple[int, str]:
    """`w4_` < `w4b_` = `w4b_axes_`: a lettered wave ranks after its number; run variants of one wave tie."""
    m = re.match(r"w(\d+)([a-z]?)", _stem(name)[0])
    return (int(m[1]), m[2]) if m else (0, "")


def _gen(arm: str) -> tuple[int, tuple[int, str]] | None:
    """(generation, wave) of a seed arm: `b_seed` < `b2_seed` < `w4_b3_seed`; None for any other arm."""
    m = B_ARM.fullmatch(_stem(arm)[1])
    return None if m is None else (int(m[1] or 1), _wave(arm))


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
    pre, bare = _stem(path.stem)
    arm = doc.get("arm") or (f"{pre}baseline_a" if bare == "day0_monolithic" else path.stem)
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
        "mode": doc["mode"], "split": doc.get("split") or doc.get("val_split"), "steps": doc.get("steps"), "source": source, "val_history": doc.get("val_history", []), "vs": vs,
        "live_spend_microusd": (doc.get("live_spend") or {}).get("microusd"),
        "leaks": None if leaks is None else sum(map(len, leaks.values())), "canary_rejections": doc.get("canary_rejections"), **extra,
    }  # fmt: skip


def _blocked(doc: dict[str, Any], source: str) -> dict[str, Any]:
    """`<fit>.blocked.json`: a fit run with no result; its reason from `status` ("blocked: 0 proposals in 8 steps")."""
    reason = str(doc.get("status") or "").removeprefix("blocked").lstrip(": ") or "no reason recorded"
    return {"mode": doc.get("mode", "quality"), "split": doc.get("split") or doc.get("val_split"), "steps": doc.get("steps"), "source": source,
            "blocked": reason, "val_history": [], "vs": {}, "live_spend_microusd": None, "leaks": None}  # fmt: skip


def _check(label: str, value: Any, ok: bool | None) -> dict[str, Any]:
    return {"label": label, "value": value, "ok": ok}


_n = lambda x: "–" if x is None else f"{x:,.0f}"  # noqa: E731
_f3 = lambda x: "–" if x is None else f"{x:.3f}"  # noqa: E731
_lt = lambda a, b: None if a is None or b is None else a < b  # noqa: E731
_ge = lambda v, t: None if v is None else v >= t  # noqa: E731
_pp = lambda x: f"{x * 100:+.1f} pp"  # noqa: E731
_chg = lambda cut: f"{0.0 - cut * 100:+.1f}%"  # a cut (0.797) as a change (-79.7%)  # noqa: E731
_boot = lambda b: f"{_pp(b['mean_delta'])} [{_pp(b['ci_low'])}, {_pp(b['ci_high'])}] {b['verdict']}"  # noqa: E731


def _gate1(suites: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Per suite with a `baseline_a` arm: its newest-generation seed arm vs A on the gate metric, mean cost, p50 and
    p95 latency. No paired bootstrap vs A is recorded for seed arms, so the quality row stays pending (point means)."""
    checks = []
    for s in suites:
        bases = [a for a in s["arms"] if _stem(a["arm"])[1] == "baseline_a"]
        seeds = [a for a in s["arms"] if _gen(a["arm"])]
        if not bases:
            continue
        base, m = max(bases, key=lambda a: _wave(a["arm"])), s["gate_metric"]
        score = lambda a: a["primary_mean"] if m == s["primary_metric"] else a["secondary"].get(m)  # noqa: E731
        if not seeds:
            checks.append(_check(f"{s['suite']} {m}", "no seed arm yet", None))
            continue
        a = max(seeds, key=lambda a: _gen(a["arm"]))
        if a["n"] != base["n"] or a["errors"] or score(a) is None:
            checks.append(_check(f"{s['suite']} {m} ({a['arm']})", f"incomplete: n {a['n']} vs A {base['n']}, {a['errors'] or 0} errors", None))
            continue
        checks += [
            _check(f"{s['suite']} {m} ({a['arm']})", f"{_f3(score(a))} vs A {_f3(score(base))} (no paired bootstrap vs A)", None),
            *(_check(f"{s['suite']} {label}", f"{_n(a[k])} vs A {_n(base[k])}", _lt(a[k], base[k]))
              for label, k in (("cost µUSD", "mean_cost_microusd"), ("p50 ms", "p50_latency_ms"), ("p95 ms", "p95_latency_ms"))),
        ]  # fmt: skip
    return checks


def _gate2(suites: list[dict[str, Any]], runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Citation grounding of every val/holdout workflow arm + grounding vetoes of the holdout gate runs; the other
    criteria have no evidence file yet (pending)."""
    rates = [a["citation_grounding_rate"] for s in suites if s["split"] != "train" for a in s["arms"]
             if not _stem(a["arm"])[1].startswith("baseline") and a["citation_grounding_rate"] is not None]  # fmt: skip
    vetoes = [r["grounding_vetoes"] for r in runs]
    return [
        _check("build() rejection of invalid graphs", "not measured", None),
        _check(f"citation grounding rate (min of {len(rates)} val/holdout arms)", min(rates, default=None),
               min(rates) == 1.0 if rates else None),
        _check(f"grounding vetoes ({len(vetoes)} holdout gate runs)", sum(vetoes), sum(vetoes) == 0 if vetoes else None),
        _check("clean abstention on unrecorded facts", "not measured", None),
        _check("bounded termination (max_iter, budget caps)", "not measured", None),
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
    """`holdout_gate4.<suite>` (seed vs fit(quality) on the locked holdout) + that wave's `fit_quality` run (val
    verdict as evidence text, edited-value leaks, canary rejections). No holdout baseline_c run yet: pending."""
    s, b, run, val = d["suite"], d["fit_vs_seed"], d["fit_quality"], (fit or {}).get("vs", {}).get("seed")
    leaks, canary = (fit or {}).get("leaks"), (fit or {}).get("canary_rejections")
    return [
        _check(f"{s} holdout fit vs Day-0 seed", _boot(b) + (f" (val {_boot(val)})" if val else ""), b["verdict"] == "Green"),
        _check(f"{s} holdout fit vs blind rewrite (baseline_c)", "no holdout run", None),
        _check(f"{s} holdout grounding vetoes", run["grounding_vetoes"], run["grounding_vetoes"] == 0),
        _check(f"{s} leaks (edited values)", leaks, None if leaks is None else leaks == 0),
        _check(f"{s} canary-regressing candidates rejected", "no fit run" if canary is None else f"{canary} rejected; regressing total not recorded", None),
    ]  # fmt: skip


def _parity(r: dict[str, Any]) -> tuple[int, int, bool]:
    """`replay_parity.*`: (identical traces, traces, ok): ok = a cross-seed replay (`pythonhashseed` set and !=
    `recorded_pythonhashseed`) with byte-identical scorecard and traces, no cassette misses and $0 live spend."""
    same = r["traces"] - len(r["trace_digest_mismatches"])
    cross = r.get("pythonhashseed") not in (None, r.get("recorded_pythonhashseed"))
    clean = not r.get("cassette_misses") and (r.get("replay_live_spend") or {}).get("microusd") == 0
    return same, r["traces"], cross and clean and bool(r["scorecard_identical"]) and same == r["traces"] == r["traces_replayed"]


def _gate5(d: dict[str, Any], replays: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`holdout_gate5.<suite>` (pareto teacher vs candidate on the locked holdout) + that suite's replay parity runs."""
    s, b, t, c = d["suite"], d["candidate_vs_teacher"], d["teacher"], d["candidate"]
    p95 = d.get("model_latency_p95_cut", d["wall_p95_cut"])  # model time: replayed wall latency is not a cut
    par = [_parity(r) for r in replays]
    seen = ", ".join(sorted({f"{n}/{total}" for n, total, _ in par}))
    return [
        _check(f"{s} holdout cost", f"{_chg(d['cost_cut'])} ({_n(t['cost_microusd_mean'])} → {_n(c['cost_microusd_mean'])} µUSD)",
               d["cost_cut"] >= 0.45),
        _check(f"{s} holdout quality (CI low >= -1.0 pp)", f"{t['mean']:.3f} → {c['mean']:.3f} ({_boot(b)})", b["ci_low"] >= -0.01),
        _check(f"{s} p95 latency (model / wall)", f"{_chg(p95)} / {_chg(d['wall_p95_cut'])}", p95 > 0),
        _check(f"{s} replay parity", f"{seen} traces × {len(par)} replays" if par else "no replay",
               all(ok for *_, ok in par) if par else None),
    ]  # fmt: skip


def _latest(items: list[tuple[tuple[tuple[int, str], bool, str], dict[str, Any]]]) -> list[tuple[str, dict[str, Any]]]:
    """(prefix, doc) of the latest wave per suite."""
    top: dict[str, tuple[int, str]] = {}
    for (w, *_), d in items:
        top[d["suite"]] = max(w, top.get(d["suite"], w))
    return [(pre, d) for (w, _, pre), d in items if w == top[d["suite"]]]


def _status(checks: list[dict[str, Any]]) -> str:
    oks = [c["ok"] for c in checks]
    return "fail" if False in oks else "pass" if oks and all(oks) else "pending"


def gates(suites: list[dict[str, Any]], fits: dict[str, list[dict[str, Any]]], ev: dict[str, list[Any]]) -> list[dict[str, Any]]:
    """Gate 3 from the latest (after-fix) report; Gates 4/5 per suite from its latest holdout gate + replay parity files.
    Gate 5 passes when one suite meets all its criteria; an evaluation error makes a gate pending, never a 500."""
    g3 = max(ev.get("gate3_report", []), key=lambda e: e[0], default=None)
    g4, g5 = _latest(ev.get("holdout_gate4", [])), _latest(ev.get("holdout_gate5", []))
    replays = [(k[2], d) for k, d in ev.get("replay_parity", []) if d.get("name") == CANDIDATE]
    quality = lambda s, pre: next((f for f in reversed(fits.get(s, [])) if f["mode"] == "quality" and not f.get("blocked") and _stem(Path(f["source"]).name)[0] == pre), None)  # noqa: E731
    runs = lambda: [v for _, d in (*g4, *g5) for v in d.values() if isinstance(v, dict) and "grounding_vetoes" in v]  # noqa: E731
    groups = {  # gate -> its checks, grouped per suite for Gate 5
        1: lambda: [_gate1(suites)],
        2: lambda: [_gate2(suites, runs())],
        3: lambda: [_gate3(g3[1]) if g3 else []],
        4: lambda: [[c for pre, d in g4 for c in _gate4(d, quality(d["suite"], pre))]],
        5: lambda: [_gate5(d, [r for p, r in replays if r["suite"] == d["suite"] and p == pre]) for pre, d in g5],
    }
    out = []
    for g, target in GATES.items():
        try:
            per = groups[g]()
        except (TypeError, ValueError, KeyError, AttributeError, ZeroDivisionError) as e:
            per = [[_check("evaluation error", error_text(e), None)]]
        st = [_status(c) for c in per]
        status = ("pass" if "pass" in st else "fail" if st and set(st) == {"fail"} else "pending") if g == 5 else st[0]
        out.append({"gate": g, "target": target, "status": status, "checks": [c for grp in per for c in grp]})
    return out


def benchmarks(root: Path) -> dict[str, Any]:
    suites: dict[tuple[str, str], dict[str, Any]] = {}
    fits: dict[str, list[dict[str, Any]]] = {}
    ev: dict[str, list[tuple[tuple[tuple[int, str], bool, str], dict[str, Any]]]] = {}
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
                if kind != "gate3_report" and not isinstance(doc.get("suite"), str):
                    raise ValueError("gate evidence without a `suite`")
                validate[kind](doc)  # a malformed evidence file is an error here, not a broken gate later
                ev.setdefault(kind, []).append(((_wave(path.name), ".after_fix." in bare, _stem(path.name)[0]), doc))
                continue
            if bare.endswith(".blocked.json"):
                fits.setdefault(doc["suite"], []).append(_blocked(doc, source))
                continue
            if doc.get("mode") in ("quality", "pareto"):
                fits.setdefault(doc["suite"], []).append(_fit(doc, source))
                continue
            rows = _rows(path, doc, source)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, ZeroDivisionError) as e:  # one bad file never fails the listing
            errors.append({"file": source, "error": error_text(e)})
            continue
        for suite, split, arm in rows:
            suites.setdefault((suite, split), {"suite": suite, "split": split, "arms": []})["arms"].append(arm)
    split_of = {(s, a["arm"]): sp for (s, sp), row in sorted(suites.items(), reverse=True)  # reversed: the first wins
                if sp.startswith(("holdout", "val")) for a in row["arms"]}  # fmt: skip
    for row in suites.values():  # primary metric: baseline_a's, else the suite's gate metric, else the most common
        base = sorted((_wave(a["arm"]), a["metric"]) for a in row["arms"] if _stem(a["arm"])[1] == "baseline_a" and a["metric"])
        common = Counter(a["metric"] for a in row["arms"] if a["metric"]).most_common(1)
        m = row["primary_metric"] = (base[-1][1] if base else None) or GATE_METRIC.get(row["suite"]) or (common[0][0] if common else "mean")
        for a in row["arms"]:  # scored under another primary metric (t2 arms since Wave 3: verified_acc): re-key
            if a["metric"] and a["metric"] != m:
                a["secondary"] = {**a["secondary"], a["metric"]: a["primary_mean"]}
                a["primary_mean"] = a["secondary"].get(m)
            a["metric"] = a["metric"] or m  # `by_stratum` is under the arm's own metric
        row["gate_metric"] = GATE_METRIC.get(row["suite"], m)
        row["fits"] = [f for f in fits.get(row["suite"], []) if (f["split"] or split_of.get((row["suite"], f.get("chosen")), "val")) == row["split"]]
    out = list(suites.values())
    return jsonable({"suites": out, "gates": gates(out, fits, ev), "errors": errors})
