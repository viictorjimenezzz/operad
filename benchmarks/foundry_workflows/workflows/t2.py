"""`T2FinancialWorkflow` (Baseline B seed) for `t2-ragbench`: numeric QA over filing tables.

    question -> Parallel(table: SQLPlanner(luna, effort none) -> SafeTabular(t2_ragbench_financials),
                         text:  SearchScreenRead(t2-ragbench, approve = screen-approved + top-4 ranks))
             -> Fn(render_evidence)                       $0: titled [C#] excerpts + [T#] rows
             -> VerifiedSynthesizer(FormulaWriter)        luna (effort low): operands + expression, $0 DraftAuditor
             -> ToolNode(calculate)                       $0 Decimal arithmetic + unit scale
             -> Fn(compose)                               "Final answer: <value>" + citations

    uv run --no-sync python -m benchmarks.foundry_workflows.workflows.t2 --split train --limit 8
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import json
import operator
import re
from decimal import Decimal, InvalidOperation, localcontext
from functools import cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from benchmarks.foundry_workflows import datasets
from operad import Agent, Configuration, Fn, Parallel, ToolNode, Workflow, tool
from operad.agents import SearchScreenRead, SQLPlanner, VerifiedSynthesizer
from operad.agents.patterns import PATCH_RULE, PatchIn, Screened
from operad.eval.seam import EvalContext
from operad.platform.knowledge import KnowledgeQuery, KnowledgeTabular, ReadRequest, TableOut, TabularQuery
from operad.platform.sidecar import FocusedVerbatimWindow
from operad.runtime.context import current_context
from operad.utils.errors import KnowledgeError

DB = "t2-ragbench"
SUITE = "t2-ragbench"
MAX_TABLE_ROWS = 40
TOP_RANKS = 4  # search ranks always read, whatever the screen says
CATALOG = (
    "table t2_ragbench_financials (one row per reported cell of a filing table): company VARCHAR (full name, match "
    "with ILIKE), line_item VARCHAR (row label, lower case), fiscal_period VARCHAR, fiscal_year INTEGER (period the "
    "value refers to), filing_year INTEGER (year of the report), value_raw VARCHAR (cell as printed), value_numeric "
    "DOUBLE, unit_scale VARCHAR ('millions' | 'thousands' | 'units' | 'percent' | 'per_share' | 'billions' | 'ones'), "
    "metric_category VARCHAR. statement_type is 'other_schedule' on every row: never filter on it."
)


# -- ports ------------------------------------------------------------------------------------
class Question(BaseModel):
    question: str


class Answer(BaseModel):
    answer: str
    derivation: str
    citations: list[str]


Scale = Literal["units", "thousands", "millions", "billions", "percent"]


class Operand(BaseModel):
    name: str = Field(description="Identifier used in `expression`, e.g. rev_2015.")
    label: str = Field(description="Line item, entity and period.")
    value: str = Field(description="The number exactly as printed, e.g. 1,570 or (23.4).")
    scale: Scale
    source: str = Field(description="Its citation, e.g. [C3] or [T1].")


class Solution(BaseModel):
    reasoning: str
    operands: list[Operand]
    expression: str
    result_kind: Literal["amount", "percent", "ratio", "number"]


class SolveIn(PatchIn[Solution]):
    question: str
    evidence: str


class EvidenceIn(BaseModel):
    windows: list[FocusedVerbatimWindow]
    table: TableOut


class EvidenceText(BaseModel):
    text: str


class CalcResult(BaseModel):
    ok: bool
    value: str
    display: str
    error: str


class ComposeIn(BaseModel):
    solution: Solution
    result: CalcResult


# -- leaves -----------------------------------------------------------------------------------
class FormulaWriter(Agent):
    input, output = SolveIn, Solution
    role = "You are a meticulous financial analyst."
    task = (
        "Answer the numeric `question` from `evidence`: filing excerpts [C#], each headed by its document title "
        "(company, report year, table caption, units), and SQL rows [T#] extracted from filing tables. Pick the "
        "operands the answer needs, each with its citation, and write `expression`, arithmetic over operand names "
        "(+ - * / parentheses, numeric constants) whose value is the answer; a deterministic calculator evaluates it."
    )
    pinned_rules = (
        "Match the company, line item, fiscal year or period, and scale the question asks; prefer [C#] text over "
        "[T#] rows, which can be mis-extracted.",
        "Change from X to Y is Y - X; percentage change is (Y - X) / X * 100; for change, ratio or average "
        "questions take every period's operand, from the same table when possible.",
        "Copy each value as printed and set `scale` from the table header or title units (e.g. '$ in thousands'); "
        "parenthesized values are negative. Never convert units inside `expression`.",
        "result_kind: percent for percentages and percentage changes (expression already x100), ratio for "
        "proportions or ratios not asked as a percent, amount for money, number for counts and per-share values.",
        "When the evidence states the asked quantity itself (a total, index level, rate or reported change), its "
        "expression is that single operand; compute only what the evidence does not state.",
        "Cite in `source` with [C#]/[T#] aliases from `evidence` only; never use quotation marks.",
        PATCH_RULE,
    )


class SafeTabular(KnowledgeTabular):
    """KnowledgeTabular that turns a rejected SQL plan into an empty table instead of failing the run."""

    async def _answer(self, sc: Any, ticket: Any, x: TabularQuery) -> TableOut:
        try:
            return await super()._answer(sc, ticket, x)
        except KnowledgeError:
            return TableOut(alias="", columns=[], rows=[], truncated=False)


class TableLookup(Workflow[KnowledgeQuery, TableOut]):
    def __init__(self) -> None:
        super().__init__()
        self.planner = SQLPlanner(context=CATALOG, config=Configuration(model="gpt-6-luna", reasoning_effort="none"))
        self.tabular = SafeTabular(DB)

    def forward(self, x):
        return self.tabular(sql=self.planner(x).sql)


# -- $0 transforms ----------------------------------------------------------------------------
@cache
def _titles() -> dict[str, str]:
    """`id_datasource -> title` of the publication's source descriptions (company, report year, caption, units)."""
    path = Path(str(datasets.SOURCE_DESCRIPTIONS).format(suite=SUITE))
    return {d["root_source"]["id_datasource"]: d.get("title") or "" for d in json.loads(path.read_text())["documents"]}


def render_evidence(x: EvidenceIn) -> EvidenceText:
    sc = current_context().sidecar  # type: ignore[union-attr]
    blocks = []
    for w in x.windows:
        title = _titles().get(sc.get(w.alias).reference["identity"].get("id_datasource", ""), "")
        blocks.append(f"[{w.alias}] {title}\n{w.text}")
    t = x.table
    if t.alias and t.rows:
        rows = "\n".join(" | ".join("" if v is None else str(v) for v in r) for r in t.rows[:MAX_TABLE_ROWS])
        blocks.append(f"[{t.alias}] SQL rows ({' | '.join(t.columns)})\n{rows}")
    return EvidenceText(text="\n\n".join(blocks) or "(no evidence found)")


def approve_or_top(x: Screened) -> ReadRequest:
    """Screen-approved aliases plus the top search ranks: a table's 220-char receipt often hides the asked row."""
    rel = {s.index: s.scores["relevance"] for s in x.scores}
    ranked = sorted((i for i in rel if rel[i].choice == "relevant"), key=lambda i: -rel[i].probabilities.get("relevant", 0.0))
    keep = list(dict.fromkeys([*ranked[:8], *range(min(TOP_RANKS, len(x.evidence)))]))
    return ReadRequest(aliases=[x.evidence[i].alias for i in keep], focus=x.query)


_MULT = {"units": 1, "thousands": 10**3, "millions": 10**6, "billions": 10**9, "percent": 1}
_WORD = {"thousands": "thousand", "millions": "million", "billions": "billion"}
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}


def _number(text: str) -> Decimal:
    s = text.strip().translate({0x2212: "-", 0x2013: "-", 0xA0: " "})
    neg = s.startswith("(") and s.endswith(")")
    s = re.sub(r"[^\d.\-]", "", s)
    v = Decimal(s)
    return -abs(v) if neg else v


def _eval(node: ast.AST, env: dict[str, Decimal]) -> Decimal:
    if isinstance(node, ast.Expression):
        return _eval(node.body, env)
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.left, env), _eval(node.right, env))
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub | ast.UAdd):
        v = _eval(node.operand, env)
        return -v if isinstance(node.op, ast.USub) else v
    if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
        return Decimal(str(node.value))
    if isinstance(node, ast.Name) and node.id in env:
        return env[node.id]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("abs", "min", "max"):
        args = [_eval(a, env) for a in node.args]
        return {"abs": lambda: abs(args[0]), "min": lambda: min(args), "max": lambda: max(args)}[node.func.id]()
    raise ValueError(f"unsupported expression element {ast.dump(node)[:80]}")


def _fmt(v: Decimal, places: int) -> str:
    q = v.quantize(Decimal(1).scaleb(-places))
    s = f"{q:f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


@tool
def calculate(operands: list[Operand], expression: str, result_kind: str) -> CalcResult:
    """Evaluate `expression` over the operands with Decimal math; amounts keep their shared scale word."""
    amounts = {o.scale for o in operands if o.scale != "percent"}
    shared = amounts.pop() if len(amounts) == 1 else "units"
    try:
        with localcontext() as ctx:
            ctx.prec = 28
            env = {o.name: _number(o.value) * (1 if o.scale in ("percent", shared) else _MULT[o.scale]) for o in operands}
            v = _eval(ast.parse(expression.replace("^", "**").strip(), mode="eval"), env)
    except (SyntaxError, ValueError, KeyError, InvalidOperation, ZeroDivisionError, IndexError) as exc:
        return CalcResult(ok=False, value="", display="", error=f"{type(exc).__name__}: {exc}"[:200])
    if result_kind == "percent":
        display = f"{_fmt(v, 2 if abs(v) >= 1 else 4)}%"
    elif result_kind == "ratio":
        display = _fmt(v, 4)
    else:
        display = _fmt(v, 2 if abs(v) >= 1 else 4) + (f" {_WORD[shared]}" if shared in _WORD else "")
    return CalcResult(ok=True, value=_fmt(v, 6), display=display, error="")


def compose(x: ComposeIn) -> Answer:
    s, r = x.solution, x.result
    cites = list(dict.fromkeys(m for o in s.operands for m in re.findall(r"[CT]\d+", o.source)))
    marks = f" [{', '.join(cites)}]" if cites else ""
    terms = "; ".join(f"{o.name} = {o.label}: {o.value} {o.scale} {o.source}" for o in s.operands)
    final = r.display if r.ok else "not computable"
    derivation = f"{terms}; {s.expression} = {final}".replace('"', "'")
    return Answer(answer=f"Final answer: {final}{marks}", derivation=derivation, citations=cites)


# -- workflow ---------------------------------------------------------------------------------
class T2FinancialWorkflow(Workflow[Question, Answer]):
    def __init__(self) -> None:
        super().__init__()
        text = SearchScreenRead(DB)
        text.approve = Fn(approve_or_top, input=Screened, output=ReadRequest)
        self.retrieve = Parallel(table=TableLookup(), text=text)
        self.evidence = Fn(render_evidence, input=EvidenceIn, output=EvidenceText)
        self.solve = VerifiedSynthesizer(FormulaWriter(config=Configuration(model="gpt-6-luna", reasoning_effort="low")))
        self.calc = ToolNode(calculate)
        self.compose = Fn(compose, input=ComposeIn, output=Answer)

    def forward(self, x):
        r = self.retrieve(query=x.question)
        ev = self.evidence(windows=r.text.windows, table=r.table)
        s = self.solve(question=x.question, evidence=ev.text)
        c = self.calc(operands=s.operands, expression=s.expression, result_kind=s.result_kind)
        return self.compose(solution=s, result=c)


def to_record(ctx: EvalContext) -> dict[str, Any]:
    """Scorer record: cited/retrieved `id_datasource`s mapped to scorer doc ids (search-rank order)."""
    ids = datasets.source_doc_ids(SUITE)
    doc = {c.alias: ids.get(c.reference["identity"].get("id_datasource", ""), "") for c in ctx.citations}
    cited = [doc.get(m, "") for m in ctx.predicted.citations]
    return {
        "answer": ctx.predicted.answer,
        "cited_doc_ids": [d for d in dict.fromkeys(cited) if d],
        "retrieved_doc_ids": [d for d in dict.fromkeys(doc.values()) if d],
        "cited_excerpts": [],
    }


async def main(split: str, limit: int | None, concurrency: int, name: str) -> None:
    from benchmarks.foundry_workflows.harness import baseline_a_scores, run
    from operad.eval.stats import paired_bootstrap

    sc = await run(T2FinancialWorkflow(), SUITE, split, to_record=to_record, name=name, concurrency=concurrency, limit=limit)
    print(json.dumps({"n": sc.n, "mean": sc.mean, "per_stratum": sc.per_stratum, "grounding": sc.citation_grounding_rate,
                      "cost_mean": sc.cost_microusd_mean, "cost_total": sc.cost_microusd_total,
                      "p50_ms": sc.latency_p50_ms, "p95_ms": sc.latency_p95_ms}, indent=1))
    if split == "val" and limit is None:
        print(paired_bootstrap(sc.scores, baseline_a_scores(SUITE)).model_dump())


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="train", choices=("train", "val"))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--concurrency", type=int, default=2)
    ap.add_argument("--name", default="b_seed")
    a = ap.parse_args()
    # run the importable module, not `__main__`: tool cassette keys and spec import paths use `__module__`
    from benchmarks.foundry_workflows.workflows import t2

    asyncio.run(t2.main(a.split, a.limit, a.concurrency, a.name))
