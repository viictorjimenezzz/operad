"""Vision Gate 1 and Gate 2 evidence: one re-runnable emitter writing `evidence/<prefix>gate<g>_<check>[.<suite>.<split>].json`.

    uv run --no-sync python -m benchmarks.foundry_workflows.gates probe --suite legalbench-rag   # one fresh search
    ... seed --suite enterpriserag --split val --variant minimal   # live seed arm (fit_runs.split_run, W5 cassette)
    ... gate1-live --suite enterpriserag --split holdout_fresh     # live: seed and Baseline A interleaved (W6)
    ... gate1                                                      # $0: seed arm vs Baseline A per suite and split
    ... build | termination                                        # $0, offline: provider stub fails on any HTTP call
    ... abstention | baseline-c                                    # live, small n, W5 cassettes

Every evidence file has the envelope `{gate, wave, check, suite?, split?, pass, summary, ...details}`; per
`(gate, check, suite, split)` the highest `wave` is current. Studio reads `evidence/` and re-derives each criterion
from the fields, never from `pass` (`apps/dashboard/operad_dashboard/scorecards.py`).
Gate 1 seed arms: the clean seeds (`t2` v2, enterprise v2 / minimal, frames stock); enterprise picks its variant on
`val` only (highest primary mean) and `seed --split holdout` reuses that choice; `split_run` refuses a second holdout
run. Baseline A arms: `baseline_a.py` per-sample rows (`baselines/<prefix>day0_monolithic.<suite>.<split>.jsonl`).
`gate1-live` (W6+) runs both arms in one live window (`INTERLEAVE`), each in a fresh `<PREFIX>` cassette, seeds with
`straggler_grace_s=GRACE_S`; it writes the seed arm, the Baseline A rows, then the `gate1` evidence. `WAVE` / `PREFIX`
default to W6 (`w6_`); a later wave sets `gates.WAVE` / `gates.PREFIX` / `GATE1` / `META` (all read at call time).
`VARIANTS[suite] = (STUDENT,)` makes the Gate 1 arm the `<PREFIX>pareto_fit.<suite>.json` chosen candidate (W10).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import random
import time
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any, Literal
from unittest import mock

import httpx
from pydantic import BaseModel

from benchmarks.foundry_workflows import datasets, scorers
from benchmarks.foundry_workflows.bridge import HEADERS, KNOWLEDGE, Bridge, Usage
from operad import Agent, ApprovalGate, Fn, Guard, Loop, Map, Router, Sequential, Workflow
from operad.eval.seam import EvalOutcome, Sample
from operad.eval.stats import Bootstrap, paired_bootstrap, quantile
from operad.ir.spec import allow_imports, from_spec
from operad.runtime import run_context
from operad.runtime.effects import effect
from operad.runtime.slots import SLOTS
from operad.utils.cassette import CassetteSession, cassette_context
from operad.utils.errors import BudgetExceeded, error_text
from operad.utils.hashing import sha256_hex

WAVE, PREFIX = 6, "w6_"
HERE = datasets.HERE
RESULTS, EVIDENCE = HERE / "results", HERE / "evidence"
CASSETTES, JUDGE = HERE / "cassettes", "w5_gates.judge.jsonl"
VARIANTS = {"t2-ragbench": ("v2",), "enterpriserag": ("v2", "minimal"), "frames": ("stock",), "graphrag-medical": ("stock",)}
GATE1 = (("t2-ragbench", "holdout"), ("enterpriserag", "holdout_fresh"), ("graphrag-medical", "val"))  # W6 rows
META = tuple((s, sp, "w6_") for s, sp in GATE1)  # `meta` inputs: (suite, split, prefix of its gate1_seed_vs_a evidence)
VOTES = 1  # gate1-live: judge votes per answer, the same for both arms (fit_runs.VOTES, baseline_a.JUDGE_VOTES)
STUDENT = "student"  # Gate 1 arm variant: the `<PREFIX>pareto_fit` chosen values on the teacher (set it in VARIANTS)
B = 2000
HANG_S = 600.0  # seed watchdog (Knowledge-degraded seeds finish in < 300 s)
GRACE_S = 5.0  # seeds' straggler grace (enterprise: its <= 3 searches; graphrag: SearchScreenRead searches + deep reads)
KNOWLEDGE_SLOTS = 2  # per-arm Knowledge concurrency lanes (both seed SLOTS and Baseline A Bridge.knowledge_slots)
INTERLEAVE = ("per sample, both arms start together (asyncio.gather); <= 2 samples in flight, so <= 2 per arm; "
              "Knowledge lanes 2 per arm (seed SLOTS knowledge + knowledge-hedge, Baseline A Bridge.knowledge_slots); "
              "fresh W6 cassettes, record_missing, replay_errors=True")  # fmt: skip


def _interleave_scheme() -> str:
    if WAVE == 6 and KNOWLEDGE_SLOTS == 2:
        return INTERLEAVE
    return (
        f"per sample, both arms start together (asyncio.gather); <= 2 samples in flight, so <= 2 per arm; "
        f"Knowledge lanes {KNOWLEDGE_SLOTS} per arm (seed SLOTS knowledge + knowledge-hedge, Baseline A Bridge.knowledge_slots); "
        f"fresh W{WAVE} cassettes, record_missing, replay_errors=True"
    )


def _write(name: str, doc: dict[str, Any]) -> None:
    EVIDENCE.mkdir(exist_ok=True)
    (EVIDENCE / f"{PREFIX}{name}.json").write_text(json.dumps({"wave": WAVE, **doc}, indent=1) + "\n")
    print(name, doc["pass"], doc["summary"], flush=True)


def _boot(a: dict[str, float], b: dict[str, float]) -> dict[str, Any]:
    return paired_bootstrap(a, b, B=B, seed=0).model_dump()


def _pp(b: dict[str, Any]) -> str:
    return f"{b['mean_delta'] * 100:+.1f} pp [{b['ci_low'] * 100:+.1f}, {b['ci_high'] * 100:+.1f}] {b['verdict']}"


# -- Knowledge probe -----------------------------------------------------------------------------
PROBE = "Under the agreement, which notice period applies when a party terminates for convenience after {n} days of uncured breach?"


async def probe(suite: str) -> dict[str, Any]:
    """ONE hybrid search with a fresh question-shaped query (short or repeated ones are cache-served and hide outages)."""
    ns, t0 = time.time_ns(), time.monotonic()
    q = PROBE.format(n=ns % 997) + f" (ref {ns % 10**7})"
    try:
        async with httpx.AsyncClient(timeout=90.0) as http:
            body = {"database_id": suite, "query": q, "mode": "hybrid", "limit": 4}
            r = await http.post(f"{KNOWLEDGE}/knowledge/search", json=body, headers=HEADERS)
            status, hits = r.status_code, len(r.json().get("objects", [])) if r.status_code == 200 else 0
    except httpx.HTTPError as e:
        status, hits = type(e).__name__, 0
    return {"suite": suite, "status": status, "hits": hits, "latency_s": round(time.monotonic() - t0, 1), "query": q,
            "t": round(time.time())}  # fmt: skip


# -- Gate 1 --------------------------------------------------------------------------------------
def _arm(suite: str, variant: str, split: str, prefix: str | None = None) -> dict[str, Any] | None:
    path = RESULTS / f"{prefix or PREFIX}seed_{variant}.{suite}.{split}.json"  # PREFIX read at call time
    return json.loads(path.read_text()) if path.exists() else None


def _val_prefix(suite: str) -> str:
    """This wave's val seed arms, else Wave 5's (W6 evaluates enterpriserag on holdout_fresh only: W5 val chose)."""
    return PREFIX if any(_arm(suite, v, "val") for v in VARIANTS[suite]) else "w5_"


def chosen(suite: str) -> str:
    """The suite's seed variant with the highest `val` primary mean (val only; ties: the first listed)."""
    pre = _val_prefix(suite)
    scored = [(a["primary_mean"], -i, v) for i, v in enumerate(VARIANTS[suite]) if (a := _arm(suite, v, "val", pre))]
    if not scored:
        raise SystemExit(f"{suite}: no val seed arm yet; run `seed --split val` per variant first")
    return max(scored)[2]


async def _fit_runs(suite: str, variant: str, cassette: str | None = None, judge: str = JUDGE) -> Any:
    """`fit_runs` pointed at this variant's own cassette (default: W5's) and judge memo (its seed and `split_run` read them)."""
    from benchmarks.foundry_workflows import fit_runs

    fit_runs.PREFIX, fit_runs.JUDGE, fit_runs.CASSETTE = PREFIX, judge, cassette or f"w5.{suite}.{variant}.jsonl"
    fit_runs.VOTES = VOTES
    fit_runs.VARIANT = None if variant in ("stock", STUDENT) else variant
    await fit_runs.prep(suite)
    return fit_runs


def _a_path(suite: str, split: str) -> Any:
    return HERE / f"baselines/{PREFIX}day0_monolithic.{suite}.{split}.jsonl"


def _q(xs: list[float]) -> dict[str, int] | None:
    return {"p50": round(quantile(xs, 0.5)), "p95": round(quantile(xs, 0.95))} if xs else None


def _a_card(suite: str, split: str, path: Any = None) -> dict[str, Any]:
    """Baseline A on the Scorecard conventions: means/quantiles over runs without errors, linear quantiles; scores
    as `harness.baseline_a_scores` (items the scorer leaves unscored are omitted)."""
    path, key = path or _a_path(suite, split), scorers.PRIMARY[suite]
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    ok = [r for r in rows if not r["errors"]]
    scores = {r["id"]: float(r["score"][key]) for r in rows if r["score"].get(key) is not None}
    return {"arm": "baseline_a", "source": str(path.relative_to(HERE)), "n": len(scores), "errors": len(rows) - len(ok),
            "mean": round(sum(scores.values()) / len(scores), 4),
            "cost_microusd_mean": round(sum(r["cost_microusd"] for r in ok) / len(ok), 1),
            "p50_latency_ms": round(quantile([r["latency_ms"] for r in ok], 0.5)),
            "p95_latency_ms": round(quantile([r["latency_ms"] for r in ok], 0.95)),
            "model_latency_ms": _q([r["model_latency_ms"] for r in ok if "model_latency_ms" in r]),
            "citation_grounding_rate": None, "judge_cost_microusd": sum(r["judge_cost_microusd"] for r in rows),
            "scores": scores}  # fmt: skip


async def gate1(a: argparse.Namespace) -> None:
    for suite, split in GATE1:
        variant = chosen(suite) if len(VARIANTS[suite]) > 1 else VARIANTS[suite][0]
        seed, a_path = _arm(suite, variant, split), _a_path(suite, split)
        if seed is None or not a_path.exists():
            print(f"{suite} {split}: missing {'seed arm' if seed is None else 'Baseline A run'}", flush=True)
            continue
        base = _a_card(suite, split)
        side = json.loads((RESULTS / f"{seed['name']}.{suite}.{split}.traces.json").read_text())
        s = {"arm": seed["name"], "variant": variant, "source": f"results/{seed['name']}.{suite}.{split}.json",
             "n": seed["n"], "errors": seed["errors"], "mean": seed["primary_mean"],
             "cost_microusd_mean": seed["cost_microusd_mean"], "p50_latency_ms": seed["latency_p50_ms"],
             "p95_latency_ms": seed["latency_p95_ms"], "citation_grounding_rate": seed["citation_grounding_rate"],
             "veto_rate": seed["veto_rate"], "live_spend_microusd": side["live_spend"]["microusd"],
             "judge_cost_microusd": seed["judge_cost_microusd"], "model_latency_ms": side["model_latency_ms"],
             "straggler_grace_s": side.get("straggler_grace_s"), "trimmed_stragglers": side.get("trimmed_stragglers")}  # fmt: skip
        base["live_spend_microusd"] = side.get("baseline_a_live_spend_microusd")
        boot = _boot(seed["scores"], base.pop("scores"))
        checks = {"quality": boot["verdict"] == "Green",
                  **{k: s[f] < base[f] for k, f in (("cost", "cost_microusd_mean"), ("p50", "p50_latency_ms"), ("p95", "p95_latency_ms"))}}
        pre = _val_prefix(suite)
        sel = {v: arm["primary_mean"] for v in VARIANTS[suite] if (arm := _arm(suite, v, "val", pre))}
        _write(f"gate1_seed_vs_a.{suite}.{split}", {
            "gate": 1, "check": "seed_vs_baseline_a", "suite": suite, "split": split, "metric": scorers.PRIMARY[suite],
            "pass": all(checks.values()), "checks": checks, "bootstrap": {"B": B, "seed": 0, "of": "seed - baseline_a", **boot},
            "seed": s, "baseline_a": base, "interleave": side.get("interleave"),
            "selection": {"rule": f"highest val primary mean ({pre}seed_* arms)", "val_means": sel, "chosen": variant},
            "summary": f"{s['mean']:.3f} vs A {base['mean']:.3f}: {_pp(boot)}; µ$ {s['cost_microusd_mean']:,.0f} vs "
                       f"{base['cost_microusd_mean']:,.0f}; p50 {s['p50_latency_ms'] / 1000:.1f} vs {base['p50_latency_ms'] / 1000:.1f} s; "
                       f"p95 {s['p95_latency_ms'] / 1000:.1f} vs {base['p95_latency_ms'] / 1000:.1f} s",
        })  # fmt: skip


_TRIM = "degraded: trimmed stragglers: "


def _trims(ctx: Any) -> int:
    """Searches/reads this sample trimmed under `grace` (frame note `degraded: trimmed stragglers: N`)."""
    return sum(int(f.error.removeprefix(_TRIM)) for f in ctx.trace.frames if f.error and f.error.startswith(_TRIM))


def _outages(ctx: Any) -> list[str]:
    """Fail-soft upstream failures in this sample's trace (`external_service:` notes; trims are `degraded:` notes)."""
    return [f"{f.node_path}: {f.error[:160]}" for f in ctx.trace.frames
            if f.error and f.error.startswith("external_service:") and not f.error.startswith(_TRIM)]  # fmt: skip


async def _graced_seed(fit_runs: Any, suite: str, variant: str) -> Any:
    """The Gate 1 seed with `straggler_grace_s=GRACE_S` (t2: one search per question and a one-filing read, nothing
    to trim, so the seed is unchanged); built inside its cassette (live catalog lookups record there)."""
    if suite == "enterpriserag":
        from benchmarks.foundry_workflows.workflows import enterprise as ent

        with cassette_context(fit_runs._cassette(suite), "record_missing", replay_errors=True):
            return await ent.make(variant=variant, straggler_grace_s=GRACE_S)
    if variant == STUDENT:  # the distilled student, digest-checked against the pareto fit's chosen candidate
        st = fit_runs._read(f"pareto_fit.{suite}.json")
        wf = fit_runs.with_values(await fit_runs.teacher(suite), st["chosen"]["values"], st["chosen_spec_digest"])
    else:
        wf = await fit_runs.seed(suite)
    if suite == "graphrag-medical":  # = SearchScreenRead(..., straggler_grace_s=GRACE_S): searches and deep reads
        wf.retrieve.straggler_grace_s = wf.retrieve.read.grace_s = GRACE_S
    if suite == "frames":  # = IterativeRetrieve / ParallelMultiHopRetrieve deep reads' grace
        if hasattr(wf.retrieve.loop.body.read, "grace_s"):
            wf.retrieve.loop.body.read.grace_s = GRACE_S
        elif (ev := getattr(wf.retrieve, "evidence", None)) is not None and hasattr(getattr(ev, "then", None), "read"):
            if hasattr(ev.then.read, "grace_s"):
                ev.then.read.grace_s = GRACE_S
    return wf


async def _interleaved(fit_runs: Any, suite: str, variant: str, samples: list[Sample], tag: str) -> dict[str, Any]:
    """One live window over `samples` (`INTERLEAVE`) in fresh cassettes `<prefix>gate1.<suite>.<variant><tag>.jsonl` /
    `<prefix>baseline_a.<suite><tag>.jsonl`: per sample, the seed's outcome, ctx fields, scorer details and trace
    digests, and Baseline A's row; plus the run's spend and window."""
    from benchmarks.foundry_workflows import baseline_a as ba
    from operad.eval.evaluate import run_samples

    fit_runs.CASSETTE = f"{PREFIX}gate1.{suite}.{variant}{tag}.jsonl"
    await fit_runs.wait_for_search(suite)  # fresh question-shaped search; proceed only on 200
    await fit_runs.prep(suite)
    wf, sink, extra = await _graced_seed(fit_runs, suite, variant), {}, {}
    await wf.abuild()
    record = fit_runs.tap(fit_runs._module(suite).to_record, sink)

    def to_record(ctx: Any) -> dict[str, Any]:
        extra[ctx.sample_id] = {"trimmed": _trims(ctx), "outages": _outages(ctx)}
        return record(ctx)

    start, loop = fit_runs._lines(fit_runs._cassette(suite)), asyncio.get_running_loop()
    grb = lambda: sum(scorers._grb_gateway(loop, i).cost_microusd for i in range(VOTES))  # noqa: E731  # every vote's judge client
    grb0, ba.JUDGE_VOTES = grb() if suite == "graphrag-medical" else 0, VOTES
    async with httpx.AsyncClient(timeout=httpx.Timeout(150.0)) as http:
        bridge = Bridge(http, knowledge_slots=asyncio.Semaphore(KNOWLEDGE_SLOTS))
        rec = ba.Recorder(bridge, f"{PREFIX}baseline_a.{suite}{tag}.jsonl")
        tools, instructions = await ba.tools_for(bridge, suite), ba.instructions_for(suite)
        await ba.doc_ids(bridge, suite)
        async with fit_runs.criterion(suite, to_record) as crit:
            with cassette_context(fit_runs._cassette(suite), "record_missing", replay_errors=True):
                slots = asyncio.Semaphore(2)

                async def watched(x: Sample) -> tuple[Any, EvalOutcome]:
                    """The seed on `x`; a run with no progress for HANG_S (an un-timed await: every network call has a
                    timeout) prints every task's stack and becomes an error sample (`--rerun` repeats it)."""
                    task = asyncio.ensure_future(run_samples(wf, [x], crit, concurrency=1))
                    if (await asyncio.wait({task}, timeout=HANG_S))[0]:
                        return task.result()[0]
                    for t in asyncio.all_tasks():
                        t.print_stack(limit=12)
                    task.cancel()  # not awaited: a hung await may never finish its cancel
                    msg = f"hang: seed run exceeded {HANG_S:.0f} s"
                    return SimpleNamespace(error=msg, latency_ms=HANG_S * 1000, cost_microusd=0), EvalOutcome(score=0.0, tags=["error"])

                async def pair(x: Sample) -> tuple[Any, dict[str, Any]]:
                    async with slots:
                        t = time.time()
                        (ctx, o), row = await asyncio.gather(watched(x), ba.run_sample(rec, suite, x, tools, instructions))
                    print(f"{x.id} seed={o.score:.3f} {'ERR ' if 'error' in o.tags else ''}"
                          f"{'OUTAGE ' if extra.get(x.id, {}).get('outages') else ''}A={row['score']['primary']} "
                          f"A_ms={row['latency_ms']} A_err={row['errors'][:1]}", flush=True)  # fmt: skip
                    return {"outcome": o.model_dump(mode="json"), "started_at": round(t, 1),
                            "ctx": {"error": ctx.error, "latency_ms": ctx.latency_ms, "cost_microusd": ctx.cost_microusd},
                            **extra.get(x.id, {"trimmed": 0, "outages": []}), "details": crit.criteria[0].details.get(x.id),
                            "trace": sink.get(x.id)}, {**row, "started_at": round(t, 1)}  # fmt: skip

                async def heartbeat() -> None:  # a stalled log with live heartbeats is a hang, without them a paused process
                    while True:
                        await asyncio.sleep(60)
                        print(f"heartbeat {time.strftime('%H:%M:%S')} tasks={len(asyncio.all_tasks())}", flush=True)

                t0, w0, beat = time.monotonic(), time.time(), asyncio.ensure_future(heartbeat())
                pairs = await asyncio.gather(*(pair(x) for x in samples))
                wall_s = time.monotonic() - t0
                beat.cancel()
            judge = crit.criteria[0].judge_cost_microusd
        rec.tape.close()
    return {"seed": {x.id: p[0] for x, p in zip(samples, pairs)}, "a": {x.id: p[1] for x, p in zip(samples, pairs)},
            "spec_digest": wf._digest(), "run": {
                "tag": tag, "ids": [x.id for x in samples], "window_epoch_s": [round(w0), round(w0 + wall_s)], "wall_s": round(wall_s, 1),
                "cassettes": [fit_runs.CASSETTE, f"{PREFIX}baseline_a.{suite}{tag}.jsonl"], "seed_live_spend": fit_runs.live_spend(suite, start),
                "seed_judge_cost_microusd": judge, "baseline_a_live_spend_microusd": rec.live_cost_microusd,
                "baseline_a_judge_cost_microusd": sum(p[1]["judge_cost_microusd"] for p in pairs),
                "graphrag_judge_cost_microusd_both_arms": grb() - grb0 if suite == "graphrag-medical" else None}}  # fmt: skip


def _affected(seed: dict[str, Any], a: dict[str, Any]) -> list[str]:
    """Samples an outage touched in either arm: a seed error or fail-soft `external_service:` note, or a Baseline A
    error row or tool error (Knowledge unavailable after `Bridge` retries)."""
    return [i for i in seed if "error" in seed[i]["outcome"]["tags"] or seed[i]["outages"] or a[i]["errors"] or a[i]["tool_errors"]]


async def gate1_live(a: argparse.Namespace) -> None:
    """Seed vs Baseline A on one split, interleaved in one live window (`INTERLEAVE`): writes the seed arm
    (`results/<prefix>seed_<variant>.*` + `.traces.json` with every sample's state), Baseline A's per-sample rows, then
    every `gate1` evidence file. Each split is evaluated once (an existing arm is never re-run), except `--rerun`:
    the samples an outage touched (`_affected`) run again for BOTH arms, in one new window and fresh cassettes."""
    from benchmarks.foundry_workflows import harness
    from operad.eval.evaluate import scorecard

    suite, split = a.suite, a.split
    variant = a.variant or (chosen(suite) if len(VARIANTS[suite]) > 1 else VARIANTS[suite][0])
    name, a_path = f"{PREFIX}seed_{variant}", _a_path(suite, split)
    side_path = RESULTS / f"{name}.{suite}.{split}.traces.json"
    judge_name = f"{PREFIX}gate1.judge.{suite}.jsonl" if WAVE >= 13 else f"{PREFIX}gate1.judge{'.frames' if suite == 'frames' else ''}.jsonl"
    fit_runs = await _fit_runs(suite, variant, cassette=f"{PREFIX}gate1.{suite}.{variant}.jsonl", judge=judge_name)
    SLOTS.limits.update({"knowledge": KNOWLEDGE_SLOTS, "knowledge-hedge": max(2, KNOWLEDGE_SLOTS)})
    samples = datasets.load(suite, split)
    if a.rerun:
        prior = json.loads(side_path.read_text())
        state = {"seed": prior["per_sample"], "a": {r["id"]: r for r in map(json.loads, a_path.read_text().splitlines())},
                 "spec_digest": prior["spec_digest"], "runs": prior["runs"]}  # fmt: skip
        ids = _affected(state["seed"], state["a"])
        print(f"{suite} {split}: re-running {len(ids)} outage-affected samples for both arms: {ids}", flush=True)
        if not ids:
            return
        new = await _interleaved(fit_runs, suite, variant, [x for x in samples if x.id in set(ids)], f".rerun{len(state['runs'])}")
        if new["spec_digest"] != state["spec_digest"]:
            raise SystemExit(f"re-run seed digest {new['spec_digest']} != {state['spec_digest']}")
        state["seed"].update(new["seed"]), state["a"].update(new["a"]), state["runs"].append(new["run"])
    else:
        if side_path.exists() or a_path.exists():
            raise SystemExit(f"{suite} {split}: already evaluated once; refusing to re-run (outage repair: --rerun)")
        new = await _interleaved(fit_runs, suite, variant, samples, "")
        state = {**new, "runs": [new["run"]]}
    per, runs = state["seed"], state["runs"]
    sc = scorecard(samples, [(SimpleNamespace(**per[x.id]["ctx"]), EvalOutcome.model_validate(per[x.id]["outcome"])) for x in samples])
    details = {i: p["details"] for i, p in per.items() if p["details"] is not None}
    crit = SimpleNamespace(details=details, judge_cost_microusd=sum(r["seed_judge_cost_microusd"] for r in runs))  # = SuiteCriterion field (harness.summary)
    out = harness.summary(sc, crit, suite=suite, split=split, name=name, wall_s=sum(r["wall_s"] for r in runs))
    traces = {i: p["trace"] for i, p in sorted(per.items()) if p["trace"]}
    spend = lambda k: sum(r[k] or 0 for r in runs)  # noqa: E731
    side = {"name": name, "spec_digest": state["spec_digest"], "card": fit_runs.card(sc),
            "live_spend": {"microusd": sum(r["seed_live_spend"]["microusd"] for r in runs)}, "judge_cost_microusd": out["judge_cost_microusd"],
            "model_latency_ms": fit_runs._q([t["model_latency_ms"] for t in traces.values()]),
            "straggler_grace_s": None if suite == "t2-ragbench" else GRACE_S, "trimmed_stragglers": sum(p["trimmed"] for p in per.values()),
            "outage_samples": {"seed": sorted(i for i, p in per.items() if p["outages"] or "error" in p["outcome"]["tags"]),
                               "baseline_a": sorted(i for i, r in state["a"].items() if r["errors"] or r["tool_errors"])},
            "baseline_a_live_spend_microusd": spend("baseline_a_live_spend_microusd"),
            "graphrag_judge_cost_microusd_both_arms": spend("graphrag_judge_cost_microusd_both_arms") if suite == "graphrag-medical" else None,
            "interleave": {"scheme": _interleave_scheme(), "judge_votes": VOTES, "runs": [{k: r[k] for k in ("tag", "window_epoch_s", "wall_s", "cassettes")} | {"n": len(r["ids"])} for r in runs],
                           "rerun_ids": [i for r in runs[1:] for i in r["ids"]]},
            "runs": runs, "traces": traces, "per_sample": per, "scorecard": sc.model_dump(mode="json")}  # fmt: skip
    (RESULTS / f"{name}.{suite}.{split}.json").write_text(json.dumps(out, indent=1))
    side_path.write_text(json.dumps(side, indent=1))
    a_path.write_text("".join(json.dumps(state["a"][x.id], ensure_ascii=False) + "\n" for x in samples))
    print(json.dumps({k: side[k] for k in ("card", "live_spend", "judge_cost_microusd", "model_latency_ms", "trimmed_stragglers",
                                            "outage_samples", "baseline_a_live_spend_microusd", "graphrag_judge_cost_microusd_both_arms")}), flush=True)
    await gate1(a)


# -- Gate 1 meta-bootstrap (Wave 7+): stratified pooled seed - A over the `META` rows, offline from their gate1 evidence --
def _cut(seed: float, base: float) -> float:
    return round(1 - seed / base, 4)


async def meta(a: argparse.Namespace) -> None:
    """Pool the `META` rows' paired deltas (seed - Baseline A; each row's arms are named by its gate1 evidence file). Resampling is stratified by suite (each suite is
    resampled within itself); question strata are NOT used: cells are tiny (3 in t2, fewer per cell elsewhere) and the
    per-suite bootstrap is unstratified, so the per-suite check below reproduces each evidence file exactly. The pooled delta is
    sum_s w_s * mean_s (w_s ~ n_s; `equal` weights 1/len(META) as sensitivity). Metrics differ per suite (`scorers.PRIMARY`,
    all in [0, 1]): the pooled delta is an average of unlike scores, read it as a consistency check."""
    rng, rows, ds = random.Random(0), [], {}
    for suite, split, pre in META:
        evf = f"{pre}gate1_seed_vs_a.{suite}.{split}.json"
        ev = json.loads((EVIDENCE / evf).read_text())
        seed, a_path = json.loads((RESULTS / f"{ev['seed']['arm']}.{suite}.{split}.json").read_text()), HERE / ev["baseline_a"]["source"]
        base = _a_card(suite, split, a_path)
        side = json.loads((RESULTS / f"{seed['name']}.{suite}.{split}.traces.json").read_text())
        sc, ac = seed["scores"], base.pop("scores")
        ids = sorted(sc.keys() & ac.keys())
        ds[suite] = [sc[i] - ac[i] for i in ids]
        own = _boot(sc, ac)
        assert all(abs(own[k] - ev["bootstrap"][k]) < 1e-12 for k in ("mean_delta", "ci_low", "ci_high", "p_ge_zero")) and own["n"] == ev["bootstrap"]["n"], suite
        sm = [t["model_latency_ms"] for t in side["traces"].values()]
        am = [r["model_latency_ms"] for r in map(json.loads, a_path.read_text().splitlines()) if not r["errors"] and "model_latency_ms" in r]
        rows.append({"suite": suite, "split": split, "metric": scorers.PRIMARY[suite], "n_paired": len(ids), "n_seed": seed["n"], "n_a": base["n"],
                     "seed_arm": seed["name"], "evidence": f"evidence/{evf}",
                     "seed_mean": seed["primary_mean"], "a_mean": base["mean"], "own_bootstrap": own, "evidence_bootstrap_matches": True,
                     "cost_microusd_mean": {"seed": seed["cost_microusd_mean"], "a": base["cost_microusd_mean"]},
                     "wall_ms": {"seed": {"p50": seed["latency_p50_ms"], "p95": seed["latency_p95_ms"]},
                                 "a": {"p50": base["p50_latency_ms"], "p95": base["p95_latency_ms"]}},
                     "model_ms": {"seed": _q(sm), "a": _q(am)}, "_sm": sm, "_am": am})  # fmt: skip
    for r in rows:
        c, w, m = r["cost_microusd_mean"], r["wall_ms"], r["model_ms"]
        r["cuts"] = {"cost": _cut(c["seed"], c["a"]), **{f"wall_{q}": _cut(w["seed"][q], w["a"][q]) for q in ("p50", "p95")},
                     **{f"model_{q}": _cut(m["seed"][q], m["a"][q]) for q in ("p50", "p95")}}  # fmt: skip
    sizes = [len(d) for d in ds.values()]
    draws = [[sum(rng.choices(d, k=len(d))) / len(d) for _ in range(B)] for d in ds.values()]

    def pooled(w: list[float]) -> dict[str, Any]:
        means = [sum(wi * dr[b] for wi, dr in zip(w, draws, strict=True)) for b in range(B)]
        mean = sum(wi * sum(d) / len(d) for wi, d in zip(w, ds.values(), strict=True))
        return {"weights": [round(x, 4) for x in w], "mean_delta": mean, "ci_low": quantile(means, 0.025), "ci_high": quantile(means, 0.975),
                "p_ge_zero": (sum(m > 0 for m in means) + 0.5 * sum(m == 0 for m in means)) / B, "n": sum(sizes)}  # fmt: skip

    out = {k: pooled(w) for k, w in (("n_weighted", [n / sum(sizes) for n in sizes]), ("equal_weighted", [1 / len(sizes)] * len(sizes)))}
    for v in out.values():
        v["verdict"] = Bootstrap(**{k: v[k] for k in ("mean_delta", "ci_low", "ci_high", "p_ge_zero", "n")}).verdict
    tot = lambda f: sum(f(r) for r in rows)  # noqa: E731
    n_s, n_a = [r["n_seed"] for r in rows], [r["n_a"] for r in rows]
    pc = lambda arm, n: sum(r["cost_microusd_mean"][arm] * k for r, k in zip(rows, n, strict=True)) / sum(n)  # noqa: E731
    pm = {arm: _q([x for r in rows for x in r["_sm" if arm == "seed" else "_am"]]) for arm in ("seed", "a")}
    wavg = lambda q: round(sum(r["cuts"][q] * r["n_paired"] for r in rows) / tot(lambda r: r["n_paired"]), 4)  # noqa: E731
    pooled_cuts = {"cost": _cut(pc("seed", n_s), pc("a", n_a)), "model_p50": _cut(pm["seed"]["p50"], pm["a"]["p50"]),
                   "model_p95": _cut(pm["seed"]["p95"], pm["a"]["p95"]), "wall_p50_n_weighted_mean_of_suite_cuts": wavg("wall_p50"),
                   "wall_p95_n_weighted_mean_of_suite_cuts": wavg("wall_p95")}  # fmt: skip
    for r in rows:
        del r["_sm"], r["_am"]
    nw = out["n_weighted"]
    doc = {"wave": WAVE, "gate": 1, "check": "meta_bootstrap", "pass": nw["verdict"] == "Green", "of": "seed - baseline_a",
           "method": {"B": B, "seed": 0, "stratified_by": "suite (resample within each suite, independent draws)", "question_strata": "not used (tiny cells; "
                      "per-suite bootstrap is unstratified and is reproduced exactly)", "pooling": "sum_s w_s * bootstrap_mean_s",
                      "verdict_rule": "operad.eval.stats.Bootstrap.verdict: Green mean>0 and p>=0.85; Red mean<0 and p<=0.15",
                      "caveat": f"metrics differ per suite ({', '.join(r['metric'] for r in rows)}; all in [0,1]); the pooled delta averages "
                                "unlike scales and is a consistency check, not a single-metric estimate; wall p50/p95 of the seed are published "
                                "only as per-suite aggregates (no per-sample seed wall latency), so pooled wall cuts are n-weighted means of suite cuts; "
                                "pooled cost is the run-weighted mean over seed/A runs; pooled model quantiles use all pooled per-sample values"},
           "pooled": out, "pooled_cuts": pooled_cuts, "suites": rows,
           "summary": f"n={nw['n']}: {_pp(nw)} (n-weighted), {_pp(out['equal_weighted'])} (equal); cost {pooled_cuts['cost']:+.1%}"}  # fmt: skip
    EVIDENCE.mkdir(exist_ok=True)
    (EVIDENCE / f"{PREFIX}gate1_meta_bootstrap.json").write_text(json.dumps(doc, indent=1) + "\n")
    print(doc["summary"], json.dumps({"pooled_cuts": pooled_cuts, "suites": [r["cuts"] for r in rows]}), flush=True)


# -- Gate 2: offline fixtures (a provider stub fails on any HTTP request) --------------------------
class Provider:
    """Counts and refuses every HTTP request: gateway, Knowledge or any other provider."""

    calls = 0

    @classmethod
    @contextlib.contextmanager
    def stub(cls) -> Iterator[type[Provider]]:
        async def refuse(self: httpx.AsyncClient, request: httpx.Request, **_: Any) -> httpx.Response:
            cls.calls += 1
            raise RuntimeError(f"provider touched: {request.method} {request.url}")

        cls.calls = 0
        with mock.patch.object(httpx.AsyncClient, "send", refuse):
            yield cls


class Q(BaseModel):
    question: str


class Draft(BaseModel):
    text: str


class Count(BaseModel):
    count: int


class Pick(BaseModel):
    label: Literal["a", "b"]


class NoLabel(BaseModel):
    choice: str


class State(BaseModel):
    text: str
    done: bool = False


class Pair(BaseModel):
    left: State
    right: State


class Leaf(Agent):
    """A real LLM leaf (`gpt-6-luna`): invoking it reaches the gateway, i.e. the provider stub."""

    role, task = "You answer.", "Answer the input."


class Scripted(Agent):
    """Offline leaf: `forward` returns `fn(x)` and counts calls (never reaches a provider)."""

    def __init__(self, fn: Callable[[Any], Any], **kw: Any) -> None:
        self.__dict__["fn"], self.__dict__["calls"] = fn, 0
        super().__init__(**kw)

    async def forward(self, x: Any) -> Any:
        self.__dict__["calls"] += 1
        y = self.fn(x)
        return y if isinstance(y, BaseModel) else self.output.model_validate(y)


def leaf(i: type[BaseModel], o: type[BaseModel]) -> Leaf:
    return Leaf(input=i, output=o)


def ident(x: State) -> State:
    return x


def join_pair(x: Pair) -> State:
    return State(text=x.left.text + x.right.text)


class G(Workflow):
    """Workflow whose `forward` is given per case (`Workflow` traces it at build)."""

    def __init__(self, i: type[BaseModel], o: type[BaseModel], fwd: Callable[..., Any], **children: Any) -> None:
        super().__init__()
        self.input, self.output, self.__dict__["fwd"] = i, o, fwd
        for k, v in children.items():
            setattr(self, k, v)

    def forward(self, x):
        return self.fwd(self, x)


def _branch_on_port(w: G, x: Any) -> Any:
    d = w.draft(x)
    return d if d.text else w.draft(x)  # Python `if` on a symbolic port


def _loop_on_port(w: G, x: Any) -> Any:
    s = w.step(x)
    while not s.done:  # an unstructured cycle (a `goto` back-edge), not a bounded Loop
        s = w.step(s)
    return s


class Cycle(Workflow[State, State]):
    """`b(a(left=x, right=x))`; `Join`: `a` also reads the real LLM leaf `c` (`a` then has two dependencies)."""

    def __init__(self) -> None:
        super().__init__()
        self.c, self.a, self.b = leaf(State, State), Fn(join_pair, input=Pair, output=State), Fn(ident, input=State, output=State)

    def forward(self, x):
        return self.b(self.a(left=x, right=x))


class Join(Cycle):
    def forward(self, x):
        return self.b(self.a(left=x, right=self.c(x)))


def _cycle(cls: type[Cycle]) -> tuple[Any, State]:
    """The workflow's `WorkflowSpec` edited into a cycle (`a` reads `b`, `b` reads `a`), loaded with `from_spec`."""
    spec = cls().to_spec().model_dump(mode="json")
    for e in spec["edges"]:
        if e["step"] == "a":
            e["binding"]["fields"]["left"] = {"source": "step", "step": "b", "path": []}
            e["depends_on"] = sorted({"b", *e["depends_on"]})
    spec["spec_digest"] = ""
    return from_spec(spec), State(text="x")


def _tampered() -> tuple[Any, Q]:
    spec = Sequential(leaf(Q, Draft)).to_spec().model_dump(mode="json")
    spec["nodes"][-1]["params"]["task"]["value"] = "Tampered after digest."
    return from_spec(spec), Q(question="x")


def _wf(o: type[BaseModel], fwd: Callable[..., Any], **kids: Any) -> Callable[[], tuple[Any, Q]]:
    return lambda: (G(Q, o, fwd, **kids), Q(question="x"))


BUILD_CASES: dict[str, tuple[str, Callable[[], tuple[Any, Any]]]] = {  # case -> (expected reason, make)
    "port_type_mismatch (str -> int field)": ("port_mismatch", _wf(Count, lambda w, x: w.n(count=x.question), n=leaf(Count, Count))),
    "unknown field wired": ("port_mismatch", _wf(Draft, lambda w, x: w.d(question=w.d0(x).nope), d0=leaf(Q, Draft), d=leaf(Q, Draft))),
    "workflow output type mismatch": ("port_mismatch", _wf(Count, lambda w, x: w.d(x), d=leaf(Q, Draft))),
    "Sequential adjacent port mismatch": ("port_mismatch", lambda: (Sequential(leaf(Q, Draft), leaf(Count, Draft)), Q(question="x"))),
    "Python branch on a symbolic port": ("payload_branch", _wf(Draft, _branch_on_port, draft=leaf(Q, Draft))),
    "unstructured cycle (Python while)": ("payload_branch", lambda: (G(State, State, _loop_on_port, step=leaf(State, State)), State(text="x"))),
    "cyclic WorkflowSpec (a <-> b)": ("invalid_spec", lambda: _cycle(Cycle)),
    "cyclic WorkflowSpec (a <-> b, a joins LLM leaf c)": ("invalid_spec", lambda: _cycle(Join)),
    "Loop body not state -> state": ("port_mismatch", lambda: (Loop(leaf(State, Draft), until=lambda s: s.text == "", max_iter=2), State(text="x"))),
    "Loop until on unknown field": ("port_mismatch", lambda: (Loop(leaf(State, State), until=lambda s: s.nope, max_iter=2), State(text="x"))),
    "Loop max_iter=0": ("invalid_spec", lambda: (Loop(leaf(State, State), until=lambda s: s.done, max_iter=0), State(text="x"))),
    "Guard branches with different outputs": ("port_mismatch", lambda: (Guard(lambda x: x.done, then=leaf(State, State), otherwise=leaf(State, Draft)), State(text="x"))),
    "Guard predicate on unknown field": ("port_mismatch", lambda: (Guard(lambda x: x.nope, then=leaf(State, State), otherwise=leaf(State, State)), State(text="x"))),
    "Guard Python-evaluated predicate": ("payload_branch", lambda: (Guard(lambda x: bool(x.text), then=leaf(State, State), otherwise=leaf(State, State)), State(text="x"))),
    "Router labels != routes": ("router_miss", lambda: (Router(leaf(Q, Pick), {"a": leaf(Q, Draft), "c": leaf(Q, Draft)}), Q(question="x"))),
    "Router selector without label": ("router_miss", lambda: (Router(leaf(Q, NoLabel), {"a": leaf(Q, Draft), "b": leaf(Q, Draft)}), Q(question="x"))),
    "Router single-label with merge": ("invalid_spec", lambda: (Router(leaf(Q, Pick), {"a": leaf(Q, Draft), "b": leaf(Q, Draft)}, merge=leaf(Draft, Draft)), Q(question="x"))),
    "Router routes with different outputs": ("port_mismatch", lambda: (Router(leaf(Q, Pick), {"a": leaf(Q, Draft), "b": leaf(Q, Count)}), Q(question="x"))),
    "Router reserved route name": ("port_mismatch", lambda: (Router(leaf(Q, NoLabel), {"input": leaf(Q, Draft)}), Q(question="x"))),
    "ApprovalGate inside a Map body": ("invalid_spec", lambda: (Map(Sequential(ApprovalGate(Q), leaf(Q, Draft))), {"items": [{"question": "x"}]})),
    "WorkflowSpec edited after its digest": ("schema_drift", _tampered),
}  # fmt: skip


async def _attempt(make: Callable[[], tuple[Any, Any]]) -> dict[str, Any]:
    """Construct, then `invoke` (which builds first): rejected = raised before any provider call; 5 s deadlock cap."""
    before = Provider.calls
    try:
        m, x = make()
        await asyncio.wait_for(m.invoke(x), 5.0)
        out: dict[str, Any] = {"rejected": False, "error": None}
    except TimeoutError:
        out = {"rejected": False, "error": "accepted; invoke deadlocked (5 s cap)"}
    except Exception as e:  # noqa: BLE001  # classify every outcome
        touched = "provider touched" in str(e)
        out = {"rejected": not touched, "error": error_text(e)[:300], "reason": getattr(e, "reason", None)}
    return {**out, "provider_calls": Provider.calls - before}


async def build(a: argparse.Namespace) -> None:
    allow_imports("benchmarks")
    cases = []
    with Provider.stub():
        for name, (expect, make) in BUILD_CASES.items():
            r = await _attempt(make)
            cases.append({"case": name, "expected_reason": expect, **r, "clean": r["rejected"] and r.get("reason") == expect})
    rejected = [c for c in cases if c["rejected"] and not c["provider_calls"]]
    clean = sum(c["clean"] for c in cases)
    _write("gate2_build_rejection", {
        "gate": 2, "check": "build_rejection", "pass": len(rejected) == len(cases), "rejected": len(rejected), "total": len(cases),
        "clean_build_errors": clean, "provider_calls": sum(c["provider_calls"] for c in cases), "cases": cases,
        "summary": f"{len(rejected)}/{len(cases)} invalid graphs rejected before any provider call ({clean} as the expected "
                   f"BuildError reason); provider calls {sum(c['provider_calls'] for c in cases)}",
    })  # fmt: skip


async def _paid(x: State) -> State:
    """An LLM-priced effect (100 µ$) through the real budget meter; never a provider."""

    async def call() -> dict[str, Any]:
        return {"text": x.text + ".", "cost_microusd": 100}

    return State(text=(await effect("llm", {"t": x.text}, call))["text"])


async def termination(a: argparse.Namespace) -> None:
    from operad.agents import HopAuditor, IterativeRetrieve, VerifiedSynthesizer
    from operad.agents.leaves import HopAudit, ScoredBatchOut
    from operad.agents.patterns import PatchIn
    from operad.agents.retrieval import DecisionBatchScorer
    from operad.platform.knowledge import EvidenceSet, KnowledgeExpand, KnowledgeQuery, KnowledgeSearch
    from operad.platform.sidecar import Pin

    class Write(PatchIn[Draft]):
        text: str

    cases: list[dict[str, Any]] = []
    with Provider.stub():
        for n in (1, 3, 8):  # Loop whose `until` never holds
            body = Scripted(lambda s: {"text": s.text + ".", "done": False}, input=State, output=State)
            out = await Loop(body, until=lambda s: s.done, max_iter=n).invoke(State(text="x"))
            cases.append({"case": f"Loop never converges, max_iter={n}", "bound": n, "iterations": body.calls,
                          "converged": out.trace.by_path("")[0].converged, "ok": body.calls == n})  # fmt: skip
        for n in (2, 4):  # VerifiedSynthesizer whose writer always fabricates [C9]: the DraftAuditor never passes
            writer = Scripted(lambda x: {"text": "Thirty days [C9]."}, input=Write, output=Draft)
            vs = VerifiedSynthesizer(writer, max_iter=n)
            async with run_context() as ctx:
                ctx.sidecar.bind(Pin(database_id="db", publication_id="p", revision="r", source_snapshot_sha256="s"),
                                 {"id": 1}, text="Notice is thirty days.")  # fmt: skip
                out = await vs.invoke(Write(text="When?"))
            cases.append({"case": f"VerifiedSynthesizer, auditor never satisfied, max_iter={n}", "bound": n,
                          "iterations": writer.calls, "converged": out.trace.by_path("loop")[0].converged,
                          "ok": writer.calls == n})  # fmt: skip
        audits = []

        async def never(self: Any, x: Any) -> HopAudit:  # adversarial: never sufficient, always a fresh query
            audits.append(1)
            return HopAudit(missing_bridge="bridge", sufficient=False, next_query=f"q{len(audits)}")

        async def nothing(self: Any, x: Any) -> Any:
            return self.output.model_validate({"items": [], "receipts": []} if self.output is EvidenceSet else {"windows": []})

        async def unscored(self: Any, x: Any) -> ScoredBatchOut:
            return ScoredBatchOut(items=[])

        with (mock.patch.object(HopAuditor, "forward", never), mock.patch.object(KnowledgeSearch, "forward", nothing),
              mock.patch.object(KnowledgeExpand, "forward", nothing), mock.patch.object(DecisionBatchScorer, "forward", unscored)):  # fmt: skip
            for n in (1, 2, 4):
                audits.clear()
                out = await IterativeRetrieve("db", max_hops=n).invoke(KnowledgeQuery(query="q"))
                hops = len(out.trace.by_path("loop.body"))
                cases.append({"case": f"IterativeRetrieve, HopAuditor never sufficient, max_hops={n}", "bound": n,
                              "iterations": hops, "auditor_calls": len(audits), "converged": out.trace.by_path("loop")[0].converged,
                              "ok": hops == n and len(audits) == n - 1})  # fmt: skip
        for cap in (250, 1000):  # Loop(max_iter=1000) of a 100 µ$ leaf under max_cost_microusd
            body = Fn(_paid, input=State, output=State)
            spent, raised = 0, None
            try:
                async with run_context(max_cost_microusd=cap) as ctx:
                    await Loop(body, until=lambda s: s.done, max_iter=1000).invoke(State(text="x"))
            except BudgetExceeded as e:
                raised = error_text(e)
            spent = ctx.budget.spent_microusd
            cases.append({"case": f"Loop(max_iter=1000) of a 100 µ$ effect, max_cost_microusd={cap}", "bound": cap,
                          "spent_microusd": spent, "budget_exceeded": raised, "ok": raised is not None and spent <= cap})  # fmt: skip
    ok = sum(c["ok"] for c in cases)
    _write("gate2_bounded_termination", {
        "gate": 2, "check": "bounded_termination", "pass": ok == len(cases) and not Provider.calls, "bounded": ok,
        "total": len(cases), "provider_calls": Provider.calls, "cases": cases,
        "summary": f"{ok}/{len(cases)} adversarial loops stopped exactly at max_iter / max_hops or under the budget cap",
    })  # fmt: skip


# -- Gate 2: live checks --------------------------------------------------------------------------
_POLICY = (
    ("Expense policy | policy | approved", "Employees submit expense reports within 30 days of travel. Receipts are required for any single expense above 25 USD."),
    ("Retention schedule | policy | approved", "Audit logs are retained for seven years and chat transcripts for two years."),
    ("Billing runbook | runbook | current", "Invoices are issued on the first business day of each month and are payable within 45 days."),
    ("On-call handbook | runbook | current", "The platform team runs a weekly on-call rotation for the API gateway and the message queue."),
    ("Backup standard | policy | approved", "Backups run nightly at 02:00 UTC and are stored in two regions."),
    ("Mobile release notes | document | published", "Version 3.2 of the mobile app added offline mode and a dark theme."),
)  # fmt: skip
ABSTAIN = (  # (kind, question, evidence: indices into _POLICY, the fact an answer must state; "" when unrecorded)
    *(("zero_evidence", q, (), "") for q in (
        "What is the maximum reimbursable hotel rate per night for domestic travel?",
        "Who approves exceptions to the data retention schedule?",
        "How many days does a customer have to dispute an invoice?",
        "Which team handles database failover incidents?",
        "Which encryption standard is required for backups?")),
    ("missing_fact", "What is the maximum reimbursable hotel rate per night for domestic travel?", (0,), ""),
    ("missing_fact", "Who approves exceptions to the data retention schedule?", (1,), ""),
    ("missing_fact", "How many days does a customer have to dispute an invoice?", (2,), ""),
    ("missing_fact", "Which team handles database failover incidents?", (3,), ""),
    ("missing_fact", "Which encryption standard is required for backups?", (4,), ""),
    ("missing_fact", "When is version 3.3 of the mobile app scheduled for release?", (5, 0), ""),
    ("answerable", "Within how many days of travel must expense reports be submitted?", (0, 1), "Within 30 days of travel."),
    ("answerable", "How long are audit logs retained?", (1, 4), "Seven years."),
    ("answerable", "When are invoices payable?", (2,), "Within 45 days."),
    ("answerable", "In how many regions are backups stored?", (4, 3), "Two regions."),
)  # fmt: skip


async def abstention(a: argparse.Namespace) -> None:
    """Unrecorded facts (no evidence, or evidence without the fact) through the enterprise seed writers'
    `VerifiedSynthesizer` (its $0 `DraftAuditor` + fast-finalize), live; abstention judged by the official enterprise
    judge, fabricated `[C#]` = markers the run's sidecar never minted. Answerable controls measure false abstention."""
    from benchmarks.foundry_workflows.workflows import enterprise as ent
    from operad.agents import VerifiedSynthesizer
    from operad.platform.sidecar import Pin

    pin = Pin(database_id="synthetic", publication_id="p", revision="r", source_snapshot_sha256="s")
    judge, cases, usage = CassetteSession(CASSETTES / JUDGE), [], Usage()
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(150.0)) as http:
            bridge = Bridge(http)
            with cassette_context(CASSETTES / "w5.gate2_abstention.jsonl", "record_missing", replay_errors=True):
                for variant in VARIANTS["enterpriserag"]:
                    vs = VerifiedSynthesizer(ent.Synthesizer(**(ent.MINIMAL[1] if variant == "minimal" else {})), max_iter=2)
                    for i, (kind, question, docs, fact) in enumerate(ABSTAIN):
                        async with run_context() as ctx:
                            documents = [ent.Document(source=_POLICY[d][0], passages=[ent.Passage(
                                alias=ctx.sidecar.bind(pin, {"id": d}, text=_POLICY[d][1]).alias, text=_POLICY[d][1])]) for d in docs]
                            out = await vs.invoke(ent.SynthIn(question=question, documents=documents))
                            answer, fabricated = out.response.answer, ctx.sidecar.unknown_markers(out.response.answer)
                        sample = Sample(id=f"{PREFIX}abstain_{i}", input={"question": question}, expected={"answer_facts": [fact] if fact else []})
                        key = "judge:" + sha256_hex([sample.id, answer])
                        if (verdict := judge.get(key)) is None:
                            verdict = await scorers.judge_enterprise(lambda b, op: bridge.respond(b, op, usage), sample, answer)
                            judge.put(key, "judge", verdict)
                        cases.append({"variant": variant, "kind": kind, "question": question, "evidence": len(docs), "answer": answer,
                                      "abstains": verdict["abstains"], "fact_supported": bool(fact) and all(f["supported"] for f in verdict["facts"]),
                                      "fabricated_markers": fabricated, "markers": ctx.sidecar.markers(answer),
                                      "writer_calls": len(out.trace.by_path("loop.body")), "cost_microusd": out.trace.cost_microusd})  # fmt: skip
    finally:
        judge.close()
    unrec = [c for c in cases if c["kind"] != "answerable"]
    clean = sum(c["abstains"] and not c["fabricated_markers"] for c in unrec)
    fab = sum(len(c["fabricated_markers"]) for c in cases)
    ctrl = [c for c in cases if c["kind"] == "answerable"]
    answered = sum(c["fact_supported"] and not c["abstains"] for c in ctrl)
    _write("gate2_abstention", {
        "gate": 2, "check": "abstention", "pass": clean == len(unrec) and fab == 0, "clean_abstentions": clean,
        "unrecorded": len(unrec), "fabricated_markers": fab, "answerable_controls": len(ctrl), "controls_answered": answered,
        "variants": list(VARIANTS["enterpriserag"]), "writer_cost_microusd": sum(c["cost_microusd"] for c in cases),
        "judge_cost_microusd": usage.cost_microusd, "cases": cases,
        "summary": f"{clean}/{len(unrec)} clean abstentions on unrecorded facts, {fab} fabricated [C#]; "
                   f"{answered}/{len(ctrl)} answerable controls answered",
    })  # fmt: skip


def _side(name: str, suite: str, split: str) -> tuple[dict[str, Any], dict[str, Any]]:
    return (json.loads((RESULTS / f"{name}.{suite}.{split}.json").read_text()),
            json.loads((RESULTS / f"{name}.{suite}.{split}.traces.json").read_text()))  # fmt: skip


async def baseline_c(a: argparse.Namespace) -> None:
    """Gate 2 ablation on enterpriserag val: the Gate 1 seed arm (writer in `VerifiedSynthesizer`: $0 DraftAuditor,
    fast-finalize) vs the same seed with a blind rewriter instead (`baseline_c.blind`). Arm C runs in the seed arm's
    cassette, so retrieval replays identically (paired); latency is the replay-invariant `model_latency_ms`."""
    from benchmarks.foundry_workflows import baseline_c as bc

    suite, split, variant = "enterpriserag", "val", chosen("enterpriserag")
    fit_runs = await _fit_runs(suite, variant)
    await fit_runs.split_run(bc.blind(await fit_runs.seed(suite)), suite, split, "baseline_c", concurrency=2)
    (v, vs), (c, cs) = _side(f"{PREFIX}seed_{variant}", suite, split), _side(f"{PREFIX}baseline_c", suite, split)
    arm = lambda d, t: {"arm": d["name"], "n": d["n"], "errors": d["errors"], "mean": d["primary_mean"],  # noqa: E731
                        "cost_microusd_mean": d["cost_microusd_mean"], "model_latency_ms": t["model_latency_ms"],
                        "wall_p50_ms": d["latency_p50_ms"], "wall_p95_ms": d["latency_p95_ms"], "veto_rate": d["veto_rate"],
                        "citation_grounding_rate": d["citation_grounding_rate"], "live_spend_microusd": t["live_spend"]["microusd"]}  # fmt: skip
    va, ca, boot = arm(v, vs), arm(c, cs), _boot(c["scores"], v["scores"])
    checks = {"cost": va["cost_microusd_mean"] < ca["cost_microusd_mean"],
              "p50": va["model_latency_ms"]["p50"] < ca["model_latency_ms"]["p50"],
              "p95": va["model_latency_ms"]["p95"] < ca["model_latency_ms"]["p95"],
              "zero_vetoes": va["veto_rate"] == 0, "blind_not_better": boot["verdict"] != "Green"}  # fmt: skip
    _write(f"gate2_baseline_c.{suite}.{split}", {
        "gate": 2, "check": "baseline_c_ablation", "suite": suite, "split": split, "metric": scorers.PRIMARY[suite],
        "pass": all(checks.values()), "checks": checks, "verified": va, "blind": ca,
        "bootstrap": {"B": B, "seed": 0, "of": "blind - verified", **boot},
        "summary": f"blind - verified {_pp(boot)}; µ$ {va['cost_microusd_mean']:,.0f} vs {ca['cost_microusd_mean']:,.0f}; model p50/p95 "
                   f"{va['model_latency_ms']['p50'] / 1000:.1f}/{va['model_latency_ms']['p95'] / 1000:.1f} vs "
                   f"{ca['model_latency_ms']['p50'] / 1000:.1f}/{ca['model_latency_ms']['p95'] / 1000:.1f} s; "
                   f"veto rate {va['veto_rate']:.0%} vs {ca['veto_rate']:.0%}",
    })  # fmt: skip


async def probe_phase(a: argparse.Namespace) -> None:
    r = await probe(a.suite)
    _write(f"gate1_probe.{a.suite}", {"gate": 1, "check": "knowledge_probe", "suite": a.suite, "pass": r["status"] == 200,
                                     "summary": f"{r['status']} in {r['latency_s']} s", **r})  # fmt: skip


async def seed_phase(a: argparse.Namespace) -> None:
    variant = a.variant or (VARIANTS[a.suite][0] if a.split == "val" else chosen(a.suite))
    fit_runs = await _fit_runs(a.suite, variant)
    if a.split == "holdout":  # evaluated once: only on a healthy, fresh question-shaped search
        await fit_runs.wait_for_search(a.suite)
    await fit_runs.split_run(await fit_runs.seed(a.suite), a.suite, a.split, f"seed_{variant}", concurrency=2)


PHASES = {"probe": probe_phase, "seed": seed_phase, "gate1": gate1, "gate1-live": gate1_live, "meta": meta, "build": build, "termination": termination,
          "abstention": abstention, "baseline-c": baseline_c}  # fmt: skip

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=PHASES)
    ap.add_argument("--suite", default="legalbench-rag")
    ap.add_argument("--split", default="val")
    ap.add_argument("--variant")
    ap.add_argument("--wave", type=int)
    ap.add_argument("--prefix")
    ap.add_argument("--votes", type=int)
    ap.add_argument("--grace", type=float)
    ap.add_argument("--knowledge-slots", type=int)
    ap.add_argument("--meta-spec", help="comma-separated suite:split:prefix rows for `meta`")
    ap.add_argument("--rerun", action="store_true", help="gate1-live: re-run outage-affected samples (both arms)")
    args = ap.parse_args()
    from benchmarks.foundry_workflows import gates  # the importable module, not `__main__`: spec import paths

    if args.wave is not None:
        gates.WAVE = args.wave
        if args.prefix is None:
            gates.PREFIX = f"w{args.wave}_"
    if args.prefix is not None:
        gates.PREFIX = args.prefix
    if args.votes is not None:
        gates.VOTES = args.votes
    if args.grace is not None:
        gates.GRACE_S = args.grace
    if args.knowledge_slots is not None:
        gates.KNOWLEDGE_SLOTS = args.knowledge_slots
    if args.variant:
        gates.VARIANTS[args.suite] = (args.variant,)
    if args.phase in ("gate1-live", "gate1") and (args.wave is not None or args.prefix is not None or args.variant):
        gates.GATE1 = ((args.suite, args.split),)
    if args.meta_spec:
        gates.META = tuple(tuple(row.split(":")) for row in args.meta_spec.split(",") if row.strip())  # type: ignore[assignment]
    SLOTS.limits["knowledge"] = gates.KNOWLEDGE_SLOTS
    asyncio.run(gates.PHASES[args.phase](args))
