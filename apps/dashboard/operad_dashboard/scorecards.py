"""`GET /api/benchmarks`: result JSONs under `{baselines,results,evidence}/` as suite x arm rows, optimizer runs, Vision Gates.

A file name may carry a wave prefix (`w3_`, `w4b_`, or with a run variant `w4b_axes_`, `w4b_axes_v2_`): arm names keep
it; per (evidence kind, suite[, split]) the latest wave wins (`w4_` < `w4b_` < `w5_`; of one wave's files, `evidence/` then the newest). Gate 4 pairs with the `fit_quality` run of its prefix, Gate 5 with the
replays of its prefix, its baseline_c row with the `scores` of `<prefix>holdout_fit_quality.<suite>.<split>` minus the
latest-wave `baseline_c_blind.<suite>.<split>` arm. Arm files: Baseline A per-suite summaries (`day0_monolithic.json` -> `baseline_a`), harness summaries
(`<name>.<suite>.<split>[.limitN].json`: `b_seed`, `baseline_c`, `pareto_front0`, ...) and raw `Scorecard` dumps.
Optimizer runs: `fit_quality.<suite>.json` / `pareto_fit.<suite>.json` (on their declared `split` / `val_split`, else the
chosen arm's lexicographically first holdout/val split, e.g. `val60`, else `val`). Gate evidence: `gate3_report[.after_fix].json`,
`holdout_gate4.<suite>.json`, `holdout_gate5.<suite>.json`, `replay_parity.*.json` (Gate 5: cross-seed replays of the
`holdout_pareto_candidate` run), Gate 1/2 envelopes `gate1_seed_vs_a.<suite>.<split>.json` (of a suite, only its latest
wave's splits), `gate1_meta_bootstrap.json` (`gates.py meta`: one pooled row), `gate2_build_rejection.json`,
`gate2_abstention.json`, `gate2_bounded_termination.json`, `gate2_baseline_c.<suite>.<split>.json` (orch-optim
`gates.py`; Studio re-derives each criterion from the fields, never from `pass`). Sidecars (`*.traces.json`, other `gate3_*` Gate 3 inputs, other `replay_*` replayed
scorecards) and `*_probe[.<suite>].json` service probes are skipped; a `*.blocked.json` fit run (no result) lists as a
`blocked` fit with its reason, never gate evidence; anything else -> `errors`. One latest-wave rule (`_top`) keeps only
the newest wave's Gate 1 envelopes per suite, Gate 2 grounding arms per (suite, split) and Gate 4 fit runs per suite.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

from operad.eval.stats import paired_bootstrap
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
SKIP = ("*.traces.json", "gate3_*", "replay_*", "*_probe.*")  # matched on the name without its wave prefix
_KIND = r"(?:fit|holdout|pareto|replay|gate\d)_"
PREFIX = re.compile(rf"w\d+[a-z]?_(?:(?:(?!{_KIND})[a-z0-9]+_)+(?={_KIND}))?")  # `w3_`, `w4b_`, run variants `w4b_axes_v2_`
GATE2 = ("gate2_build_rejection", "gate2_abstention", "gate2_bounded_termination", "gate2_baseline_c")
EVIDENCE = ("gate1_seed_vs_a", "gate1_meta_bootstrap", *GATE2, "gate3_report", "holdout_gate4", "holdout_gate5", "replay_parity")
SUITELESS = ("gate1_meta_bootstrap", "gate2_build_rejection", "gate2_abstention", "gate2_bounded_termination", "gate3_report")
CANDIDATE = "holdout_pareto_candidate"  # `fit_runs.py`: the Gate 5 candidate's holdout run; its replays are the parity evidence
B_ARM = re.compile(r"b(\d*)_seed")  # protocol arm B (seed workflows); fit/pareto arms re-score from cassettes (replay latency)
GATES = {
    1: "Decisively beat Baseline A (monolithic gpt-6-luna) on the gate metric (paired bootstrap) at lower mean cost, p50 and p95 latency",
    2: "100% build() rejection of invalid graphs, 0% fabricated [C#], 100% clean abstention, bounded termination; "
       "Baseline C ablation: cheaper, faster, 0 vetoes",
    3: ">= 40 failing traces: >= 85% top-1 node, >= 90% DATA_GAP/CONTROL_FLOW/NO_FAULT abstention precision, 0 collateral",
    4: "Significant locked-holdout gain over Day-0 and blind rewriting, 0 leaks, 0 grounding regressions",
    5: "Discovers (>= 1 suite meets all): >= 45% cost cut + p95 latency cut at non-inferior holdout quality (CI low >= -1.0 pp), "
       "byte-identical cassette replay",
}
Row = tuple[str, str, dict[str, Any]]  # suite, split, arm
Ev = tuple[tuple[tuple[int, str], bool, str, bool, int], dict[str, Any]]  # ((wave, after_fix, prefix, in evidence/, mtime_ns), doc)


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
        vs = {"seed": doc["val"].get("fit_vs_seed"), "baseline_a": doc["val"].get("fit_vs_a")}
        extra = {"diffs": [d["path"] for d in doc["diffs"]], "abstained": doc.get("abstained"), "abstain_reason": doc.get("abstain_reason")}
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


def _check(label: str, value: Any, ok: bool | None, threshold: str | None = None, evidence: tuple[str | None, ...] = ()) -> dict[str, Any]:
    """One criterion: its measured `value`, `ok` (None: pending), the `threshold` it is held to and its `evidence` files."""
    return {"label": label, "value": value, "ok": ok, "threshold": threshold, "evidence": list(dict.fromkeys(e for e in evidence if e))}


_n = lambda x: "–" if x is None else f"{x:,.0f}"  # noqa: E731
_f3 = lambda x: "–" if x is None else f"{x:.3f}"  # noqa: E731
_lt = lambda a, b: None if a is None or b is None else a < b  # noqa: E731
_ge = lambda v, t: None if v is None else v >= t  # noqa: E731
_pp = lambda x: f"{x * 100:+.1f} pp"  # noqa: E731
_chg = lambda cut: f"{0.0 - cut * 100:+.1f}%"  # a cut (0.797) as a change (-79.7%)  # noqa: E731
_GREEN = "paired bootstrap Green"
_boot = lambda b: f"{_pp(b['mean_delta'])} [{_pp(b['ci_low'])}, {_pp(b['ci_high'])}] {b['verdict']}"  # noqa: E731


def _seed_vs_a(d: dict[str, Any]) -> list[dict[str, Any]]:
    """`gate1_seed_vs_a.<suite>.<split>`: the seed arm vs Baseline A, a paired bootstrap of seed - A on the gate metric
    (Green = decisive) and lower mean cost, p50 and p95 latency. Incomplete (pending) when the seed run has errors or a
    sample A scored is not paired (samples A's scorer leaves unscored are omitted, as in its mean)."""
    s, a, b, at, ev = d["seed"], d["baseline_a"], d["bootstrap"], f"{d['suite']} {d['split']}", (d.get("_file"),)
    if s["errors"] or b["n"] != a["n"]:
        return [_check(f"{at} {d['metric']} ({s['arm']})", f"incomplete: {b['n']} paired of A {a['n']}, {s['errors']} seed errors ({_boot(b)})", None, _GREEN, ev)]
    return [
        _check(f"{at} {d['metric']} ({s['arm']}) vs A", f"{_f3(s['mean'])} vs {_f3(a['mean'])} ({_boot(b)}, n {b['n']}/{s['n']})", b["verdict"] == "Green", _GREEN, ev),
        *(_check(f"{at} {label}", f"{_n(s[k])} vs A {_n(a[k])}", _lt(s[k], a[k]), "< A", ev)
          for label, k in (("cost µUSD", "cost_microusd_mean"), ("p50 ms", "p50_latency_ms"), ("p95 ms", "p95_latency_ms"))),
    ]  # fmt: skip


def _meta(d: dict[str, Any]) -> list[dict[str, Any]]:
    """`gate1_meta_bootstrap` (`gates.py meta`): the n-weighted paired bootstrap of seed - A pooled over `suites`
    [{suite, split, n_paired}] (`pooled.n_weighted`) and `pooled_cuts` (0.6 = -60%) of mean cost, wall p50 / p95 (n-weighted
    means of the suite cuts) and model p50 / p95. As a per-suite row: Green (Yellow fails) and every cost / wall cut > 0."""
    b, c, ss = d["pooled"]["n_weighted"], d["pooled_cuts"], d["suites"]
    cut = lambda *ks: " / ".join(_chg(c[k]) for k in ks)  # noqa: E731
    wall = ("wall_p50_n_weighted_mean_of_suite_cuts", "wall_p95_n_weighted_mean_of_suite_cuts")
    at = ", ".join(f"{s['suite']} {s['split']} n {s['n_paired']}" for s in ss)
    return [_check(f"pooled meta-bootstrap ({len(ss)} suites, n-weighted) vs A", f"{_boot(b)}, n {b['n']} ({at}); cost {cut('cost')}, "
                   f"wall p50 / p95 {cut(*wall)} (model {cut('model_p50', 'model_p95')})",
                   b["verdict"] == "Green" and min(c["cost"], *(c[k] for k in wall)) > 0,
                   f"{_GREEN}, cost / wall p50 / p95 cut > 0", (d.get("_file"),))]  # fmt: skip


def _gate1(suites: list[dict[str, Any]], seed_vs_a: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The latest `gate1_seed_vs_a` per suite and split (of the suite's latest wave); a suite with a `baseline_a` arm and
    no such file: its newest-generation seed arm vs A per split by point means (no paired bootstrap: quality pending)."""
    checks = [c for d in seed_vs_a for c in _seed_vs_a(d)]
    done = {d["suite"] for d in seed_vs_a}
    for s in suites:
        bases = [a for a in s["arms"] if _stem(a["arm"])[1] == "baseline_a"]
        seeds = [a for a in s["arms"] if _gen(a["arm"])]
        if not bases or s["suite"] in done:
            continue
        base, m, at = max(bases, key=lambda a: _wave(a["arm"])), s["gate_metric"], f"{s['suite']} {s['split']}"
        score = lambda a: a["primary_mean"] if m == s["primary_metric"] else a["secondary"].get(m)  # noqa: E731
        if not seeds:
            checks.append(_check(f"{at} {m}", "no b_seed arm or gate1_seed_vs_a evidence yet", None, _GREEN, (base["source"],)))
            continue
        a = max(seeds, key=lambda a: _gen(a["arm"]))
        ev = (a["source"], base["source"])
        if a["n"] != base["n"] or a["errors"] or score(a) is None:
            checks.append(_check(f"{at} {m} ({a['arm']})", f"incomplete: n {a['n']} vs A {base['n']}, {a['errors'] or 0} errors", None, _GREEN, ev))
            continue
        checks += [
            _check(f"{at} {m} ({a['arm']})", f"{_f3(score(a))} vs A {_f3(score(base))} (no paired bootstrap vs A)", None, _GREEN, ev),
            *(_check(f"{at} {label}", f"{_n(a[k])} vs A {_n(base[k])}", _lt(a[k], base[k]), "< A", ev)
              for label, k in (("cost µUSD", "mean_cost_microusd"), ("p50 ms", "p50_latency_ms"), ("p95 ms", "p95_latency_ms"))),
        ]  # fmt: skip
    return checks


def _build(d: dict[str, Any]) -> list[dict[str, Any]]:
    """`gate2_build_rejection`: every invalid graph rejected before any provider call (`rejected` counts only those)."""
    ok = d["rejected"] == d["total"] > 0 and d["provider_calls"] == 0
    return [_check("build() rejection of invalid graphs", f"{d['rejected']}/{d['total']} before a provider call, "
                   f"{d['provider_calls']} provider calls", ok, "all rejected, 0 provider calls", (d.get("_file"),))]  # fmt: skip


def _abstention(d: dict[str, Any]) -> list[dict[str, Any]]:
    """`gate2_abstention`: every unrecorded fact abstained without a `[C#]`, every answerable control answered (an
    always-abstaining workflow fails; no controls: pending), 0 fabricated markers in all cases."""
    answered, controls, ev = d["controls_answered"], d["answerable_controls"], (d.get("_file"),)
    return [
        _check("clean abstention on unrecorded facts", f"{d['clean_abstentions']}/{d['unrecorded']}", d["clean_abstentions"] == d["unrecorded"] > 0, "all (> 0)", ev),
        _check("answerable controls answered", f"{answered}/{controls}", answered == controls if controls else None, "all", ev),
        _check("fabricated [C#] (abstention cases)", d["fabricated_markers"], d["fabricated_markers"] == 0, "0", ev),
    ]  # fmt: skip


def _termination(d: dict[str, Any]) -> list[dict[str, Any]]:
    """`gate2_bounded_termination`: every adversarial loop stopped at its `max_iter` / `max_hops` / budget cap, offline."""
    ok = d["bounded"] == d["total"] > 0 and d["provider_calls"] == 0
    return [_check("bounded termination (max_iter, budget caps)", f"{d['bounded']}/{d['total']} bounded", ok, "all bounded, 0 provider calls", (d.get("_file"),))]


def _baseline_c(d: dict[str, Any]) -> list[dict[str, Any]]:
    """`gate2_baseline_c.<suite>.<split>`: `VerifiedSynthesizer` arm vs a blind rewriter on the same retrieval: lower
    cost and model p50/p95 latency, 0 vetoes, and the blind arm not significantly better (bootstrap of blind - verified)."""
    v, c, b, at, ev = d["verified"], d["blind"], d["bootstrap"], f"{d['suite']} {d['split']} Baseline C", (d.get("_file"),)
    vl, cl = v["model_latency_ms"], c["model_latency_ms"]
    return [
        _check(f"{at} cost µUSD", f"{_n(v['cost_microusd_mean'])} vs blind {_n(c['cost_microusd_mean'])}", _lt(v["cost_microusd_mean"], c["cost_microusd_mean"]), "< blind", ev),
        _check(f"{at} model p50 / p95 ms", f"{_n(vl['p50'])} / {_n(vl['p95'])} vs blind {_n(cl['p50'])} / {_n(cl['p95'])}",
               vl["p50"] < cl["p50"] and vl["p95"] < cl["p95"], "both < blind", ev),
        _check(f"{at} veto rate", f"{v['veto_rate']:.0%} vs blind {c['veto_rate']:.0%}", v["veto_rate"] == 0, "0%", ev),
        _check(f"{at} blind - verified", f"{_f3(c['mean'])} vs {_f3(v['mean'])} ({_boot(b)})", b["verdict"] != "Green", "blind not Green", ev),
    ]  # fmt: skip


_G2 = {  # Gate 2 evidence kind -> (its criterion while unmeasured, its checks, its threshold while unmeasured)
    "gate2_build_rejection": ("build() rejection of invalid graphs", _build, "all rejected, 0 provider calls"),
    "gate2_abstention": ("clean abstention on unrecorded facts", _abstention, "all (> 0), 0 fabricated [C#]"),
    "gate2_bounded_termination": ("bounded termination (max_iter, budget caps)", _termination, "all bounded, 0 provider calls"),
    "gate2_baseline_c": ("Baseline C ablation (blind rewrite vs VerifiedSynthesizer)", _baseline_c, "cheaper, faster, 0% vetoes"),
}


def _gate2(suites: list[dict[str, Any]], runs: list[dict[str, Any]], ev: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Citation grounding of the latest-wave val/holdout workflow arms per (suite, split), grounding vetoes of the holdout
    gate runs, and the latest `gate2_*` evidence files; a criterion without its file is pending."""
    rows = [(s, a) for s in suites if s["split"] != "train" for a in s["arms"]
            if not _stem(a["arm"])[1].startswith("baseline") and a["citation_grounding_rate"] is not None]  # fmt: skip
    arms = [a for _, a in _top(rows, lambda r: (r[0]["suite"], r[0]["split"]), lambda r: _src_wave(r[1]))]
    rates, low = [a["citation_grounding_rate"] for a in arms], min(arms, key=lambda a: a["citation_grounding_rate"], default=None)
    vetoes = [r["grounding_vetoes"] for r in runs]
    of = lambda k: [c for d in ev[k] for c in _G2[k][1](d)] or [_check(_G2[k][0], "not measured", None, _G2[k][2])]  # noqa: E731
    return [
        *of("gate2_build_rejection"),
        _check(f"citation grounding rate (min of {len(rates)} latest-wave val/holdout arms)", min(rates, default=None),
               min(rates) == 1.0 if rates else None, "1.0", (low and low["source"],)),
        _check(f"grounding vetoes ({len(vetoes)} holdout gate runs)", sum(vetoes), sum(vetoes) == 0 if vetoes else None, "0",
               tuple(sorted({r["_file"] for r in runs if r["_file"]}))),
        *of("gate2_abstention"),
        *of("gate2_bounded_termination"),
        *of("gate2_baseline_c"),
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
    pooled, ev = a.get("abstention_pooled_4_kinds"), (r.get("_file"),)
    return [
        _check("failing traces", a["n"], a["n"] >= 40, ">= 40", ev),
        _check("top-1 localization %", a["top1_pct"], _ge(a["top1_pct"], 85), ">= 85", ev),
        _check("DG/CF/NF abstention precision %", precision, _ge(precision, 90), ">= 90", ev),
        *([_check("abstention P / R % (4 kinds pooled)", f"{pooled['precision_pct']} / {pooled['recall_pct']}",
                  _ge(pooled["precision_pct"], 90), "P >= 90", ev)] if pooled else []),
        _check("collateral edits", rep.get("collateral_edits"), rep.get("collateral_edits") == 0 if rep.get("n") else None, "0", ev),
        _check("pinned_rules intact", f"{kept}/{total}", kept == total if total else None, "all", ev),
    ]  # fmt: skip


def _gate4(d: dict[str, Any], fit: dict[str, Any] | None, blind: dict[str, dict[str, float]] | None) -> list[dict[str, Any]]:
    """`holdout_gate4.<suite>` (seed vs fit(quality) on the locked holdout) + that wave's `fit_quality` run (val
    verdict as evidence text, edited-value leaks, canary rejections) + `blind` {fit arm source: its scores, baseline_c
    arm source: its scores}: fit - blind (Green passes, Red fails; no baseline_c arm: pending).
    Rows 0, 2, 3 (holdout Green, 0 vetoes, 0 leaks) decide a passing suite."""
    s, b, run, val = d["suite"], d["fit_vs_seed"], d["fit_quality"], (fit or {}).get("vs", {}).get("seed")
    bc = blind and paired_bootstrap(*blind.values()).model_dump()
    leaks, canary = (fit or {}).get("leaks"), (fit or {}).get("canary_rejections")
    ev, fev = (d.get("_file"),), (d.get("_file"), (fit or {}).get("source"))
    return [
        _check(f"{s} holdout fit vs Day-0 seed", _boot(b) + (f" (val {_boot(val)})" if val else ""), b["verdict"] == "Green", _GREEN, fev),
        _check(f"{s} holdout fit vs blind rewrite (baseline_c)", _boot(bc) if bc else "no holdout run",
               bc and {"Green": True, "Red": False}.get(bc["verdict"]), _GREEN, tuple(blind or ())),
        _check(f"{s} holdout grounding vetoes", run["grounding_vetoes"], run["grounding_vetoes"] == 0, "0", ev),
        _check(f"{s} leaks (edited values)", leaks, None if leaks is None else leaks == 0, "0", fev[1:]),
        _check(f"{s} canary-regressing candidates rejected", "no fit run" if canary is None else f"{canary} rejected; regressing total not recorded", None, "all", fev[1:]),
    ]  # fmt: skip


def _seed_end(suite: str, f: dict[str, Any]) -> dict[str, Any]:
    """A newer wave's `fit_quality` run that ended on the seed (no promoted diff, or abstained): no holdout spent, neutral."""
    why = f"abstained: {f['abstain_reason']}" if f["abstained"] else "no change shipped (0 promotions; holdout preserved)"
    return _check(f"{suite} fit ({_stem(Path(f['source']).name)[0].rstrip('_')})", why, None, None, (f["source"],))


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
    seen, ev = ", ".join(sorted({f"{n}/{total}" for n, total, _ in par})), (d.get("_file"),)
    return [
        _check(f"{s} holdout cost", f"{_chg(d['cost_cut'])} ({_n(t['cost_microusd_mean'])} → {_n(c['cost_microusd_mean'])} µUSD)",
               d["cost_cut"] >= 0.45, "<= -45.0%", ev),
        _check(f"{s} holdout quality (CI low >= -1.0 pp)", f"{t['mean']:.3f} → {c['mean']:.3f} ({_boot(b)})", b["ci_low"] >= -0.01, "CI low >= -1.0 pp", ev),
        _check(f"{s} p95 latency (model / wall)", f"{_chg(p95)} / {_chg(d['wall_p95_cut'])}", p95 > 0, "model < 0%", ev),
        _check(f"{s} replay parity", f"{seen} traces × {len(par)} replays" if par else "no replay",
               all(ok for *_, ok in par) if par else None, "all identical, cross-seed, 0 misses, $0", tuple(r.get("_file") for r in replays)),
    ]  # fmt: skip


def _latest(items: list[Ev], key: Any = lambda d: d["suite"]) -> list[tuple[str, dict[str, Any]]]:
    """(prefix, doc) of one file per `key` (the suite): the latest wave; of its files (one name in `results/` and
    `evidence/`, run variants) the one in `evidence/`, then the newest, so a stale duplicate never decides a gate."""
    best: dict[Any, tuple[tuple[Any, ...], str, dict[str, Any]]] = {}
    for (w, _, pre, in_ev, mtime), d in items:
        if (k := key(d)) not in best or (w, in_ev, mtime) > best[k][0]:
            best[k] = ((w, in_ev, mtime), pre, d)
    return [(pre, d) for _, pre, d in best.values()]


def _src_wave(x: dict[str, Any]) -> tuple[int, str]:
    """The wave of an arm or fit run, from its source file name."""
    return _wave(Path(x["source"]).name)


def _top(items: list[Any], key: Any, wave: Any) -> list[Any]:
    """The items of each `key`'s latest `wave` (a `_wave` rank): Gate 1 envelopes per suite, Gate 2 grounding arms per
    (suite, split), Gate 4 fit runs and baseline_c arms per suite."""
    top: dict[Any, tuple[int, str]] = {}
    for x in items:
        top[key(x)] = max(top.get(key(x), (-1, "")), wave(x))
    return [x for x in items if wave(x) == top[key(x)]]


def _status(checks: list[dict[str, Any]]) -> str:
    oks = [c["ok"] for c in checks]
    return "fail" if False in oks else "pass" if oks and all(oks) else "pending"


def gates(suites: list[dict[str, Any]], fits: dict[str, list[dict[str, Any]]], ev: dict[str, list[Any]], scores: dict[str, dict[str, float]]) -> list[dict[str, Any]]:
    """Gates 1/2 from the latest envelope per kind, suite and split (Gate 1: of the suite's latest wave only, + the latest
    pooled meta-bootstrap); Gate 3 from the latest (after-fix) report; Gates 4/5 per suite from its latest holdout gate +
    replay parity files. Gate 4: a suite whose latest-wave `fit_quality` runs are newer than its holdout and all ended on
    the seed shows one neutral row per run instead; it passes with no failing row and one suite's holdout Green at 0
    vetoes and 0 leaks (`scores`: per-sample scores of each arm source, for the baseline_c row). Gate 5 passes when one suite meets all its criteria; an evaluation error makes a gate pending, never a 500."""
    g3, meta = (max(ev.get(k, []), key=lambda e: e[0], default=None) for k in ("gate3_report", "gate1_meta_bootstrap"))
    ev = {**ev, "gate1_seed_vs_a": _top(ev.get("gate1_seed_vs_a", []), lambda e: e[1]["suite"], lambda e: e[0][0])}
    g4, g5 = _latest(ev.get("holdout_gate4", [])), _latest(ev.get("holdout_gate5", []))
    g12 = {k: [d for _, d in _latest(ev.get(k, []), lambda d: (d.get("suite"), d.get("split")))] for k in ("gate1_seed_vs_a", *GATE2)}
    replays = [(k[2], d) for k, d in ev.get("replay_parity", []) if d.get("name") == CANDIDATE]
    quality = lambda s, pre: next((f for f in reversed(fits.get(s, [])) if f["mode"] == "quality" and not f.get("blocked") and _stem(Path(f["source"]).name)[0] == pre), None)  # noqa: E731
    fit4 = _top([(s, f) for s, fs in fits.items() for f in fs if f["mode"] == "quality" and not f.get("blocked")], lambda x: x[0], lambda x: _src_wave(x[1]))
    newer = lambda s, pre: [f for k, f in fit4 if k == s and _src_wave(f) > _wave(pre)]  # noqa: E731
    on_seed = lambda fs: bool(fs) and all(f["abstained"] or not f["diffs"] for f in fs)  # noqa: E731
    src = {(s["suite"], s["split"], a["arm"]): a["source"] for s in suites for a in s["arms"] if a.get("source") in scores}
    blinds = _top([k for k in src if _stem(k[2])[1] == "baseline_c_blind"], lambda k: k[0], lambda k: _wave(k[2]))
    pairs = lambda s, pre: [(src.get((s, k[1], f"{pre}holdout_fit_quality")), src[k]) for k in blinds if k[0] == s]  # noqa: E731
    blind = lambda s, pre: next(({f: scores[f] for f in p} for p in pairs(s, pre) if p[0]), None)  # noqa: E731
    runs = lambda: [{**v, "_file": d.get("_file")} for _, d in (*g4, *g5) for v in d.values() if isinstance(v, dict) and "grounding_vetoes" in v]  # noqa: E731
    groups = {  # gate -> its checks, grouped per suite for Gate 5
        1: lambda: [_gate1(suites, g12["gate1_seed_vs_a"]) + (_meta(meta[1]) if meta else [])],
        2: lambda: [_gate2(suites, runs(), g12)],
        3: lambda: [_gate3(g3[1]) if g3 else []],
        4: lambda: [[_seed_end(d["suite"], f) for f in fs] if on_seed(fs := newer(d["suite"], pre)) else _gate4(d, quality(d["suite"], pre), blind(d["suite"], pre)) for pre, d in g4],
        5: lambda: [_gate5(d, [r for p, r in replays if r["suite"] == d["suite"] and p == pre]) for pre, d in g5],
    }
    out = []
    for g, target in GATES.items():
        try:
            per = groups[g]()
        except (TypeError, ValueError, KeyError, AttributeError, ZeroDivisionError) as e:
            per = [[_check("evaluation error", error_text(e), None)]]
        st = [_status(c) for c in per]
        if g == 5:
            status = "pass" if "pass" in st else "fail" if st and set(st) == {"fail"} else "pending"
        elif g == 4:
            green = any(len(c) == 5 and c[0]["ok"] and c[2]["ok"] and c[3]["ok"] for c in per)
            status = "fail" if "fail" in st else "pass" if green else "pending"
        else:
            status = st[0]
        out.append({"gate": g, "target": target, "status": status, "checks": [c for grp in per for c in grp]})
    return out


def benchmarks(root: Path) -> dict[str, Any]:
    suites: dict[tuple[str, str], dict[str, Any]] = {}
    fits: dict[str, list[dict[str, Any]]] = {}
    ev: dict[str, list[Ev]] = {}
    scores: dict[str, dict[str, float]] = {}  # arm source -> its per-sample `scores` (Gate 4 baseline_c row)
    validate = {"gate1_seed_vs_a": _seed_vs_a, "gate1_meta_bootstrap": _meta, **{k: f for k, (_, f, _) in _G2.items()}, "gate3_report": _gate3,
                "holdout_gate4": lambda d: _gate4(d, None, None), "holdout_gate5": lambda d: _gate5(d, []), "replay_parity": _parity}  # fmt: skip
    errors = []
    for path in sorted(p for sub in ("baselines", "results", "evidence") for p in (root / sub).glob("*.json")):
        source, bare = str(path.relative_to(root)), _stem(path.name)[1]
        kind = bare.split(".")[0]
        if kind not in EVIDENCE and any(fnmatch(bare, pat) for pat in SKIP):
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(doc, dict):
                raise ValueError("not a JSON object")
            if kind in EVIDENCE:
                if kind not in SUITELESS and not isinstance(doc.get("suite"), str):
                    raise ValueError("gate evidence without a `suite`")
                validate[kind](doc)  # a malformed evidence file is an error here, not a broken gate later
                key = (_wave(path.name), ".after_fix." in bare, _stem(path.name)[0], path.parent.name == "evidence", path.stat().st_mtime_ns)
                ev.setdefault(kind, []).append((key, {**doc, "_file": source}))  # `_file`: each check's `evidence`
                continue
            if bare.endswith(".blocked.json"):
                fits.setdefault(doc["suite"], []).append(_blocked(doc, source))
                continue
            if doc.get("mode") in ("quality", "pareto"):
                fits.setdefault(doc["suite"], []).append(_fit(doc, source))
                continue
            rows = _rows(path, doc, source)
            if isinstance(doc.get("scores"), dict):
                scores[source] = doc["scores"]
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
    return jsonable({"suites": out, "gates": gates(out, fits, ev, scores), "errors": errors})
