"""Thin wrappers over the official `bench-hub/scorers` (imported by path, never copied).

`score(suite, sample, record) -> dict` with `primary` set to the suite headline:
- legalbench-rag: `union_char_f1` (deterministic char-span P/R/F1 over a byte-exact rebuild of the 714-doc corpus).
- t2-ragbench: `verified_acc` (hub verified-gold manifest over the deterministic, scale/sign aware
  `numerical_accuracy_tol`, reported as secondary; manifest-`excluded` items score None = unrated).
- enterpriserag: fact coverage (`gpt-6-luna` judge verdict precomputed by `judge_enterprise`), abstention on
  `info_not_found`, deterministic `cited_recall` / `zero_extra` over `expected_doc_ids`.
- frames: `judge_correct` (official FRAMES auto-rater verdict precomputed by `judge_frames`), deterministic
  `all_support_cited` / `all_support_r10` / `gold_recall_*` over `gold_doc_ids`.
- graphrag-medical: `answer_correctness` (GraphRAG-Bench leaderboard Accuracy, precomputed by `judge_graphrag`), plus
  `coverage_score` where the official `metric_config` scores it, deterministic `rouge_l`, and the diagnostics
  `statements_tp/fp/fn` (the official correctness step's statement classification) and `length_ratio` (answer words
  / reference words), which `harness.SuiteCriterion` puts in the gradient message (counts and ratios, never gold text).

Judged suites (`JUDGES`) take the verdict in `record["judge"]`: `harness.SuiteCriterion` memoises each judge call
(`vote`) per `(sample_id, answer, vote)` in `cassettes/judge.jsonl`, so a replayed run rescores byte-identically.
`judge(respond, sample, answer, vote)`: every call is an independent sample of the judge (gpt-6-luna runs at its default
temperature and nothing caches its responses, except graphrag's own per-vote disk cache); `vote(verdicts)` aggregates k.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import os
import sys
from collections import Counter
from functools import cache
from pathlib import Path
from typing import Any

from benchmarks.foundry_workflows.datasets import HERE, U, lbr_doc_text, lbr_rel_paths
from operad.eval.seam import Sample

SCORERS = U / "bench-hub/scorers"
LBR_CORPUS = HERE / ".cache/legalbench-rag"
T2_VERIFIED = SCORERS / "data/t2-ragbench_verified_manifest.json"
PRIMARY = {"legalbench-rag": "union_char_f1", "t2-ragbench": "verified_acc", "enterpriserag": "fact_score", "frames": "judge_correct",
           "graphrag-medical": "answer_correctness"}
GRB_JUDGE_CACHE = HERE / ".cache/graphrag-medical-judge"  # the official scorer's own (valid-output) cache; vote i > 0: vote<i>/
BINARY = ("judge_correct", "abstains")  # verdict fields `vote` takes by majority
STATEMENTS = ("statements_tp", "statements_fp", "statements_fn")  # graphrag correctness-step statement counts
GRB_COVERAGE = ("contextual_summarization", "creative_generation")  # official `generation_eval.metric_config`
FRAMES_ENV = {"FRAMES_JUDGE_URL": "http://127.0.0.1:18443/v1/chat/completions", "FRAMES_JUDGE_CA": "/etc/ssl/cert.pem"}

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
    if name == "frames":  # read at import (06 §4): the loopback gateway, macOS CA bundle
        os.environ.update(FRAMES_ENV)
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
    elif suite == "frames":
        out = _score_frames(q, record)
    elif suite == "graphrag-medical":
        out = _score_graphrag(q, record)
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


async def judge_enterprise(respond: Any, sample: Sample, answer: str, vote: int = 0) -> dict[str, Any]:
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


def _score_frames(q: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    fr = _official("frames")
    gold = fr.dedup(q["gold_doc_ids"])
    verdict = record.get("judge") or {}
    return {
        "judge_correct": int(verdict.get("judge_correct", 0)),
        "judged": int("judge_rationale" in verdict),
        "hop_bucket": fr.hop_bucket(q, gold),
        **fr.recall_fields(gold, fr.dedup(record.get("cited_doc_ids")), fr.dedup(record.get("retrieved_doc_ids"))),
    }


async def judge_frames(respond: Any, sample: Sample, answer: str, vote: int = 0) -> dict[str, Any]:
    """The official FRAMES auto-rater (`frames_scorer.judge`, gpt-6-luna via `FRAMES_JUDGE_URL`; its own client, so
    `respond` is unused). Citation markers are stripped first; an empty answer is 0 without a call. A persistent judge
    failure raises, so it is never memoised as a verdict."""
    fr = _official("frames")
    predicted = fr.judge_input(answer)
    if not predicted:
        return {"judge_correct": 0, "judge_skipped": "empty_answer", **fr.judge_config()}
    verdict = await fr.judge(sample.input["question"], sample.expected["gold_answer"], predicted, None)
    if "judge_error" in verdict:
        raise RuntimeError(f"frames judge: {verdict['judge_error']}")
    return verdict


@cache
def _grb_gateway(loop: asyncio.AbstractEventLoop, vote: int = 0) -> Any:  # per event loop: its client and semaphore bind to one
    grb = _official("graphrag-bench-med")
    return grb.Gateway(base_url="http://127.0.0.1:18443/v1", model=grb.DEFAULT_JUDGE, embed_model=grb.DEFAULT_EMBED, ca=None,
                       concurrency=4, cache_dir=GRB_JUDGE_CACHE / f"vote{vote}" if vote else GRB_JUDGE_CACHE, timeout=180.0)


class _Counting:
    """The official `Gateway`, also keeping the `(TP, FP, FN)` of its correctness classification step."""

    def __init__(self, gw: Any) -> None:
        self.gw, self.counts = gw, None

    def __getattr__(self, name: str) -> Any:
        return getattr(self.gw, name)

    async def chat(self, prompt: str, validate: Any) -> tuple[Any, str | None]:
        value, err = await self.gw.chat(prompt, validate)
        if validate is _official("graphrag-bench-med").v_classification:
            self.counts = value
        return value, err


def _grb_answer(answer: str) -> str:
    grb = _official("graphrag-bench-med")
    return grb.strip_citation_markers(grb.clean_text(answer))[0].strip()


def _score_graphrag(q: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    grb = _official("graphrag-bench-med")
    v, answer, gold = record.get("judge") or {}, _grb_answer(record.get("answer", "")), grb.clean_text(q["gold_answer"]).strip()
    return {
        "answer_correctness": float(v.get("answer_correctness", 0.0)),
        **{k: v.get(k) for k in ("factuality_f1", "semantic_similarity", "coverage_score", *STATEMENTS)},
        "rouge_l": grb.rouge_l_f1(answer, gold) if answer else 0.0,
        "length_ratio": len(answer.split()) / len(gold.split()) if gold else None,
        "judged": int("factuality_f1" in v),
    }


async def judge_graphrag(respond: Any, sample: Sample, answer: str, vote: int = 0) -> dict[str, Any]:
    """Official GraphRAG-Bench generation metrics (`graphrag-bench-med_scorer.QuestionScorer`: upstream prompts verbatim,
    `gpt-6-luna` judge + `text-embedding-3-large` on the loopback gateway; its own client, so `respond` is unused):
    `answer_correctness` (+ its `STATEMENTS` counts) for every type, `coverage_score` for `GRB_COVERAGE`. Vote i > 0
    uses its own disk cache, so it is a fresh judge sample. Citation markers are stripped first; an empty answer is 0
    without a call. A judge failure raises, so it is never memoised as a verdict."""
    grb, q = _official("graphrag-bench-med"), sample.expected
    predicted = _grb_answer(answer)
    if not predicted:
        return {"answer_correctness": 0.0, "judge_skipped": "empty_answer"}
    gw, fails = _Counting(_grb_gateway(asyncio.get_running_loop(), vote)), []
    qs = grb.QuestionScorer(gw, None)
    question, gold = grb.clean_text(q["question"]), grb.clean_text(q["gold_answer"]).strip()
    ac = qs.answer_correctness(question, grb.cap(predicted, grb.MAX_PROMPT_CHARS)[0], gold, fails)
    cov = qs.coverage_score(question, predicted, gold, fails) if q["stratum"] in GRB_COVERAGE else None
    verdict, coverage = await asyncio.gather(ac, cov or asyncio.sleep(0))
    if fails:
        raise RuntimeError(f"graphrag judge: {fails}")
    return {**verdict, **dict(zip(STATEMENTS, gw.counts or ())), **({} if cov is None else {"coverage_score": coverage})}


def vote(verdicts: list[dict[str, Any]]) -> dict[str, Any]:
    """One verdict from k independent verdicts of one answer: majority (ties lose) for `BINARY` fields and for each
    enterprise fact's `supported`, mean for every other number, the first verdict's other fields."""
    k, out = len(verdicts), dict(verdicts[0])
    if k == 1:
        return out
    for key, v in verdicts[0].items():
        xs = [d.get(key) for d in verdicts]
        if key in BINARY:
            out[key] = type(v)(2 * sum(map(bool, xs)) > k)
        elif key == "facts":
            facts = [f for d in verdicts for f in d.get("facts", ())]
            yes = Counter(f["index"] for f in facts if f["supported"])
            out[key] = [{"index": i, "supported": 2 * yes[i] > k} for i in sorted({f["index"] for f in facts})]
        elif all(isinstance(x, int | float) and not isinstance(x, bool) for x in xs):
            out[key] = sum(xs) / k
    return out


JUDGES = {"enterpriserag": judge_enterprise, "frames": judge_frames, "graphrag-medical": judge_graphrag}
