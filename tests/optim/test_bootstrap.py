"""BootstrapExampleMiner: train-only, passing-only, budgeted, tag-diverse."""

from __future__ import annotations

import pytest

from operad.eval.seam import EvalOutcome, Sample
from operad.optim import BootstrapExampleMiner
from tests.optim.fakes import Frame, Trace

OK, BAD = EvalOutcome(score=1.0), EvalOutcome(score=1.0, veto=True)


def run(sid: str, tags: tuple[str, ...], q: str, outcome: EvalOutcome = OK, size: int = 10):
    trace = Trace(frames=[Frame("x", input_dump={"q": q}, output_dump={"a": "y" * size}), Frame("other")])
    return Sample(id=sid, input=q, tags=tags), trace, outcome


def test_rejects_non_train_ids() -> None:
    with pytest.raises(ValueError, match="train_ids"):
        BootstrapExampleMiner().mine("x", [run("val-1", (), "q")], train_ids={"t1"})


def test_budget_veto_dedupe_and_tag_diversity() -> None:
    runs = [
        run("t4", ("dates",), "q1"),  # duplicate input seen first; smallest id (t1) wins
        run("t2", ("money",), "q2"),
        run("t3", ("dates",), "q3"),
        run("t1", ("money",), "q1"),
        run("t5", ("table",), "q5", outcome=BAD),  # vetoed
        run("t6", ("scope",), "q6", size=2000),  # over budget
    ]
    demos = BootstrapExampleMiner(k=2).mine("x", runs, train_ids={f"t{i}" for i in range(1, 7)})
    assert [(d.sample_id, d.tags) for d in demos] == [("t1", ("money",)), ("t3", ("dates",))]
    assert all(d.tokens <= 350 for d in demos)
