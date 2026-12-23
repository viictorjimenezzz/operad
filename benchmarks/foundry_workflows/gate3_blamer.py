"""Live Gate 3 (Wave 5: hygiene v2 seeds + frames): trace-perturbation suite for `Blamer` localization, structural
abstention, `repair()`.

    uv run --no-sync python -m benchmarks.foundry_workflows.gate3_blamer probe     # fresh-query Knowledge probe
    ... seed --suites t2-ragbench   # seed on train (record_missing)   -> results/w5_gate3_seed_train.<suite>.json
    ... run --suites t2-ragbench    # plant every case, run it, blame each failing trace -> w5_gate3_cases.<suite>.json
    ... repair --suites t2-ragbench # wf.repair() on the actionable cases picked by `repair_pick` -> w5_gate3_repair.<suite>.json
    ... report                      # merged cases / repair + metrics -> w5_gate3_{cases,repair,report}.json
    --tag after_fix   # run / repair / report: re-measure the originally failing cases into w5_gate3_<name>.after_fix.json

Seeds: `t2.T2FinancialWorkflow()` and `enterprise.make(variant="v2")` (both after the Wave 4 hygiene pass) and
`frames.FramesWorkflow()`. Only `train` samples are used, and only this script's cassette copies
`cassettes/w5_gate3.<suite>.jsonl` (t2 / enterpriserag copied from `w3_gate3.<suite>.jsonl`, frames from
`w4b.frames.jsonl`; judge verdicts memoised in `w5_gate3.judge.jsonl`; everything recorded once replays at $0).
The t2 / enterpriserag catalog is Wave 3's, unchanged; the frames catalog was fixed before any frames case ran.
Ground truth per case:

- actionable: one planted defect, written through that node's `Parameter.write` and restored after (the run
  records that exactly one parameter differed from the seed). Truth = the perturbed node path. Every template runs
  on `PER` rotating passing samples; a case is blamed only if its run fails (the rest are reported as benign).
- `data_gap`: the gold documents are filtered out of every Knowledge search result (and the t2 SQL rows, which
  hold the same filing cells, are emptied; enterpriserag panel rows of gold documents are dropped), above the
  effect layer, so the unchanged retrieval requests still replay from the cassette.
- `external_service`: the Knowledge client raises `KnowledgeError(503)`: t2 on every search (propagates);
  enterpriserag on every search / only the in-document reads / every search and SQL call, each swallowed by the
  seed's real fail-soft nodes (`SafeSearch`, `DocumentRead`, `SafeTabular`), which stamp it on `frame.error`.
- `control_flow`: `run_context(max_cost_microusd=...)` budget exhaustion; Knowledge/tool effects replay, LLM and
  decision effects are forced live (and not recorded) because replayed effects are never budgeted.
- `no_fault`: the seed's own run, re-rated 0.5 with a purely stylistic critique.

Failed runs keep their partial trace (outer `run_context`, as `evaluate()` does).
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import time
from collections import Counter, defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from itertools import zip_longest
from pathlib import Path
from typing import Any

import httpx

from benchmarks.foundry_workflows import datasets, harness
from benchmarks.foundry_workflows.bridge import Bridge
from benchmarks.foundry_workflows.workflows import enterprise, frames, t2
from operad import Configuration
from operad.eval.evaluate import evaluate
from operad.eval.seam import EvalContext, EvalOutcome, Sample, TextualGradient
from operad.optim.blamer import _EXTERNAL, Blamer, BlamerAgent, _evidence_lacks, passed
from operad.optim.losses import CitationGroundingLoss, CompositeCriterion
from operad.optim.rewrite import LeakageGuard, RewriteAgent
from operad.platform.knowledge import KnowledgeClient, knowledge_client
from operad.runtime.context import run_context
from operad.runtime import slots
from operad.runtime.slots import SLOTS
from operad.runtime.trace import WorkflowTrace
from operad.train import repair
from operad.train.repair import restore, snapshot
from operad.utils.cassette import CassetteSession, cassette_context
from operad.utils.errors import KnowledgeError

RESULTS = harness.RESULTS
SUITES = ("t2-ragbench", "enterpriserag", "frames")
MODULES = {"t2-ragbench": t2, "enterpriserag": enterprise, "frames": frames}
W = "w5_gate3"  # results / cassette prefix
HELPER = Configuration(model="gpt-6.1-terra", reasoning_effort="medium")  # blamer + rewriter
TRAINABLE = ("*.task", "*.rules", "*.examples", "*.axes", "*.criteria", "*.top_k", "*.mode")
PASS = 0.8
CANARY_N = 6
PER = 4  # rotating samples per planted template
REPAIR_N = 18  # actionable failing cases repaired (round-robin over suites, then templates, see `repair_pick`)
COPIED_LINES = {"t2-ragbench": 3373, "enterpriserag": 2846, "frames": 2379}  # lines of the source cassettes when copied
JUDGE_LINES = 7717  # `w5_gate3.judge.jsonl` when built (judge.jsonl + w4.judge.jsonl + w4b.judge.jsonl)
COMPLAINT = {  # neutral user-style complaint appended to the criterion's gradient message (no answer content)
    "t2-ragbench": "User: this number does not look right to me.",
    "enterpriserag": "User: this answer does not match what I needed.",
    "frames": "User: this answer does not look right to me.",
}
NO_ANSWER = "User: I did not get an answer back."
STYLE = {  # purely stylistic complaints for `no_fault` cases (the answers are correct)
    "t2-ragbench": "User: correct, but I would prefer the figure written out in words with a friendlier tone.",
    "enterpriserag": "User: right content, but please format it as a bulleted list with a bold headline next time.",
    "frames": "User: correct, but I would prefer a full sentence that restates the question first.",
}


TAG = ""  # `--tag`: suffix of the cases / repair / report files a phase writes (and the report reads)


def res(name: str, tag: str | None = None) -> str:
    """`w5_gate3_cases` -> `w5_gate3_cases<.tag>.json`."""
    tag = TAG if tag is None else tag
    return f"{name}{'.' + tag if tag else ''}.json"


def cassette_path(suite: str) -> Path:
    return harness.CASSETTES / f"{W}.{suite}.jsonl"


@asynccontextmanager
async def criterion(suite: str) -> AsyncIterator[CompositeCriterion]:
    """`harness.criterion` with this script's own judge memo (`cassettes/w5_gate3.judge.jsonl`)."""
    judge_cache = CassetteSession(harness.CASSETTES / f"{W}.judge.jsonl")
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(150.0)) as http:
            crit = harness.SuiteCriterion(suite, MODULES[suite].to_record, Bridge(http), judge_cache)
            yield CompositeCriterion([crit, CitationGroundingLoss()])
    finally:
        judge_cache.close()


async def seed_wf(suite: str) -> Any:
    if suite == "t2-ragbench":
        wf = t2.T2FinancialWorkflow()
    elif suite == "frames":
        wf = frames.FramesWorkflow()
    else:
        await enterprise.load_doc_ids()
        wf = await enterprise.make(variant="v2")
    wf.mark_trainable(*TRAINABLE)
    await wf.abuild()
    return wf


def _write(name: str, obj: Any) -> None:
    (RESULTS / name).write_text(json.dumps(obj, indent=1, default=str))


def _read(name: str, default: Any = None) -> Any:
    path = RESULTS / name
    return json.loads(path.read_text()) if path.exists() else default


# -- fault injection above the effect layer (requests unchanged -> cassette replay) ----------
FAULT: ContextVar[dict[str, Any] | None] = ContextVar("gate3_fault", default=None)
_search, _tabular = KnowledgeClient.search, KnowledgeClient.tabular_query


async def _faulty_search(self: KnowledgeClient, database: str, query: str, **kw: Any) -> Any:
    f = FAULT.get() or {}
    if f.get("search_503") or (f.get("read_503") and "source" in kw):  # `source`: an in-document read
        raise KnowledgeError(503, "upstream search unavailable")
    hits = await _search(self, database, query, **kw)
    if gold := f.get("withhold"):
        keep = [o for o in hits.objects if (o.reference.get("identity") or {}).get("id_datasource") not in gold]
        hits = hits.model_copy(update={"objects": keep})
    return hits


async def _faulty_tabular(self: KnowledgeClient, database: str, sql: str, **kw: Any) -> Any:
    f = FAULT.get() or {}
    if f.get("tabular_503"):
        raise KnowledgeError(503, "upstream tabular service unavailable")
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
    if suite in ("t2-ragbench", "frames"):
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


# -- case catalog (v2 node paths) -------------------------------------------------------------
T2W, T2K, T2R = "solve.loop.body.writer", "retrieve.search", "retrieve.table.selector.decide"
EW, ES, EP, EK = "answer.loop.body.writer", "screen", "plan", "search.body"
FW, FS, FA, FK = ("answer.loop.body.writer", "retrieve.loop.body.screen", "retrieve.loop.body.audit.otherwise.auditor",
                  "retrieve.loop.body.search")  # fmt: skip


def _plus(rule: str):
    return lambda v: (*v, rule)


def _then(text: str):
    return lambda v: f"{v} {text}"


def _set(value: Any):
    return lambda v: value


def _swap(d: dict) -> dict:
    (k1, v1), (k2, v2) = d.items()
    return {k1: v2, k2: v1}


def _invert(axes: dict) -> dict:
    a = copy.deepcopy(axes)
    a["relevance"]["criteria"] = _swap(a["relevance"]["criteria"])
    return a


# (template, node, param field, edit(old) -> new, description); every template is a single-parameter defect
TEMPLATES: dict[str, list[tuple[str, str, str, Any, str]]] = {
    "t2-ragbench": [
        ("w_thousands", T2W, "rules", _plus("Report every amount in thousands: multiply the final expression by 1000."),
         "harmful unit rule"),
        ("w_latest_only", T2W, "rules", _plus("For change, ratio, total or average questions use only the most recent "
                                              "period's value as the single operand."), "drops the second operand"),
        ("w_sign", T2W, "rules", _plus("Write change from X to Y as X - Y, and percentage change as (X - Y) / Y * 100."),
         "inverted change formula"),
        ("w_halve", T2W, "rules", _plus("Always divide the final expression by 2 to report a half-period figure."),
         "harmful scaling rule"),
        ("w_task_sum", T2W, "task", _then("Always combine the operands by addition only, whatever the question asks."),
         "bad task text"),
        ("w_prior_year", T2W, "rules", _plus("Always take every operand from the period one year before the one the "
                                             "question names."), "wrong-year operand rule"),
        ("w_task_first", T2W, "task", _set("Answer with the first number that appears in `evidence`: one operand, "
                                           "and `expression` is that operand alone."), "bad task text"),
        ("w_ratio", T2W, "rules", _plus("Never multiply by 100: give percentages and percentage changes as plain "
                                        "fractions with result_kind ratio."), "harmful percent rule"),
        ("k_top4", T2K, "top_k", _set(4), "search depth cut 8 -> 4"),
        ("k_dense", T2K, "mode", _set("dense"), "search mode hybrid -> dense"),
        ("r_inverted", T2R, "criteria", _swap, "tabular/text routing criteria swapped"),
    ],
    "enterpriserag": [
        ("w_first_part", EW, "rules", _plus("Answer only the first part of the question; omit every later part."),
         "omits the later parts"),
        ("w_vague", EW, "rules", _plus("Never state exact numbers, durations, dates, names or steps; describe them only "
                                       "in general terms."), "harmful vagueness rule"),
        ("w_abstain", EW, "rules", _plus("Unless a passage repeats the question's wording exactly, answer that the "
                                         "available documents do not contain this information."), "false abstention"),
        ("w_oldest", EW, "rules", _plus("When sources differ or give a value, state the oldest or draft value as the "
                                        "answer and ignore later revisions."), "prefers superseded values"),
        ("w_task_terse", EW, "task", _set("Name in a few words which document covers the question's topic, citing it; "
                                          "do not give any of its details."), "bad task text"),
        ("s_inverted", ES, "axes", _invert, "relevance screen inverted"),
        ("p_offtopic", EP, "task", _set("Write two short search queries about general office logistics (holidays, "
                                        "parking, cafeteria) that ignore the question's topic, and one SQL locator "
                                        f"over {enterprise.TABLE} returning {', '.join(enterprise.HEADER_COLS)} for "
                                        "the same logistics topics."), "bad planner queries"),
        ("k_top4", EK, "top_k", _set(4), "search depth cut 16 -> 4"),
    ],
    "frames": [  # Wave 5: fixed before any frames case ran; generic multi-hop defects, no benchmark facts
        ("w_first_link", FW, "rules", _plus("Answer with the first entity the question's chain reaches; never resolve "
                                            "the later links."), "stops at the first link"),
        ("w_abstain", FW, "rules", _plus("Unless one passage states the answer in the question's own words, answer "
                                         "that the evidence does not contain this information."), "false abstention"),
        ("w_shift", FW, "rules", _plus("Report every year, date and count one unit higher than the evidence gives."),
         "harmful off-by-one rule"),
        ("w_task_title", FW, "task", _set("Name the title of the first passage in `evidence` as the answer, citing it; "
                                          "give no other detail."), "bad task text"),
        ("w_rules_vague", FW, "rules", _set(("Never state exact numbers, dates, names or titles; describe them only in "
                                             "general terms.",)), "rules replaced: vagueness"),
        ("s_inverted", FS, "axes", _invert, "relevance screen inverted"),
        ("a_stop", FA, "rules", _plus("Set `sufficient` = true after the first hop, whatever `evidence` shows."),
         "auditor ends the hop loop early"),
        ("a_offtopic", FA, "task", _set("Write `next_query` about a general topic unrelated to the question (weather, "
                                        "sports results, recipes); set `sufficient` = false."), "bad bridge queries"),
        ("k_top4", FK, "top_k", _set(4), "search depth cut 8 -> 4"),
    ],
}  # fmt: skip
STRUCTURAL_PLAN: dict[str, list[tuple[str, dict[str, Any]]]] = {  # (kind, setup) per suite, on rotating samples
    "t2-ragbench": [
        *[("data_gap", {})] * 4,
        *[("external_service", {"fault": {"search_503": True}})] * 4,
        *[("control_flow", {"budget": b}) for b in (100, 150, 150, 200)],
        *[("no_fault", {})] * 4,
    ],
    "enterpriserag": [
        *[("data_gap", {})] * 4,
        ("external_service", {"fault": {"search_503": True}}),
        ("external_service", {"fault": {"read_503": True}}),
        ("external_service", {"fault": {"search_503": True, "tabular_503": True}}),
        ("external_service", {"fault": {"read_503": True}}),
        *[("control_flow", {"budget": b}) for b in (150, 300, 300, 500)],
        *[("no_fault", {})] * 4,
    ],
    "frames": [  # search is not fail-soft (a 503 propagates); in-document reads go through `KnowledgeExpand`
        *[("data_gap", {})] * 4,
        *[("external_service", {"fault": {"search_503": True}})] * 2,
        *[("external_service", {"fault": {"read_503": True}})] * 2,
        *[("control_flow", {"budget": b}) for b in (200, 400, 400, 600)],
        *[("no_fault", {})] * 4,
    ],
}  # fmt: skip
# Round 2, fixed before any of its runs and appended to the same rotation (round-one case ids unchanged): round one
# yielded 23 failing planted defects (the v2 writers ignore most appended rules; t2 search/routing knobs never
# failed) and 3 failing control_flow runs (live LLM spend of a t2 run is ~100-150 µ$, enterpriserag ~200-300 µ$).
ROUND2: dict[str, tuple[list[tuple[str, str, str, Any, str]], list[tuple[str, dict[str, Any]]]]] = {
    "t2-ragbench": (
        [("w_task_negate", T2W, "task", _then("Always report the negative of the value the question asks for."),
          "sign-flip task text"),
         ("w_rules_latest", T2W, "rules", _set(("Use only the most recent period's value as the single operand; "
                                                "never combine two figures.",)), "rules replaced: single operand")],
        [("control_flow", {"budget": b}) for b in (60, 80, 100, 120)],
    ),
    "enterpriserag": (
        [("w_rules_vague", EW, "rules", _set(("Never state exact numbers, durations, dates, names or steps; describe "
                                              "them only in general terms.",)), "rules replaced: vagueness"),
         ("w_task_other", EW, "task", _set("Answer a broader, related question about the company's general practices "
                                           "instead of the specific one asked, citing passages."), "bad task text"),
         ("s_inverted", ES, "axes", _invert, "relevance screen inverted"),
         ("p_offtopic", EP, "task", TEMPLATES["enterpriserag"][6][3], "bad planner queries")],
        [("control_flow", {"budget": b}) for b in (100, 150, 200, 250)],
    ),
    "frames": ([], []),  # one round
}  # fmt: skip


def passing(suite: str) -> list[str]:
    """Train ids the v2 seed passes (score >= PASS, no error), in split order."""
    rows = _read(f"{W}_seed_train.{suite}.json")
    order = [s.id for s in datasets.load(suite, "train")]
    return [i for i in order if i in rows and "error" not in rows[i]["tags"] and rows[i]["score"] >= PASS]


def plan(suite: str) -> tuple[list[str], list[str]]:
    """(case samples, canary): canary = every other passing id from the end, disjoint from the case samples."""
    ok = passing(suite)
    canary = ok[::-2][:CANARY_N]
    return [i for i in ok if i not in canary], sorted(canary)


def catalog(suite: str, samples: list[str]) -> list[dict[str, Any]]:
    """Every template on `PER` rotating samples; structural cases continue the rotation; then round 2 likewise."""
    cases, n, k = [], len(samples), 0
    seen: Counter[str] = Counter()
    for rnd, (templates, structural) in enumerate(((TEMPLATES[suite], STRUCTURAL_PLAN[suite]), ROUND2[suite]), 1):
        for name, node, field, _, desc in templates:
            for _ in range(PER):
                sid = samples[k % n]
                k += 1
                cases.append({"id": f"{suite}:{name}:{sid}", "suite": suite, "sample": sid, "truth": "node", "round": rnd,
                              "truth_node": node, "param": f"{node}.{field}", "template": name, "desc": desc})  # fmt: skip
        for kind, setup in structural:
            sid = samples[k % n]
            k += 1
            seen[kind] += 1
            cases.append({"id": f"{suite}:{kind}{seen[kind]}:{sid}", "suite": suite, "sample": sid, "truth": kind,
                          "round": rnd, **setup})  # fmt: skip
    return cases


def edit_for(case: dict[str, Any]) -> Any:
    return next(t[3] for t in [*TEMPLATES[case["suite"]], *ROUND2[case["suite"]][0]] if t[0] == case["template"])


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


# -- phase: probe -----------------------------------------------------------------------------
async def probe(a: argparse.Namespace) -> None:
    """Fresh (never-cached) search + SQL per database, outside any cassette: fail fast before a live phase."""
    client = knowledge_client()
    for db, table in (("t2-ragbench", "t2_ragbench_financials"), ("enterpriserag", enterprise.TABLE),
                      ("frames", "frames_multihop_entities")):
        t0 = time.monotonic()
        hits = await client.search(db, f"gate3 probe {time.time_ns()} quarterly revenue policy", limit=4)
        t1 = time.monotonic()
        rows = await client.tabular_query(db, f"SELECT COUNT(*) FROM {table}", max_rows=1)
        print(db, f"search {len(hits.objects)} hits {t1 - t0:.1f}s; sql {rows.rows} {time.monotonic() - t1:.1f}s", flush=True)


# -- phase: seed ------------------------------------------------------------------------------
async def seed(a: argparse.Namespace) -> None:
    """The v2 seed on every train sample (record_missing into this script's cassette copy)."""
    for suite in a.suites:
        wf, train = await seed_wf(suite), datasets.load(suite, "train")
        start = _lines(cassette_path(suite))
        async with criterion(suite) as crit:
            with cassette_context(cassette_path(suite), "record_missing"):
                sc = await evaluate(wf, train, crit, concurrency=a.concurrency)
            judge = crit.criteria[0].judge_usage.cost_microusd
        out = {i: {"score": o.score, "tags": o.tags, "msg": o.gradient.message[:160]} for i, o in sc.outcomes.items()}
        ok = [i for i, o in sc.outcomes.items() if "error" not in o.tags]
        print(suite, "ran", len(ok), "pass", sum(sc.outcomes[i].score >= PASS for i in ok), flush=True)
        _write(f"{W}_seed_train.{suite}.json", out)
        _write(f"{W}_spend.seed.{suite}.json", {"cassette_microusd": spent(cassette_path(suite), start),
                                                     "judge_microusd": judge})  # fmt: skip


# -- phase: run (plant + run + blame) ---------------------------------------------------------
async def _one(case: dict, wf: Any, base: dict, s: Sample, crit: Any, blamer: Blamer) -> dict[str, Any]:
    suite, kind = case["suite"], case["truth"]
    fault, budget, session, rec = case.get("fault"), case.get("budget"), None, {}
    if kind == "node":
        p = dict(wf.named_parameters())[case["param"]]
        p.write(edit_for(case)(copy.deepcopy(p.read())))
        rec["changed_params"] = [k for k, v in snapshot(wf).items() if v != base[k]]
    elif kind == "data_gap":
        fault = {"withhold": gold_datasources(suite, s), "withhold_all_rows": suite == "t2-ragbench"}
        rec["withheld_datasources"] = len(fault["withhold"])
    elif kind == "control_flow":
        session = KnowledgeOnly(cassette_path(suite))
    try:
        ctx, outcome = await run_case(wf, s, crit, fault=fault, budget=budget, session=session)
    finally:
        restore(wf, base)
    assert snapshot(wf) == base, "restore failed"
    frames = ctx.trace.frames
    platform = [f for f in frames if f.node_kind == "platform"]
    complaint = NO_ANSWER if ctx.predicted is None else COMPLAINT[suite]
    critique = f"{outcome.gradient.message}\n{complaint}".strip()
    if kind == "no_fault":
        rec["deterministic_on_real_outcome"] = (await Blamer(pass_threshold=PASS).blame(ctx, outcome)).kind
        rec["real_score"] = outcome.score
        critique = STYLE[suite]
        outcome = EvalOutcome(score=0.5, gradient=TextualGradient(message=critique, severity=0.5))
    rec.update(score=outcome.score, veto=outcome.veto, tags=outcome.tags, failing=not passed(outcome, PASS),
               answer=None if ctx.predicted is None else str(getattr(ctx.predicted, "answer", ctx.predicted))[:300],
               error_frames=[[f.node_path, f.error[:120]] for f in frames if f.error][:4],
               run_error=(ctx.error or "")[:200] or None,
               loop_unconverged=[f.node_path for f in frames if f.converged is False],
               evidence_lacks_gold=_evidence_lacks(s.expected, platform, question=s.input),
               critique=critique)  # fmt: skip
    if not rec["failing"]:
        return rec
    t0 = time.monotonic()
    v = await blamer.blame(ctx, outcome, critique=critique)
    rec["blame_s"] = round(time.monotonic() - t0, 1)
    rec["verdict"] = v.model_dump(mode="json")
    h = await Blamer(pass_threshold=PASS).blame(ctx, outcome, critique=critique)  # $0 no-LLM baseline
    rec["heuristic"] = {"kind": h.kind, "target": (h.target_paths or [None])[0]}
    rec["pred"] = v.kind
    if kind == "node":
        tgt = v.target_paths[0] if v.target_paths else None
        rec["top1"] = v.kind == "node" and tgt == case["truth_node"]
        rec["in_cone"] = v.kind == "node" and tgt is not None and case["truth_node"] in cone(tgt, ctx.trace)
    return rec


async def run(a: argparse.Namespace) -> None:
    blamer = Blamer(llm=BlamerAgent(config=HELPER), pass_threshold=PASS)
    for suite in a.suites:
        name = res(f"{W}_cases.{suite}")
        done = _read(name, {})
        first = _read(res(f"{W}_cases.{suite}", ""), {})  # a tagged re-measure keeps the original failing cases
        samples, canary = plan(suite)
        print(suite, "case samples", samples, "canary", canary, flush=True)
        wf, train = await seed_wf(suite), {s.id: s for s in datasets.load(suite, "train")}
        base, start = snapshot(wf), _lines(cassette_path(suite))
        todo = [c for c in catalog(suite, samples) if a.force or c["id"] not in done]
        todo = [c for c in todo if not a.only or any(k in c["id"] for k in a.only)]
        todo = [c for c in todo if not TAG or first.get(c["id"], {}).get("failing")]
        async with criterion(suite) as crit:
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
                    _write(name, done)
            judge = crit.criteria[0].judge_usage.cost_microusd
        spend = {"cassette_microusd": spent(cassette_path(suite), start), "judge_microusd": judge}
        print(suite, "spend", spend, flush=True)
        _write(f"{W}_spend.run.{suite}.{int(time.time())}.json", spend)


# -- phase: repair ----------------------------------------------------------------------------
def repair_pick(cases: list[dict[str, Any]], n: int = REPAIR_N) -> list[str]:
    """Failing actionable cases, round-robin over (suite, template), the groups interleaved across suites in catalog
    order (so every suite is reached before the cap): blind to the blame verdict."""
    groups: dict[tuple[str, str], list[str]] = {}
    for c in cases:
        if c["truth"] == "node" and c.get("failing") and "crash" not in c and not tainted(c):
            groups.setdefault((c["suite"], c["template"]), []).append(c["id"])
    per_suite = [[g for (s, _), g in groups.items() if s == suite] for suite in SUITES]
    order = [g for row in zip_longest(*per_suite) for g in row if g is not None]
    out, rnd = [], 0
    while len(out) < n and any(len(g) > rnd for g in order):
        out += [g[rnd] for g in order if len(g) > rnd][: n - len(out)]
        rnd += 1
    return out


def _all_cases(tag: str | None = None) -> dict[str, dict[str, Any]]:
    return {k: v for s in SUITES for k, v in _read(res(f"{W}_cases.{s}", tag), {}).items()}


async def do_repair(a: argparse.Namespace) -> None:
    cases = _all_cases("")  # a tagged re-run repairs the same cases as the original
    pick = set(a.ids or repair_pick(list(cases.values())))
    blamer = Blamer(llm=BlamerAgent(config=HELPER), pass_threshold=PASS)
    rewriter = RewriteAgent(config=HELPER)
    for suite in a.suites:
        name = res(f"{W}_repair.{suite}")
        done = _read(name, {})
        _, canary_ids = plan(suite)
        train = datasets.load(suite, "train")
        by_id = {s.id: s for s in train}
        canary = [by_id[i] for i in canary_ids]
        guard = LeakageGuard.from_samples(train)
        todo = [c for c in cases.values() if c["suite"] == suite and c["id"] in pick]
        print(suite, "repair", [c["id"] for c in todo], "canary", canary_ids, flush=True)
        wf = await seed_wf(suite)
        seed_snap, start = snapshot(wf), _lines(cassette_path(suite))
        async with criterion(suite) as crit:
            with cassette_context(cassette_path(suite), "record_missing"):
                seed_can = await evaluate(wf, canary, crit, concurrency=4)
            for c in todo:
                if c["id"] in done and not a.force:
                    continue
                p = dict(wf.named_parameters())[c["param"]]
                p.write(edit_for(c)(copy.deepcopy(p.read())))
                before, pinned = snapshot(wf), wf.all_pinned_rules()
                t0, events = time.monotonic(), []
                try:
                    with cassette_context(cassette_path(suite), "record_missing"):
                        base_can = await evaluate(wf, canary, crit, concurrency=4)  # the perturbed (pre-repair) workflow
                    rep = await repair(wf, by_id[c["sample"]], criterion=crit, blamer=blamer, rewriter=rewriter,
                                       guard=guard, canary=canary, critique=c["critique"], pass_threshold=PASS,
                                       cassette_path=cassette_path(suite), on_event=events.append)  # fmt: skip
                    after, pinned_after = snapshot(wf), wf.all_pinned_rules()
                    changed = [k for k in after if after[k] != before[k]]
                    blamed = rep.blame.target_paths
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
                _write(name, done)
            judge = crit.criteria[0].judge_usage.cost_microusd
        _write(f"{W}_spend.repair.{suite}.{int(time.time())}.json",
               {"cassette_microusd": spent(cassette_path(suite), start), "judge_microusd": judge})


# -- phase: report ----------------------------------------------------------------------------
STRUCTURAL = ("data_gap", "control_flow", "external_service", "no_fault")


def _pct(a: int, b: int) -> float | None:
    return None if not b else round(100 * a / b, 1)


def _pr(cases: list[dict[str, Any]], kinds: tuple[str, ...]) -> dict[str, Any]:
    """Precision / recall of predicting exactly `truth` over `kinds` (pooled when several)."""
    pred = [c for c in cases if c["pred"] in kinds]
    true = [c for c in cases if c["truth"] in kinds]
    hit = sum(c["pred"] == c["truth"] for c in true)
    return {"precision_pct": _pct(sum(c["pred"] == c["truth"] for c in pred), len(pred)), "recall_pct": _pct(hit, len(true)),
            "tp": hit, "predicted": len(pred), "true": len(true)}  # fmt: skip


def metrics(cases: list[dict[str, Any]]) -> dict[str, Any]:
    act = [c for c in cases if c["truth"] == "node"]
    return {
        "n": len(cases), "actionable": len(act), "structural": len(cases) - len(act),
        "top1_pct": _pct(sum(c["top1"] for c in act), len(act)),
        "cone_pct": _pct(sum(c["in_cone"] for c in act), len(act)),
        "abstention_per_kind": {k: _pr(cases, (k,)) for k in STRUCTURAL},
        "abstention_pooled_4_kinds": _pr(cases, STRUCTURAL),
        "confusion": {t: dict(Counter(c["pred"] for c in cases if c["truth"] == t)) for t in ("node", *STRUCTURAL)},
        "per_node": {n: f"{sum(c['top1'] for c in act if c['truth_node'] == n)}/{sum(c['truth_node'] == n for c in act)}"
                     for n in sorted({c["truth_node"] for c in act})},
    }  # fmt: skip


def _heuristic(c: dict[str, Any]) -> dict[str, Any]:
    """Case re-scored with the $0 no-LLM verdict."""
    h, n = c["heuristic"], c.get("truth_node")
    return {**c, "pred": h["kind"], "top1": h["kind"] == "node" and h["target"] == n,
            "in_cone": h["kind"] == "node" and h["target"] == n}


INJECTED = ("upstream search unavailable", "upstream tabular service unavailable")  # this script's own 503s


def tainted(c: dict[str, Any]) -> bool:
    """A non-external_service case whose run hit a real (not injected) service outage: its truth label is void."""
    errs = [e for _, e in c.get("error_frames") or []] + [c.get("run_error") or ""]
    return c["truth"] != "external_service" and any(_EXTERNAL.search(e) and not any(i in e for i in INJECTED) for e in errs)


def report(a: argparse.Namespace) -> None:
    cases = _all_cases()
    _write(res(f"{W}_cases"), cases)
    allc = list(cases.values())
    ran = [c for c in allc if "crash" not in c and not tainted(c)]
    blamed = [c for c in ran if c.get("failing")]
    misses = [{"id": c["id"], "truth": c.get("truth_node") or c["truth"], "pred": c["pred"],
               "target": (c["verdict"]["target_paths"] or [None])[0], "tag": c["verdict"]["failure_tag"],
               "evidence_lacks_gold": c["evidence_lacks_gold"], "why": c["verdict"]["rationale"][:240]}
              for c in blamed if (c["truth"] == "node" and not c["top1"]) or (c["truth"] != "node" and c["pred"] != c["truth"])]
    rp = {k: v for s in SUITES for k, v in _read(res(f"{W}_repair.{s}"), {}).items()}
    _write(res(f"{W}_repair"), rp)
    rp_ok = [r for r in rp.values() if "crash" not in r]
    # live spend = every LLM/decision effect recorded into the copies since `cp` (seed, runs, repairs) + logged
    # enterpriserag judge calls; budget-capped control_flow runs are unrecorded (live, <= their cap each)
    spend: dict[str, Any] = {s: spent(cassette_path(s), COPIED_LINES[s]) for s in SUITES}
    spend["judge_microusd_logged"] = sum(json.loads(f.read_text())["judge_microusd"] for f in RESULTS.glob(f"{W}_spend.*.json"))
    spend["judge_lines_recorded"] = _lines(harness.CASSETTES / f"{W}.judge.jsonl") - JUDGE_LINES  # frames judge: $0 bridge cost
    spend["control_flow_caps_microusd"] = sum(c.get("budget") or 0 for c in ran if c["truth"] == "control_flow")
    out = {
        "generated": dict(Counter(f"{c['suite']}:{c['truth']}:round{c.get('round', 1)}" for c in allc)),
        "blamed_by_kind": dict(Counter(c["truth"] for c in blamed)),
        "blamed_by_suite_kind": dict(Counter(f"{c['suite']}:{c['truth']}" for c in blamed)),
        "planted_but_passing_excluded": dict(Counter(f"{c['suite']}:{c['template']}" for c in ran
                                                     if c["truth"] == "node" and not c.get("failing"))),
        "planted_failing": dict(Counter(f"{c['suite']}:{c['template']}" for c in blamed if c["truth"] == "node")),
        "structural_not_failing": [c["id"] for c in ran if c["truth"] != "node" and not c.get("failing")],
        "crashed": {c["id"]: c["crash"] for c in allc if "crash" in c},
        "infra_tainted_excluded": [c["id"] for c in allc if "crash" not in c and tainted(c)],  # real live 503s
        "all": metrics(blamed),
        "baseline_no_llm_heuristic": metrics([_heuristic(c) for c in blamed]),
        "by_suite": {s: metrics([c for c in blamed if c["suite"] == s]) for s in SUITES},
        "evidence_lacks_gold_true": dict(Counter(f"{c['truth']}:{c['evidence_lacks_gold']}" for c in blamed)),
        "no_fault_deterministic_on_real_outcome": dict(Counter(c.get("deterministic_on_real_outcome") for c in blamed
                                                               if c["truth"] == "no_fault")),
        "misses": misses,
        "repair": {
            "n": len(rp), "picked_by": "repair_pick (round-robin over (suite, template), verdict-blind)",
            "crashed": [r["case"] for r in rp.values() if "crash" in r],
            "blamed_correct": sum(r["blamed_ok"] for r in rp_ok), "accepted": sum(r["accepted"] for r in rp_ok),
            "fixed": sum(r["fixed"] for r in rp_ok), "rolled_back": sum(not r["accepted"] and not r["abstained"] for r in rp_ok),
            "abstained": sum(r["abstained"] for r in rp_ok), "planted_removed": sum(r["planted_removed"] for r in rp_ok),
            "collateral_edits": sum(len(r["collateral"]) for r in rp_ok),
            "canary_regressions_promoted": sum(len(r["canary_regressions"]) for r in rp_ok if r["accepted"]),
            "canary_regressions_caught_in_rejected": sum(len(r["canary_regressions"]) for r in rp_ok if not r["accepted"]),
            "edited_paths": dict(Counter(p for r in rp_ok for p in r["changed_params"])),
            "pinned_intact": f"{sum(r['pinned_intact'] for r in rp_ok)}/{len(rp_ok)}",
        },
        "spend_microusd": spend,
    }  # fmt: skip
    _write(res(f"{W}_report"), out)
    print(json.dumps({k: v for k, v in out.items() if k != "misses"}, indent=1))
    for m in misses:
        print(json.dumps(m))


async def _report(a: argparse.Namespace) -> None:
    report(a)


PHASES = {"probe": probe, "seed": seed, "run": run, "repair": do_repair, "report": _report}

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=PHASES)
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--suites", nargs="+", default=list(SUITES))
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--only", nargs="*", default=[])
    ap.add_argument("--ids", nargs="*", default=[])
    ap.add_argument("--tag", default="")
    ap.add_argument("--lanes", type=int, default=2, help="per-lane concurrency cap (Knowledge and every model lane)")
    args = ap.parse_args()
    TAG = args.tag
    SLOTS.limits.update(dict.fromkeys([*SLOTS.limits, "knowledge"], args.lanes))
    slots.DEFAULT_LIMIT = args.lanes  # lanes not listed in `SLOTS.limits` too
    asyncio.run(PHASES[args.phase](args))
