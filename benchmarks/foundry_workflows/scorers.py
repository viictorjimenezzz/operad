"""Thin wrappers over the official `bench-hub/scorers` (imported by path, never copied).

`score(suite, sample, record) -> dict` with `primary` set to the suite headline:
- legalbench-rag: `union_char_f1` (deterministic char-span P/R/F1 over a byte-exact rebuild of the 714-doc corpus).
- t2-ragbench: `verified_acc` (hub verified-gold manifest over the deterministic, scale/sign aware
  `numerical_accuracy_tol`, reported as secondary; manifest-`excluded` items score None = unrated).
- enterpriserag: fact coverage (`gpt-6-luna` judge verdict precomputed by `judge_enterprise`), abstention on
  `info_not_found`, deterministic `cited_recall` / `zero_extra` over `expected_doc_ids`.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
from functools import cache
from pathlib import Path
from typing import Any

from benchmarks.foundry_workflows.datasets import HERE, U, lbr_doc_text, lbr_rel_paths
from operad.eval.seam import Sample

SCORERS = U / "bench-hub/scorers"
LBR_CORPUS = HERE / ".cache/legalbench-rag"
T2_VERIFIED = SCORERS / "data/t2-ragbench_verified_manifest.json"
PRIMARY = {"legalbench-rag": "union_char_f1", "t2-ragbench": "verified_acc", "enterpriserag": "fact_score"}

JUDGE_PROMPT = (
    "You are a strict grader. You receive a question, a candidate answer, and a numbered list of required facts. "
    "For each fact decide whether the candidate answer states it: paraphrase is fine, but numbers, names and "
    "identifiers must match, and a fact the answer contradicts, hedges between alternatives, or omits is not "
    "supported. Separately decide whether the answer abstains, i.e. says the available documents do not contain "
    "enough information to answer the question (fully or in part). Judge only the candidate answer text."
)
JUDGE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["facts", "abstains"],
    "properties": {
        "facts": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["index", "supported"],
                                             "properties": {"index": {"type": "integer"}, "supported": {"type": "boolean"}}}},
        "abstains": {"type": "boolean"},
    },
}
JUDGE_CACHE_KEY = "operad:EnterpriseJudge:" + hashlib.sha256((JUDGE_PROMPT + json.dumps(JUDGE_SCHEMA, sort_keys=True)).encode()).hexdigest()[:16]


@cache
def _official(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), SCORERS / f"{name}_scorer.py")
    module = sys.modules[spec.name] = importlib.util.module_from_spec(spec)  # dataclasses need the module registered
    spec.loader.exec_module(module)
    return module


def _lbr_corpus(doc_ids: list[str]) -> Path:
    """Materialize the docs the scorer will open (`docs/<doc_id>.md`) from the official corpus."""
    (LBR_CORPUS / "docs").mkdir(parents=True, exist_ok=True)
    for doc_id in doc_ids:
        path = LBR_CORPUS / "docs" / f"{doc_id}.md"
        if doc_id in lbr_rel_paths() and not path.exists():
            path.write_text(lbr_doc_text(doc_id), encoding="utf-8", newline="\n")
    return LBR_CORPUS


@cache
def _t2_verified() -> dict[str, dict[str, Any]]:
    return json.loads(T2_VERIFIED.read_text())["items"]


def score(suite: str, sample: Sample, record: dict[str, Any]) -> dict[str, Any]:
    q = sample.expected
    if suite == "legalbench-rag":
        docs = [*q["gold_doc_ids"], *record.get("cited_doc_ids", []), *(c["doc_id"] for c in record.get("cited_excerpts", []))]
        out = _official("legalbench-rag").score(q, record, _lbr_corpus(docs))
    elif suite == "t2-ragbench":
        t2 = _official("t2-ragbench")
        q = {**q, "gold_doc_ids": q.get("live_gold_doc_ids") or q["gold_doc_ids"]}
        out = t2.score(q, record)
        item = _t2_verified().get(sample.id) or {}
        status = item.get("status")
        out["verified_acc"] = (None if status == "excluded" else
                               t2.score({**q, "gold_answer": item["verified_gold"]}, record)["numerical_accuracy_tol"]
                               if status == "relabeled" else out["numerical_accuracy_tol"])
    else:
        out = _score_enterprise(q, record)
    return {"primary": out[PRIMARY[suite]], **out}


def _score_enterprise(q: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    verdict = record.get("judge") or {}
    supported = {f["index"] for f in verdict.get("facts", []) if f["supported"]}
    n_facts = len(q["answer_facts"])
    coverage = sum(i in supported for i in range(1, n_facts + 1)) / n_facts if n_facts else None
    abstains = bool(verdict.get("abstains"))
    unanswerable = q["question_type"] == "info_not_found"
    expected, cited = set(q["expected_doc_ids"]), set(record.get("cited_doc_ids") or [])
    return {
        "fact_score": float(abstains) if unanswerable else (coverage or 0.0),
        "fact_coverage": coverage,
        "all_facts": int(coverage == 1.0) if coverage is not None and not unanswerable else None,
        "abstained": int(abstains),
        "false_abstention": int(abstains and not unanswerable),
        "cited_recall": len(cited & expected) / len(expected) if expected else None,
        "zero_extra": int(cited <= expected),
        "judged": int(bool(verdict)),
    }


async def judge_enterprise(respond: Any, sample: Sample, answer: str) -> dict[str, Any]:
    """One `gpt-6-luna` judge call; `respond(body, operation)` returns the parsed `/v1/responses` JSON."""
    facts = "\n".join(f"{i}. {f}" for i, f in enumerate(sample.expected["answer_facts"], 1))
    body = {
        "model": "gpt-6-luna",
        "store": False,
        "prompt_cache_key": JUDGE_CACHE_KEY,
        "instructions": JUDGE_PROMPT,
        "input": f"Question:\n{sample.input['question']}\n\nCandidate answer:\n{answer}\n\nRequired facts:\n{facts}",
        "text": {"format": {"type": "json_schema", "name": "verdict", "schema": JUDGE_SCHEMA, "strict": True}},
    }
    res = await respond(body, "foundry_bench_judge")
    return json.loads(next(c["text"] for o in res["output"] if o["type"] == "message" for c in o["content"] if c["type"] == "output_text"))
