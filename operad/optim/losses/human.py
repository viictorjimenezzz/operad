"""`HumanFeedbackLoss`: human ratings keyed by sample and run, never by output content."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from operad.eval.seam import EvalContext, EvalOutcome, TextualGradient


class HumanFeedbackLoss:
    """Ratings from JSONL rows `{"sample_id", "trace_id"?, "rating": 0..1, "rationale"?, "tags"?}`.

    Lookup is `(sample_id, ctx.trace.run_id)` first, then the latest row for `sample_id`,
    so a re-run (new trace id, e.g. epoch 2) still finds its rating. Unrated samples return
    `score=nan` with tag `"unrated"`, which aggregators drop from means. The file is
    re-read whenever its mtime changes.
    """

    name = "human_feedback"
    veto = False

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._mtime: int | None = None
        self._rows: dict[tuple[str, str | None], dict[str, Any]] = {}

    def _load(self) -> dict[tuple[str, str | None], dict[str, Any]]:
        mtime = self.path.stat().st_mtime_ns if self.path.exists() else None
        if mtime != self._mtime:
            self._rows = {}
            for line in self.path.read_text(encoding="utf-8").splitlines() if mtime is not None else ():
                if line.strip():
                    row = json.loads(line)
                    self._rows[(row["sample_id"], row.get("trace_id"))] = row
                    self._rows[(row["sample_id"], None)] = row
            self._mtime = mtime
        return self._rows

    async def __call__(self, ctx: EvalContext) -> EvalOutcome:
        rows = self._load()
        row = rows.get((ctx.sample_id, getattr(ctx.trace, "run_id", None))) or rows.get((ctx.sample_id, None))
        if row is None:
            return EvalOutcome(score=math.nan, tags=["unrated"])
        score = float(row["rating"])
        gradient = TextualGradient.null_gradient()
        if score < 1.0:
            gradient = TextualGradient(message=f"Human rating {score:.2f}: {row.get('rationale', '')}", severity=1.0 - score)
        return EvalOutcome(score=score, gradient=gradient, tags=list(row.get("tags", ())))


__all__ = ["HumanFeedbackLoss"]
