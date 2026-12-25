"""`Workflow.from_intent`: enum-grounded catalog digest ($0) -> one architect call -> $0 lint + compile (<= 1 repair)."""

from __future__ import annotations

import asyncio
import functools
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal, get_args, get_origin

from pydantic import BaseModel, Field, create_model

from operad.agents.leaves import DecisionBatchScorer, ScoredItem
from operad.agents.patterns import PATCH_RULE, ConfidenceCascade, PatchIn, VerifiedSynthesizer
from operad.agents.retrieval import HybridEvidence, HybridTabularRetrieve, IterativeRetrieve, SearchScreenRead
from operad.core.agent import Agent
from operad.core.build import PortProxy, Workflow, _require
from operad.core.config import Configuration
from operad.core.module import Module
from operad.core.operators import ApprovalGate
from operad.ir.expr import RefExpr
from operad.ir.spec import import_path, load
from operad.platform import foundry as foundry_mod
from operad.platform import knowledge as kn
from operad.tools import Tool
from operad.tools.calc import NumericCalcTool
from operad.utils.errors import BuildError

FieldType = Literal["str", "int", "float", "bool", "list[str]"]
Archetype = Literal[
    "SearchScreenRead", "HybridTabularRetrieve", "IterativeRetrieve", "KnowledgeSearch", "KnowledgeRetrieve",
    "KnowledgeRead", "KnowledgeTabular", "KnowledgeAsk", "DecisionBatchScorer", "Agent", "VerifiedSynthesizer",
    "PredictNode", "SolveNode", "OfficeNode",
]  # fmt: skip
_MACROS = {m.__name__: m for m in (SearchScreenRead, HybridTabularRetrieve, IterativeRetrieve)}
_DATABASE = get_args(Archetype)[:8]  # steps bound to one catalog database
_FOUNDRY = ("PredictNode", "SolveNode", "OfficeNode")
_OFFICE_GOAL = re.compile(
    r"\b(?:office\s+deliverable|(?:export|generate|produce)\s+(?:as\s+|to\s+)?(?:a\s+)?(word|sheet|slides|docx|pptx|xlsx)\s*"
    r"(?:deliverable|memo|report|deck|document|spreadsheet)?)\b",
    re.I,
)
_OFFICE_KIND_MAP = {"word": "word", "docx": "word", "sheet": "sheet", "xlsx": "sheet", "slides": "slides", "pptx": "slides"}
_PRIMITIVES: dict[str, type] = {"str": str, "int": int, "float": float, "bool": bool}
TASK_MAX = 300  # compact goal charters (law 4); longer plan tasks are clipped at compile
PROCEDURE_MAX = 3  # a task with more numbered/bulleted lines is a procedure, not a goal charter
CALC_RULE = ("Compute every number with the `calculate` tool (one expression per step, operands copied from the "
             "evidence, intermediates unrounded); never do arithmetic yourself. A stated decrease, decline or loss in an "
             "amount is negative unless the question asks for its magnitude; ratios and rates keep their natural sign. "
             "Report final values rounded as asked, else percentages and ratios to 2 decimals (wrap the last expression "
             "in round(x, 2)); when the answer is a single value, always end with 'Final answer: <value>' copied from "
             "the last `calculate` result plus its unit (a percentage keeps its % sign), never qualified as "
             "approximate, about or roughly.")  # fmt: skip
ANSWER_RULE = ("Answer every part of the question directly from the evidence that addresses it, even partially: never "
               "write that the documents do not identify, state or specify something any given evidence addresses, and "
               "never hedge between alternatives. Say the documents lack the information only for a part no given "
               "evidence addresses. When sources conflict, follow the governing, latest or exception-stating one.")  # fmt: skip
HOP_RULE = ("The evidence was gathered hop by hop: chain its bridge facts (each entity found leads to the next) and "
            "answer directly from them; compute date, age, year and count differences with `calculate`; never hedge "
            "or abstain when the bridge facts are in the evidence, and never call a link unresolved that the "
            "evidence states; end with one direct final answer.")  # fmt: skip
# The final writer: evidence-bound, audited, <= 1 patch; the token cap only clips runaways (README section 11).
SYNTHESIS_CONFIG = Configuration(reasoning_effort="low", max_output_tokens=3072)
_AMOUNTS = r"number of|how many|totals?|sum of|average|per year|year[- ]over[- ]year|growth|ratios?"
_COMPARE = r"compare[ds]?|comparison"
_CONFLICT = r"conflict\w*|contradict\w*|supersed\w*|retract\w*|clauses?"
_KEYWORDS = {  # $0 goal/plan heuristics; shared vocabulary is written once above
    # attach `calculate` (wide on purpose: an unused tool is harmless); a "%" also counts (see `needs_calc`)
    "calc": (_AMOUNTS, _COMPARE, r"calculat\w*|compute[ds]?|computation|percent\w*|grew|cagr|yoy|increase[ds]?|"
             r"decrease[ds]?|change in|difference|mean|median|sum|aggregate[ds]?|margins?|how much|more than|"
             r"less than|exceed\w*"),
    # lint -> HybridTabularRetrieve (narrow: a false positive forces a needless, harmful repair)
    "tabular": (_AMOUNTS,),
    "exceptions": (_CONFLICT, r"polic(?:y|ies)|legal\w*|(?<!scientific )laws?|statut\w*|regulat\w*|complian\w*|"
                   r"contract\w*|exceptions?|exempt\w*|provisos?|amend\w*|overrid\w*|waive\w*|notwithstanding|authorit\w*|"
                   r"precedence|governing"),
    "multi": (_COMPARE, _CONFLICT, r"across|each|both|multiple|several|inconsisten\w*|extract\w*|spans?|verbatim|"
              r"list (?:all|every)"),
    # SearchScreenRead reads around approved hits (`deep`), except for span-extraction or numeric goals (`shallow`)
    "deep": (r"documents?|documentation|polic(?:y|ies)|procedur\w*|handbooks?|manuals?|guidelines?",),
    "shallow": (_AMOUNTS, r"clauses?|spans?|verbatim|extract\w*"),
    # lint + architect -> IterativeRetrieve (narrow: "multiple documents" alone is multi-document, not multi-hop)
    "hops": (r"multi[- ]?hop|bridge[- ]?entit(?:y|ies)|chained (?:facts|reasoning)|cross[- ]articles?|"
             r"(?:several|multiple) wikipedia (?:articles|pages)",),
    # SearchScreenRead searches mechanism-abstracted queries + screens `transferable_mechanism` (`reasoning`)
    # (strong cues only: "TV programming", "algorithmic trading", "problem-solving training" are not reasoning goals)
    "reasoning": (r"reasoning[- ]intensive|(?:math|mathematical|scientific|technical) reasoning|theorems?|"
                  r"coding (?:problems|questions|tasks)|data structures?|scientific (?:laws|principles)|"
                  r"(?:solution|transferable) mechanisms?",),
}  # fmt: skip
_CALC, _TABULAR, _EXCEPTIONS, _MULTI, _DEEP, _SHALLOW, _HOPS, _REASONING = (
    re.compile(r"\b(?:" + "|".join(a) + r")\b", re.I) for a in _KEYWORDS.values()
)
_AUTHORITY = re.compile(r"\b(?:" + _CONFLICT + r"|polic(?:y|ies))\b", re.I)  # keeps the axis beside tabular rows
_PROCEDURE = re.compile(r"^\s*(?:\d+[.)]|[-*•]|step\s*\d+)", re.I | re.M)


# -- plan vocabulary: strict-json_schema friendly (closed literals, no free-form dicts, every field required) --
class FieldDecl(BaseModel):
    name: str
    type: FieldType
    description: str


class Binding(BaseModel):
    field: str = Field(description="Input field of this step.")
    source: str = Field(description="`input.<field>` or `<earlier step id>.<field>` (dotted subfields allowed).")


class PlanStep(BaseModel):
    id: str = Field(description="Unique snake_case identifier.")
    archetype: Archetype
    database: str | None = Field(description="Retrieval steps (SearchScreenRead, HybridTabularRetrieve, "
                                             "IterativeRetrieve, Knowledge*): a catalog database; otherwise null.")
    task: str | None = Field(description=f"Agent/VerifiedSynthesizer: goal charter <= {TASK_MAX} chars; otherwise null.")
    inputs: list[Binding]
    output_fields: list[FieldDecl] = Field(description="Agent/VerifiedSynthesizer steps (required); [] otherwise.")


class WorkflowPlanSpec(BaseModel):
    rationale: str
    input_fields: list[FieldDecl]
    steps: list[PlanStep]
    output_step: str
    needs_calc: bool = Field(description="True when the answer needs arithmetic (percent change, ratio, sum, average, "
                                         "difference, comparison of amounts).")


class ArchitectIn(BaseModel):
    goal: str
    catalog: str
    previous_plan: str
    build_error: str


# -- JSON-reconstructible dynamic nodes ---------------------------------------------------------
def _decode(code: str) -> Any:
    if code in _PRIMITIVES:
        return _PRIMITIVES[code]
    if code.startswith("list[") and code.endswith("]"):
        return list[_decode(code[5:-1])]  # type: ignore[misc]
    return load(code)


def _encode(tp: Any, where: str) -> str:
    for code, prim in _PRIMITIVES.items():
        if tp is prim:
            return code
    if get_origin(tp) is list:
        return f"list[{_encode(get_args(tp)[0], where)}]"
    if isinstance(tp, type) and issubclass(tp, BaseModel):
        return import_path(tp)
    raise BuildError("port_mismatch", f"an Agent input cannot take {tp}; bind a plainer field", path=where)


@functools.cache
def _model(name: str, fields: tuple[tuple[str, str, str], ...], base: type[BaseModel] = BaseModel) -> type[BaseModel]:
    """Cached: identical `(name, type, description)` declarations -> identical class (stable digests)."""
    return create_model(name, __base__=base, **{n: (_decode(c), Field(description=d or None)) for n, c, d in fields})


def _decls(fields: Sequence[Sequence[str]]) -> tuple[tuple[str, str, str], ...]:
    return tuple((f[0], f[1], f[2]) for f in fields)


class PlannedAgent(Agent):
    """Agent whose I/O models are rebuilt from JSON `[name, type, description]` declarations (`verified`: the input
    also takes `PatchIn`, so it can write a `VerifiedSynthesizer`)."""

    role = "You are a precise analyst inside a larger workflow."
    pinned_rules = (
        "Use only the given inputs; cite every claim with the [C#]/[T#] aliases of its evidence, never invented ones.",
        'Put quoted evidence in double quotes, copied verbatim; never paraphrase inside quotes.',
    )
    _spec_fields = ("inputs", "outputs", "verified")

    def __init__(
        self, *, inputs: Sequence[Sequence[str]], outputs: Sequence[Sequence[str]], verified: bool = False, **kw: Any
    ) -> None:
        self.inputs, self.outputs, self.verified = _decls(inputs), _decls(outputs), verified
        if verified and kw.get("pinned_rules") is None:
            kw["pinned_rules"] = (*type(self).pinned_rules, PATCH_RULE)
        super().__init__(**kw)

    @property
    def input(self) -> type[BaseModel]:  # type: ignore[override]
        return _model("AgentIn", self.inputs, PatchIn[self.output] if self.verified else BaseModel)

    @property
    def output(self) -> type[BaseModel]:  # type: ignore[override]
        return _model("AgentOut", self.outputs)


def _source(env: dict[str, Any], src: str, where: str) -> Any:
    head, *path = src.split(".")
    _require(head in env, f"unknown source {src!r}: use input.<field> or an earlier step id", where)
    v = env[head]
    for p in path:
        v = v[int(p)] if p.isdigit() else getattr(v, p)
    return v


class PlannedApprovalGate(ApprovalGate):
    """`ApprovalGate` over a `PlannedWorkflow` dynamic output model (JSON-serializable via `fields`)."""

    _spec_fields = ("fields", "prompt")
    _spec_paths = ()

    def __init__(self, *, fields: Sequence[Sequence[str]], prompt: str = "Approve to continue.") -> None:
        self.fields = _decls(fields)
        super().__init__(_model("AgentOut", self.fields), prompt=prompt)


class PlannedOfficeAdapter(Module):
    """$0 adapter turning a `PlannedAgent` output into `OfficeIn` for `OfficeNode`."""

    _spec_fields = ("fields", "title", "kind")

    def __init__(
        self, *, fields: Sequence[Sequence[str]], title: str = "Deliverable",
        kind: foundry_mod.OfficeKind = "word",
    ) -> None:
        super().__init__()
        self.fields, self.title, self.kind = _decls(fields), title, kind
        self.input, self.output = _model("AgentOut", self.fields), foundry_mod.OfficeIn

    async def forward(self, x: BaseModel) -> foundry_mod.OfficeIn:
        parts = [
            f"## {k.replace('_', ' ').title()}\n{v}"
            for k, v in x.model_dump(mode="json").items() if v not in (None, "", [])
        ]
        brief = "\n\n".join(parts) or "Summary"
        return foundry_mod.OfficeIn(title=self.title, kind=self.kind, brief=brief)


def _parse_foundry(foundry: Sequence[str | Module], goal: str = "") -> dict[str, str]:
    """Parse `foundry` specs (`office[:word|sheet|slides]`, `predict:<id>`, `solve:<id>`, or node instances) + explicit goal cues."""
    out: dict[str, str] = {}
    for item in foundry:
        if isinstance(item, foundry_mod.PredictNode):
            out["predict"] = item.endpoint_id
        elif isinstance(item, foundry_mod.SolveNode):
            out["solve"] = item.snapshot_id
        elif isinstance(item, foundry_mod.OfficeNode):
            out["office"] = "word"
        elif isinstance(item, str):
            kind, _, arg = item.strip().partition(":")
            k = kind.lower()
            if k in ("predict", "predictnode"):
                out["predict"] = arg or "default"
            elif k in ("solve", "solvenode"):
                out["solve"] = arg or "default"
            elif k in ("office", "officenode"):
                out["office"] = _OFFICE_KIND_MAP.get(arg.lower(), "word")
    if "office" not in out and (m := _OFFICE_GOAL.search(goal)):
        out["office"] = _OFFICE_KIND_MAP.get((m.group(1) or "").lower(), "word")
    return out


class PlannedWorkflow(Workflow):
    """Graph composite whose forward replays a JSON step plan; `build()` traces and verifies it as usual."""

    input_fields, steps, output_step = (), (), ""  # class-level: reserved names, never step ids
    _spec_fields = ("input_fields", "steps", "output_step")

    def __init__(self, *, input_fields: Sequence[Sequence[str]], steps: Sequence[Sequence[Any]], output_step: str) -> None:
        self.input_fields = _decls(input_fields)
        self.steps = tuple((sid, dict(binds)) for sid, binds in steps)
        self.output_step = output_step
        super().__init__()

    @property
    def input(self) -> type[BaseModel]:  # type: ignore[override]
        return _model("IntentIn", self.input_fields)

    @property
    def output(self) -> type[BaseModel]:  # type: ignore[override]
        return self._children[self.output_step].output

    def forward(self, x: Any) -> Any:
        env = {"input": x}
        for sid, binds in self.steps:
            env[sid] = self._children[sid](**{f: _source(env, src, sid) for f, src in binds.items()})
        return env[self.output_step]


# -- stage 2: $0 compiler -----------------------------------------------------------------------
def _ident(name: str, where: str) -> str:
    if not name.isidentifier() or name.startswith("_"):
        raise BuildError("invalid_spec", f"{name!r} is not a valid identifier", path=where)
    return name


def _node(
    s: PlanStep, env: dict[str, Any], tables: Mapping[str, str], screen: dict[str, bool], *, verify: bool, calc: bool,
    hop: bool, numeric: bool, extra_tools: Sequence[Tool] = (), cascade: bool = False,
    foundry_cfg: Mapping[str, str] = {},
) -> Module:  # fmt: skip
    if s.archetype in ("Agent", "VerifiedSynthesizer"):
        inputs = [(_ident(b.field, s.id), _encode(_source(env, b.source, s.id)._type, s.id), "") for b in s.inputs]
        outputs = [(_ident(f.name, s.id), f.type, f.description) for f in s.output_fields]
        _require(outputs, f"{s.archetype} steps need output_fields", s.id, "invalid_spec")
        verify = verify or s.archetype == "VerifiedSynthesizer"
        rules = (*PlannedAgent.pinned_rules, *((PATCH_RULE, ANSWER_RULE) if verify else ()), *((HOP_RULE,) if hop else ()),
                 *((CALC_RULE,) if calc else ()))
        step_tools = [*([NumericCalcTool] if calc else ()), *extra_tools]
        dedup_tools = list({t.name: t for t in step_tools}.values()) or None
        agent = PlannedAgent(inputs=inputs, outputs=outputs, verified=verify, task=(s.task or "")[:TASK_MAX], pinned_rules=rules,
                             tools=dedup_tools, config=SYNTHESIS_CONFIG if verify else None)
        frontier: Module = VerifiedSynthesizer(agent) if verify else agent
        if cascade:
            fast_cfg = Configuration(model="fast", max_output_tokens=SYNTHESIS_CONFIG.max_output_tokens if verify else None)
            fast_agent = PlannedAgent(inputs=inputs, outputs=outputs, verified=verify, task=(s.task or "")[:TASK_MAX],
                                      pinned_rules=rules, tools=dedup_tools, config=fast_cfg)
            fast: Module = VerifiedSynthesizer(fast_agent) if verify else fast_agent
            return ConfidenceCascade(fast, frontier, audit_grounding=True, require_citation_when_evidence=verify)
        return frontier
    if s.archetype == "DecisionBatchScorer":
        return DecisionBatchScorer()
    if s.archetype == "PredictNode":
        ep = s.database or foundry_cfg.get("predict")
        _require(ep, "PredictNode requires an endpoint_id (via `database` or `foundry=('predict:<id>',)`)", s.id, "invalid_spec")
        return foundry_mod.PredictNode(ep)
    if s.archetype == "SolveNode":
        snap = s.database or foundry_cfg.get("solve")
        _require(snap, "SolveNode requires a snapshot_id (via `database` or `foundry=('solve:<id>',)`)", s.id, "invalid_spec")
        return foundry_mod.SolveNode(snap)
    if s.archetype == "OfficeNode":
        return foundry_mod.OfficeNode()
    _require(s.database in tables, f"{s.archetype} needs a database from {list(tables)}", s.id, "invalid_spec")
    rows = tables[s.database]
    if s.archetype == "HybridTabularRetrieve" and not rows:
        raise BuildError("invalid_spec", f"{s.database} has no tables: use SearchScreenRead", path=s.id)
    kw = {"HybridTabularRetrieve": {"catalog": rows, "tabular_mode": "routed"}, "SearchScreenRead": screen,
          "IterativeRetrieve": {"tabular": rows or None, "tabular_mode": "routed" if numeric else "fallback",
                                "straggler_grace_s": screen["straggler_grace_s"]}}  # macro kwargs; Knowledge* take none
    return (_MACROS.get(s.archetype) or getattr(kn, s.archetype))(s.database, **kw.get(s.archetype, {}))


def needs_calc(plan: WorkflowPlanSpec, goal: str = "") -> bool:
    """$0: the plan flag, or calculation/percentage/ratio/aggregation/comparison wording in goal + plan."""
    fields = (f.description for s in plan.steps for f in s.output_fields)
    text = " ".join((goal, plan.rationale, *(s.task or "" for s in plan.steps), *fields))
    return plan.needs_calc or "%" in text or bool(_CALC.search(text))


def numeric(plan: WorkflowPlanSpec, goal: str = "") -> bool:
    """$0: the goal needs numbers, counts or filters (the plan flag or the narrow `tabular` vocabulary of the goal,
    never the wide `needs_calc` one): the lint asks for SQL rows and `IterativeRetrieve` routes its SQL."""
    return plan.needs_calc or bool(_TABULAR.search(goal))


def compile_plan(
    plan: WorkflowPlanSpec, tables: Mapping[str, str], *, goal: str = "", straggler_grace_s: float | None = None,
    tools: Sequence[Tool] = (), approval: bool = False, cascade: bool = False, foundry: Sequence[str | Module] = (),
) -> PlannedWorkflow:
    """Plan -> built workflow over `tables` (database -> table digest, "" = text only); defects are `BuildError`s. Goal
    wording sets the macro flags (`_KEYWORDS`, `numeric`); `tools`, `approval`, `cascade`, `foundry` opt in cleanly."""
    grounded = any(s.archetype in _DATABASE for s in plan.steps)
    calc, policy = needs_calc(plan, goal), bool(_EXCEPTIONS.search(goal))
    hybrid = any(s.archetype == "HybridTabularRetrieve" for s in plan.steps)
    screen = {"exceptions": policy and (not hybrid or bool(_AUTHORITY.search(goal))),  # `SearchScreenRead` flags
              "expand": policy or bool(_MULTI.search(goal)), "deep": bool(_DEEP.search(goal)) and not _SHALLOW.search(goal),
              "reasoning": bool(_REASONING.search(goal)), "straggler_grace_s": straggler_grace_s}  # fmt: skip
    hops = any(s.archetype == "IterativeRetrieve" for s in plan.steps)
    foundry_cfg = _parse_foundry(foundry, goal)
    inputs = [(_ident(f.name, "input"), f.type, f.description) for f in plan.input_fields]
    steps = [(s.id, {b.field: b.source for b in s.inputs}) for s in plan.steps]
    wf = PlannedWorkflow(input_fields=inputs, steps=steps, output_step=plan.output_step)
    env: dict[str, Any] = {"input": PortProxy(RefExpr(source="input"), wf.input)}
    out_decls: dict[str, tuple[tuple[str, str, str], ...]] = {}
    for s in plan.steps:
        if s.id in env or hasattr(PlannedWorkflow, _ident(s.id, "steps")):
            raise BuildError("invalid_spec", f"step id {s.id!r} is duplicated or reserved", path=s.id)
        last = s.id == plan.output_step
        node = _node(s, env, tables, screen, verify=grounded and last, calc=(calc or hops) and last, hop=hops and last,
                     numeric=numeric(plan, goal), extra_tools=tools if last else (), cascade=cascade and last,
                     foundry_cfg=foundry_cfg)  # fmt: skip
        setattr(wf, s.id, node)
        env[s.id] = PortProxy(RefExpr(source="step", step=s.id), wf._children[s.id].output)
        if s.archetype in ("Agent", "VerifiedSynthesizer"):
            out_decls[s.id] = _decls([(_ident(f.name, s.id), f.type, f.description) for f in s.output_fields])
    _require(plan.output_step in wf._children, f"output_step {plan.output_step!r} is not a step id", reason="invalid_spec")
    extra_steps: list[tuple[str, dict[str, str]]] = []
    cur_out = plan.output_step
    if "office" in foundry_cfg and not any(s.archetype == "OfficeNode" for s in plan.steps) and cur_out in out_decls:
        adapter_id, office_id = "office_input", "office"
        while adapter_id in wf._children:
            adapter_id += "_step"
        while office_id in wf._children:
            office_id += "_step"
        title = (goal.strip()[:80] or "Deliverable")
        adapter = PlannedOfficeAdapter(fields=out_decls[cur_out], title=title, kind=foundry_cfg["office"])  # type: ignore[arg-type]
        setattr(wf, adapter_id, adapter)
        setattr(wf, office_id, foundry_mod.OfficeNode())
        extra_steps.append((adapter_id, {f: f"{cur_out}.{f}" for f in adapter.input.model_fields}))
        extra_steps.append((office_id, {f: f"{adapter_id}.{f}" for f in foundry_mod.OfficeIn.model_fields}))
        cur_out = office_id
    if approval:
        gate_id = "approval_gate"
        while gate_id in wf._children:
            gate_id += "_step"
        out_tp = wf._children[cur_out].output
        prompt = f"Approve final output of {cur_out}?"
        if cur_out in out_decls:
            gate: Module = PlannedApprovalGate(fields=out_decls[cur_out], prompt=prompt)
        else:
            gate = ApprovalGate(out_tp, prompt=prompt)
        setattr(wf, gate_id, gate)
        extra_steps.append((gate_id, {f: f"{cur_out}.{f}" for f in out_tp.model_fields}))
        cur_out = gate_id
    if extra_steps:
        wf.steps = (*wf.steps, *extra_steps)
        wf.output_step = cur_out
    return wf.build()


def lint_plan(plan: WorkflowPlanSpec, tables: Mapping[str, str], goal: str = "") -> list[str]:
    """$0 plan lint ([] = clean); each message is repair feedback for the architect."""
    errors = []
    for s in plan.steps:
        if s.archetype in ("Agent", "VerifiedSynthesizer"):
            task = (s.task or "").strip()
            if not task:
                errors.append(f"step {s.id}: empty task; write a goal charter (goal, output contract, citation duty)")
            elif len(task) > TASK_MAX:
                errors.append(f"step {s.id}: task has {len(task)} chars; compress it to a goal charter <= {TASK_MAX} chars")
            elif len(_PROCEDURE.findall(task)) > PROCEDURE_MAX:
                errors.append(f"step {s.id}: task is a step-by-step procedure; state the goal and output contract instead")
    retrieval = [s for s in plan.steps if s.archetype in _DATABASE]
    if tables and not retrieval:
        errors.append(f"the goal has knowledge databases {list(tables)} but no step retrieves from them")
    if retrieval:
        out = next((s for s in plan.steps if s.id == plan.output_step), None)
        has_synth = any(s.archetype in ("Agent", "VerifiedSynthesizer") for s in plan.steps)
        ok_out = out is not None and (out.archetype in ("Agent", "VerifiedSynthesizer") or (out.archetype in _FOUNDRY and has_synth))
        if not ok_out:
            errors.append("a knowledge-backed plan must answer in one final VerifiedSynthesizer output step")
        errors += [f"step {s.id}: only the output step may be a VerifiedSynthesizer; never add an Agent after it"
                   for s in plan.steps if s.archetype == "VerifiedSynthesizer" and s.id != plan.output_step
                   and (out is None or out.archetype not in _FOUNDRY)]  # fmt: skip
    # IterativeRetrieve compiles `routed` for these goals (`numeric`): its SQL can run, so it counts as tabular
    sql = ("HybridTabularRetrieve", "IterativeRetrieve", "KnowledgeTabular")
    tabular = {s.database for s in retrieval if s.archetype in sql}
    if numeric(plan, goal):
        errors += [f"{db} has DuckDB tables and the goal needs numbers, counts or filters: retrieve with "
                   f"HybridTabularRetrieve on {db}" for db in dict.fromkeys(s.database for s in retrieval)
                   if tables.get(db or "") and db not in tabular]  # fmt: skip
    if _MULTI.search(goal) and len(retrieval) == 1 and retrieval[0].archetype not in _MACROS:
        errors.append(f"the goal is multi-document/conflict/extraction: replace the single {retrieval[0].archetype} step "
                      "with SearchScreenRead (one per distinct sub-question)")
    ids = {s.id for s in plan.steps}
    chained = [s.id for s in retrieval if any(b.source.split(".")[0] in ids for b in s.inputs)]
    if _HOPS.search(goal) and (chained or not any(s.archetype == "IterativeRetrieve" for s in retrieval)):
        errors.append("the goal is multi-hop: retrieve with ONE IterativeRetrieve step (it searches each missing "
                      "bridge fact in turn) bound to input.<question>, never a fixed chain of retrieval steps"
                      + (f" ({', '.join(chained)} read earlier steps)" if chained else ""))
    if _REASONING.search(goal) and not _HOPS.search(goal) and any(s.archetype == "IterativeRetrieve" for s in retrieval):
        errors.append("the goal is reasoning-intensive retrieval: retrieve with SearchScreenRead (it searches the "
                      "underlying mechanism, not the surface question), never IterativeRetrieve")
    return errors


# -- stage 1: architect -------------------------------------------------------------------------
def _ports(m: type[BaseModel]) -> str:
    def name(tp: Any) -> str:
        return tp.__name__ if isinstance(tp, type) else re.sub(r"(?:\w+\.)+", "", str(tp))

    return "{" + ", ".join(f"{n}: {name(f.annotation)}" for n, f in m.model_fields.items()) + "}"


def _archetypes() -> str:
    nodes = [*_MACROS.values(), *(getattr(kn, a) for a in _DATABASE[len(_MACROS) :]), DecisionBatchScorer]
    lines = [f"- {c.__name__}: {_ports(c.input)} -> {_ports(c.output)}. {c.__doc__.splitlines()[0]}" for c in nodes]
    models = (kn.Evidence, kn.EvidenceSet, kn.VerbatimSet, kn.FocusedVerbatimWindow, kn.TableOut, HybridEvidence, ScoredItem)
    lines += [f"  {m.__name__} = {_ports(m)}" for m in models]
    lines.append("- Agent: one LLM call; its inputs are typed from the bound sources; returns `output_fields`; `task` instructs it.")
    lines.append("- VerifiedSynthesizer: an Agent whose draft gets a $0 citation/quote audit and <= 1 targeted patch.")
    for fc in (foundry_mod.PredictNode, foundry_mod.SolveNode, foundry_mod.OfficeNode):
        lines.append(f"- {fc.__name__}: {_ports(fc.input)} -> {_ports(fc.output)}. {fc.__doc__.splitlines()[0]}")
    return "\n".join(lines)


class IntentArchitect(Agent):
    """Stage 1: goal + catalog digest -> `WorkflowPlanSpec` in one structured call."""

    input, output = ArchitectIn, WorkflowPlanSpec
    role = "You are the operad workflow architect: you compose typed archetypes into the smallest dataflow graph for a goal."
    task = "Design the workflow for `goal` over the `catalog` databases. Archetypes (input -> output):\n" + _archetypes()
    pinned_rules = (
        "A step reads only `input.<field>` or fields of EARLIER steps (`<step_id>.<field>`).",
        "Bind every required input field of non-Agent steps; Agent inputs bind fields, never whole steps.",
        "Retrieve with SearchScreenRead (16 receipts -> 1 s1-decision screen -> verbatim windows of approved [C#]); "
        "never flood full documents into an Agent.",
        "When the catalog lists tables for a database and the goal needs numbers, filters, counts or status, "
        "retrieve with HybridTabularRetrieve (its SQL planner sees the enum values).",
        "Multi-hop goals (chained facts, bridge entities, facts across several articles): retrieve with ONE "
        "IterativeRetrieve on the question; never chain retrieval steps through an Agent.",
        "Reasoning-intensive goals (problem solving, theorems, algorithms, coding, scientific laws): retrieve with ONE "
        "SearchScreenRead on the question (it searches the underlying solution mechanism); never IterativeRetrieve.",
        "Multi-document or multi-part goals: one retrieval step per distinct sub-question (they run in parallel); "
        "dense single-document policy or clinical prose: one focused retrieval feeding one synthesis.",
        "Answer in ONE final VerifiedSynthesizer citing [C#]/[T#] and quoting evidence verbatim; never add a "
        "rewriter, reviewer or paraphrasing Agent after it.",
        f"Agent `task` is a goal charter <= {TASK_MAX} chars (goal, output contract, citation duty), not a procedure; "
        "for clause or span extraction it states the span boundary (the complete clause, verbatim).",
        "Set `needs_calc` when the answer needs arithmetic; the final synthesizer then gets an exact `calculate` tool.",
        "Prefer the fewest steps that satisfy these rules.",
        "When `build_error` is non-empty, return `previous_plan` with exactly those errors fixed.",
    )
    config = Configuration(model="thinking_high")


_ENUM_NAME = re.compile(r"(?:^|_)(?:type|kind|status|scale|category|family|site|tool|tier|role|unit|priority|severity|sector)$")
_ENUM_FIRST = ("statement_type", "tool", "status", "organ_site", "ko_family", "item_kind", "unit_scale", "policy_authority_status")
_TYPES = {"VARCHAR": "", "DOUBLE": ":num", "INTEGER": ":int", "BIGINT": ":int", "BOOLEAN": ":bool", "DATE": ":date", "TIMESTAMP": ":ts"}


def _enum_columns(table: dict[str, Any]) -> list[str]:
    """Up to 4 low-cardinality VARCHAR columns (enum-like names; documented panel columns first)."""
    cols = [c["name"] for c in table.get("columns", ()) if c.get("data_type") == "VARCHAR" and _ENUM_NAME.search(c["name"])]
    return sorted(cols, key=lambda c: c not in _ENUM_FIRST)[:4]


def _values(v: Any) -> str:
    if isinstance(v, BaseException):
        return "?"
    shown = " | ".join(repr(str(x)[:40]) for x in v.values)
    return shown + (f" (+{v.distinct_count - len(v.values)} more)" if v.distinct_count > len(v.values) else "")


async def _section(client: kn.KnowledgeClient, db: str) -> tuple[str, str]:
    """(header, table digest or ""). Bridge tables are tenant-wide: a database lists only its own
    (`metadata.default_table` or the `<slug>_` panel prefix). Each call fails independently."""

    async def tables() -> list[tuple[dict[str, Any], dict[str, Any]]]:
        schema = await client.tabular_schema(db)
        default, prefix = (schema.get("metadata") or {}).get("default_table"), db.replace("-", "_") + "_"
        mine = [t for t in schema.get("tables") or () if t["name"] == default or t["name"].startswith(prefix)]
        jobs = [(t, c) for t in mine for c in _enum_columns(t)]
        vals = await asyncio.gather(*(client.tabular_values(db, t["name"], c) for t, c in jobs), return_exceptions=True)
        return [(t, {c: v for (u, c), v in zip(jobs, vals) if u is t}) for t in mine]

    pin, overview, found = await asyncio.gather(client.head(db), client.tabular_overview(db), tables(), return_exceptions=True)
    stats = {} if isinstance(overview, BaseException) else {t["name"]: t for t in overview.get("tables") or ()}
    lines = []
    for t, enums in [] if isinstance(found, BaseException) else found:
        o = stats.get(t["name"], {})
        cols = ", ".join(c["name"] + _TYPES.get(c.get("data_type"), "") for c in t.get("columns", ()))
        desc = f" -- {o['description'][:100]}" if o.get("description") else ""
        lines.append(f"  table {t['name']} ({o.get('row_count', '?')} rows): {cols}{desc}")
        lines += [f"    {c} values: {_values(v)}" for c, v in enums.items()]
    return f"- {db}" + ("" if isinstance(pin, BaseException) else f" (revision {pin.revision[:8]})"), "\n".join(lines)


async def _catalog(databases: Sequence[str]) -> dict[str, tuple[str, str]]:
    client = kn.knowledge_client()
    return dict(zip(databases, await asyncio.gather(*(_section(client, db) for db in databases))))


def _render(catalog: Mapping[str, tuple[str, str]]) -> str:
    return "\n".join(f"{h}\n{t}" if t else f"{h}: text objects only" for h, t in catalog.values()) or "(no knowledge databases)"


async def catalog_digest(databases: Sequence[str]) -> str:
    """Stage 0 ($0): head pin + each database's tables with top enum values (~400-700 tokens); failures degrade."""
    return _render(await _catalog(databases))


async def from_intent(
    goal: str, *, knowledge: str | Sequence[str] = (), tools: Sequence[Tool] = (), approval: bool = False,
    cascade: bool = False, foundry: Sequence[str | Module] = (), config: Configuration | None = None,
    straggler_grace_s: float | None = None,
) -> Module:
    """Goal -> built workflow: catalog digest, 1 architect call, $0 lint + compile, <= 1 plan repair.
    Opt-in `tools`, `approval` (`ApprovalGate`), `cascade` (`ConfidenceCascade`), and `foundry`
    (`PredictNode`/`SolveNode`/`OfficeNode`) wire cleanly onto the compiled workflow."""
    opts: dict[str, Any] = {
        "goal": goal, "straggler_grace_s": straggler_grace_s, "tools": tools,
        "approval": approval, "cascade": cascade, "foundry": foundry,
    }
    catalog = await _catalog(knowledge.split() if isinstance(knowledge, str) else list(knowledge))  # never its characters
    tables = {db: t for db, (_, t) in catalog.items()}
    rendered = _render(catalog)
    if tools:
        rendered += "\n\nTools available:\n" + "\n".join(f"- {t.name}: {t.description}" for t in tools)
    if f_cfg := _parse_foundry(foundry, goal):
        rendered += "\n\nFoundry nodes available:\n" + "\n".join(f"- {k}: {v}" for k, v in f_cfg.items())
    architect = IntentArchitect(config=config)
    x = ArchitectIn(goal=goal, catalog=rendered, previous_plan="", build_error="")
    plan = (await architect.invoke(x)).response
    errors = lint_plan(plan, tables, goal)
    try:
        wf: Module | None = compile_plan(plan, tables, **opts)
        if not errors:
            return wf
    except BuildError as e:
        wf, errors = None, [str(e), *errors]
    x = x.model_copy(update={"previous_plan": plan.model_dump_json(), "build_error": "\n".join(errors)})
    fixed = (await architect.invoke(x)).response
    try:
        repaired = compile_plan(fixed, tables, **opts)
    except BuildError:
        if wf is None:
            raise
        return wf
    return repaired if wf is None or len(lint_plan(fixed, tables, goal)) <= len(errors) else wf
