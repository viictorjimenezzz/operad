"""`T2FinancialWorkflow` v2 (Baseline B seed) for `t2-ragbench`: numeric QA over filing tables.

    question -> HybridTabularRetrieve(routed)     top-8 query-focused windows [C#]; s1-decision router runs
                                                  SQLPlanner(luna, effort none) -> rows [T#] only for tabular queries
             -> Fn(render_evidence)               $0: titled [C#] excerpts + [T#] rows
             -> VerifiedSynthesizer(FormulaWriter) luna (effort low): operands + expression + found_all, $0 audit
             -> Guard(found_all, else Deepen)     KnowledgeExpand on the rank-1 filing -> re-solve (F2)
             -> Fn(bind) -> ToolNode(NumericCalcTool)  $0 Decimal arithmetic over scale-normalised operands
             -> Fn(compose)                       "Final answer: <value>" + citations

    uv run --no-sync python -m benchmarks.foundry_workflows.workflows.t2 --split train --limit 8 [--variant generic]

Every prompt is a generic goal charter; nothing in it is specific to any split's questions. `variant="generic"` is the
same graph, schema, calculator and $0 transforms with an unspecialized writer (1-line task, no role, rules or examples)
and the auto-generated `catalog_digest` instead of the hand-annotated `CATALOG` (Gate 4 zero-shot start; never tune).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from decimal import Decimal, InvalidOperation
from functools import cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from benchmarks.foundry_workflows import datasets
from operad import Agent, Configuration, Fn, Guard, ToolNode, Workflow
from operad.agents import VerifiedSynthesizer
from operad.agents.patterns import PATCH_RULE, HybridEvidence, HybridTabularRetrieve, PatchIn, _Graph
from operad.agents.retrieval import SQLPlanner
from operad.eval.seam import EvalContext
from operad.platform.knowledge import KnowledgeExpand, KnowledgeTabular, ReadRequest, TableOut, VerbatimSet
from operad.platform.sidecar import FocusedVerbatimWindow
from operad.runtime.context import current_context
from operad.tools.calc import NumericCalcTool

DB = "t2-ragbench"
SUITE = "t2-ragbench"
MAX_TABLE_ROWS = 40
DEEP_KEEP = 3  # search windows kept beside the expanded rank-1 filing on a deepen pass
LUNA_LOW = Configuration(model="gpt-6-luna", reasoning_effort="low")
CATALOG = (
    "table t2_ragbench_financials (one row per reported cell of a filing table): company VARCHAR (full name, match "
    "with ILIKE), line_item VARCHAR (row label, lower case), fiscal_period VARCHAR, fiscal_year INTEGER (period the "
    "value refers to), filing_year INTEGER (year of the report), value_raw VARCHAR (cell as printed), value_numeric "
    "DOUBLE, unit_scale VARCHAR ('millions' | 'thousands' | 'units' | 'percent' | 'per_share' | 'billions' | 'ones'), "
    "metric_category VARCHAR. statement_type is 'other_schedule' on every row: never filter on it."
)
# `variant="generic"`: `catalog_digest(["t2-ragbench"])` at revision 9f718082, frozen (the constructor stays offline).
GENERIC_CATALOG = (
    "- t2-ragbench (revision 9f718082)\n"
    "  table t2_ragbench_financials (7293 rows): metric_row_id, series_id, doc_id, id_datasource, company, "
    "company_sector, line_item, metric_category, statement_type, fiscal_period, fiscal_year:int, filing_year:int, "
    "fiscal_period_end:date, published_at:date, value_raw, value_numeric:num, unit_scale, unit_multiplier:num, "
    "value_normalized:num, is_per_share:bool, prior_value_numeric:num, yoy_change_pct:num, yoy_growth_positive:int, "
    "has_restatement:bool -- Benchmark panel dataset for t2-ragbench (PK: metric_row_id)\n"
    "    statement_type values: 'other_schedule'\n"
    "    unit_scale values: 'millions' | 'units' | 'thousands' | 'percent' | 'billions' | 'per_share' | 'ones'\n"
    "    company_sector values: 'Unspecified'\n"
    "    metric_category values: 'other_schedule' | 'debt_and_interest' | 'revenue' | 'tax' | 'expense' | "
    "'assets_and_equity' | 'net_income' | 'operating_income' | 'cash_flow'"
)
GENERIC_WRITER = {"role": "", "task": "Answer the question using the retrieved evidence and cite sources.", "rules": (),
                  "examples": ()}  # fmt: skip
Variant = Literal["v2", "generic", "v3"]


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
    label: str = Field(description="Short line item and period, e.g. net revenue 2015.")
    value: str = Field(description="The number exactly as printed, e.g. 1,570 or (23.4).")
    scale: Scale
    source: str = Field(description="Its citation, e.g. [C3] or [T1].")


class Solution(BaseModel):
    reasoning: str = Field(description="One short sentence: which figures answer the question and how.")
    operands: list[Operand]
    expression: str
    result_kind: Literal["amount", "percent", "ratio", "number", "year"]
    found_all: bool = Field(description="False when an operand the answer needs is not in `evidence`.")


class SolveIn(PatchIn[Solution]):
    question: str
    evidence: str


class EvidenceIn(BaseModel):
    windows: list[FocusedVerbatimWindow]
    table: TableOut
    more: list[FocusedVerbatimWindow] = []  # in-document expansion; replaces same-alias windows, read first


class EvidenceText(BaseModel):
    text: str


class DeepenIn(BaseModel):
    question: str
    retrieved: HybridEvidence
    solution: Solution


class CalcIn(BaseModel):
    expression: str


class ComposeIn(BaseModel):
    solution: Solution
    value: str  # calculator result ("" when it failed)


# -- leaves -----------------------------------------------------------------------------------
class FormulaWriter(Agent):
    input, output = SolveIn, Solution
    role = "You are a meticulous financial analyst."
    task = (
        "Answer the numeric `question` from `evidence` (filing excerpts [C#] headed by their document title: company, "
        "report year, caption, units; SQL rows [T#]): pick the cited operands it needs and write `expression` over "
        "their names (+ - * / ** parentheses, numeric constants); a calculator evaluates it."
    )
    rules = (
        "Match the company, line item, period and scale the question asks; prefer [C#] text over [T#] rows.",
        "When the evidence states the asked quantity itself, `expression` is that single operand. Change is new - old; "
        "percentage change is (new - old) / old * 100; take every period's operand from the same table when possible.",
        "Copy values as printed and set `scale` from the table or title units; parenthesized values are negative. "
        "The calculator reconciles operands of different scales: never multiply or divide by 1,000 to convert units.",
        "A stated decrease, decline or loss in an amount is negative unless the question asks for its magnitude; "
        "ratios and rates keep their natural sign.",
        "result_kind: percent for percentages (expression already x100), ratio for proportions or ratios not asked as "
        "a percent, amount for money, number for counts and per-share values, year when the answer is a year (decide "
        "it yourself; its expression is that four-digit year alone).",
        "Always commit to one non-empty expression: when an exact figure is missing, use the closest figure the "
        "evidence gives for it and set `found_all` false.",
    )
    pinned_rules = ("Cite each operand's `source` with [C#]/[T#] aliases from `evidence` only; never use quotation marks.",
                    PATCH_RULE)  # fmt: skip
    config = LUNA_LOW


def writer(variant: Variant = "v2") -> VerifiedSynthesizer:
    return VerifiedSynthesizer(FormulaWriter(**(GENERIC_WRITER if variant == "generic" else {})))


class SafeCalc(ToolNode):
    """`ToolNode(NumericCalcTool)` whose rejected expression yields an empty result instead of failing the run."""

    async def forward(self, x: Any) -> Any:
        try:
            return await super().forward(x)
        except RuntimeError:
            return self.output(result="")


# -- $0 transforms ----------------------------------------------------------------------------
@cache
def _titles() -> dict[str, str]:
    """`id_datasource -> title` of the publication's source descriptions (company, report year, caption, units)."""
    path = Path(str(datasets.SOURCE_DESCRIPTIONS).format(suite=SUITE))
    return {d["root_source"]["id_datasource"]: d.get("title") or "" for d in json.loads(path.read_text())["documents"]}


def render_evidence(x: EvidenceIn) -> EvidenceText:
    sc = current_context().sidecar  # type: ignore[union-attr]
    more = {w.alias for w in x.more}
    blocks = []
    for w in [*x.more, *(w for w in x.windows if w.alias not in more)]:
        title = _titles().get(sc.get(w.alias).reference["identity"].get("id_datasource", ""), "")
        blocks.append(f"[{w.alias}] {title}\n{w.text}")
    t = x.table
    if t.alias and t.rows:
        rows = "\n".join(" | ".join("" if v is None else str(v) for v in r) for r in t.rows[:MAX_TABLE_ROWS])
        blocks.append(f"[{t.alias}] SQL rows ({' | '.join(t.columns)})\n{rows}")
    return EvidenceText(text="\n\n".join(blocks) or "(no evidence found)")


def keep_solution(x: DeepenIn) -> Solution:
    return x.solution


def rank1(x: DeepenIn) -> ReadRequest:
    """The rank-1 search hit alone: `KnowledgeExpand` reads its filing around the question."""
    return ReadRequest(aliases=[w.alias for w in x.retrieved.evidence.windows[:1]], focus=x.question)


def top3_distinct(x: DeepenIn) -> ReadRequest:
    """First 3 distinct-document search hits for `variant="v3"` deep expansion."""
    ctx = current_context()
    aliases: list[str] = []
    seen_docs: set[str] = set()
    for w in x.retrieved.evidence.windows:
        doc = ""
        if ctx is not None:
            doc = ctx.sidecar.get(w.alias).reference.get("identity", {}).get("id_datasource", "")
        key = doc or w.alias
        if key not in seen_docs:
            seen_docs.add(key)
            aliases.append(w.alias)
            if len(aliases) >= 3:
                break
    return ReadRequest(aliases=aliases, focus=x.question)


def keep_table(x: DeepenIn) -> TableOut:
    return x.retrieved.table


class DeepenEvidenceIn(BaseModel):
    retrieved: HybridEvidence
    more: VerbatimSet


class DeepenV3EvidenceIn(BaseModel):
    retrieved: HybridEvidence
    more: VerbatimSet
    table: TableOut


def deepened(x: DeepenEvidenceIn) -> EvidenceIn:
    """The expanded rank-1 filing first, then the next DEEP_KEEP search windows."""
    return EvidenceIn(windows=x.retrieved.evidence.windows[: 1 + DEEP_KEEP], table=x.retrieved.table, more=x.more.windows)


def deepened_v3(x: DeepenV3EvidenceIn) -> EvidenceIn:
    """Expanded top-3 filings first, then remaining search windows and (original or fallback) SQL rows."""
    return EvidenceIn(windows=x.retrieved.evidence.windows[: 3 + DEEP_KEEP], table=x.table, more=x.more.windows)


_MULT = {"units": 1, "thousands": 10**3, "millions": 10**6, "billions": 10**9, "percent": 1}
_WORD = {"thousands": "thousand", "millions": "million", "billions": "billion"}
_NAME = re.compile(r"\b[A-Za-z_]\w*\b")


def _number(text: str) -> Decimal:
    s = text.strip().translate({0x2212: "-", 0x2013: "-", 0xA0: " "})
    neg = s.startswith("(") and s.endswith(")")
    v = Decimal(re.sub(r"[^\d.\-]", "", s))
    return -abs(v) if neg else v


def _shared(s: Solution) -> str:
    amounts = {o.scale for o in s.operands if o.scale != "percent"}
    return amounts.pop() if len(amounts) == 1 else "units"


def bind(s: Solution) -> CalcIn:
    """Operand names -> printed values (amounts of mixed scale normalised to units) for `NumericCalcTool`."""
    shared, env = _shared(s), {}
    for o in s.operands:
        try:
            env[o.name] = _number(o.value) * (1 if o.scale in ("percent", shared) else _MULT[o.scale])
        except InvalidOperation:
            continue
    expr = _NAME.sub(lambda m: f"({env[m[0]]:f})" if m[0] in env else m[0], s.expression.replace("^", "**"))
    return CalcIn(expression=expr.strip())


def _fmt(v: Decimal, places: int) -> str:
    s = f"{v.quantize(Decimal(1).scaleb(-places)):f}"
    return s.rstrip("0").rstrip(".") if "." in s else s


def compose(x: ComposeIn) -> Answer:
    s = x.solution
    cites = list(dict.fromkeys(m for o in s.operands for m in re.findall(r"[CT]\d+", o.source)))
    marks = f" [{', '.join(cites)}]" if cites else ""
    final = "not computable"
    if x.value:
        v, shared = Decimal(x.value), _shared(s)
        if s.result_kind == "year":
            final = _fmt(v, 0)
        elif s.result_kind == "percent":
            final = f"{_fmt(v, 2 if abs(v) >= 1 else 4)}%"
        elif s.result_kind == "ratio":
            final = _fmt(v, 4)
        else:
            final = _fmt(v, 2 if abs(v) >= 1 else 4) + (f" {_WORD[shared]}" if shared in _WORD else "")
    terms = "; ".join(f"{o.name} = {o.label}: {o.value} {o.scale} {o.source}" for o in s.operands)
    derivation = f"{terms}; {s.expression} = {final}".replace('"', "'")
    return Answer(answer=f"Final answer: {final}{marks}", derivation=derivation, citations=cites)


# -- workflow ---------------------------------------------------------------------------------
class Deepen(Workflow[DeepenIn, Solution]):
    """F2: read the rank-1 filing around the question (sibling tables, notes) and solve again."""

    def __init__(self, variant: Variant = "v2") -> None:
        super().__init__()
        self.target = Fn(rank1, input=DeepenIn, output=ReadRequest)
        self.expand = KnowledgeExpand(DB, max_docs=2)  # one alias in: one filing read
        self.merge = Fn(deepened, input=DeepenEvidenceIn, output=EvidenceIn)
        self.evidence = Fn(render_evidence, input=EvidenceIn, output=EvidenceText)
        self.solve = writer(variant)

    def forward(self, x):
        more = self.expand(self.target(x))
        ev = self.evidence(self.merge(retrieved=x.retrieved, more=more))
        return self.solve(question=x.question, evidence=ev.text)


class _DeepenSQL(_Graph):
    def forward(self, x):
        return self.tabular(sql=self.planner(query=x.question).sql)


class DeepenV3(Workflow[DeepenIn, Solution]):
    """v3 deepen: expand top-3 distinct filings + SQL fallback if initial retrieval skipped SQL, then re-solve."""

    def __init__(self, variant: Variant = "v3") -> None:
        super().__init__()
        self.target = Fn(top3_distinct, input=DeepenIn, output=ReadRequest)
        self.expand = KnowledgeExpand(DB, max_docs=3, fail_soft=True)
        sql_fallback = _DeepenSQL(
            DeepenIn, TableOut,
            planner=SQLPlanner(context=CATALOG, config=Configuration(model="gpt-6-luna", reasoning_effort="none")),
            tabular=KnowledgeTabular(DB, fail_soft=True),
        )
        self.table = Guard(lambda x: x.retrieved.table.alias, then=Fn(keep_table, input=DeepenIn, output=TableOut),
                           otherwise=sql_fallback)  # fmt: skip
        self.merge = Fn(deepened_v3, input=DeepenV3EvidenceIn, output=EvidenceIn)
        self.evidence = Fn(render_evidence, input=EvidenceIn, output=EvidenceText)
        self.solve = writer("v2" if variant == "v3" else variant)

    def forward(self, x):
        more = self.expand(self.target(x))
        table = self.table(x)
        ev = self.evidence(self.merge(retrieved=x.retrieved, more=more, table=table))
        return self.solve(question=x.question, evidence=ev.text)


class T2FinancialWorkflow(Workflow[Question, Answer]):
    def __init__(self, variant: Variant = "v2") -> None:
        super().__init__()
        catalog = GENERIC_CATALOG if variant == "generic" else CATALOG
        self.retrieve = HybridTabularRetrieve(DB, catalog=catalog, tabular_mode="routed")
        self.retrieve.table.tabular.planner.config = Configuration(model="gpt-6-luna", reasoning_effort="none")
        self.evidence = Fn(render_evidence, input=EvidenceIn, output=EvidenceText)
        self.solve = writer("v2" if variant == "v3" else variant)
        deepener: Any = DeepenV3(variant) if variant == "v3" else Deepen(variant)
        self.deepen = Guard(lambda x: x.solution.found_all, then=Fn(keep_solution, input=DeepenIn, output=Solution),
                            otherwise=deepener)  # fmt: skip
        self.bind = Fn(bind, input=Solution, output=CalcIn)
        self.calc = SafeCalc(NumericCalcTool)
        self.compose = Fn(compose, input=ComposeIn, output=Answer)

    def forward(self, x):
        r = self.retrieve(query=x.question)
        ev = self.evidence(windows=r.evidence.windows, table=r.table)
        s = self.deepen(question=x.question, retrieved=r, solution=self.solve(question=x.question, evidence=ev.text))
        c = self.calc(expression=self.bind(s).expression)
        return self.compose(solution=s, value=c.result)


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


async def main(split: str, limit: int | None, concurrency: int, name: str, variant: Variant = "v2") -> None:
    from benchmarks.foundry_workflows.harness import baseline_a_scores, run
    from operad.eval.stats import paired_bootstrap

    sc = await run(T2FinancialWorkflow(variant), SUITE, split, to_record=to_record, name=name, concurrency=concurrency, limit=limit)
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
    ap.add_argument("--name", default="b2_seed")
    ap.add_argument("--variant", default="v2", choices=("v2", "generic", "v3"))
    a = ap.parse_args()
    # run the importable module, not `__main__`: tool cassette keys and spec import paths use `__module__`
    from benchmarks.foundry_workflows.workflows import t2

    asyncio.run(t2.main(a.split, a.limit, a.concurrency, a.name, a.variant))
