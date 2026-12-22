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


def test_hard_anchors_rank_score_then_entropy_then_jaccard() -> None:
    from operad.optim import hard_anchors

    def r(sid, q, score, stratum="s", ent=0.0):
        out = {"choice": "a", "probabilities": {"a": 1.0}, "entropy": ent}
        return Sample(id=sid, input=q, stratum=stratum), Trace(frames=[Frame("x", input_dump={"q": q}, output_dump=out)]), EvalOutcome(score=score)

    fail = [r("f", "late fee waiver", 0.0)]
    passing = [r("p1", "late fee", 1.0), r("p2", "zzz", 1.0, ent=0.6), r("p3", "x", 0.9), r("p4", "late fee waiver", 0.9, "other")]
    assert [a["input"]["q"] for a in hard_anchors("x", passing, fail, k=3)] == ["x", "zzz", "late fee"]
    demos = BootstrapExampleMiner(k=1, pass_threshold=0.8).mine("x", passing[:2], train_ids={"p1", "p2"})
    assert [d.sample_id for d in demos] == ["p2"]  # same coverage: the near-boundary (high-entropy) pass wins
