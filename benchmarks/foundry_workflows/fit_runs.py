"""Live Gate 4 (`fit(mode="quality")`) and Gate 5 (`fit(mode="pareto")`) proving runs on one suite.

    uv run --no-sync python -m benchmarks.foundry_workflows.fit_runs --suite t2-ragbench probe
    ... quality | holdout-quality | pareto | holdout-pareto | replay --name holdout_fit_quality

Protocol: `fit` learns from `train` only and gates on `val`; each final candidate runs `holdout` once
(`holdout-*` refuses to re-run an existing holdout result). Phases hand state over through
`results/fit_quality.<suite>.json` and `results/pareto_fit.<suite>.json` (final param values + spec digest).

Everything runs in the suite's own cassette (`SUITES[...]["cassette"]`; `record_missing` with `replay_errors=True`,
so a recorded error replays and is never overwritten, and `replay` for the parity check; workflows are built
inside it too, so live catalog lookups replay), with Knowledge search capped at `--search-concurrency` lanes.
Replayed effects keep their recorded cost but take ~0 ms, so wall-clock latency is only comparable between runs
that replay the same effects; every holdout/val run here also reports `model_latency_ms`: per sample, the sum of
the recorded gateway `latency_ms` of its LLM/decision effects (serial, replay-invariant). `live_spend` sums the
cost of newly recorded effects.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import math
import inspect
import os
import time
from collections import Counter
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel

from benchmarks.foundry_workflows import datasets, harness
from benchmarks.foundry_workflows.bridge import HEADERS, KNOWLEDGE
from operad import Configuration
from operad.core.config import resolve_model
from operad.eval.evaluate import Scorecard, evaluate
from operad.eval.stats import paired_bootstrap, quantile
from operad.optim.blamer import Blamer, BlamerAgent
from operad.optim.rewrite import LeakageGuard, RewriteAgent, _violations
from operad.runtime.slots import SLOTS
from operad.train import fit
from operad.train.repair import grounding_vetoes
from operad.utils.cassette import cassette_context, current_cassette
from operad.utils.hashing import sha256_hex

# module, workflow factory (class or async fn), optional async scorer prep, Knowledge database, cassette file
SUITES = {
    "t2-ragbench": {"module": "benchmarks.foundry_workflows.workflows.t2", "factory": "T2FinancialWorkflow",
                    "db": "t2-ragbench", "cassette": "t2-ragbench.jsonl"},
    "enterpriserag": {"module": "benchmarks.foundry_workflows.workflows.enterprise", "factory": "make",
                      "prep": "load_doc_ids", "db": "enterpriserag", "cassette": "fit.enterpriserag.jsonl"},
    "frames": {"module": "benchmarks.foundry_workflows.workflows.frames", "factory": "FramesWorkflow",
               "db": "frames", "cassette": "frames.jsonl"},
    "graphrag-medical": {"module": "benchmarks.foundry_workflows.workflows.graphrag_medical",
                         "factory": "GraphRAGMedicalWorkflow", "db": "graphrag-medical", "cassette": "w5.graphrag-medical.jsonl"},
}  # fmt: skip
TRAINABLE = ("*.task", "*.rules", "*.examples", "*.axes", "*.criteria", "*.top_k")
PARETO_TRAINABLE = ("*.config", "*.examples", "*.top_k", "*.confidence_threshold")  # pareto moves only trainable params
HELPER = Configuration(model="gpt-6.1-terra", reasoning_effort="medium")  # blamer + rewriter
TEACHER = {"model": "gpt-6.1-terra", "reasoning_effort": "low"}  # the real frontier tier, priced live at 189 µ$/call
PRICED = ("llm", "decision")
RESULTS = harness.RESULTS
VOLATILE = {"name", "wall_s", "latency_p50_ms", "latency_p95_ms"}  # wall-time fields: differ under replay
PREFIX, CASSETTE = "", None  # `--prefix` on every result name; `--cassette` overrides the suite's cassette file
VAL, VARIANT, JUDGE, VOTES, HOLDOUT = "val", None, "judge.jsonl", 1, "holdout"  # `--val`, `--variant`, `--judge-cassette`, `--judge-votes`, `--holdout`
GRACE = None  # `--grace`: the seed's `straggler_grace_s` (enterpriserag, frames; tombstones replay as trims)
HASHSEED = os.environ.get("PYTHONHASHSEED", "random")


# -- workflows ----------------------------------------------------------------------------------
def _module(suite: str) -> Any:
    return importlib.import_module(SUITES[suite]["module"])  # never `__main__`: tool cassette keys use `__module__`


async def prep(suite: str, mode: str = "record_missing") -> None:
    """The suite's scorer prep (e.g. enterprise doc-id map), inside its cassette."""
    if name := SUITES[suite].get("prep"):
        with cassette_context(_cassette(suite), mode, replay_errors=True):
            await getattr(_module(suite), name)()


async def seed(suite: str) -> Any:
    """Fresh seed workflow, built inside the suite cassette (call with no cassette context open)."""
    with cassette_context(_cassette(suite), "record_missing", replay_errors=True):
        kw = {**({"variant": VARIANT} if VARIANT else {}), **({"straggler_grace_s": GRACE} if GRACE is not None else {})}
        wf = getattr(_module(suite), SUITES[suite]["factory"])(**kw)
        return await wf if inspect.isawaitable(wf) else wf


async def teacher(suite: str) -> Any:
    """The seed with every LLM leaf on `TEACHER`; `s1-decision` leaves stay."""
    wf = await seed(suite)
    for _, q in wf.named_parameters():
        if q.kind == "config" and resolve_model(q.read().model) != "s1-decision":
            q.write(q.read().model_copy(update=TEACHER))
    return wf


def _json(v: Any) -> Any:
    if isinstance(v, BaseModel):
        return v.model_dump(mode="json")
    if isinstance(v, list | tuple):
        return [_json(x) for x in v]
    if isinstance(v, dict):
        return {k: _json(x) for k, x in v.items()}
    return v


def with_values(wf: Any, values: dict[str, Any], digest: str | None = None) -> Any:
    params = dict(wf.named_parameters())
    for p, v in values.items():
        params[p].write(Configuration.model_validate(v) if params[p].kind == "config" else v)
    if digest is not None and wf._digest() != digest:
        raise SystemExit(f"reloaded workflow digest {wf._digest()} != recorded {digest}")
    return wf


def leak_check(wf: Any, train: list) -> dict[str, list[str]]:
    """`apply_rewrite`'s own check (LeakageGuard over string leaves, train-only example ids, constraints)."""
    guard = LeakageGuard.from_samples(train)
    return {p: _violations(q, q.read(), guard) for p, q in wf.named_parameters() if q.kind in ("text", "rules", "criteria", "examples")}


def criterion(suite: str, to_record: Any) -> Any:
    """`harness.criterion` with `--judge-cassette` and `--judge-votes`."""
    return harness.criterion(suite, to_record, judge_cassette=JUDGE, judge_votes=VOTES)


# -- measurement --------------------------------------------------------------------------------
def _cassette(suite: str) -> Path:
    return harness.CASSETTES / (CASSETTE or SUITES[suite]["cassette"])


def _lines(path: Path) -> int:
    return sum(1 for _ in path.open()) if path.exists() else 0


def live_spend(suite: str, start: int) -> dict[str, Any]:
    rows = [json.loads(line) for line in _cassette(suite).read_text().splitlines()[start:] if line.strip()]
    return {"microusd": sum(int(r["response"].get("cost_microusd") or 0) for r in rows if r["kind"] in PRICED),
            "new_effects": dict(Counter(r["kind"] for r in rows)),
            "search_lexical_fallbacks": sum("fallback_mode" in r["response"] for r in rows if r["kind"] == "knowledge_query")}


def tap(to_record: Any, sink: dict[str, Any]) -> Any:
    """`to_record` that also logs each trace's digests and its recorded model latency."""

    def record(ctx: Any) -> dict[str, Any]:
        cs = current_cassette()
        lat = sum(float(r.get("latency_ms") or 0) for f in ctx.trace.frames for k in f.effect_keys
                  if cs is not None and (r := cs.get(k)) is not None)  # fmt: skip
        sink[ctx.sample_id] = {"spec_digest": ctx.trace.spec_digest, "model_latency_ms": round(lat, 1),
                               "hash_content": None if ctx.predicted is None else sha256_hex(ctx.predicted.model_dump(mode="json"))}  # fmt: skip
        return to_record(ctx)

    return record


def _q(xs: list[float]) -> dict[str, float]:
    return {"p50": round(quantile(xs, 0.5)), "p95": round(quantile(xs, 0.95))} if xs else {}


def _ms(x: float) -> int | None:
    return None if math.isnan(x) else round(x)


def card(sc: Scorecard) -> dict[str, Any]:
    return {"n": sc.n, "mean": round(sc.mean, 4), "per_stratum": {k: round(v, 4) for k, v in sorted(sc.per_stratum.items())},
            "cost_microusd_mean": round(sc.cost_microusd_mean, 1), "latency_p50_ms": _ms(sc.latency_p50_ms),
            "latency_p95_ms": _ms(sc.latency_p95_ms), "grounding_vetoes": grounding_vetoes(sc),
            "errors": sum("error" in o.tags for o in sc.outcomes.values())}  # fmt: skip


def boot(a: dict[str, float], b: dict[str, float]) -> dict[str, Any]:
    return paired_bootstrap(a, b, B=2000, seed=0).model_dump()


async def split_run(wf: Any, suite: str, split: str, name: str, *, baseline: Scorecard | None = None,
                    concurrency: int = 2, mode: str = "record_missing") -> tuple[Scorecard, dict[str, Any]]:  # fmt: skip
    """`harness.run`'s evaluation and `results/<name>.<suite>.<split>.json` summary, but in the suite's own cassette,
    plus a `.traces.json` sidecar (digests, model latency, live spend, scorecard)."""
    name = PREFIX + name
    if split.startswith("holdout") and mode != "replay" and (RESULTS / f"{name}.{suite}.{split}.json").exists():
        raise SystemExit(f"{name}: holdout already evaluated once; refusing to re-run")
    sink: dict[str, Any] = {}
    start, samples = _lines(_cassette(suite)), datasets.load(suite, split)
    await wf.abuild()
    async with criterion(suite, tap(_module(suite).to_record, sink)) as crit:
        with cassette_context(_cassette(suite), mode, replay_errors=True):
            t0 = time.monotonic()
            sc = await evaluate(wf, samples, crit, concurrency=concurrency, baseline=baseline)
        out = harness.summary(sc, crit.criteria[0], suite=suite, split=split, name=name, wall_s=time.monotonic() - t0)
    (RESULTS / f"{name}.{suite}.{split}.json").write_text(json.dumps(out, indent=1))
    side = {"name": name, "pythonhashseed": HASHSEED, "spec_digest": wf._digest(), "card": card(sc), "live_spend": live_spend(suite, start),
            "judge_cost_microusd": out["judge_cost_microusd"],
            "model_latency_ms": _q([t["model_latency_ms"] for t in sink.values()]),
            "traces": dict(sorted(sink.items())), "scorecard": sc.model_dump(mode="json")}  # fmt: skip
    (RESULTS / f"{name}.{suite}.{split}.traces.json").write_text(json.dumps(side, indent=1))
    print(json.dumps({"run": name, **side["card"], "model_latency_ms": side["model_latency_ms"],
                      "live_spend": side["live_spend"], "judge_cost_microusd": out["judge_cost_microusd"]}), flush=True)  # fmt: skip
    return sc, side


def _logger(events: list[dict[str, Any]]) -> Any:
    def on_event(e: dict[str, Any]) -> None:
        events.append(_json(e))
        print(json.dumps({"t": round(time.time()), **events[-1]})[:400], flush=True)

    return on_event


def _counts(events: list[dict[str, Any]]) -> dict[str, Any]:
    return dict(Counter(f"{e['type']}:{e.get('stage', '')}".rstrip(":") for e in events))


def _write(name: str, obj: dict[str, Any]) -> None:
    (RESULTS / (PREFIX + name)).write_text(json.dumps(_json(obj), indent=1))


def _read(name: str) -> dict[str, Any]:
    return json.loads((RESULTS / (PREFIX + name)).read_text())


# -- Knowledge search probe ---------------------------------------------------------------------
PROBES = ("Which policy sets the approval owner and the review cadence for {n} vendor contracts?",
          "How did the reported operating income change between fiscal {y} and the prior year?",
          "Who was the head of state of the country that hosted the {y} international exhibition?")  # fmt: skip


async def wait_for_search(suite: str, *, tries: int = 11, delay_s: float = 240.0) -> None:
    """One hybrid search with a fresh question-shaped query (no bridge cache hit: short or repeated queries hide
    outages); proceed only on 200, else retry every `delay_s` (<= ~45 min)."""
    for i in range(tries):
        ns, t0 = time.time_ns(), time.monotonic()
        q = PROBES[(ns // 1000) % len(PROBES)].format(n=ns % 997, y=1900 + ns % 120) + f" (ref {ns % 10**7})"
        try:
            async with httpx.AsyncClient(timeout=30.0) as http:
                body = {"database_id": SUITES[suite]["db"], "query": q, "mode": "hybrid", "limit": 4}
                status = (await http.post(f"{KNOWLEDGE}/knowledge/search", json=body, headers=HEADERS)).status_code
        except httpx.HTTPError as e:
            status = f"{type(e).__name__}"
        print(json.dumps({"probe": i, "status": status, "latency_s": round(time.monotonic() - t0, 1), "query": q,
                          "t": round(time.time())}), flush=True)  # fmt: skip
        if status == 200:
            return
        if i < tries - 1:
            await asyncio.sleep(delay_s)
    raise SystemExit("Knowledge search not healthy after ~45 min of probes")


# -- phases -------------------------------------------------------------------------------------
async def quality(suite: str, a: argparse.Namespace) -> None:
    train, val, start = datasets.load(suite, "train"), datasets.load(suite, VAL), _lines(_cassette(suite))
    await prep(suite)
    seed_sc, _ = await split_run(await seed(suite), suite, VAL, "fit_seed", concurrency=2)  # fit replays it at $0
    wf = (await seed(suite)).mark_trainable(*(a.trainable.split(",") if a.trainable else TRAINABLE))
    events: list[dict[str, Any]] = []
    async with criterion(suite, _module(suite).to_record) as crit:
        rep = await fit(wf, train, val, crit, mode="quality", steps=a.steps, blamer=Blamer(llm=BlamerAgent(config=HELPER)),
                        rewriter=RewriteAgent(config=HELPER), minibatch=8, seed=0, max_cost_microusd=a.budget,
                        cassette_path=_cassette(suite), on_event=_logger(events), concurrency=a.fit_concurrency, pass_threshold=a.pass_threshold,
                        **({} if a.train_canary is None else {"train_canary": a.train_canary}))  # fmt: skip
        fit_judge = crit.criteria[0].judge_cost_microusd
    best = {d.path: d.new for d in rep.diffs}  # {} when nothing was promoted or the fit abstained
    best_sc, _ = await split_run(wf, suite, VAL, "fit_quality_best", baseline=seed_sc, concurrency=8)  # full val, replayed
    has_a = VAL == "val" and (harness.HERE / f"baselines/day0_monolithic.{suite}.val.jsonl").exists()  # `val` only
    a_scores = harness.baseline_a_scores(suite) if has_a else {}
    _write(f"fit_quality.{suite}.json", {
        "suite": suite, "mode": "quality", "steps": a.steps, "minibatch": 8, "max_cost_microusd": a.budget,
        "helper_config": HELPER, "pass_threshold": a.pass_threshold, "trainable": [p for p, q in wf.named_parameters() if q.requires_grad],
        "val_split": VAL, "variant": VARIANT, "judge_votes": VOTES, "train_canary": a.train_canary,
        "val": {"seed": card(seed_sc), "fit": card(best_sc), "fit_vs_seed": boot(best_sc.scores, seed_sc.scores),
                **({"baseline_a_mean": round(sum(a_scores.values()) / len(a_scores), 4), "fit_vs_a": boot(best_sc.scores, a_scores),
                    "seed_vs_a": boot(seed_sc.scores, a_scores)} if a_scores else {})},
        "val_history": rep.val_history, "event_counts": _counts(events),
        "canary_rejections": sum(e["type"] == "rejected" and e.get("stage") == "canary" for e in events),
        "train_canary_rejections": sum(e.get("reason") == "train_canary" for e in events),
        "diffs": [{"path": d.path, "old": d.old, "new": d.new} for d in rep.diffs], "final_values": best,
        "bootstrapped_examples_count": rep.bootstrapped_examples_count, "data_gaps": rep.data_gaps, "val_verdict": rep.val_verdict,
        "abstained": rep.abstained, "abstain_reason": rep.abstain_reason,
        "fit_spent_microusd": rep.spent_microusd, "live_spend": live_spend(suite, start),
        "fit_judge_cost_microusd": fit_judge, "leak_check": (lc := leak_check(wf, train)), "spec_digest": wf._digest(),
        "leak_check_edited": {d.path: lc[d.path] for d in rep.diffs if d.path in lc},
        "archive": [{"paths": sorted(c.assignment), **card(c.scorecard)} for c in rep.pareto_front], "events": events,
    })  # fmt: skip


async def holdout_quality(suite: str, a: argparse.Namespace) -> None:
    st, holdout = _read(f"fit_quality.{suite}.json"), datasets.load(suite, HOLDOUT)
    if not st["diffs"] or st["val_verdict"] != "Green":  # a locked holdout is spent only on a val-Green fit
        raise SystemExit(f"{suite}: fit is not val-Green ({st['val_verdict']}, abstained={st['abstained']}); holdout stays locked")
    if not a.skip_probe:
        await wait_for_search(suite)
    await prep(suite)
    seed_h, s_side = await split_run(await seed(suite), suite, HOLDOUT, "holdout_seed", concurrency=2)
    best = with_values(await seed(suite), st["final_values"], st["spec_digest"])
    fit_h, f_side = await split_run(best, suite, HOLDOUT, "holdout_fit_quality", baseline=seed_h, concurrency=a.concurrency)
    _write(f"holdout_gate4.{suite}.json", {
        "suite": suite, "n": len(holdout), "seed": s_side["card"], "fit_quality": f_side["card"],
        "fit_vs_seed": boot(fit_h.scores, seed_h.scores), "live_spend": {"seed": s_side["live_spend"], "fit": f_side["live_spend"]},
        "judge_cost_microusd": {"seed": s_side["judge_cost_microusd"], "fit": f_side["judge_cost_microusd"]},
        "model_latency_ms": {"seed": s_side["model_latency_ms"], "fit": f_side["model_latency_ms"]},
    })  # fmt: skip


async def pareto(suite: str, a: argparse.Namespace) -> None:
    await wait_for_search(suite)  # the `top_k` downshift searches anew
    train, val, start = datasets.load(suite, "train"), datasets.load(suite, VAL), _lines(_cassette(suite))
    await prep(suite)
    t_sc, t_side = await split_run(await teacher(suite), suite, VAL, "pareto_teacher", concurrency=8)
    wf, events = (await teacher(suite)).mark_trainable(*PARETO_TRAINABLE), []
    for _, q in wf.named_parameters():  # s1-decision configs have no lower tier; their effort knob is a no-op
        if q.kind == "config" and resolve_model(q.read().model) == "s1-decision":
            q.requires_grad = False
    blamer = Blamer(llm=BlamerAgent(config=HELPER)) if a.pareto_blamer == "llm" else Blamer()  # heuristic: $0 blame counts
    async with criterion(suite, _module(suite).to_record) as crit:
        rep = await fit(wf, train, val, crit, mode="pareto", steps=a.steps, blamer=blamer, seed=0, max_cost_microusd=a.budget,
                        parity=a.parity, cassette_path=_cassette(suite), on_event=_logger(events), concurrency=a.fit_concurrency)  # fmt: skip
        fit_judge = crit.criteria[0].judge_cost_microusd
    front = []
    for i, c in enumerate(rep.pareto_front):  # $0 replay: replay-invariant model latency of each front member
        _, side = await split_run(with_values(await teacher(suite), _json(c.assignment)), suite, VAL, f"pareto_front{i}",
                                  concurrency=8, mode="replay")  # fmt: skip
        front.append({"values": c.assignment, **card(c.scorecard), "model_latency_ms": side["model_latency_ms"],
                      "replay_mean": side["card"]["mean"], "delta_vs_teacher": round(c.scorecard.mean - t_sc.mean, 4)})  # fmt: skip
    fit_values = {d.path: d.new for d in rep.diffs}
    if a.choose == "fit":  # fit's own gate: the candidate `fit` ends on
        chosen_values = fit_values
    else:  # cheapest front member within -1.0 pp of the teacher on val
        ok = [f for f in front if f["mean"] >= t_sc.mean - 0.010]
        chosen_values = min(ok, key=lambda f: f["cost_microusd_mean"])["values"] if ok else {}
    c_sc, c_side = await split_run(with_values(await teacher(suite), _json(chosen_values)), suite, VAL, "pareto_chosen",
                                   baseline=t_sc, concurrency=8, mode="replay")  # fmt: skip
    chosen = {"values": chosen_values, **c_side["card"], "model_latency_ms": c_side["model_latency_ms"],
              "delta_vs_teacher": round(c_sc.mean - t_sc.mean, 4)}  # fmt: skip
    _write(f"pareto_fit.{suite}.json", {
        "suite": suite, "mode": "pareto", "val_split": VAL, "steps": a.steps, "max_cost_microusd": a.budget, "teacher_model": TEACHER,
        "parity": a.parity, "blamer": a.pareto_blamer, "trainable": [p for p, q in wf.named_parameters() if q.requires_grad],
        "teacher_val": {**t_side["card"], "model_latency_ms": t_side["model_latency_ms"]},
        "val_history": rep.val_history, "event_counts": _counts(events), "fit_final_values": fit_values,
        "front": front, "chosen": chosen, "chosen_rule": a.choose, "chosen_vs_teacher_val": boot(c_sc.scores, t_sc.scores),
        "chosen_spec_digest": with_values(await teacher(suite), _json(chosen_values))._digest(),
        "fit_spent_microusd": rep.spent_microusd, "live_spend": live_spend(suite, start), "fit_judge_cost_microusd": fit_judge,
        "leak_check": leak_check(wf, train), "events": events,
    })  # fmt: skip


async def holdout_pareto(suite: str, a: argparse.Namespace) -> None:
    st = _read(f"pareto_fit.{suite}.json")
    if not st["chosen"] or not st["chosen"]["values"]:
        raise SystemExit("no compressed candidate within -1.0 pp of the teacher on val: nothing to hold out")
    if not a.skip_probe:
        await wait_for_search(suite)
    await prep(suite)
    t_h, t_side = await split_run(await teacher(suite), suite, HOLDOUT, "holdout_pareto_teacher", concurrency=a.concurrency)
    cand = with_values(await teacher(suite), st["chosen"]["values"], st["chosen_spec_digest"])
    c_h, c_side = await split_run(cand, suite, HOLDOUT, "holdout_pareto_candidate", baseline=t_h, concurrency=a.concurrency)
    cut = lambda k: round(1 - c_side["card"][k] / t_side["card"][k], 4) if t_side["card"][k] else None  # noqa: E731
    lat = lambda s, q: s["model_latency_ms"][q]  # noqa: E731
    _write(f"holdout_gate5.{suite}.json", {
        "suite": suite, "teacher": {**t_side["card"], "model_latency_ms": t_side["model_latency_ms"]},
        "candidate": {**c_side["card"], "model_latency_ms": c_side["model_latency_ms"]}, "candidate_values": st["chosen"]["values"],
        "candidate_vs_teacher": boot(c_h.scores, t_h.scores), "cost_cut": cut("cost_microusd_mean"),
        "wall_p95_cut": cut("latency_p95_ms"), "model_latency_p95_cut": round(1 - lat(c_side, "p95") / lat(t_side, "p95"), 4),
        "model_latency_p50_cut": round(1 - lat(c_side, "p50") / lat(t_side, "p50"), 4),
        "live_spend": {"teacher": t_side["live_spend"], "candidate": c_side["live_spend"]},
        "judge_cost_microusd": {"teacher": t_side["judge_cost_microusd"], "candidate": c_side["judge_cost_microusd"]},
    })  # fmt: skip


async def replay(suite: str, a: argparse.Namespace) -> None:
    """Re-run one finished `--replay-split` evaluation with `mode="replay"`; compare scorecard + per-trace digests."""
    sp = a.replay_split
    orig = _read(f"{a.name}.{suite}.{sp}.traces.json")
    await prep(suite, "replay")
    seeded = await (teacher if "pareto" in a.name else seed)(suite)
    values = {"holdout_fit_quality": lambda: _read(f"fit_quality.{suite}.json")["final_values"],
              "holdout_pareto_candidate": lambda: _read(f"pareto_fit.{suite}.json")["chosen"]["values"]}  # fmt: skip
    wf = with_values(seeded, values[a.name]()) if a.name in values else seeded
    base = {"holdout_fit_quality": "holdout_seed", "holdout_pareto_candidate": "holdout_pareto_teacher"}.get(a.name)
    baseline = None if base is None else Scorecard.model_validate(_read(f"{base}.{suite}.{sp}.traces.json")["scorecard"])
    tag = f"replay_{a.name}.h{HASHSEED}"
    sc, side = await split_run(wf, suite, sp, tag, baseline=baseline, concurrency=8, mode="replay")
    strip = lambda d: {k: v for k, v in d.items() if k not in VOLATILE}  # noqa: E731
    o_sum, r_sum = _read(f"{a.name}.{suite}.{sp}.json"), _read(f"{tag}.{suite}.{sp}.json")
    o_sc, r_sc = strip(orig["scorecard"]), strip(side["scorecard"])
    o_tr, r_tr = orig["traces"], side["traces"]
    _write(f"replay_parity.{a.name}.h{HASHSEED}.{suite}.json", {
        "suite": suite, "name": a.name, "excluded_fields": sorted(VOLATILE), "pythonhashseed": HASHSEED,
        "recorded_pythonhashseed": orig.get("pythonhashseed"),
        "summary_identical": json.dumps(strip(o_sum), sort_keys=True) == json.dumps(strip(r_sum), sort_keys=True),
        "scorecard_identical": json.dumps(o_sc, sort_keys=True) == json.dumps(r_sc, sort_keys=True),
        "traces": len(o_tr), "traces_replayed": len(r_tr),
        "trace_digest_mismatches": sorted(i for i in o_tr.keys() | r_tr.keys()
                                          if {k: o_tr.get(i, {}).get(k) for k in ("spec_digest", "hash_content")}
                                          != {k: r_tr.get(i, {}).get(k) for k in ("spec_digest", "hash_content")}),
        "summary_field_diffs": sorted(k for k in strip(o_sum).keys() | strip(r_sum).keys() if strip(o_sum).get(k) != strip(r_sum).get(k)),
        "cassette_misses": {i: o["gradient"]["message"][:200] for i, o in sc.model_dump(mode="json")["outcomes"].items()
                            if "CassetteMiss" in o["gradient"]["message"]},
        "replay_live_spend": side["live_spend"],
    })  # fmt: skip
    print((RESULTS / f"{PREFIX}replay_parity.{a.name}.h{HASHSEED}.{suite}.json").read_text())


PHASES = {"quality": quality, "holdout-quality": holdout_quality, "pareto": pareto, "holdout-pareto": holdout_pareto,
          "replay": replay, "probe": lambda suite, a: wait_for_search(suite, tries=1)}  # fmt: skip

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=PHASES)
    ap.add_argument("--suite", default="t2-ragbench", choices=SUITES)
    ap.add_argument("--steps", type=int, default=8)
    ap.add_argument("--budget", type=int, default=600_000, help="fit max_cost_microusd (live spend; replayed effects are $0)")
    ap.add_argument("--concurrency", type=int, default=4, help="evaluate concurrency once retrieval is cached")
    ap.add_argument("--search-concurrency", type=int, default=2)
    ap.add_argument("--fit-concurrency", type=int, default=8, help="fit(concurrency=...): every fit evaluation")
    ap.add_argument("--pareto-blamer", choices=("llm", "heuristic"), default="llm")
    ap.add_argument("--name", default="holdout_fit_quality", help="replay: which recorded run to re-run")
    ap.add_argument("--replay-split", default="holdout", help="replay: the split that run evaluated")
    ap.add_argument("--parity", choices=("strict", "noisy"), default="strict",
                    help="pareto quality gate at n >= 50: strict (deterministic metric) or noisy (LLM-judged)")
    ap.add_argument("--choose", choices=("fit", "cheapest"), default="fit", help="pareto candidate sent to holdout")
    ap.add_argument("--prefix", default="", help="prefix of every result file name (e.g. w3_)")
    ap.add_argument("--cassette", help="cassette file under cassettes/ (default: the suite's)")
    ap.add_argument("--judge-cassette", default="judge.jsonl", help="judge-verdict memo file under cassettes/")
    ap.add_argument("--judge-votes", type=int, default=1, help="independent judge calls per answer (LLM-judged suites)")
    ap.add_argument("--train-canary", type=int, help="quality: fit(train_canary=...) held-out-train size (0: off; default: fit's)")
    ap.add_argument("--holdout", default="holdout", help="the locked split holdout-* evaluates once (e.g. holdout_fresh)")
    ap.add_argument("--val", default="val", help="the gate split fit selects on (e.g. val60)")
    ap.add_argument("--variant", help="seed variant passed to the suite factory (e.g. minimal)")
    ap.add_argument("--grace", type=float, help="seed straggler_grace_s passed to the suite factory (e.g. 5.0)")
    ap.add_argument("--trainable", help="quality: comma-separated param globs (default: TRAINABLE)")
    ap.add_argument("--pass-threshold", type=float, help="quality: fit pass_threshold (default: the blamer's 0.8)")
    ap.add_argument("--skip-probe", action="store_true", help="skip live Knowledge search probe (for cached-retrieval runs)")
    args = ap.parse_args()
    PREFIX, CASSETTE, VAL, VARIANT, JUDGE, VOTES, HOLDOUT = (args.prefix, args.cassette, args.val, args.variant, args.judge_cassette,
                                                         args.judge_votes, args.holdout)
    GRACE = args.grace
    SLOTS.limits["knowledge"] = args.search_concurrency  # Knowledge search lane (gateway lanes keep their limits)
    asyncio.run(PHASES[args.phase](args.suite, args))
