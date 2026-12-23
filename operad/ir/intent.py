"""`Workflow.from_intent`: enum-grounded catalog digest ($0) -> one architect call -> $0 lint + compile (<= 1 repair)."""

from __future__ import annotations

import asyncio
import functools
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal, get_args, get_origin

from pydantic import BaseModel, Field, create_model

from operad.agents.leaves import DecisionBatchScorer, ScoredItem
from operad.agents.patterns import (
    PATCH_RULE,
    HybridEvidence,
    HybridTabularRetrieve,
    IterativeRetrieve,
    PatchIn,
    SearchScreenRead,
    VerifiedSynthesizer,
)
from operad.core.agent import Agent
from operad.core.build import PortProxy, Workflow
from operad.core.config import Configuration
from operad.core.module import Module
from operad.ir.expr import RefExpr
from operad.ir.spec import import_path, load
from operad.platform import knowledge as kn
from operad.tools.calc import NumericCalcTool
from operad.utils.errors import BuildError

FieldType = Literal["str", "int", "float", "bool", "list[str]"]
Archetype = Literal[
    "SearchScreenRead", "HybridTabularRetrieve", "IterativeRetrieve", "KnowledgeSearch", "KnowledgeRetrieve",
    "KnowledgeRead", "KnowledgeTabular", "KnowledgeAsk", "DecisionBatchScorer", "Agent", "VerifiedSynthesizer",
]  # fmt: skip
_MACROS = {m.__name__: m for m in (SearchScreenRead, HybridTabularRetrieve, IterativeRetrieve)}
_DATABASE = get_args(Archetype)[:8]  # steps bound to one catalog database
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
# The final writer: evidence-bound, audited, <= 1 patch. Reasoning tokens count against `max_output_tokens`; the cap
# only clips runaways (E8 live max 894 tokens) and a truncated reply retries once at 2x (`Agent`, `OutputTruncated`).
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
    """Agent whose I/O models are rebuilt from JSON `[name, type, description]` declarations.

    `verified=True`: the input also takes `PatchIn` (`draft` + `audit`), so it can write a `VerifiedSynthesizer`.
    """

    role = "You are a precise analyst inside a larger workflow."
    pinned_rules = (
        "Use only the given inputs; cite every claim with the [C#]/[T#] aliases of its evidence, never invented ones.",
        'Put quoted evidence in double quotes, copied verbatim; never paraphrase inside quotes.',
    )

    def __init__(
        self, *, inputs: Sequence[Sequence[str]], outputs: Sequence[Sequence[str]], verified: bool = False, **kw: Any
    ) -> None:
        self._inputs, self._outputs, self._verified = _decls(inputs), _decls(outputs), verified
        if verified and kw.get("pinned_rules") is None:
            kw["pinned_rules"] = (*type(self).pinned_rules, PATCH_RULE)
        super().__init__(**kw)

    @property
    def input(self) -> type[BaseModel]:  # type: ignore[override]
        return _model("AgentIn", self._inputs, PatchIn[self.output] if self._verified else BaseModel)

    @property
    def output(self) -> type[BaseModel]:  # type: ignore[override]
        return _model("AgentOut", self._outputs)

    def _spec_attrs(self) -> dict[str, Any]:
        decls = {"inputs": [list(f) for f in self._inputs], "outputs": [list(f) for f in self._outputs]}
        return {**super()._spec_attrs(), **decls, "verified": self._verified}


def _source(env: dict[str, Any], src: str, where: str) -> Any:
    head, *path = src.split(".")
    if head not in env:
        raise BuildError("port_mismatch", f"unknown source {src!r}: use input.<field> or an earlier step id", path=where)
    v = env[head]
    for p in path:
        v = v[int(p)] if p.isdigit() else getattr(v, p)
    return v


class PlannedWorkflow(Workflow):
    """Graph composite whose forward replays a JSON step plan; `build()` traces and verifies it as usual."""

    def __init__(self, *, input_fields: Sequence[Sequence[str]], steps: Sequence[Sequence[Any]], output_step: str) -> None:
        self._input_fields = _decls(input_fields)
        self._steps = tuple((sid, dict(binds)) for sid, binds in steps)
        self._output_step = output_step
        super().__init__()

    @property
    def input(self) -> type[BaseModel]:  # type: ignore[override]
        return _model("IntentIn", self._input_fields)

    @property
    def output(self) -> type[BaseModel]:  # type: ignore[override]
        return self._children[self._output_step].output

    def forward(self, x: Any) -> Any:
        env = {"input": x}
        for sid, binds in self._steps:
            env[sid] = self._children[sid](**{f: _source(env, src, sid) for f, src in binds.items()})
        return env[self._output_step]

    def _spec_attrs(self) -> dict[str, Any]:
        return {
            "input_fields": [list(f) for f in self._input_fields],
            "steps": [[sid, binds] for sid, binds in self._steps],
            "output_step": self._output_step,
        }


# -- stage 2: $0 compiler -----------------------------------------------------------------------
def _ident(name: str, where: str) -> str:
    if not name.isidentifier() or name.startswith("_"):
        raise BuildError("invalid_spec", f"{name!r} is not a valid identifier", path=where)
    return name


def _node(
    s: PlanStep,
    env: dict[str, Any],
    tables: Mapping[str, str],
    *,
    verify: bool,
    calc: bool,
    exceptions: bool,
    expand: bool,
    deep: bool,
    reasoning: bool,
    hop: bool,
    numeric: bool,
) -> Module:
    if s.archetype in ("Agent", "VerifiedSynthesizer"):
        inputs = [(_ident(b.field, s.id), _encode(_source(env, b.source, s.id)._type, s.id), "") for b in s.inputs]
        outputs = [(_ident(f.name, s.id), f.type, f.description) for f in s.output_fields]
        if not outputs:
            raise BuildError("invalid_spec", f"{s.archetype} steps need output_fields", path=s.id)
        verify = verify or s.archetype == "VerifiedSynthesizer"
        rules = (*PlannedAgent.pinned_rules, *((PATCH_RULE, ANSWER_RULE) if verify else ()), *((HOP_RULE,) if hop else ()),
                 *((CALC_RULE,) if calc else ()))
        kw: dict[str, Any] = {"tools": [NumericCalcTool]} if calc else {}
        if verify:
            kw["config"] = SYNTHESIS_CONFIG
        agent = PlannedAgent(
            inputs=inputs, outputs=outputs, verified=verify, task=(s.task or "")[:TASK_MAX], pinned_rules=rules, **kw
        )
        return VerifiedSynthesizer(agent) if verify else agent
    if s.archetype == "DecisionBatchScorer":
        return DecisionBatchScorer()
    if s.database not in tables:
        raise BuildError("invalid_spec", f"{s.archetype} needs a database from {list(tables)}", path=s.id)
    if s.archetype == "HybridTabularRetrieve":
        if not tables[s.database]:
            raise BuildError("invalid_spec", f"{s.database} has no tables: use SearchScreenRead", path=s.id)
        return HybridTabularRetrieve(s.database, catalog=tables[s.database], tabular_mode="routed")
    if s.archetype == "IterativeRetrieve":
        return IterativeRetrieve(s.database, tabular=tables[s.database] or None, tabular_mode="routed" if numeric else "fallback")
    if s.archetype == "SearchScreenRead":
        return SearchScreenRead(s.database, exceptions=exceptions, expand=expand, deep=deep, reasoning=reasoning)
    return getattr(kn, s.archetype)(s.database)


def _plan_text(plan: WorkflowPlanSpec, goal: str) -> str:
    fields = (f.description for s in plan.steps for f in s.output_fields)
    return " ".join((goal, plan.rationale, *(s.task or "" for s in plan.steps), *fields))


def needs_calc(plan: WorkflowPlanSpec, goal: str = "") -> bool:
    """$0: the plan flag, or calculation/percentage/ratio/aggregation/comparison wording in goal + plan."""
    text = _plan_text(plan, goal)
    return plan.needs_calc or "%" in text or bool(_CALC.search(text))


def numeric(plan: WorkflowPlanSpec, goal: str = "") -> bool:
    """$0: the goal needs numbers, counts or filters (the plan flag or the narrow `tabular` vocabulary of the goal,
    never the wide `needs_calc` one): the lint asks for SQL rows and `IterativeRetrieve` routes its SQL."""
    return plan.needs_calc or bool(_TABULAR.search(goal))


def compile_plan(plan: WorkflowPlanSpec, tables: Mapping[str, str], *, goal: str = "") -> PlannedWorkflow:
    """Plan -> built workflow over `tables` (database -> its table digest, "" = text only).

    The output Agent of a Knowledge-backed plan always compiles to a `VerifiedSynthesizer`; it gets the
    `calculate` tool when `needs_calc`, and `SYNTHESIS_CONFIG` (`reasoning_effort="low"`, `max_output_tokens=3072`);
    `SearchScreenRead` screens policy/legal/conflict goals on an extra `authority_or_exception` axis (beside a `HybridTabularRetrieve`,
    whose rows carry the status flags, only for policy/conflict wording) and, for those and multi-part goals, searches
    <= 3 planned queries; for document/policy/procedure goals (not span extraction or numeric ones) it reads around
    approved hits (`deep`); for reasoning-intensive goals (theorems, data structures, coding problems, scientific laws)
    it searches mechanism-abstracted queries and screens on `transferable_mechanism` (`reasoning`).
    `HybridTabularRetrieve` gates its SQL behind the s1-decision router (`routed`); `IterativeRetrieve` (multi-hop goals)
    does too for `numeric` goals, else runs its SQL on a database with tables only when hop 1 finds no confidently
    relevant text (`fallback`), and its plan's synthesizer gets `HOP_RULE` + `calculate`.
    Every defect is a `BuildError` whose text is fed back for repair.
    """
    grounded = any(s.archetype in _DATABASE for s in plan.steps)
    calc, policy = needs_calc(plan, goal), bool(_EXCEPTIONS.search(goal))
    hybrid = any(s.archetype == "HybridTabularRetrieve" for s in plan.steps)
    exceptions = policy and (not hybrid or bool(_AUTHORITY.search(goal)))
    expand = policy or bool(_MULTI.search(goal))
    deep = bool(_DEEP.search(goal)) and not _SHALLOW.search(goal)
    reasoning, hops = bool(_REASONING.search(goal)), any(s.archetype == "IterativeRetrieve" for s in plan.steps)
    inputs = [(_ident(f.name, "input"), f.type, f.description) for f in plan.input_fields]
    steps = [(s.id, {b.field: b.source for b in s.inputs}) for s in plan.steps]
    wf = PlannedWorkflow(input_fields=inputs, steps=steps, output_step=plan.output_step)
    env: dict[str, Any] = {"input": PortProxy(RefExpr(source="input"), wf.input)}
    for s in plan.steps:
        if s.id in env or hasattr(PlannedWorkflow, _ident(s.id, "steps")):
            raise BuildError("invalid_spec", f"step id {s.id!r} is duplicated or reserved", path=s.id)
        last = s.id == plan.output_step
        node = _node(
            s, env, tables, verify=grounded and last, calc=(calc or hops) and last, exceptions=exceptions, expand=expand,
            deep=deep, reasoning=reasoning, hop=hops and last, numeric=numeric(plan, goal),
        )  # fmt: skip
        setattr(wf, s.id, node)
        env[s.id] = PortProxy(RefExpr(source="step", step=s.id), wf._children[s.id].output)
    if plan.output_step not in wf._children:
        raise BuildError("invalid_spec", f"output_step {plan.output_step!r} is not a step id")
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
        if out is None or out.archetype not in ("Agent", "VerifiedSynthesizer"):
            errors.append("a knowledge-backed plan must answer in one final VerifiedSynthesizer output step")
        errors += [f"step {s.id}: only the output step may be a VerifiedSynthesizer; never add an Agent after it"
                   for s in plan.steps if s.archetype == "VerifiedSynthesizer" and s.id != plan.output_step]  # fmt: skip
    # IterativeRetrieve compiles `routed` for these goals (`numeric`): its SQL can run, so it counts as tabular
    sql = ("HybridTabularRetrieve", "IterativeRetrieve", "KnowledgeTabular")
    tabular = {s.database for s in retrieval if s.archetype in sql}
    if numeric(plan, goal):
        errors += [f"{db} has DuckDB tables and the goal needs numbers, counts or filters: retrieve with "
                   f"HybridTabularRetrieve on {db}" for db in dict.fromkeys(s.database for s in retrieval)
                   if tables.get(db or "") and db not in tabular]  # fmt: skip
    screened = any(s.archetype in _MACROS for s in retrieval)
    if _MULTI.search(goal) and len(retrieval) == 1 and not screened:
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


async def from_intent(goal: str, *, knowledge: Sequence[str] = (), config: Configuration | None = None) -> Module:
    """Goal -> built, spec-round-trippable workflow: catalog digest, 1 architect call, $0 lint + compile.

    Build and lint errors go (verbatim) into <= 1 repair call. The repaired plan wins only if it compiles and
    lints no worse than the original; otherwise the original is returned when that one built.
    """
    catalog = await _catalog(list(knowledge))
    tables = {db: t for db, (_, t) in catalog.items()}
    architect = IntentArchitect(config=config)
    x = ArchitectIn(goal=goal, catalog=_render(catalog), previous_plan="", build_error="")
    plan = (await architect.invoke(x)).response
    errors = lint_plan(plan, tables, goal)
    try:
        wf: Module | None = compile_plan(plan, tables, goal=goal)
        if not errors:
            return wf
    except BuildError as e:
        wf, errors = None, [str(e), *errors]
    x = x.model_copy(update={"previous_plan": plan.model_dump_json(), "build_error": "\n".join(errors)})
    fixed = (await architect.invoke(x)).response
    try:
        repaired = compile_plan(fixed, tables, goal=goal)
    except BuildError:
        if wf is None:
            raise
        return wf
    return repaired if wf is None or len(lint_plan(fixed, tables, goal)) <= len(errors) else wf
