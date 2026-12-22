"""`RubricJudgeLoss`: an LLM judge that sees input, answer, reference, cited evidence and trace."""

from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any

from pydantic import BaseModel, Field
from pydantic_core import to_jsonable_python

from operad.core.agent import Agent
from operad.eval.seam import EvalContext, EvalOutcome, Leaf, Sample, TextualGradient

_TRACE_CHARS = 240  # per-frame output budget in the trace summary


class JudgeInput(BaseModel):
    rubric: str = Field(description="Grading criteria to apply.")
    input: str = Field(description="The workflow input.")
    predicted: str = Field(description="The workflow answer to grade.")
    expected: str = Field(default="", description="Reference answer, if any.")
    evidence: list[str] = Field(default_factory=list, description="Cited sources as '[C#] text'.")
    trace: str = Field(default="", description="One line per node: 'path: truncated output'.")


class FieldCritique(BaseModel):
    field: str = Field(description="Answer field name.")
    critique: str = Field(description="Critique for this field.")


class JudgeOutput(BaseModel):
    score: float = Field(description="0..1, higher is better.")
    critique: str = Field(default="", description="What is wrong and how to fix it.")
    by_field: list[FieldCritique] = Field(default_factory=list, description="Critique per answer field.")
    tags: list[str] = Field(default_factory=list, description="Short failure labels.")


class RubricJudge(Agent[JudgeInput, JudgeOutput]):
    input = JudgeInput
    output = JudgeOutput
    role = "You are a strict, calibrated grader."
    task = (
        "Grade the predicted answer against the rubric, using the input, the reference answer, "
        "the cited evidence and the execution trace. Penalize claims the evidence does not support."
    )


class RubricDraftInput(BaseModel):
    task: str = Field(description="What the workflow must do.")
    examples: list[str] = Field(default_factory=list, description="Representative input/expected pairs.")


class RubricDraft(BaseModel):
    rubric: str = Field(description="Numbered, independently checkable grading criteria.")


class RubricDrafter(Agent[RubricDraftInput, RubricDraft]):
    input = RubricDraftInput
    output = RubricDraft
    role = "You design grading rubrics."
    task = (
        "Write a concise rubric for the task. Criteria must generalize: never copy entities, "
        "identifiers or answers from the examples."
    )


def _dump(x: Any) -> str:
    return x if isinstance(x, str) else json.dumps(to_jsonable_python(x, fallback=str), ensure_ascii=False)


def _trace_summary(trace: Any) -> str:
    if trace is None:
        return ""
    return "\n".join(
        f"{f.node_path}: " + (f"ERROR {f.error}" if getattr(f, "error", None) else _dump(f.output_dump)[:_TRACE_CHARS])
        for f in trace.frames
    )


class RubricJudgeLoss:
    """Judge score in [0, 1]; scores below `pass_threshold` carry the critique as gradient."""

    veto = False

    def __init__(self, judge: Leaf, rubric: str, *, pass_threshold: float = 0.8, name: str = "rubric_judge") -> None:
        self.judge = judge
        self.rubric = rubric
        self.pass_threshold = pass_threshold
        self.name = name

    async def __call__(self, ctx: EvalContext) -> EvalOutcome:
        x = JudgeInput(
            rubric=self.rubric,
            input=_dump(ctx.input),
            predicted=_dump(ctx.predicted),
            expected="" if ctx.expected is None else _dump(ctx.expected),
            evidence=[f"[{c.alias}] {c.text}" for c in ctx.citations],
            trace=_trace_summary(ctx.trace),
        )
        out: JudgeOutput = (await self.judge(x)).response
        score = min(1.0, max(0.0, float(out.score)))
        if score >= self.pass_threshold:
            gradient = TextualGradient.null_gradient()
        else:
            by_field = {fc.field: fc.critique for fc in out.by_field}
            gradient = TextualGradient(message=out.critique, by_field=by_field, severity=1.0 - score)
        return EvalOutcome(score=score, gradient=gradient, tags=list(out.tags))


async def draft_rubric_loss(
    task: str, examples: Iterable[Any], drafter: Leaf, *, judge: Leaf, pass_threshold: float = 0.8
) -> RubricJudgeLoss:
    """One `drafter` call (e.g. a built `RubricDrafter`) writes the rubric that `judge` applies."""
    rows = [_dump({"input": e.input, "expected": e.expected} if isinstance(e, Sample) else e) for e in examples]
    out = await drafter(RubricDraftInput(task=task, examples=rows))
    return RubricJudgeLoss(judge, out.response.rubric, pass_threshold=pass_threshold)


__all__ = [
    "JudgeInput",
    "JudgeOutput",
    "RubricDraft",
    "RubricDraftInput",
    "RubricDrafter",
    "RubricJudge",
    "RubricJudgeLoss",
    "draft_rubric_loss",
]
