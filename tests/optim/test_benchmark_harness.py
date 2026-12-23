"""Offline invariants of the live `"Benchmark"` harness (splits + scorer wrappers); skips without the sources."""

from __future__ import annotations

import json

import pytest

from benchmarks.foundry_workflows import datasets as ds
from operad.eval.seam import Sample
from operad.eval.stats import assert_disjoint

SOURCES = (ds.LBR_EXPORT, ds.LBR_MINI, ds.LBR_DATASET, ds.T2_EXPORT, ds.T2_POOL, ds.T2_FULL300, ds.ENT_FULL, ds.ENT_DEV100,
           ds.FRAMES_TSV, ds.FRAMES_W11, ds.FRAMES_EXPORT, ds.FRAMES_FULL300, ds.FRAMES_HOPGATE,
           *(ds.U / f"bench-hub/scorers/{s}_scorer.py" for s in ("legalbench-rag", "t2-ragbench", "frames")))
pytestmark = pytest.mark.skipif(not all(p.exists() for p in SOURCES), reason="read-only benchmark sources absent")

COUNTS = {"legalbench-rag": {"train": 64, "val": 24, "holdout": 72}, "t2-ragbench": {"train": 51, "val": 24, "holdout": 66},
          "enterpriserag": {"train": 70, "val": 30, "holdout": 60, "val60": 60}, "frames": {"train": 40, "val": 20, "holdout": 40},
          "graphrag-medical": {"train": 40, "val": 40, "holdout": 60}}


@pytest.mark.parametrize("suite", ds.SUITES)
def test_splits_disjoint_exact_and_pinned(suite: str) -> None:
    ids, _ = ds.regenerate(suite)
    assert {s: len(set(v)) for s, v in ids.items()} == COUNTS[suite]  # exact counts, no duplicates
    assert_disjoint(**ids)
    assert json.loads(ds.manifest_path(suite).read_text()) == ids
    val = ds.load(suite, "val")
    assert all(set(s.input) == {"question"} for s in val)


def test_enterprise_val60_is_the_untouched_pool() -> None:
    ids, full = ds.regenerate("enterpriserag")
    dev100 = {r["question_id"] for r in ds._jsonl(ds.ENT_DEV100)}
    assert set(ids["val60"]) <= set(full) - dev100 - set(ids["holdout"])


def test_frames_splits_avoid_every_earlier_panel_and_resolve_docs() -> None:
    ids, rows = ds.regenerate("frames")
    used = set().union(*(set(v) for v in ids.values()))
    assert not {rows[q]["original_id"] for q in used} & set().union(*ds.frames_excluded().values())
    docs = set(ds.source_doc_ids("frames").values())
    assert all(rows[q]["gold_doc_ids"] and set(rows[q]["gold_doc_ids"]) <= docs for q in used)


def test_legalbench_perfect_record_scores_one() -> None:
    from benchmarks.foundry_workflows.scorers import score

    sample = ds.load("legalbench-rag", "val")[0]
    spans = sample.expected["gold_spans"]
    excerpts = [{"doc_id": s["doc_id"], "excerpt": ds.lbr_doc_text(s["doc_id"])[s["start"]:s["end"]]} for s in spans]
    docs = sample.expected["gold_doc_ids"]
    out = score("legalbench-rag", sample, {"answer": "", "cited_doc_ids": docs, "retrieved_doc_ids": docs, "cited_excerpts": excerpts})
    assert out["primary"] == out["union_char_f1"] == 1.0 and out["doc_recall"] == 1.0


@pytest.mark.parametrize(("answer", "expected"), [("Final answer: $125.5 million", 1), ("Final answer: 125,500 million", 0), ("", 0)])
def test_t2_numeric_tolerance_and_scale(answer: str, expected: int) -> None:
    from benchmarks.foundry_workflows.scorers import score

    q = {"id": "fixture", "question": "What was total revenue, in millions?", "gold_answer": "125.5", "gold_doc_ids": ["d1"]}
    out = score("t2-ragbench", Sample(id="fixture", input={"question": q["question"]}, expected=q), {"answer": answer, "cited_doc_ids": ["d1"]})
    assert out["primary"] == out["verified_acc"] == out["numerical_accuracy_tol"] == expected


def test_t2_verified_manifest_excluded_is_unrated() -> None:
    from benchmarks.foundry_workflows.scorers import _t2_verified, score

    qid = next(k for k, v in _t2_verified().items() if v.get("status") == "excluded")
    q = {"id": qid, "question": "What was total revenue?", "gold_answer": "1", "gold_doc_ids": ["d1"]}
    out = score("t2-ragbench", Sample(id=qid, input={"question": q["question"]}, expected=q), {"answer": "Final answer: 1"})
    assert out["primary"] is None and out["numerical_accuracy_tol"] == 1


def test_enterprise_coverage_abstention_and_cited_recall() -> None:
    from benchmarks.foundry_workflows.scorers import score

    q = {"question_type": "basic", "answer_facts": ["a", "b"], "expected_doc_ids": ["dsid_1", "dsid_2"]}
    rec = {"cited_doc_ids": ["dsid_1"], "judge": {"facts": [{"index": 1, "supported": True}, {"index": 2, "supported": False}], "abstains": False}}
    out = score("enterpriserag", Sample(id="e", input={"question": "?"}, expected=q), rec)
    assert (out["primary"], out["cited_recall"], out["zero_extra"], out["false_abstention"]) == (0.5, 0.5, 1, 0)
    unanswerable = {**q, "question_type": "info_not_found", "expected_doc_ids": []}
    out = score("enterpriserag", Sample(id="e", input={"question": "?"}, expected=unanswerable), {"judge": {"facts": [], "abstains": True}})
    assert out["primary"] == 1.0 and out["cited_recall"] is None


def test_frames_scores_memoised_verdict_and_support() -> None:
    from benchmarks.foundry_workflows.scorers import JUDGES, score

    q = {"question": "?", "gold_answer": "x", "gold_doc_ids": ["d1", "d2"], "hardness_signals": {"num_gold_docs": 2}}
    sample = Sample(id="f", input={"question": "?"}, expected=q)
    rec = {"cited_doc_ids": ["d1", "d2"], "retrieved_doc_ids": ["d1", "d2", "d3"], "judge": {"judge_correct": 1, "judge_rationale": "r"}}
    out = score("frames", sample, rec)
    assert (out["primary"], out["all_support_cited"], out["all_support_r10"], out["judged"]) == (1, 1, 1, 1)
    out = score("frames", sample, {"cited_doc_ids": ["d1"]})  # no verdict: 0, never a judge call
    assert (out["primary"], out["all_support_cited"], out["gold_recall_cited"], out["judged"]) == (0, 0, 0.5, 0)
    assert "frames" in JUDGES and score("frames", sample, rec) == score("frames", sample, rec)
