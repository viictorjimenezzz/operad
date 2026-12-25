"""Criteria (`Loss`es) over a full `EvalContext`; see `operad.eval` for aggregation."""

from __future__ import annotations

from .criterion import CompositeCriterion, Criterion
from .grounding import CitationGroundingLoss
from .human import HumanFeedbackLoss
from .judge import (
    JudgeInput,
    JudgeOutput,
    RubricDraft,
    RubricDraftInput,
    RubricDrafter,
    RubricJudge,
    RubricJudgeLoss,
    draft_loss,
    draft_rubric_loss,
)

__all__ = [
    "CitationGroundingLoss",
    "CompositeCriterion",
    "Criterion",
    "HumanFeedbackLoss",
    "JudgeInput",
    "JudgeOutput",
    "RubricDraft",
    "RubricDraftInput",
    "RubricDrafter",
    "RubricJudge",
    "RubricJudgeLoss",
    "draft_loss",
    "draft_rubric_loss",
]
