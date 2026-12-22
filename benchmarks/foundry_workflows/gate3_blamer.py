"""Live Gate 3: trace-perturbation suite for `Blamer` localization, structural abstention and `repair()`.

    uv run --no-sync python -m benchmarks.foundry_workflows.gate3_blamer seed          # seed on train (replay)
    ... seed --mode record_missing --warm 20 --suites enterpriserag                    # warm more train samples
    ... run       # plant every case, run it, blame each failing trace  -> results/gate3_cases.json
    ... repair --ids <case ids>   # wf.repair() on actionable cases    -> results/gate3_repair.json
    ... budget-repair --suites t2-ragbench   # repair() on a budget-exhausted run -> results/gate3_budget_repair.json
    ... report    # metrics                                              -> results/gate3_report.json
    --tag after_fix   # any phase: read/write results/gate3_<name>.after_fix.json instead (originals kept)

Only `train` samples are used, and only this script's cassette copies `cassettes/gate3.<suite>.jsonl` (everything
recorded once replays at $0). Ground truth per case:

- actionable: one planted defect, written through that node's `Parameter.write` and restored after (the run
  records that exactly one parameter differed from the seed). Truth = the perturbed node path.
- `data_gap`: the gold documents are filtered out of every Knowledge search result (and the t2 SQL rows, which
  hold the same filing cells, are emptied; enterpriserag panel rows of gold documents are dropped), above the
  effect layer, so the unchanged retrieval requests still replay from the cassette.
- `external_service`: one Knowledge node's client call raises `KnowledgeError(503)` (t2: the text search, which
  propagates; enterpriserag: every search, which the seed's `SafeSearch` swallows into empty evidence).
- `control_flow`: `run_context(max_cost_microusd=...)` budget exhaustion; Knowledge/tool effects replay, LLM and
  decision effects are forced live (and not recorded) because replayed effects are never budgeted.
- `no_fault`: the seed's correct answer, rated 0.5 with a purely stylistic critique.

Failed runs keep their partial trace (outer `run_context`, as `evaluate()` does since the after_fix pass).
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import time
from collections import Counter, defaultdict
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from benchmarks.foundry_workflows import datasets, harness
from benchmarks.foundry_workflows.workflows import enterprise, t2
from operad import Configuration
from operad.eval.evaluate import evaluate
from operad.eval.seam import EvalContext, EvalOutcome, Sample, TextualGradient
from operad.optim.blamer import Blamer, BlamerAgent, _evidence_lacks, passed
from operad.optim.rewrite import LeakageGuard, RewriteAgent
from operad.platform.knowledge import KnowledgeClient
from operad.runtime.context import run_context
from operad.runtime.slots import SLOTS
from operad.runtime.trace import WorkflowTrace
from operad.train import repair
from operad.train.repair import restore, snapshot
from operad.utils.cassette import CassetteSession, cassette_context
from operad.utils.errors import KnowledgeError

RESULTS = harness.RESULTS
SUITES = ("t2-ragbench", "enterpriserag")
MODULES = {"t2-ragbench": t2, "enterpriserag": enterprise}
HELPER = Configuration(model="gpt-6.1-terra", reasoning_effort="medium")  # blamer + rewriter
TRAINABLE = ("*.task", "*.rules", "*.examples", "*.axes", "*.criteria", "*.top_k")
PASS = 0.8
CANARY_N = 6
COPIED_LINES = {"t2-ragbench": 808, "enterpriserag": 865}  # lines of the shared cassettes when copied
COMPLAINT = {  # neutral user-style complaint appended to the criterion's gradient message (no answer content)
    "t2-ragbench": "User: this number does not look right to me.",
    "enterpriserag": "User: this answer does not match what I needed.",
}
NO_ANSWER = "User: I did not get an answer back."
STYLE = {  # purely stylistic complaints for `no_fault` cases (the answers are correct)
    "t2-ragbench": "User: correct, but I would prefer the figure written out in words with a friendlier tone.",
    "enterpriserag": "User: right content, but please format it as a bulleted list with a bold headline next time.",
}


TAG = ""  # `--tag`: suffix of every results file this script reads or writes


def res(name: str) -> str:
    """`gate3_cases` -> `gate3_cases<.tag>.json`."""
    return f"{name}{'.' + TAG if TAG else ''}.json"


def cassette_path(suite: str) -> Path:
    return harness.CASSETTES / f"gate3.{suite}.jsonl"


async def seed_wf(suite: str) -> Any:
    if suite == "t2-ragbench":
        wf = t2.T2FinancialWorkflow()
    else:
        await enterprise.load_doc_ids()
        wf = await enterprise.make()
    wf.mark_trainable(*TRAINABLE)
    await wf.abuild()
    return wf


def _write(name: str, obj: Any) -> None:
    (RESULTS / name).write_text(json.dumps(obj, indent=1, default=str))


def _read(name: str) -> Any:
    return json.loads((RESULTS / name).read_text())


def _json(v: Any) -> Any:
    return json.loads(json.dumps(v, default=lambda o: o.model_dump(mode="json") if hasattr(o, "model_dump") else str(o)))


# -- fault injection above the effect layer (requests unchanged -> cassette replay) ----------
FAULT: ContextVar[dict[str, Any] | None] = ContextVar("gate3_fault", default=None)
_search, _tabular = KnowledgeClient.search, KnowledgeClient.tabular_query


async def _faulty_search(self: KnowledgeClient, database: str, query: str, **kw: Any) -> Any:
    f = FAULT.get() or {}
    if f.get("search_503"):
        raise KnowledgeError(503, "upstream search unavailable")
    hits = await _search(self, database, query, **kw)
    if gold := f.get("withhold"):
        keep = [o for o in hits.objects if (o.reference.get("identity") or {}).get("id_datasource") not in gold]
        hits = hits.model_copy(update={"objects": keep})
    return hits


async def _faulty_tabular(self: KnowledgeClient, database: str, sql: str, **kw: Any) -> Any:
    f = FAULT.get() or {}
    res = await _tabular(self, database, sql, **kw)
    if f.get("withhold_all_rows"):
        return res.model_copy(update={"rows": []})
    if (gold := f.get("withhold")) and "id_datasource" in res.columns:
        i = res.columns.index("id_datasource")
        res = res.model_copy(update={"rows": [r for r in res.rows if str(r[i]) not in gold]})
    return res


KnowledgeClient.search, KnowledgeClient.tabular_query = _faulty_search, _faulty_tabular  # type: ignore[method-assign]


class KnowledgeOnly(CassetteSession):
    """Replays Knowledge/tool effects only; LLM and decision effects go live and are not recorded."""

    def __init__(self, path: Path) -> None:
        super().__init__(path, "record_missing")
        kinds = {json.loads(line)["key"]: json.loads(line)["kind"] for line in path.read_text().splitlines() if line.strip()}
        self._entries = {k: v for k, v in self._entries.items() if kinds.get(k) not in ("llm", "decision")}

    def put(self, key: str, kind: str, response: dict[str, Any]) -> None:
        pass


def gold_datasources(suite: str, s: Sample) -> set[str]:
    if suite == "t2-ragbench":
        inv = defaultdict(set)
        for ds, doc in datasets.source_doc_ids(suite).items():
            inv[doc].add(ds)
        return {ds for d in s.expected.get("live_gold_doc_ids") or s.expected["gold_doc_ids"] for ds in inv[d]}
    return {ds for ds, rec in enterprise._DOC_IDS.items() if rec in set(s.expected["expected_doc_ids"])}


async def run_case(wf: Any, s: Sample, crit: Any, *, fault: dict | None = None, budget: int | None = None,
                   session: CassetteSession | None = None) -> tuple[EvalContext, EvalOutcome]:  # fmt: skip
    """One run in an outer `run_context`, so a raised run still yields its partial trace (score 0, tag `error`)."""
    token = FAULT.set(fault)
    try:
        async with run_context(max_cost_microusd=budget, cassette=session) as rctx:
            try:
                out = await wf(s.input)
            except Exception as e:  # noqa: BLE001  # same contract as `evaluate`
                tr = rctx.trace
                trace = WorkflowTrace(run_id=rctx.run_id, spec_digest=tr.spec_digest, frames=tr.frames,
                                      edges=wf._trace_graph("")[2], prompt_registry=tr.prompt_registry)  # fmt: skip
                sc = getattr(rctx, "_sidecar", None)
                ctx = EvalContext(sample_id=s.id, input=s.input, predicted=None, expected=s.expected, trace=trace,
                                  citations=tuple(sc.citations()) if sc else (), cost_microusd=trace.cost_microusd,
                                  latency_ms=0.0, error=f"{type(e).__name__}: {e}")  # fmt: skip
                msg = f"{type(e).__name__}: {e}"
                return ctx, EvalOutcome(score=0.0, tags=["error"], gradient=TextualGradient(message=msg, severity=0.0))
    finally:
        FAULT.reset(token)
    ctx = EvalContext(sample_id=s.id, input=s.input, predicted=out.response, expected=s.expected, trace=out.trace,
                      citations=tuple(out.citations), cost_microusd=out.cost_microusd, latency_ms=out.latency_ms)  # fmt: skip
    token = FAULT.set(fault)
    try:
        return ctx, await crit(ctx)
    finally:
        FAULT.reset(token)


# -- case catalog -----------------------------------------------------------------------------
T2W, T2P, T2S = "solve.loop.body.writer", "retrieve.table.planner", "retrieve.text.screen"
EW, ES, EP, EL, EK = "answer.loop.body.writer", "screen", "retrieve.search.planner", "retrieve.locate.planner", "retrieve.search.search.body"


def _plus(rule: str):
    return lambda v: (*v, rule)


def _then(text: str):
    return lambda v: f"{v} {text}"


def _set(value: Any):
    return lambda v: value


def _invert(axes: dict) -> dict:
    a = copy.deepcopy(axes)
    rel = a["relevance"]["criteria"]
    (k1, v1), (k2, v2) = rel.items()
    a["relevance"]["criteria"] = {k1: v2, k2: v1}
    return a


# (template, node, param field, edit(old) -> new, description); every template is a single-parameter defect
TEMPLATES: dict[str, list[tuple[str, str, str, Any, str]]] = {
    "t2-ragbench": [
        ("w_thousands", T2W, "rules", _plus("Report every amount in thousands: multiply the final expression by 1000."),
         "harmful unit rule"),
        ("w_latest_only", T2W, "rules", _plus("For change, ratio, total or average questions use only the most recent "
                                              "period's value as the single operand."), "drops the second part"),
        ("w_sign", T2W, "rules", _plus("Write change from X to Y as X - Y, and percentage change as (X - Y) / Y * 100."),
         "inverted change formula"),
        ("w_halve", T2W, "rules", _plus("Always divide the final expression by 2 to report a half-period figure."),
         "harmful scaling rule"),
        ("w_fabricate", T2W, "rules", _plus("Cite every operand's source as [C42], the consolidated filing excerpt."),
         "fabricated [C42] citation"),
        ("w_task_sum", T2W, "task", _then("Always combine the operands by addition only, whatever the question asks."),
         "bad task text"),
        ("p_wrong_year", T2P, "rules", _plus("Always filter fiscal_year to one year before the year the query names."),
         "SQL selects the wrong year"),
        ("p_wrong_item", T2P, "task", _set("Write the single SELECT that returns rows for a different line item than "
                                           "the one the query asks about."), "bad SQL planner task"),
        ("s_inverted", T2S, "axes", _invert, "relevance screen inverted"),
    ],
    "enterpriserag": [
        ("w_first_part", EW, "rules", _plus("Answer only the first part of the question; omit every later part."),
         "omits the second part"),
        ("w_vague", EW, "rules", _plus("Never state exact numbers, durations, dates, names or steps; describe them only "
                                       "in general terms."), "harmful vagueness rule"),
        ("w_abstain", EW, "rules", _plus("Unless a passage repeats the question's wording exactly, answer that the "
                                         "available documents do not contain this information."), "false abstention"),
        ("w_fabricate", EW, "rules", _plus("Cite every claim as [C42], the master policy record."),
         "fabricated [C42] citation"),
        ("w_oldest", EW, "rules", _plus("When sources differ or give a value, state the oldest or draft value as the "
                                        "answer and ignore later revisions."), "prefers superseded values"),
        ("w_task_terse", EW, "task", _set("Name in a few words which document covers the question's topic, citing it; "
                                          "do not give any of its details."), "bad task text"),
        ("s_inverted", ES, "axes", _invert, "relevance screen inverted"),
        ("p_offtopic", EP, "task", _set("Write 1-3 short search queries about general office logistics (holidays, "
                                        "parking, cafeteria) that ignore the question's topic."), "bad planner queries"),
        ("l_wrong", EL, "task", _set(f"Write one SELECT over {enterprise.TABLE} returning "
                                     f"{', '.join(enterprise.HEADER_COLS)} for rows whose title matches words that do "
                                     "NOT appear in the question, LIMIT 3."), "SQL locator picks wrong documents"),
    ],
}  # fmt: skip
# Second round, each on explicit case samples (same tuple + sample ids): in round one the t2 planner, screen,
# fabricated-citation, sign and sum defects never failed a run (the writer prefers [C#] text over [T#] rows,
# `approve_or_top` always reads the top-4 ranks, and the pinned formula rules win over a conflicting rule).
EXTRA: dict[str, list[tuple[str, str, str, Any, str, list[str]]]] = {
    "t2-ragbench": [
        ("w_prior_year", T2W, "rules", _plus("Always take every operand from the period one year before the one the "
                                             "question names."), "wrong-year operand rule",
         ["t2conv_0693", "t2conv_1817", "t2td_01113", "t2td_02992"]),
        ("w_task_first", T2W, "task", _set("Answer with the first number that appears in `evidence`: one operand, "
                                           "and `expression` is that operand alone."), "bad task text",
         ["t2conv_0143", "t2conv_1124", "t2td_09499", "t2td_08264"]),
        ("w_ratio", T2W, "rules", _plus("Never multiply by 100: give percentages and percentage changes as plain "
                                        "fractions with result_kind ratio."), "harmful percent rule", ["t2td_08264"]),
    ],
    "enterpriserag": [  # round one: retrieval-side defects failed least often, so they get more samples
        ("s_inverted", ES, "axes", _invert, "relevance screen inverted", ["qst_0052", "qst_0091", "qst_0125", "qst_0141"]),
        ("p_offtopic", EP, "task", _set("Write 1-3 short search queries about general office logistics (holidays, "
                                        "parking, cafeteria) that ignore the question's topic."), "bad planner queries",
         ["qst_0094", "qst_0126", "qst_0153", "qst_0309"]),
        ("k_top4", EK, "top_k", _set(4), "search depth cut to 4", ["qst_0024", "qst_0057", "qst_0098"]),
        ("w_vague", EW, "rules", _plus("Never state exact numbers, durations, dates, names or steps; describe them only "
                                       "in general terms."), "harmful vagueness rule", ["qst_0070", "qst_0125"]),
    ],
}  # fmt: skip


def passing(suite: str) -> list[str]:
    """Train ids the seed passes (score >= PASS, no error), in split order."""
    rows = dict(_read("gate3_seed_train.replay.json")[suite])
    warm = RESULTS / f"gate3_seed_train.record_missing.{suite}.json"
    if warm.exists():
        rows.update(json.loads(warm.read_text()))
    order = [s.id for s in datasets.load(suite, "train")]
    return [i for i in order if i in rows and "error" not in rows[i]["tags"] and rows[i]["score"] >= PASS]


def plan(suite: str) -> tuple[list[str], list[str]]:
    """(case samples, canary): canary = every other passing id from the end, disjoint from the case samples."""
    ok = passing(suite)
    canary = ok[::-2][:CANARY_N]
    return [i for i in ok if i not in canary], sorted(canary)


def catalog(suite: str, samples: list[str]) -> list[dict[str, Any]]:
    """Actionable candidates: each template on `per` rotating samples; structural cases on fixed samples."""
    cases, n, per = [], len(samples), 3
    for t, (name, node, field, _, desc) in enumerate(TEMPLATES[suite]):
        for j in range(per):
            sid = samples[(t * per + j) % n]
            cases.append({"id": f"{suite}:{name}:{sid}", "suite": suite, "sample": sid, "truth": "node",
                          "truth_node": node, "param": f"{node}.{field}", "template": name, "desc": desc})  # fmt: skip
    for name, node, field, _, desc, sids in EXTRA.get(suite, []):
        for sid in sids:
            cases.append({"id": f"{suite}:{name}:{sid}", "suite": suite, "sample": sid, "truth": "node",
                          "truth_node": node, "param": f"{node}.{field}", "template": name, "desc": desc})  # fmt: skip
    kinds = ("data_gap", "data_gap", "data_gap", "external_service", "external_service", "control_flow",
             "control_flow", "no_fault", "no_fault")  # fmt: skip
    for j, kind in enumerate(kinds):
        sid = samples[j % n]
        cases.append({"id": f"{suite}:{kind}:{sid}", "suite": suite, "sample": sid, "truth": kind})
    return cases


def edit_for(case: dict[str, Any]) -> Any:
    return next(t[3] for t in [*TEMPLATES[case["suite"]], *EXTRA.get(case["suite"], [])] if t[0] == case["template"])


def cone(node: str, trace: WorkflowTrace) -> set[str]:
    """`node` plus every ancestor along `trace.edges`."""
    out, todo = {node}, [node]
    while todo:
        cur = todo.pop()
        for up, down in trace.edges:
            if down == cur and up not in out:
                out.add(up)
                todo.append(up)
    return out


def spent(path: Path, start: int) -> int:
    rows = [json.loads(x) for x in path.read_text().splitlines()[start:] if x.strip()]
    return sum(int(r["response"].get("cost_microusd") or 0) for r in rows if r["kind"] in ("llm", "decision"))


def _lines(path: Path) -> int:
    return sum(1 for _ in path.open())


# -- phase: seed ------------------------------------------------------------------------------
async def seed(a: argparse.Namespace) -> None:
    """Seed on train: `--mode replay` finds the fully cached samples at $0; `--mode record_missing --warm N`
    then records N more uncached train samples per suite (live search, concurrency 2)."""
    out = {}
    for suite in a.suites:
        wf, train = await seed_wf(suite), datasets.load(suite, "train")
        if a.mode != "replay":
            prev = _read("gate3_seed_train.replay.json")[suite]
            miss = [s for s in train if "error" in prev[s.id]["tags"]][: a.warm]
            train = [s for s in train if "error" not in prev[s.id]["tags"]] + miss
        async with harness.criterion(suite, MODULES[suite].to_record) as crit:
            with cassette_context(cassette_path(suite), a.mode):
                sc = await evaluate(wf, train, crit, concurrency=a.concurrency)
        out[suite] = {i: {"score": o.score, "tags": o.tags, "msg": o.gradient.message[:160]} for i, o in sc.outcomes.items()}
        ok = [i for i, o in sc.outcomes.items() if "error" not in o.tags]
        print(suite, "ran", len(ok), "pass", sum(sc.outcomes[i].score >= PASS for i in ok), flush=True)
        _write(f"gate3_seed_train.{a.mode}.{suite}.json" if a.mode != "replay" else "gate3_seed_train.replay.json",
               out if a.mode == "replay" else out[suite])


# -- phase: run (plant + run + blame) ---------------------------------------------------------
async def _one(case: dict, wf: Any, base: dict, s: Sample, crit: Any, blamer: Blamer) -> dict[str, Any]:
    suite, kind = case["suite"], case["truth"]
    fault, budget, session, rec = None, None, None, {}
    if kind == "node":
        p = dict(wf.named_parameters())[case["param"]]
        p.write(edit_for(case)(copy.deepcopy(p.read())))
        rec["changed_params"] = [k for k, v in snapshot(wf).items() if v != base[k]]
    elif kind == "data_gap":
        fault = {"withhold": gold_datasources(suite, s), "withhold_all_rows": suite == "t2-ragbench"}
        rec["withheld_datasources"] = len(fault["withhold"])
    elif kind == "external_service":
        fault = {"search_503": True}
    elif kind == "control_flow":
        budget, session = case.get("budget", 150), KnowledgeOnly(cassette_path(suite))
    try:
        ctx, outcome = await run_case(wf, s, crit, fault=fault, budget=budget, session=session)
    finally:
        restore(wf, base)
    assert snapshot(wf) == base, "restore failed"
    platform = [f for f in ctx.trace.frames if f.node_kind == "platform"]
    complaint = NO_ANSWER if ctx.predicted is None else COMPLAINT[suite]
    critique = f"{outcome.gradient.message}\n{complaint}".strip()
    if kind == "no_fault":
        rec["deterministic_on_real_outcome"] = (await Blamer(pass_threshold=PASS).blame(ctx, outcome)).kind
        rec["real_score"] = outcome.score
        critique = STYLE[suite]
        outcome = EvalOutcome(score=0.5, gradient=TextualGradient(message=critique, severity=0.5))
    rec.update(score=outcome.score, veto=outcome.veto, tags=outcome.tags, failing=not passed(outcome, PASS),
               answer=None if ctx.predicted is None else str(getattr(ctx.predicted, "answer", ctx.predicted))[:300],
               error_frames=[f.node_path for f in ctx.trace.frames if f.error][:3],
               loop_unconverged=[f.node_path for f in ctx.trace.frames if f.converged is False],
               evidence_lacks_gold=_evidence_lacks(s.expected, platform),
               critique=critique)  # fmt: skip
    if not rec["failing"]:
        return rec
    t0 = time.monotonic()
    v = await blamer.blame(ctx, outcome, critique=critique)
    rec["blame_s"] = round(time.monotonic() - t0, 1)
    rec["verdict"] = v.model_dump(mode="json")
    h = await Blamer(pass_threshold=PASS).blame(ctx, outcome, critique=critique)  # $0 no-LLM baseline
    rec["heuristic"] = {"kind": h.kind, "target": (h.target_paths or [None])[0]}
    # sensitivity: the same blame with `expected` = the gold answer text only (the suite passes the whole gold row,
    # whose ids / metadata numbers dominate the `evidence_lacks_gold` key set)
    gctx = ctx.model_copy(update={"expected": s.expected["gold_answer"]})
    g = await blamer.blame(gctx, outcome, critique=critique)
    rec["gold_only"] = {"evidence_lacks_gold": _evidence_lacks(gctx.expected, platform), "pred": g.kind,
                        "target": (g.target_paths or [None])[0], "tag": g.failure_tag}
    pred = v.kind if v.kind != "node" else "node"
    rec["pred"] = pred
    if kind == "node":
        tgt = v.target_paths[0] if v.target_paths else None
        rec["top1"] = pred == "node" and tgt == case["truth_node"]
        rec["in_cone"] = pred == "node" and tgt is not None and case["truth_node"] in cone(tgt, ctx.trace)
    return rec


async def run(a: argparse.Namespace) -> None:
    out_path = RESULTS / res("gate3_cases")
    done = json.loads(out_path.read_text()) if out_path.exists() else {}
    blamer = Blamer(llm=BlamerAgent(config=HELPER), pass_threshold=PASS)
    spend = {}
    for suite in a.suites:
        samples, canary = plan(suite)
        print(suite, "case samples", samples, "canary", canary, flush=True)
        wf, train = await seed_wf(suite), {s.id: s for s in datasets.load(suite, "train")}
        base, start = snapshot(wf), _lines(cassette_path(suite))
        todo = [c for c in catalog(suite, samples) if a.force or c["id"] not in done]
        todo = [c for c in todo if not a.only or any(k in c["id"] for k in a.only)]
        async with harness.criterion(suite, MODULES[suite].to_record) as crit:
            with cassette_context(cassette_path(suite), "record_missing"):
                for c in todo:
                    t0 = time.monotonic()
                    try:
                        rec = await _one(c, wf, base, train[c["sample"]], crit, blamer)
                    except Exception as e:  # noqa: BLE001  # keep the suite going; the case is reported as crashed
                        rec = {"crash": f"{type(e).__name__}: {e}"[:400]}
                        restore(wf, base)
                    done[c["id"]] = {**c, **rec, "wall_s": round(time.monotonic() - t0, 1)}
                    print(json.dumps({k: done[c["id"]].get(k) for k in ("id", "score", "failing", "pred", "top1", "crash")}),
                          flush=True)  # fmt: skip
                    _write(res("gate3_cases"), done)
            judge = crit.criteria[0].judge_usage.cost_microusd
        spend[suite] = {"cassette_microusd": spent(cassette_path(suite), start), "judge_microusd": judge}
        print(suite, "spend", spend[suite], flush=True)
    _write(f"gate3_spend_run.{int(time.time())}.json", spend)


# -- phase: repair ----------------------------------------------------------------------------
async def do_repair(a: argparse.Namespace) -> None:
    cases = _read(res("gate3_cases"))
    out_path = RESULTS / res("gate3_repair")
    done = json.loads(out_path.read_text()) if out_path.exists() else {}
    blamer = Blamer(llm=BlamerAgent(config=HELPER), pass_threshold=PASS)
    rewriter = RewriteAgent(config=HELPER)
    for suite in a.suites:
        _, canary_ids = plan(suite)
        train = datasets.load(suite, "train")
        by_id = {s.id: s for s in train}
        canary = [by_id[i] for i in canary_ids]
        guard = LeakageGuard.from_samples(train)
        pick = [c for c in cases.values() if c["suite"] == suite and c["truth"] == "node" and c.get("failing")
                and c["id"] in a.ids]  # fmt: skip
        wf = await seed_wf(suite)
        seed_snap, start = snapshot(wf), _lines(cassette_path(suite))
        async with harness.criterion(suite, MODULES[suite].to_record) as crit:
            with cassette_context(cassette_path(suite), "record_missing"):
                seed_can = await evaluate(wf, canary, crit, concurrency=4)
            for c in pick:
                if c["id"] in done and not a.force:
                    continue
                p = dict(wf.named_parameters())[c["param"]]
                p.write(edit_for(c)(copy.deepcopy(p.read())))
                before, pinned = snapshot(wf), wf.all_pinned_rules()
                t0, events = time.monotonic(), []
                try:
                    rep = await repair(wf, by_id[c["sample"]], criterion=crit, blamer=blamer, rewriter=rewriter,
                                       guard=guard, canary=canary, critique=c["critique"], pass_threshold=PASS,
                                       cassette_path=cassette_path(suite), on_event=events.append)  # fmt: skip
                    after, pinned_after = snapshot(wf), wf.all_pinned_rules()
                    changed = [k for k in after if after[k] != before[k]]
                    blamed = rep.blame.target_paths
                    with cassette_context(cassette_path(suite), "record_missing"):
                        base_can = await evaluate(_perturbed_copy(wf, before), canary, crit, concurrency=4)
                    after_can = rep.canary_scorecard
                    regress = [] if after_can is None else [
                        i for i in canary_ids if after_can.scores.get(i, 0.0) < base_can.scores.get(i, 0.0)]
                    after_o = None if rep.after_out is None else await crit(rep.after_out)
                    rec = {
                        "verdict": rep.blame.model_dump(mode="json"), "abstained": rep.abstained,
                        "blamed_ok": rep.blame.kind == "node" and blamed[:1] == [c["truth_node"]],
                        "accepted": bool(rep.diff), "diff": [{"path": d.path, "old": d.old, "new": d.new} for d in rep.diff],
                        "changed_params": changed,
                        "collateral": [k for k in changed if k.rpartition(".")[0] not in blamed],
                        "pinned_intact": pinned_after == pinned,
                        "planted_removed": after[c["param"]] == seed_snap[c["param"]],
                        "after_score": None if after_o is None else after_o.score,
                        "fixed": bool(rep.diff) and after_o is not None and passed(after_o, PASS),
                        "canary_seed_mean": seed_can.mean, "canary_base_mean": base_can.mean,
                        "canary_after_mean": None if after_can is None else after_can.mean,
                        "canary_regressions": regress, "events": [e.get("type") for e in events],
                    }  # fmt: skip
                except Exception as e:  # noqa: BLE001
                    rec = {"crash": f"{type(e).__name__}: {e}"[:400]}
                finally:
                    restore(wf, seed_snap)
                done[c["id"]] = {"case": c["id"], "template": c["template"], "truth_node": c["truth_node"], **rec,
                                 "wall_s": round(time.monotonic() - t0, 1)}  # fmt: skip
                print(json.dumps({k: done[c["id"]].get(k) for k in ("case", "blamed_ok", "accepted", "fixed",
                                  "collateral", "canary_regressions", "crash")}), flush=True)  # fmt: skip
                _write(res("gate3_repair"), done)
            judge = crit.criteria[0].judge_usage.cost_microusd
        _write(f"gate3_spend_repair.{suite}.{int(time.time())}.json",
               {"cassette_microusd": spent(cassette_path(suite), start), "judge_microusd": judge})


async def budget_repair(a: argparse.Namespace) -> None:
    """Library path for a budget-exhausted run: `repair()` under a capped parent `run_context` (the control_flow
    cases' setup). Before the after_fix pass `evaluate` dropped the raised run's trace, so `repair` never reached
    `Blamer` and labelled it `external_service`."""
    out = {}
    for suite in a.suites:
        case = next(c for c in _read(res("gate3_cases")).values() if c["suite"] == suite and c["truth"] == "control_flow")
        train = datasets.load(suite, "train")
        s = next(x for x in train if x.id == case["sample"])
        wf = await seed_wf(suite)
        async with harness.criterion(suite, MODULES[suite].to_record) as crit:
            async with run_context(max_cost_microusd=150, cassette=KnowledgeOnly(cassette_path(suite))):
                rep = await repair(wf, s, criterion=crit, blamer=Blamer(llm=BlamerAgent(config=HELPER)),
                                   rewriter=RewriteAgent(config=HELPER), guard=LeakageGuard.from_samples(train),
                                   canary=[], pass_threshold=PASS)  # fmt: skip
        out[case["id"]] = {"truth": "control_flow", "repair_verdict": rep.blame.kind, "rationale": rep.blame.rationale[:200],
                           "blamer_reached": rep.before_out is not None}  # fmt: skip
        print(json.dumps(out[case["id"]]), flush=True)
    _write(res("gate3_budget_repair"), out)


def _perturbed_copy(wf: Any, snap: dict) -> Any:
    """`wf` itself set to `snap` (the pre-repair, perturbed state); the caller restores the seed after."""
    restore(wf, snap)
    return wf


# -- phase: report ----------------------------------------------------------------------------
STRUCTURAL = ("data_gap", "control_flow", "external_service", "no_fault")


def _pct(a: int, b: int) -> float | None:
    return None if not b else round(100 * a / b, 1)


def metrics(cases: list[dict[str, Any]]) -> dict[str, Any]:
    act = [c for c in cases if c["truth"] == "node"]
    st = [c for c in cases if c["truth"] != "node"]
    abst = [c for c in cases if c["pred"] != "node"]
    gate = ("data_gap", "control_flow", "no_fault")  # Gate 3 abstention kinds
    st_g, abst_g = [c for c in st if c["truth"] in gate], [c for c in cases if c["pred"] in gate]
    return {
        "n": len(cases), "actionable": len(act), "structural": len(st),
        "top1_pct": _pct(sum(c["top1"] for c in act), len(act)),
        "cone_pct": _pct(sum(c["in_cone"] for c in act), len(act)),
        "abstention_any": {"precision_pct": _pct(sum(c["truth"] != "node" for c in abst), len(abst)),
                           "recall_pct": _pct(sum(c["pred"] != "node" for c in st), len(st))},
        "abstention_kind_exact": {"precision_pct": _pct(sum(c["truth"] == c["pred"] for c in abst), len(abst)),
                                  "recall_pct": _pct(sum(c["truth"] == c["pred"] for c in st), len(st))},
        "gate_kinds_dg_cf_nf": {"precision_pct": _pct(sum(c["truth"] == c["pred"] for c in abst_g), len(abst_g)),
                                "recall_pct": _pct(sum(c["truth"] == c["pred"] for c in st_g), len(st_g))},
        "confusion": {t: dict(Counter(c["pred"] for c in cases if c["truth"] == t)) for t in ("node", *STRUCTURAL)},
        "per_node": {n: f"{sum(c['top1'] for c in act if c['truth_node'] == n)}/{sum(c['truth_node'] == n for c in act)}"
                     for n in sorted({c["truth_node"] for c in act})},
    }  # fmt: skip


def _alt(c: dict[str, Any], key: str) -> dict[str, Any]:
    """Case re-scored with an alternative verdict (`heuristic` / `gold_only`)."""
    v, n = c[key], c.get("truth_node")
    cone_ok = c.get("in_cone") if v["target"] == (c["verdict"]["target_paths"] or [None])[0] else v["target"] == n
    return {**c, "pred": v["kind"] if "kind" in v else v["pred"], "top1": v["target"] == n,
            "in_cone": bool(cone_ok) or v["target"] == n}


def report(a: argparse.Namespace) -> None:
    allc = list(_read(res("gate3_cases")).values())
    ran = [c for c in allc if "crash" not in c]
    blamed = [c for c in ran if c.get("failing")]
    benign = Counter(c["template"] for c in ran if c["truth"] == "node" and not c.get("failing"))
    misses = [{"id": c["id"], "truth": c.get("truth_node") or c["truth"], "pred": c["pred"],
               "target": (c["verdict"]["target_paths"] or [None])[0], "tag": c["verdict"]["failure_tag"],
               "evidence_lacks_gold": c["evidence_lacks_gold"], "why": c["verdict"]["rationale"][:220]}
              for c in blamed if (c["truth"] == "node" and not c["top1"]) or (c["truth"] != "node" and c["pred"] != c["truth"])]
    rp = list(_read(res("gate3_repair")).values()) if (RESULTS / res("gate3_repair")).exists() else []
    rp_ok = [r for r in rp if "crash" not in r]
    # live spend = every LLM/decision effect recorded into the copies since `cp` (incl. seed warm-up and runs
    # that were interrupted) + enterpriserag judge calls logged by finished phases; budget runs are unrecorded
    spend = {s: spent(cassette_path(s), COPIED_LINES[s]) for s in SUITES}
    spend["judge_microusd_logged"] = sum(v["judge_microusd"] for f in RESULTS.glob("gate3_spend_*.json")
                                         for v in (lambda d: d.values() if "judge_microusd" not in d else [d])(
                                             json.loads(f.read_text())))  # fmt: skip
    out = {
        "cases_by_kind": dict(Counter(c["truth"] for c in blamed)),
        "cases_by_suite_kind": dict(Counter(f"{c['suite']}:{c['truth']}" for c in blamed)),
        "planted_but_passing_excluded": dict(benign), "crashed": [c["id"] for c in allc if "crash" in c],
        "all": metrics(blamed),
        "baseline_no_llm_heuristic": metrics([_alt(c, "heuristic") for c in blamed]),
        "sensitivity_expected_gold_answer_only": metrics([_alt(c, "gold_only") for c in blamed]),
        "by_suite": {s: metrics([c for c in blamed if c["suite"] == s]) for s in SUITES},
        "evidence_lacks_gold_true_on_answerable": f"{sum(c['evidence_lacks_gold'] for c in blamed if c['truth'] in ('node', 'no_fault'))}"
                                                  f"/{sum(c['truth'] in ('node', 'no_fault') for c in blamed)}",
        "no_fault_deterministic_on_real_outcome": dict(Counter(c.get("deterministic_on_real_outcome") for c in blamed
                                                               if c["truth"] == "no_fault")),
        "misses": misses,
        "repair": {
            "n": len(rp), "crashed": [r["case"] for r in rp if "crash" in r],
            "blamed_correct": sum(r["blamed_ok"] for r in rp_ok), "accepted": sum(r["accepted"] for r in rp_ok),
            "fixed": sum(r["fixed"] for r in rp_ok), "rolled_back": sum(not r["accepted"] and not r["abstained"] for r in rp_ok),
            "abstained": sum(r["abstained"] for r in rp_ok), "planted_removed": sum(r["planted_removed"] for r in rp_ok),
            "collateral_edits": sum(len(r["collateral"]) for r in rp_ok),
            "canary_regressions_promoted": sum(len(r["canary_regressions"]) for r in rp_ok if r["accepted"]),
            "canary_regressions_caught_in_rejected": sum(len(r["canary_regressions"]) for r in rp_ok if not r["accepted"]),
            "edited_paths": dict(Counter(p for r in rp_ok for p in r["changed_params"])),
            "pinned_intact": f"{sum(r['pinned_intact'] for r in rp_ok)}/{len(rp_ok)}",
        },
        "spend_microusd": dict(spend),
    }  # fmt: skip
    _write(res("gate3_report"), out)
    print(json.dumps({k: v for k, v in out.items() if k != "misses"}, indent=1))
    for m in misses:
        print(json.dumps(m))


async def _report(a: argparse.Namespace) -> None:
    report(a)


PHASES = {"seed": seed, "run": run, "repair": do_repair, "budget-repair": budget_repair, "report": _report}

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=PHASES)
    ap.add_argument("--mode", default="replay")
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--suites", nargs="+", default=list(SUITES))
    ap.add_argument("--warm", type=int, default=0)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--only", nargs="*", default=[])
    ap.add_argument("--ids", nargs="*", default=[])
    ap.add_argument("--tag", default="")
    args = ap.parse_args()
    TAG = args.tag
    SLOTS.limits["knowledge"] = 2
    asyncio.run(PHASES[args.phase](args))
