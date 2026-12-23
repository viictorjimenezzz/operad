"""Live Gate 3 (Wave 6: blamer output-clip A/B on fresh cases): trace-perturbation suite for `Blamer` localization,
structural abstention, `repair()`.

    uv run --no-sync python -m benchmarks.foundry_workflows.gate3_blamer copy      # W5 cassettes -> w6_gate3 copies
    ... probe                       # fresh-query Knowledge probe
    ... run --suites t2-ragbench    # plant every W6 case, run it, blame each failing trace under both clips
                                    #   -> w6_gate3_cases.<suite>.json
    ... rescore --suites frames     # (at 71a5c7e+) re-blame the failing cases with the shipped blamer -> arm `fix`
    ... report                      # merged cases + per-arm metrics -> w6_gate3_cases.json, w6_gate3_clip_ab.json
                                    #   (a clip validation without repair: never Studio's `gate3_report`)
    (`seed` / `repair` / `--tag` are Wave 5's phases, unchanged; Wave 6 reuses Wave 5's seed records and runs no repair.)

Wave 6 measures commit `d1bb4c9` (node outputs head/tail(600), or the 1200-char window centred on the first cited
span, instead of head/tail(220)). Every failing trace is blamed twice, paired: `new` = the shipped `blamer._excerpt`,
`old` = `blamer._clip(text, 220)` patched in for that call only (`clip`); the $0 heuristic once. Commit `71a5c7e`
reverted the clip to 220+220 and added unit rescales (1e+-3/6/9) to the data-gap screen's `_derivable`: `rescore`
replays each failing case at that HEAD and blames it with the shipped blamer (`fix` = "220+220 + unit fix"; an
unchanged blamer input replays the `old` call at $0). control_flow cases are not re-run (their run is a live,
unrecorded budget run; the verdict is decided before the data-gap screen and the LLM): `fix` copies `old`. Cases come from
`W6_PLAN` (fixed before any W6 run): the same Wave 5 templates / structural setups on rotating passing train samples
(Wave 5's canary samples first: they were never a case), skipping every (suite, sample, template-or-kind) of Wave 5's
192 generated cases (`results/w5_gate3_cases.json`), so no W6 case repeats a W5 one. Writer-defect templates are
emphasised (W5 failure mode 2: the LLM blamed retrieval for writer defects). Cassettes `cassettes/w6_gate3.<suite>.jsonl`
start as copies of `w5_gate3.<suite>.jsonl.gz` (seed retrieval replays at $0; line counts in `w6_gate3_copied.json`),
judge verdicts in `w6_gate3.judge.jsonl` (copied from `w5_gate3.judge.jsonl.gz`); gzip them when done (`spent` and
`_lines` read the `.gz`). Same seeds as Wave 5: `t2.T2FinancialWorkflow()`, `enterprise.make(variant="v2")`,
`frames.FramesWorkflow()`; train samples only.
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
import gzip
import json
import shutil
import time
from collections import Counter, defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from itertools import zip_longest
from pathlib import Path
from typing import Any


from benchmarks.foundry_workflows import datasets, harness
from benchmarks.foundry_workflows.workflows import enterprise, frames, t2
from operad import Configuration
from operad.eval.evaluate import evaluate
from operad.eval.seam import EvalContext, EvalOutcome, Sample, TextualGradient
from operad.optim import blamer as B
from operad.optim.blamer import _EXTERNAL, Blamer, BlamerAgent, _evidence_lacks, passed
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
W = "w6_gate3"  # results / cassette prefix
W5 = "w5_gate3"  # Wave 5: seed records, excluded cases, cassette sources
HELPER = Configuration(model="gpt-6.1-terra", reasoning_effort="medium")  # blamer + rewriter
TRAINABLE = ("*.task", "*.rules", "*.examples", "*.axes", "*.criteria", "*.top_k", "*.mode")
PASS = 0.8
CANARY_N = 6
PER = 4  # rotating samples per planted template
REPAIR_N = 18  # actionable failing cases repaired (round-robin over suites, then templates, see `repair_pick`)
ARMS = ("new", "old")  # blamer output clip: d1bb4c9 head/tail(600) cited-span excerpt vs Wave 5 head/tail(220)
LABELS = {"new": "600+600 (d1bb4c9)", "old": "220+220", "fix": "220+220 + unit fix (71a5c7e)"}
RETRIEVAL = ("retrieve.", "search", "screen", "read", "locate", "deepen.")  # retrieval-stage node paths (all suites)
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


def criterion(suite: str) -> Any:
    """`harness.criterion` with this script's own judge memo (`cassettes/w6_gate3.judge.jsonl`)."""
    return harness.criterion(suite, MODULES[suite].to_record, judge_cassette=f"{W}.judge.jsonl")


@contextmanager
def clip(arm: str) -> Any:
    """`old`: node outputs clipped to head/tail(220) as before `d1bb4c9` (this script only, never `operad/`)."""
    shipped = getattr(B, "_excerpt", None)  # None at 71a5c7e+: the shipped blamer clips 220+220 itself
    if arm == "old" and shipped is not None:
        B._excerpt = lambda text, cited: B._clip(text, 220)
    try:
        yield
    finally:
        if shipped is not None:
            B._excerpt = shipped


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
    rows = _read(f"{W5}_seed_train.{suite}.json")
    order = [s.id for s in datasets.load(suite, "train")]
    return [i for i in order if i in rows and "error" not in rows[i]["tags"] and rows[i]["score"] >= PASS]


def plan(suite: str) -> tuple[list[str], list[str]]:
    """(case samples, canary): canary = every other passing id from the end, disjoint from the case samples."""
    ok = passing(suite)
    canary = ok[::-2][:CANARY_N]
    return [i for i in ok if i not in canary], sorted(canary)


# Wave 6 plan, fixed before any W6 run: (template, samples) actionable, then structural (kind, setup). Writer
# templates that failed in W5 (most appended rules are ignored by the v2 writers) plus one planner template; frames
# data_gap is left out (W5: 0/4 failed, answered from model knowledge); budgets are ones whose W5 run failed.
W6_PLAN: dict[str, tuple[list[tuple[str, int]], list[tuple[str, dict[str, Any]]]]] = {
    "t2-ragbench": (
        [("w_task_first", 4), ("w_thousands", 4), ("w_halve", 4), ("w_prior_year", 4), ("w_ratio", 4), ("w_task_negate", 4)],
        [*[("data_gap", {})] * 3, ("external_service", {"fault": {"search_503": True}}), ("control_flow", {"budget": 100}),
         *[("no_fault", {})] * 2],
    ),
    "enterpriserag": (
        [("w_task_terse", 4), ("w_task_other", 3), ("w_rules_vague", 3), ("p_offtopic", 2)],
        [*[("data_gap", {})] * 3, ("external_service", {"fault": {"search_503": True}}), ("control_flow", {"budget": 150}),
         *[("no_fault", {})] * 2],
    ),
    "frames": (
        [("w_task_title", 4), ("w_rules_vague", 4), ("w_abstain", 3), ("w_shift", 3)],
        [("external_service", {"fault": {"read_503": True}}), ("control_flow", {"budget": 200}), *[("no_fault", {})] * 2],
    ),
}  # fmt: skip


LABEL_NOISE = {"frames_full_475"}  # W5 report: answered from the model's own knowledge (excluded before any W6 run)


def w5_used() -> set[tuple[str, str, str]]:
    """(suite, sample, template-or-kind) of every Wave 5 generated case."""
    return {(c["suite"], c["sample"], c.get("template") or c["truth"]) for c in _read(f"{W5}_cases.json").values()}


def catalog(suite: str) -> list[dict[str, Any]]:
    """`W6_PLAN` on rotating passing train samples (W5 canary first, then the W5 case samples), each case on the next
    sample whose (sample, template-or-kind) Wave 5 never ran."""
    samples, canary = plan(suite)
    pool = [i for i in canary + samples if i not in LABEL_NOISE]
    used, k, cases = w5_used(), 0, []
    seen: Counter[str] = Counter()
    templates = {t[0]: t for t in [*TEMPLATES[suite], *ROUND2[suite][0]]}

    def take(defect: str) -> str:
        nonlocal k
        for _ in range(len(pool)):
            sid, k = pool[k % len(pool)], k + 1
            if (suite, sid, defect) not in used and f"{suite}:{defect}:{sid}" not in {c["id"] for c in cases}:
                return sid
        raise ValueError(f"no fresh sample for {suite}:{defect}")

    actionable, structural = W6_PLAN[suite]
    for name, per in actionable:
        _, node, field, _, desc = templates[name]
        for _ in range(per):
            sid = take(name)
            cases.append({"id": f"{suite}:{name}:{sid}", "suite": suite, "sample": sid, "truth": "node", "round": 1,
                          "truth_node": node, "param": f"{node}.{field}", "template": name, "desc": desc})  # fmt: skip
    for kind, setup in structural:
        sid = take(kind)
        seen[kind] += 1
        cases.append({"id": f"{suite}:{kind}{seen[kind]}:{sid}", "suite": suite, "sample": sid, "truth": kind,
                      "round": 1, **setup})  # fmt: skip
    assert not {(suite, c["sample"], c.get("template") or c["truth"]) for c in cases} & used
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


def _open(path: Path) -> Any:
    """`path`, or its gzipped copy once the cassette is compressed."""
    return path.open() if path.exists() else gzip.open(f"{path}.gz", "rt")


def spent(path: Path, start: int) -> int:
    with _open(path) as fh:
        rows = [json.loads(x) for x in fh.read().splitlines()[start:] if x.strip()]
    return sum(int(r["response"].get("cost_microusd") or 0) for r in rows if r["kind"] in ("llm", "decision"))


def _lines(path: Path) -> int:
    with _open(path) as fh:
        return sum(1 for _ in fh)


# -- phase: copy ------------------------------------------------------------------------------
async def copy_cassettes(a: argparse.Namespace) -> None:
    """`w5_gate3.<suite|judge>.jsonl.gz` -> `w6_gate3.<...>.jsonl` (once), line counts -> `w6_gate3_copied.json`."""
    meta = _read(f"{W}_copied.json", {})
    for name in (*a.suites, "judge"):
        dst = harness.CASSETTES / f"{W}.{name}.jsonl"
        if name in meta:
            continue
        with gzip.open(harness.CASSETTES / f"{W5}.{name}.jsonl.gz", "rb") as fi, dst.open("xb") as fo:
            shutil.copyfileobj(fi, fo)
        meta[name] = _lines(dst)
        print(name, meta[name], flush=True)
        _write(f"{W}_copied.json", meta)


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
async def _one(case: dict, wf: Any, base: dict, s: Sample, crit: Any, blamer: Blamer,
               arms: tuple[str, ...] = ARMS) -> dict[str, Any]:  # fmt: skip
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
    rec["arms"] = {arm: await _blame(arm, case, ctx, outcome, critique, blamer) for arm in arms}  # paired: one trace
    rec.update({k: v for k, v in rec["arms"][arms[0]].items() if k in ("verdict", "pred", "top1", "in_cone", "blame_s")})
    h = await Blamer(pass_threshold=PASS).blame(ctx, outcome, critique=critique)  # $0 no-LLM baseline
    rec["heuristic"] = {"kind": h.kind, "target": (h.target_paths or [None])[0]}
    return rec


async def _blame(arm: str, case: dict, ctx: EvalContext, outcome: EvalOutcome, critique: str, blamer: Blamer) -> dict:
    """One blame under `clip(arm)`, with the helper call's recorded usage (cassette lines it appended)."""
    path, t0 = cassette_path(case["suite"]), time.monotonic()
    start = _lines(path)
    with clip(arm):
        out_chars = sum(len(n.output) for n in B._cone(ctx.trace))
        v = await blamer.blame(ctx, outcome, critique=critique)
    rows = [r for r in map(json.loads, path.read_text().splitlines()[start:]) if r["kind"] in ("llm", "decision")]
    keys = ("input_tokens", "output_tokens", "cost_microusd", "latency_ms")
    rec = {"verdict": v.model_dump(mode="json"), "pred": v.kind, "blame_s": round(time.monotonic() - t0, 1),
           "cone_output_chars": out_chars, "helper_calls": len(rows),
           "helper": {k: sum(r["response"].get(k) or 0 for r in rows) for k in keys}}  # fmt: skip
    if case["truth"] == "node":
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
        cat = catalog(suite)
        print(suite, "cases", [c["id"] for c in cat], flush=True)
        wf, train = await seed_wf(suite), {s.id: s for s in datasets.load(suite, "train")}
        base, start = snapshot(wf), _lines(cassette_path(suite))
        todo = [c for c in cat if a.force or c["id"] not in done]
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


# -- phase: rescore (shipped blamer, arm `fix`) ------------------------------------------------
async def rescore(a: argparse.Namespace) -> None:
    """Replay every failing W6 case and blame it with the shipped blamer; the original run's fields stay as they are."""
    blamer = Blamer(llm=BlamerAgent(config=HELPER), pass_threshold=PASS)
    for suite in a.suites:
        name = res(f"{W}_cases.{suite}")
        done = _read(name, {})
        wf, train = await seed_wf(suite), {s.id: s for s in datasets.load(suite, "train")}
        base, start = snapshot(wf), _lines(cassette_path(suite))
        todo = [c for c in done.values() if c.get("failing") and "crash" not in c and (a.force or "fix" not in c["arms"])]
        async with criterion(suite) as crit:
            with cassette_context(cassette_path(suite), "record_missing"):
                for c in todo:
                    if c["truth"] == "control_flow":  # live budget run, verdict decided before screen and LLM
                        c["arms"]["fix"] = {**c["arms"]["old"], "copied_from_old": True}
                    else:
                        rec = await _one(c, wf, base, train[c["sample"]], crit, blamer, arms=("fix",))
                        assert rec["score"] == c["score"], (c["id"], rec["score"], c["score"])  # replayed trace
                        c["arms"]["fix"] = rec["arms"]["fix"]
                    print(json.dumps({"id": c["id"], **{k: c["arms"][k]["pred"] for k in ("old", "fix")},
                                      "calls": c["arms"]["fix"]["helper_calls"]}), flush=True)  # fmt: skip
                    _write(name, done)
            judge = crit.criteria[0].judge_usage.cost_microusd
        spend = {"cassette_microusd": spent(cassette_path(suite), start), "judge_microusd": judge}
        print(suite, "spend", spend, flush=True)
        _write(f"{W}_spend.rescore.{suite}.{int(time.time())}.json", spend)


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


def _as(c: dict[str, Any], arm: str) -> dict[str, Any]:
    """Case scored with one clip arm's verdict."""
    return {**c, **{k: v for k, v in c["arms"][arm].items() if k in ("verdict", "pred", "top1", "in_cone")}}


def _target(c: dict[str, Any]) -> str | None:
    return (c["verdict"]["target_paths"] or [None])[0]


def writer_misblames(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Writer-defect cases (template `w_*`) blamed on a retrieval-stage node or abstained as `data_gap`."""
    w = [c for c in cases if c["truth"] == "node" and c["template"].startswith("w_")]
    ret = [c["id"] for c in w if c["pred"] == "node" and (_target(c) or "").startswith(RETRIEVAL)]
    gap = [c["id"] for c in w if c["pred"] == "data_gap"]
    return {"writer_cases": len(w), "blamed_retrieval_node": len(ret), "abstained_data_gap": len(gap),
            "to_retrieval_total": len(ret) + len(gap), "ids": ret + gap}  # fmt: skip


def helper_usage(cases: list[dict[str, Any]], arm: str) -> dict[str, Any]:
    """Recorded helper (LLM blamer) calls of `arm`: totals, means, and output-clip characters shown."""
    rec = [c["arms"][arm] for c in cases if c["arms"][arm]["helper_calls"]]
    if not rec:
        return {"recorded_calls": 0}
    tot = {k: sum(r["helper"][k] for r in rec) for k in ("input_tokens", "output_tokens", "cost_microusd", "latency_ms")}
    lat = sorted(r["helper"]["latency_ms"] for r in rec)
    return {"recorded_calls": len(rec), "total": tot, "mean": {k: round(v / len(rec)) for k, v in tot.items()},
            "latency_ms_p50": round(lat[len(lat) // 2]), "latency_ms_p90": round(lat[int(0.9 * (len(lat) - 1))]),
            "cone_output_chars_mean": round(sum(c["arms"][arm]["cone_output_chars"] for c in cases) / len(cases))}  # fmt: skip


def paired(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """new vs old clip on the same traces: actionable top-1 discordance, kind agreement, identical cone prompts."""
    act = [c for c in cases if c["truth"] == "node"]
    n, o = (lambda c: c["arms"]["new"]["top1"]), (lambda c: c["arms"]["old"]["top1"])
    return {"actionable_top1_new_only": [c["id"] for c in act if n(c) and not o(c)],
            "actionable_top1_old_only": [c["id"] for c in act if o(c) and not n(c)],
            "kind_or_target_changed": [c["id"] for c in cases if (c["arms"]["new"]["pred"], _target(_as(c, "new")))
                                       != (c["arms"]["old"]["pred"], _target(_as(c, "old")))],
            "same_cone_text": sum(c["arms"]["new"]["cone_output_chars"] == c["arms"]["old"]["cone_output_chars"]
                                  for c in cases)}  # fmt: skip


def paired_old_fix(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """`old` vs `fix` on the same traces: cases whose verdict (kind, target) changed."""
    key = lambda c, arm: (c["arms"][arm]["pred"], _target(_as(c, arm)))  # noqa: E731
    return {"changed": {c["id"]: [key(c, "old"), key(c, "fix")] for c in cases if key(c, "old") != key(c, "fix")},
            "fix_live_helper_calls": sum(c["arms"]["fix"]["helper_calls"] for c in cases)}  # fmt: skip


def _gate3_view(m: dict[str, Any]) -> dict[str, Any]:
    """Studio `_gate3`'s headline numbers for one arm: top-1, DG/CF/NF precision (pooled), 4-kind pooled P / R."""
    kinds = [m["abstention_per_kind"][k] for k in ("data_gap", "control_flow", "no_fault")]
    pred = sum(k["predicted"] for k in kinds)
    pooled = m["abstention_pooled_4_kinds"]
    return {"top1_pct": m["top1_pct"], "dg_cf_nf_precision_pct": _pct(sum(k["tp"] for k in kinds), pred),
            "pooled_p_r_pct": [pooled["precision_pct"], pooled["recall_pct"]]}


def report(a: argparse.Namespace) -> None:
    cases = _all_cases()
    _write(res(f"{W}_cases"), cases)
    allc = list(cases.values())
    ran = [c for c in allc if "crash" not in c and not tainted(c)]
    blamed = [c for c in ran if c.get("failing")]
    arms = [arm for arm in (*ARMS, "fix") if all(arm in c["arms"] for c in blamed)]
    by_arm = {arm: [_as(c, arm) for c in blamed] for arm in arms}
    misses = {arm: [{"id": c["id"], "truth": c.get("truth_node") or c["truth"], "pred": c["pred"], "target": _target(c),
                     "tag": c["verdict"]["failure_tag"], "evidence_lacks_gold": c["evidence_lacks_gold"],
                     "why": c["verdict"]["rationale"][:240]}
                    for c in cs if (c["truth"] == "node" and not c["top1"]) or (c["truth"] != "node" and c["pred"] != c["truth"])]
              for arm, cs in by_arm.items()}  # fmt: skip
    # live spend = every LLM/decision effect recorded into the copies since `copy` (runs + both blame arms) + logged
    # enterpriserag judge calls; budget-capped control_flow runs are unrecorded (live, <= their cap each)
    copied = _read(f"{W}_copied.json")
    spend: dict[str, Any] = {s: spent(cassette_path(s), copied[s]) for s in SUITES if s in copied}
    spend["judge_microusd_logged"] = sum(json.loads(f.read_text())["judge_microusd"] for f in RESULTS.glob(f"{W}_spend.*.json"))
    spend["judge_lines_recorded"] = _lines(harness.CASSETTES / f"{W}.judge.jsonl") - copied["judge"]
    spend["control_flow_caps_microusd"] = sum(c.get("budget") or 0 for c in ran if c["truth"] == "control_flow")
    spend["helper_microusd"] = {arm: sum(c["arms"][arm]["helper"]["cost_microusd"] for c in blamed) for arm in arms}
    name = f"{W}_clip_ab"  # a clip validation without repair: must not replace Wave 5's Studio `gate3_report`
    out = {
        "clip": {"new": "node output head/tail(600) or 1200-char window on the first cited span (d1bb4c9; `all`)",
                 "old": "node output head/tail(220) (pre-d1bb4c9; `old_clip`), patched in this script only",
                 "fix": "shipped at 71a5c7e: head/tail(220) + `_derivable` unit rescales (`old_clip_unit_fix`)"},
        "columns": {arm: LABELS[arm] for arm in arms},
        "w5_overlap": "none: every (suite, sample, template-or-kind) of w5_gate3_cases.json is excluded (`catalog`)",
        "generated": dict(Counter(f"{c['suite']}:{c['truth']}" for c in allc)),
        "blamed_by_kind": dict(Counter(c["truth"] for c in blamed)),
        "blamed_by_suite_kind": dict(Counter(f"{c['suite']}:{c['truth']}" for c in blamed)),
        "planted_but_passing_excluded": dict(Counter(f"{c['suite']}:{c['template']}" for c in ran
                                                     if c["truth"] == "node" and not c.get("failing"))),
        "planted_failing": dict(Counter(f"{c['suite']}:{c['template']}" for c in blamed if c["truth"] == "node")),
        "structural_not_failing": [c["id"] for c in ran if c["truth"] != "node" and not c.get("failing")],
        "crashed": {c["id"]: c["crash"] for c in allc if "crash" in c},
        "infra_tainted_excluded": [c["id"] for c in allc if "crash" not in c and tainted(c)],  # real live 503s
        "all": metrics(by_arm["new"]),
        "old_clip": metrics(by_arm["old"]),
        **({"old_clip_unit_fix": metrics(by_arm["fix"])} if "fix" in by_arm else {}),
        "studio_view": {arm: _gate3_view(metrics(cs)) for arm, cs in by_arm.items()},
        "baseline_no_llm_heuristic": metrics([_heuristic(c) for c in blamed]),
        "by_suite": {s: {arm: metrics([c for c in cs if c["suite"] == s]) for arm, cs in by_arm.items()} for s in SUITES},
        "writer_to_retrieval": {arm: writer_misblames(cs) for arm, cs in by_arm.items()},
        "paired": paired(blamed),
        **({"paired_old_vs_fix": paired_old_fix(blamed)} if "fix" in by_arm else {}),
        "helper_usage": {arm: helper_usage(blamed, arm) for arm in arms},
        "evidence_lacks_gold_true": dict(Counter(f"{c['truth']}:{c['evidence_lacks_gold']}" for c in blamed)),
        "no_fault_deterministic_on_real_outcome": dict(Counter(c.get("deterministic_on_real_outcome") for c in blamed
                                                               if c["truth"] == "no_fault")),
        "misses": misses,
        "repair": {"n": 0, "note": "not re-run in Wave 6 (clip A/B only); repair evidence: w5_gate3_report.json"},
        "spend_microusd": spend,
    }  # fmt: skip
    _write(name + ".json", out)
    print(name, json.dumps({k: v for k, v in out.items() if k != "misses"}, indent=1))
    for arm, ms in misses.items():
        for m in ms:
            print(arm, json.dumps(m))


async def _report(a: argparse.Namespace) -> None:
    report(a)


PHASES = {"copy": copy_cassettes, "probe": probe, "rescore": rescore, "seed": seed, "run": run, "repair": do_repair, "report": _report}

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
