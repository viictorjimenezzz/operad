"""`Workflow.from_intent`: catalog digest ($0) -> one structured architect call -> $0 compile + build (<= 1 repair)."""

from __future__ import annotations

import asyncio
import functools
import re
from collections.abc import Sequence
from typing import Any, Literal, get_args, get_origin

from pydantic import BaseModel, Field, create_model

from operad.agents.leaves import DecisionBatchScorer, ScoredItem
from operad.core.agent import Agent
from operad.core.build import PortProxy, Workflow
from operad.core.config import Configuration
from operad.core.module import Module
from operad.ir.expr import RefExpr
from operad.ir.spec import import_path, load
from operad.platform import knowledge as kn
from operad.utils.errors import BuildError

FieldType = Literal["str", "int", "float", "bool", "list[str]"]
Archetype = Literal[
    "KnowledgeSearch", "KnowledgeRetrieve", "KnowledgeRead", "KnowledgeTabular", "KnowledgeAsk", "DecisionBatchScorer", "Agent"
]  # fmt: skip
_KNOWLEDGE = get_args(Archetype)[:5]
_PRIMITIVES: dict[str, type] = {"str": str, "int": int, "float": float, "bool": bool}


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
    database: str | None = Field(description="Knowledge* steps: a catalog database; otherwise null.")
    task: str | None = Field(description="Agent steps: the instruction; otherwise null.")
    inputs: list[Binding]
    output_fields: list[FieldDecl] = Field(description="Agent steps only; [] otherwise.")


class WorkflowPlanSpec(BaseModel):
    rationale: str
    input_fields: list[FieldDecl]
    steps: list[PlanStep]
    output_step: str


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
def _model(name: str, fields: tuple[tuple[str, str, str], ...]) -> type[BaseModel]:
    """Cached: identical `(name, type, description)` declarations -> identical class (stable digests)."""
    return create_model(name, **{n: (_decode(c), Field(description=d or None)) for n, c, d in fields})


def _decls(fields: Sequence[Sequence[str]]) -> tuple[tuple[str, str, str], ...]:
    return tuple((f[0], f[1], f[2]) for f in fields)


class PlannedAgent(Agent):
    """Agent whose I/O models are rebuilt from JSON `[name, type, description]` declarations."""

    role = "You are a precise analyst inside a larger workflow."
    pinned_rules = ("Use only the given inputs. When evidence carries [C#] aliases, cite claims with those aliases only.",)

    def __init__(self, *, inputs: Sequence[Sequence[str]], outputs: Sequence[Sequence[str]], **kw: Any) -> None:
        self._inputs, self._outputs = _decls(inputs), _decls(outputs)
        super().__init__(**kw)

    @property
    def input(self) -> type[BaseModel]:  # type: ignore[override]
        return _model("AgentIn", self._inputs)

    @property
    def output(self) -> type[BaseModel]:  # type: ignore[override]
        return _model("AgentOut", self._outputs)

    def _spec_attrs(self) -> dict[str, Any]:
        return {**super()._spec_attrs(), "inputs": [list(f) for f in self._inputs], "outputs": [list(f) for f in self._outputs]}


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


def _node(s: PlanStep, env: dict[str, Any], databases: Sequence[str]) -> Module:
    if s.archetype == "Agent":
        inputs = [(_ident(b.field, s.id), _encode(_source(env, b.source, s.id)._type, s.id), "") for b in s.inputs]
        outputs = [(_ident(f.name, s.id), f.type, f.description) for f in s.output_fields]
        if not outputs:
            raise BuildError("invalid_spec", "Agent steps need output_fields", path=s.id)
        return PlannedAgent(inputs=inputs, outputs=outputs, task=s.task or "")
    if s.archetype == "DecisionBatchScorer":
        return DecisionBatchScorer()
    if s.database not in databases:
        raise BuildError("invalid_spec", f"{s.archetype} needs a database from {list(databases)}", path=s.id)
    return getattr(kn, s.archetype)(s.database)


def compile_plan(plan: WorkflowPlanSpec, databases: Sequence[str]) -> PlannedWorkflow:
    """Plan -> built workflow; every defect is a `BuildError` whose text is fed back for repair."""
    inputs = [(_ident(f.name, "input"), f.type, f.description) for f in plan.input_fields]
    steps = [(s.id, {b.field: b.source for b in s.inputs}) for s in plan.steps]
    wf = PlannedWorkflow(input_fields=inputs, steps=steps, output_step=plan.output_step)
    env: dict[str, Any] = {"input": PortProxy(RefExpr(source="input"), wf.input)}
    for s in plan.steps:
        if s.id in env or hasattr(PlannedWorkflow, _ident(s.id, "steps")):
            raise BuildError("invalid_spec", f"step id {s.id!r} is duplicated or reserved", path=s.id)
        setattr(wf, s.id, _node(s, env, databases))
        env[s.id] = PortProxy(RefExpr(source="step", step=s.id), wf._children[s.id].output)
    if plan.output_step not in wf._children:
        raise BuildError("invalid_spec", f"output_step {plan.output_step!r} is not a step id")
    return wf.build()


# -- stage 1: architect -------------------------------------------------------------------------
def _ports(m: type[BaseModel]) -> str:
    def name(tp: Any) -> str:
        return tp.__name__ if isinstance(tp, type) else re.sub(r"(?:\w+\.)+", "", str(tp))

    return "{" + ", ".join(f"{n}: {name(f.annotation)}" for n, f in m.model_fields.items()) + "}"


def _archetypes() -> str:
    nodes = [*(getattr(kn, a) for a in _KNOWLEDGE), DecisionBatchScorer]
    lines = [f"- {c.__name__}: {_ports(c.input)} -> {_ports(c.output)}. {c.__doc__.splitlines()[0]}" for c in nodes]
    lines += [f"  {m.__name__} = {_ports(m)}" for m in (kn.Evidence, kn.FocusedVerbatimWindow, ScoredItem)]
    lines.append("- Agent: one LLM call; its inputs are typed from the bound sources; returns `output_fields`; `task` instructs it.")
    return "\n".join(lines)


class IntentArchitect(Agent):
    """Stage 1: goal + catalog digest -> `WorkflowPlanSpec` in one structured call."""

    input, output = ArchitectIn, WorkflowPlanSpec
    role = "You are the operad workflow architect: you compose typed archetypes into the smallest dataflow graph for a goal."
    task = "Design the workflow for `goal` over the `catalog` databases. Archetypes (input -> output):\n" + _archetypes()
    pinned_rules = (
        "A step reads only `input.<field>` or fields of EARLIER steps (`<step_id>.<field>`).",
        "Bind every required input field of non-Agent steps; Agent inputs bind fields, never whole steps.",
        "Prefer the fewest, cheapest steps: KnowledgeRetrieve then one Agent answers most questions.",
        "When `build_error` is non-empty, return `previous_plan` with exactly that error fixed.",
    )
    config = Configuration(model="thinking_high")


async def catalog_digest(databases: Sequence[str]) -> str:
    """Stage 0 ($0): head pin + tabular tables per database (~400 tokens); failures degrade to the slug.

    Tables are tenant-wide on the bridge (identical per database), so each is listed once.
    """
    client = kn.knowledge_client()
    calls = [(client.head(db), client.tabular_schema(db), client.tabular_overview(db)) for db in databases]
    found = await asyncio.gather(*(c for trio in calls for c in trio), return_exceptions=True)
    lines, seen = [], set()
    for i, db in enumerate(databases):
        pin, schema, overview = found[3 * i : 3 * i + 3]
        lines.append(f"- {db}" + ("" if isinstance(pin, BaseException) else f" (revision {pin.revision[:8]})"))
        stats = {} if isinstance(overview, BaseException) else {t["name"]: t for t in overview.get("tables") or ()}
        tables = [] if isinstance(schema, BaseException) else schema.get("tables") or []
        if not tables:
            lines[-1] += ": text objects only"
        for t in (t for t in tables if t["name"] not in seen):
            seen.add(t["name"])
            o, cols = stats.get(t["name"], {}), ", ".join(c["name"] for c in t.get("columns", [])[:16])
            desc = f" -- {o['description'][:100]}" if o.get("description") else ""
            lines.append(f"  table {t['name']} ({o.get('row_count', '?')} rows): {cols}{desc}")
    return "\n".join(lines) or "(no knowledge databases)"


async def from_intent(goal: str, *, knowledge: Sequence[str] = (), config: Configuration | None = None) -> Module:
    """Goal -> built, spec-round-trippable workflow: catalog digest, 1 architect call, <= 1 repair call."""
    databases = list(knowledge)
    architect = IntentArchitect(config=config)
    x = ArchitectIn(goal=goal, catalog=await catalog_digest(databases), previous_plan="", build_error="")
    plan = (await architect.invoke(x)).response
    try:
        return compile_plan(plan, databases)
    except BuildError as e:
        x = x.model_copy(update={"previous_plan": plan.model_dump_json(), "build_error": str(e)})
    return compile_plan((await architect.invoke(x)).response, databases)
