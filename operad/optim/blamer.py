"""Topological causal `Blamer` (04-SOTA-DESIGN §2.1, C4.3).

Conventions (shared with `pullback`, `rewrite`, `bootstrap`):

- A parameter path is `f"{node_path}.{field}"` (`planner.rules`, `planner.config`, `search.top_k`); a node owns the
  params under `node_path + "."`. Frames are in execution order, a topological order of the DAG; Map/Loop items are
  frames sharing `node_path` with distinct `iteration_or_item_index`.
- `node_kind`: `cognitive` (prompt params), `platform` (Knowledge*/ToolNode: only declared hyperparams), `transform`
  (Select/Fn/auditors) and `composite` (Sequential/Parallel/Router/Guard/Map/Loop) have 0 params. A Router's selector
  is the cognitive child frame `f"{router_path}.selector"`; a Guard (no selector frame) is decided by `_decider`
  (`ConfidenceCascade.escalate` -> `verify`, else `fast`).
- Retrieval evidence is the output of `platform` frames other than `_SERVICES` (model results, not source text).
  Gold key content comes from `gold_answer_text(expected)` only (answer-bearing fields, never ids/metadata).
- Passing is `passed(outcome, threshold)`; `fit`/`repair` resolve the run's bar (`repair.calibrated`) and hand it to
  the blamer and the example miner, so `PASS_THRESHOLD` is only the fallback.
- A node verdict carries a closed `FailureTag`; `backward.TAG_KINDS` maps it to the param kinds it may edit.
- Node views (`_cone`) clip every text to head + " ... " + tail (`_HEAD`; a `_screen` frame: `_SCREEN_HEAD`), so tail
  exception clauses stay visible. The LLM's critique is the outcome's message plus `Per field: k: v; ...`.

Decision (deterministic first, LLM second):
1. Passing or unrated -> `no_fault`. A run paused at an `ApprovalGate` (`ctx.error` starts with `PAUSED`; checked
   first: never a node's fault) -> `control_flow`. An `_external` frame (else run) error -> `external_service` on the
   first failing leaf (frames are parents-first), even when the node then returned an empty result. A `BudgetExceeded`
   frame or run error, or a `_capped` loop that does not `_feeds_cognitive` (its last draft is the answer) ->
   `control_flow`; a capped loop feeding a cognitive consumer is no stop (the LLM critique notes the cap).
2. `_evidence_lacks` -> `data_gap`, unless the LLM returns `no_fault` or blames a node other than a `_wide_search`.
3. The LLM names the earliest defective node (or `no_fault` for purely stylistic critiques); the answer is validated
   against the trace and re-credited (`credit_path`: routers/unfired branches -> the selector or a Guard's decider,
   transforms -> their upstream producer; platform nodes -> the upstream cognitive producer of their query, except
   under `retrieval_miss`). Without an LLM (or on an invalid answer) the earliest leaf the critique names wins, else
   the last cognitive frame; its tag is the first closed tag among `outcome.tags`, else `no_fault`.
"""

from __future__ import annotations

import math
import re
from bisect import bisect_left
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from operad.core.agent import Agent
from operad.utils.errors import GatewayError, KnowledgeError, is_external_error
from operad.eval.seam import PAUSED, EvalContext, EvalOutcome, Leaf, TraceFrame, WorkflowTrace, all_text, as_text

VerdictKind = Literal["node", "data_gap", "control_flow", "external_service", "no_fault"]
FailureTag = Literal[
    "retrieval_miss", "precision_spill", "authority_or_vintage", "schema_or_math", "decision_boundary", "capacity",
    "no_fault",
]  # fmt: skip
FAILURE_TAGS: frozenset[str] = frozenset(FailureTag.__args__)  # type: ignore[attr-defined]
PASS_THRESHOLD = 0.8
STOPWORDS = frozenset(
    "a an the is are was were be been in on of for to by and or if not no at as it its "
    "under what which who how when where why do does did according per that this with "
    "from have has there their they these those will would should shall into than then "
    "about also only such each any all".split()
)
_UPSTREAM = re.compile(r"^(GatewayError|KnowledgeError): (?:gateways_ai|knowledge) (\d+): ")  # `error_text` of a raised outage
_TRANSPORT = re.compile(r"^(?:TimeoutError|\w*(?:Timeout|ReadError|ConnectError|WriteError|NetworkError|RemoteProtocolError)): ")
_TRIMMED = "degraded:"  # `fanout.note_trimmed` on an ok frame (`degraded: trimmed stragglers: N`): partial results, never an outage
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
_WORD = re.compile(r"[a-z][a-z0-9-]*")
_HEAD, _SCREEN_HEAD = 220, 400  # node text; screen prompt/input/criteria and per-field critique
_WIDE = 8  # hits minted by a search node that already cast a wide net (frames record hits, not top_k)
# Answer-bearing keys of a gold record, in priority order (`gold_answer_text`).
ANSWER_KEYS = ("answer", "gold_answer", "answers", "answer_facts", "expected_answer", "final_answer")
_ID_KEY = re.compile(r"(?:^|_)ids?(?:_|$)|^(?:doc|source)", re.I)  # id, *_id(s), id_*, doc*, source*
_SERVICES = frozenset({"PredictNode", "SolveNode"})  # platform nodes whose output is a model result, not evidence
_LOOP_AUDITORS = frozenset({"HopAuditor", "QueryPlanner"})


class BlameVerdict(BaseModel):
    kind: VerdictKind
    target_paths: list[str] = Field(default_factory=list)
    targeted_critiques: dict[str, str] = Field(default_factory=dict)
    failure_tag: str = ""
    rationale: str = ""
    severity: float = 0.0


class NodeView(BaseModel):
    path: str
    kind: str = Field(description="node_kind[/composite_kind], or `unfired` for a branch that did not run.")
    frames: int = Field(description="Executions of this node (>1 for Map/Loop items).")
    input: str = ""
    output: str = ""
    prompt: str = Field(default="", description="Full prompt sent (head ... tail).")


class BlameInput(BaseModel):
    input: str
    predicted: str
    expected: str
    critique: str
    evidence_lacks_gold: bool = Field(
        description="True when retrieved evidence does not contain the expected answer's key content."
    )
    nodes: list[NodeView] = Field(description="Executed nodes in topological order, unfired branches after their router.")


class BlameDecision(BaseModel):
    kind: Literal["node", "data_gap", "no_fault"]
    node_path: str = ""
    critique: str = Field(default="", description="What the blamed node must change, phrased generally.")
    failure_tag: FailureTag = Field(
        default="no_fault",
        description=(
            "retrieval_miss: evidence never retrieved (query or top_k/mode); precision_spill: right evidence, extra or "
            "over-broad spans kept; authority_or_vintage: superseded, inactive or non-authoritative source used; "
            "schema_or_math: wrong field, unit, table or arithmetic; decision_boundary: a choice/screen/threshold "
            "misjudged; capacity: the node reasoned too shallowly; no_fault: none of these."
        ),
    )
    rationale: str = ""


class BlamerAgent(Agent[BlameInput, BlameDecision]):
    """Default LLM blamer; build it with a `Configuration` and pass it as `Blamer(llm=...)`."""

    input = BlameInput
    output = BlameDecision
    role = "You localize the root cause of a failing multi-node workflow run."
    task = "Walk the nodes in order and name the earliest node whose output was defective given its input."
    rules = (
        "Return `no_fault` when the critique is purely stylistic or subjective.",
        "Return `data_gap` when `evidence_lacks_gold` is true and the retrieval queries/SQL already reasonably "
        "targeted the question's entities, topic, and period (do not speculate about hypothetical broader queries "
        "unless a query is clearly off-topic or missing key entities/periods).",
        "Blame a router (or its unfired branch) when the wrong branch fired.",
        "Blame a retrieval node only when its knobs (top_k, mode) lost the evidence; a bad query blames its writer.",
        "Pick `failure_tag` from its closed list.",
        "`node_path` must be copied exactly from `nodes`.",
    )


def passed(outcome: EvalOutcome, threshold: float) -> bool:
    return not outcome.veto and outcome.score >= threshold


def gold_answer_text(expected: Any) -> str:
    """Answer-bearing text of a gold record (shared by the data-gap screen and `LeakageGuard` gold numbers).

    A str is itself; a mapping (a BaseModel via `model_dump`) yields its first non-empty `ANSWER_KEYS` value
    (non-str values as JSON), else the string leaves of every value whose key is not id-like (`id`, `*_id`,
    `*_ids`, `id_*`, `doc*`, `source*`); anything else is `as_text`.
    """
    if isinstance(expected, BaseModel):
        expected = expected.model_dump(mode="json")
    if isinstance(expected, Mapping):
        key = next((k for k in ANSWER_KEYS if expected.get(k) not in (None, "", [], {})), None)
        if key is not None:
            return as_text(expected[key])
        return all_text([v for k, v in expected.items() if not _ID_KEY.search(str(k))])
    return as_text(expected)


def numbers(text: str) -> set[str]:
    return {format(Decimal(m.replace(",", "")).normalize(), "f") for m in _NUMBER.findall(text)}


def upstream(path: str, trace: WorkflowTrace, kinds: Iterable[str]) -> str | None:
    """Nearest executed ancestor of `path` (via `edges`) whose node_kind is in `kinds`."""
    kind_of = {f.node_path: f.node_kind for f in trace.frames}
    wanted, queue, seen = set(kinds), [path], {path}
    while queue:
        cur = queue.pop(0)
        for up, down in trace.edges:
            if down == cur and up not in seen:
                if kind_of.get(up) in wanted:
                    return up
                seen.add(up)
                queue.append(up)
    return None


def _clip(text: str, head: int = _HEAD) -> str:
    return text if len(text) <= 2 * head + 5 else f"{text[:head]} ... {text[-head:]}"


def credit_path(path: str, trace: WorkflowTrace) -> str | None:
    """Map a blamed path to the executed node that owns the fix, or None if invalid."""
    first = _first_frames(trace)
    router = next((r for r, bs in trace.unfired.items() if path in bs), None)
    if router is None and path in first and first[path].composite_kind == "router":
        router = path
    if router is not None:
        selector = f"{router}.selector" if router else "selector"
        path = selector if selector in first else _decider(router, trace)
        if path is None:
            return None
    frame = first.get(path)
    if frame is None or frame.node_kind == "composite":
        return None
    if frame.node_kind == "transform":
        return upstream(path, trace, ("cognitive", "platform"))
    return path


@dataclass(frozen=True)
class Blamer:
    llm: Leaf | None = None
    pass_threshold: float = PASS_THRESHOLD

    async def blame(self, ctx: EvalContext, outcome: EvalOutcome, *, critique: str | None = None) -> BlameVerdict:
        trace, critique = ctx.trace, critique or outcome.gradient.message
        severity = 1.0 if outcome.veto else min(1.0, max(0.0, 1.0 - outcome.score))
        frames = list(trace.frames)

        def abstain(kind: VerdictKind, paths: Iterable[str] = (), why: str = "") -> BlameVerdict:
            sev = 0.0 if kind == "no_fault" else severity
            return BlameVerdict(kind=kind, target_paths=list(dict.fromkeys(paths)), failure_tag=kind, rationale=why, severity=sev)

        if passed(outcome, self.pass_threshold):
            return abstain("no_fault", why="outcome passed")
        if math.isnan(outcome.score) and not outcome.veto:
            return abstain("no_fault", why="unrated outcome: no rating, no blame")
        if ctx.error and ctx.error.startswith(PAUSED):  # awaiting a human decision: no node failed
            return abstain("control_flow", why=ctx.error)
        hits = [f for f in frames if f.error and _external(f.error)]
        if hits:
            f = next((h for h in hits if h.node_kind != "composite"), hits[-1])
            return abstain("external_service", [f.node_path], f.error)
        if ctx.error and _external(ctx.error):  # raised before any frame recorded it
            return abstain("external_service", why=ctx.error)
        capped = [f for f in frames if _capped(f)]
        for f in frames:
            if _halted(f) or (_capped(f) and not _feeds_cognitive(f.node_path, trace)):
                return abstain("control_flow", [f.node_path], as_text(f.output_dump))
        if ctx.error and "BudgetExceeded" in ctx.error:
            return abstain("control_flow", why=ctx.error)

        platform = [f for f in frames if f.node_kind == "platform" and f.node_class not in _SERVICES]
        gap = _evidence_lacks(ctx.expected, platform, question=ctx.input)
        early = _early_loop_auditor(frames) if gap else None
        decision = None
        if self.llm is not None:
            fields = "; ".join(f"{k}: {v}" for k, v in outcome.gradient.by_field.items())
            caps = "".join(f"\nNote: loop `{f.node_path}` hit its iteration cap; downstream nodes used what it gathered."
                           for f in capped)  # fmt: skip
            if early is not None:
                caps += f"\nNote: loop stopped early at `{early.node_path}` while retrieved evidence still lacked the answer."
            x = BlameInput(
                input=as_text(ctx.input),
                predicted=as_text(ctx.predicted),
                expected=as_text(ctx.expected),
                critique=(f"{critique}\nPer field: {_clip(fields, _SCREEN_HEAD)}" if fields else critique) + caps,
                evidence_lacks_gold=gap,
                nodes=_cone(trace),
            )
            decision = BlameDecision.model_validate((await self.llm(x)).response)
            if decision.kind == "no_fault":
                return abstain("no_fault", why=decision.rationale)
        if gap and (decision is None or decision.kind == "data_gap" or _wide_search(decision.node_path, platform, ctx.input)):
            if early is not None:
                early_tag = ("decision_boundary" if isinstance(early.output_dump, Mapping) and early.output_dump.get("sufficient") is True
                             else "retrieval_miss")  # fmt: skip
                note = (
                    (decision.critique if decision and decision.critique else "")
                    or critique
                    or "Loop stopped early before retrieving the required evidence; keep searching with refined bridge queries."
                )
                return BlameVerdict(
                    kind="node",
                    target_paths=[early.node_path],
                    targeted_critiques={early.node_path: note},
                    failure_tag=early_tag,
                    rationale=f"early loop stop at {early.node_path} with missing evidence",
                    severity=severity,
                )
            why = decision.rationale if decision else "gold key content absent from all retrieved evidence"
            return abstain("data_gap", [f.node_path for f in platform], why)

        tag = decision.failure_tag if decision else next((t for t in outcome.tags if t in FAILURE_TAGS), "no_fault")
        target = _resolve(decision.node_path, trace, tag) if decision else None
        why = decision.rationale if target else "heuristic: earliest named leaf, else last cognitive node"
        if target is None:
            target = _resolve(_named_or_last(frames, " ".join([critique, *outcome.tags])), trace, tag)
        if target is None:
            return abstain("no_fault", why="no blameable node in trace")
        note = (decision.critique if decision else "") or critique or why
        return BlameVerdict(
            kind="node",
            target_paths=[target],
            targeted_critiques={target: note},
            failure_tag=tag,
            rationale=why,
            severity=severity,
        )


def _decider(guard: str, trace: WorkflowTrace) -> str | None:
    """A Guard's choice owner: the latest executed cognitive/platform producer feeding its branches via `edges`, else
    the producer of its latest transform feeder (a $0 check reads what an LLM wrote)."""
    inside = lambda p: p.startswith(f"{guard}.") if guard else True  # noqa: E731  (root: everything is inside)
    feeders = {u for u, d in trace.edges if inside(d) and not inside(u)}
    fed = [f for f in trace.frames if f.node_path in feeders]
    if node := next((f.node_path for f in reversed(fed) if f.node_kind in ("cognitive", "platform")), None):
        return node
    return upstream(fed[-1].node_path, trace, ("cognitive", "platform")) if fed else None


def _first_frames(trace: WorkflowTrace) -> dict[str, TraceFrame]:
    first: dict[str, TraceFrame] = {}
    for f in trace.frames:
        first.setdefault(f.node_path, f)
    return first


def query_writer(path: str, trace: WorkflowTrace) -> str:
    """A platform node's upstream cognitive producer (the writer of its query), if any; else `path`."""
    platform = any(f.node_path == path and f.node_kind == "platform" for f in trace.frames)
    return (upstream(path, trace, ("cognitive",)) or path) if platform else path


def _resolve(path: str | None, trace: WorkflowTrace, tag: str) -> str | None:
    path = credit_path(path, trace) if path else None
    return query_writer(path, trace) if path is not None and tag != "retrieval_miss" else path


def _external(error: str) -> bool:
    """A frame / run `error` text for an upstream outage: the engine's fail-soft `external_service:` stamp, or the
    `error_text` of a raised error that `is_external_error` (status 0/408/429/5xx, timeout, transport). A `degraded:`
    note is never an outage."""
    if error.startswith(_TRIMMED):
        return False
    if error.startswith("external_service:"):
        return True
    if m := _UPSTREAM.match(error):
        return is_external_error((GatewayError if m[1] == "GatewayError" else KnowledgeError)(int(m[2]), ""))
    return bool(_TRANSPORT.match(error))


def _capped(f: TraceFrame) -> bool:
    out = f.output_dump if isinstance(f.output_dump, dict) else {}
    return getattr(f, "converged", None) is False or (f.composite_kind == "loop" and out.get("converged") is False)


def _early_loop_auditor(frames: list[TraceFrame]) -> TraceFrame | None:
    """Cognitive auditor/query-planner inside a `Loop` that stopped early (`not _capped` or `sufficient=True`)."""
    for lf in frames:
        if lf.composite_kind != "loop":
            continue
        prefix = f"{lf.node_path}." if lf.node_path else ""
        children = [f for f in frames if f.node_kind == "cognitive" and f.node_path.startswith(prefix)]
        if not children:
            continue
        if suff := [f for f in children if isinstance(f.output_dump, Mapping) and f.output_dump.get("sufficient") is True]:
            return suff[-1]
        if not _capped(lf):
            auds = [
                f for f in children
                if f.node_class in _LOOP_AUDITORS
                or any(k in f.node_path.rsplit(".", 1)[-1].lower() for k in ("auditor", "planner"))
            ]
            if auds:
                return auds[-1]
    return None


def _halted(f: TraceFrame) -> bool:
    return bool(f.error and "BudgetExceeded" in f.error)


def _feeds_cognitive(path: str, trace: WorkflowTrace) -> bool:
    """An executed cognitive node outside `path`'s subtree is reachable via `edges` from a node inside it."""
    inside = lambda p: not path or p == path or p.startswith(path + ".")  # noqa: E731  (root: everything is inside)
    cognitive = {f.node_path for f in trace.frames if f.node_kind == "cognitive"}
    queue = [d for u, d in trace.edges if inside(u) and not inside(d)]
    seen = set(queue)
    while queue:
        cur = queue.pop(0)
        if cur in cognitive:
            return True
        for u, d in trace.edges:
            if u == cur and d not in seen:
                seen.add(d)
                queue.append(d)
    return False


def _content(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if len(w) > 3 and w not in STOPWORDS}


def _leaves(x: Any) -> str:
    """String and numeric leaves of a dump (table cells are often numbers); never keys or JSON syntax."""
    if isinstance(x, BaseModel):
        x = x.model_dump(mode="json")
    if isinstance(x, Mapping):
        x = list(x.values())
    if isinstance(x, (list, tuple)):
        return "\n".join(_leaves(v) for v in x)
    return x if isinstance(x, str) else str(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else ""


def _evidence_lacks(expected: Any, platform: list[TraceFrame], *, question: Any = None) -> bool:
    """Answer-novel gold key content (content words and numbers not in `question`; numbers alone only
    when the gold has no novel words) < 50% covered by the leaves of all retrieval (`platform`) outputs. A
    numeric-only miss is no gap when every novel gold number is `_derivable` from the evidence's numbers (a
    derived figure never appears verbatim). Cognitive outputs are never evidence: a writer always quotes some
    present number, right or wrong."""
    if expected is None or not platform:
        return False
    gold, asked = gold_answer_text(expected), all_text(question)
    words, nums = _content(gold) - set(_WORD.findall(asked.lower())), numbers(gold) - numbers(asked)
    if not (key := words | nums):
        return False
    evidence = "\n".join(_leaves(f.output_dump) for f in platform)
    present = numbers(evidence)
    if len(key & (present | set(_WORD.findall(evidence.lower())))) / len(key) >= 0.5:
        return False
    if words:
        return True
    pool = sorted({v for v in map(float, present | numbers(asked)) if v and not _label(v)})  # asked: stated operands
    return not all(_derivable(n, pool) for n in nums)


def _label(v: float) -> bool:
    """Integers below 10 ([C1] aliases, ranks, footnotes) and years label evidence; they are never operands."""
    return v.is_integer() and (v < 10 or 1900 <= v <= 2100)


_SCALES = (1.0, 100.0, 0.01)  # percent vs ratio (-25% vs -0.25)
_UNITS = (1e-3, 1e-6, 1e-9, 1e3, 1e6, 1e9)  # thousands / millions / billions (100100000 vs "100.1 million"): direct match only
_UNIT_TOL = 1e-3  # relative: the evidence figure is rounded to its own unit (100.1 million = 100,100,000 +- 0.05%)


def _derivable(gold: str, pool: list[float]) -> bool:
    """Unsigned `gold` is, up to a x100 percent/ratio rescale, a `pool` number or one +, -, x, / or percent
    change of two `pool` numbers (sorted, unsigned, nonzero), within the gold's printed precision (half its
    last digit, capped at 1% of it: the t2 scorer's tolerance, tightened so a large pool rarely matches by chance);
    or, up to a unit rescale (`_UNITS`), a `pool` number within `_UNIT_TOL`."""
    g = float(gold)
    tol = min(0.5 * 10.0 ** -len(gold.partition(".")[2]), 0.01 * g)
    for u in _UNITS:
        t = g * u
        i = bisect_left(pool, t)
        if any(abs(b - t) <= _UNIT_TOL * t for b in pool[max(0, i - 1) : i + 1]):
            return True
    for s in _SCALES:
        t, eps = g * s, tol * s
        i = bisect_left(pool, t)
        if any(abs(b - t) <= eps for b in pool[max(0, i - 1) : i + 1]):
            return True
        for a in pool:
            needs = [t - a, a - t, a + t, a * (1 + t), a * (1 - t), a / (1 + t)]  # sums, differences, % changes
            if t:
                needs += [t / a, a / t, t * a]
            for x in needs:
                i = bisect_left(pool, x)
                for b in pool[max(0, i - 1) : i + 1]:
                    rs = (a + b, a - b, a * b, a / b, (b - a) / a, (a - b) / b)
                    if any(abs(abs(r) - t) <= eps for r in rs):
                        return True
    return False


def _wide_search(path: str, platform: list[TraceFrame], question: Any) -> bool:
    """`path` is a platform node that minted >= `_WIDE` hits on a query holding >= half the question's content words."""
    core = _content(all_text(question))
    return bool(core) and any(
        f.node_path == path and len(f.minted_citations) >= _WIDE
        and len(core & set(_WORD.findall(all_text(f.input_dump).lower()))) >= len(core) / 2
        for f in platform
    )  # fmt: skip


def _named_or_last(frames: list[TraceFrame], text: str) -> str | None:
    leaves = [f for f in frames if f.node_kind != "composite"]
    for f in leaves:
        name = f.node_path.rsplit(".", 1)[-1].lower()
        if name and re.search(rf"\b{re.escape(name)}\b", text.lower()):
            return f.node_path
    cognitive = [f.node_path for f in leaves if f.node_kind == "cognitive"]
    return cognitive[-1] if cognitive else None


def _screen(out: Any, inp: Any) -> str | None:
    """A `DecisionBatchScorer` output (`items[].scores[axis].choice`) as `axis: choice=[indices] [criteria label:
    description | ...]; ...` (criteria from the input's stamped `axes`, when present), else None."""
    items = out.get("items") if isinstance(out, Mapping) else None
    if not items or not all(isinstance(i, Mapping) and isinstance(i.get("scores"), Mapping) for i in items):
        return None
    by: dict[str, dict[str, list[Any]]] = {}
    for i in items:
        for axis, d in i["scores"].items():
            by.setdefault(axis, {}).setdefault(str(d.get("choice")), []).append(i.get("index"))
    axes = inp.get("axes") if isinstance(inp, Mapping) and isinstance(inp.get("axes"), Mapping) else {}

    def criteria(a: str) -> str:
        cs = (axes.get(a) or {}).get("criteria") or {}
        return f" [criteria {_clip(' | '.join(f'{k}: {v}' for k, v in cs.items()), _SCREEN_HEAD)}]" if cs else ""

    return "; ".join(f"{a}: " + ", ".join(f"{c}={ix}" for c, ix in cs.items()) + criteria(a) for a, cs in by.items())


def _cone(trace: WorkflowTrace) -> list[NodeView]:
    counts = Counter(f.node_path for f in trace.frames)
    full_prompt = getattr(trace, "full_prompt", lambda f: f.rendered_prompt)
    views: list[NodeView] = []
    for f in _first_frames(trace).values():
        kind = f"{f.node_kind}/{f.composite_kind}" if f.composite_kind else f.node_kind
        screen = _screen(f.output_dump, f.input_dump)
        head = _HEAD if screen is None else _SCREEN_HEAD
        views.append(
            NodeView(
                path=f.node_path,
                kind=kind,
                frames=counts[f.node_path],
                input=_clip(as_text(f.input_dump), head),
                output=_clip(as_text(f.output_dump)) if screen is None else screen,
                prompt=_clip(full_prompt(f) or "", head),
            )
        )
        views += [NodeView(path=b, kind="unfired", frames=0) for b in trace.unfired.get(f.node_path, ())]
    return views


__all__ = [
    "BlameDecision",
    "BlameInput",
    "BlameVerdict",
    "Blamer",
    "BlamerAgent",
    "FAILURE_TAGS",
    "FailureTag",
    "NodeView",
    "PASS_THRESHOLD",
    "credit_path",
    "gold_answer_text",
    "passed",
]
