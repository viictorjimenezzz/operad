"""Baseline A (03-BENCHMARK-PROTOCOL §4): one `gpt-6-luna` agent, Knowledge tools, `max_tool_rounds=8`.

    uv run python -m benchmarks.foundry_workflows.baseline_a --suite legalbench-rag --split val [--limit N] [--retry-errors]

Writes `baselines/day0_monolithic.<suite>.<split>.jsonl` (per sample) and merges the suite summary into
`baselines/day0_monolithic.json` (`val`) or `baselines/day0_monolithic.<split>.json` (other splits, `arm` set so
Studio still reads it as `baseline_a`). The prompt is generic and fixed before any result was seen (Day-0).
Knowledge and gateway calls go through a `record_missing` cassette (`--cassette`, default
`cassettes/baseline_a.<suite>.jsonl`); `--retry-errors` keeps the error-free rows of the existing per-sample file
and re-runs only the rest. Judged suites (enterpriserag, frames, graphrag-medical) are scored with the suite's official judge.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import re
import statistics
import subprocess
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Any

import httpx

from benchmarks.foundry_workflows.bridge import GATEWAY, KNOWLEDGE, RETRY, Bridge, Usage
from benchmarks.foundry_workflows.datasets import HERE, load
from benchmarks.foundry_workflows.scorers import JUDGES, PRIMARY, score, vote
from operad.eval.seam import Sample
from operad.utils.cassette import CassetteSession
from operad.utils.hashing import canonical_json

MODEL = "gpt-6-luna"
JUDGE_VOTES = 1  # independent judge calls per answer, majority / mean as `scorers.vote` (`gates.VOTES` sets it)
MAX_TOOL_ROUNDS = 8
SAMPLE_CONCURRENCY = 2
KNOWLEDGE_TIMEOUT = 60.0  # hard per-request cap: an upstream search hang becomes a recorded error, not a stall
CASSETTES = HERE / "cassettes"
TABULAR = {"t2-ragbench": "t2_ragbench_financials", "enterpriserag": "enterpriserag_operations", "frames": "frames_multihop_entities"}
ELEMENT = "uth.src.dbelement.document.element.DocumentElement"
SECONDARY = {
    "legalbench-rag": ("union_char_p", "union_char_r", "cited_char_f1", "answer_char_f1", "doc_recall", "doc_cited_recall", "excerpt_align_rate", "no_prediction"),
    "t2-ragbench": ("verified_acc", "alt_gold_match", "any_candidate_match", "retrieval_r10", "cited_recall"),
    "enterpriserag": ("fact_coverage", "all_facts", "abstained", "false_abstention", "cited_recall", "zero_extra", "judged"),
    "frames": ("judged", "all_support_cited", "all_support_r10", "gold_recall_cited", "gold_recall_r10"),
    "graphrag-medical": ("factuality_f1", "semantic_similarity", "coverage_score", "rouge_l", "judged"),
}
NO_DOC_IDS = ("graphrag-medical",)  # no source-descriptions export; its scorer reads only the answer

INSTRUCTIONS = """You answer questions using a private document collection that you can only reach through tools.

How to work:
- Search with knowledge_search. If results are weak, search again with different wording or more specific terms.
- When a passage looks relevant, use knowledge_read on its marker to read the surrounding source text of that document.
- {tabular}
- Every passage shown to you has a marker such as C3. Use only information from passages you were shown.

When you have enough evidence (or have exhausted your searches), stop calling tools and reply with JSON:
- "answer": a complete, direct answer. Put the supporting marker inline after each claim, e.g. [C3]. If the question asks for a number, compute it carefully and end with "Final answer: <value with unit or scale>".
- "citations": one item per supporting passage: {{"marker": "C3", "excerpt": "<text copied character-for-character from that passage>"}}. Copy the exact sentence(s) or clause(s) that support the answer; do not paraphrase inside excerpts. Prefer passages of kind DocumentElement, which are verbatim source text.
If the documents do not contain the information needed, say so explicitly in "answer" instead of guessing."""

ANSWER_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["answer", "citations"],
    "properties": {
        "answer": {"type": "string"},
        "citations": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["marker", "excerpt"],
                                                 "properties": {"marker": {"type": "string"}, "excerpt": {"type": "string"}}}},
    },
}


def _fn(name: str, description: str, **props: dict[str, Any]) -> dict[str, Any]:
    return {"type": "function", "name": name, "description": description, "strict": True,
            "parameters": {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}}


async def tools_for(bridge: Bridge, suite: str) -> list[dict[str, Any]]:
    tools = [
        _fn("knowledge_search", "Hybrid search over the whole collection. Returns passages with markers.",
            query={"type": "string"}, limit={"type": "integer", "description": "1-20 passages"}),
        _fn("knowledge_read", "Read verbatim source text from the document that contains `marker`. `query` focuses on "
            "matching parts of that document; use \"*\" to read it in order.", marker={"type": "string"}, query={"type": "string"}),
    ]
    if table := TABULAR.get(suite):
        schema = await bridge.knowledge("GET", "/knowledge/tabular/schema", params={"database_id": suite})
        cols = ", ".join(f"{c['name']} {c['data_type']}" for t in schema["tables"] if t["name"] == table for c in t["columns"])
        tools.append(_fn("knowledge_tabular", f"Read-only DuckDB SQL over table {table}({cols}). Returns at most 50 rows.",
                         sql={"type": "string"}))
    return tools


class Recorder:
    """`record_missing` cassette over Baseline A's bridge calls. Key = sha256 of (method, url, JSON body); headers
    and tokens never enter the key or the file. Only successful responses are stored, with their live duration, so a
    replayed call reports its recorded latency and cost while spending nothing."""

    def __init__(self, bridge: Bridge, cassette: str) -> None:
        self.bridge = bridge
        self.tape = CassetteSession(CASSETTES / cassette)
        self.live_cost_microusd = 0

    @staticmethod
    def _key(url: str, body: dict[str, Any]) -> str:
        return hashlib.sha256(canonical_json(["POST", url, body]).encode()).hexdigest()

    async def knowledge(self, path: str, body: dict[str, Any]) -> tuple[dict[str, Any], float]:
        """Returns `(response, replayed_ms)`; `replayed_ms` is 0 for a live call."""
        key = self._key(KNOWLEDGE + path, body)
        if (hit := self.tape.get(key)) is not None:
            return hit["data"], hit["ms"]
        t0 = time.monotonic()
        data = await self.bridge.knowledge("POST", path, json=body, timeout=KNOWLEDGE_TIMEOUT)
        self.tape.put(key, "knowledge", {"data": data, "ms": round((time.monotonic() - t0) * 1000)})
        return data, 0.0

    async def respond(self, body: dict[str, Any], operation: str, usage: Usage) -> tuple[dict[str, Any], float]:
        body = {"store": False, **body}  # the exact body `Bridge.respond` sends
        key = self._key(GATEWAY + "/v1/responses", body)
        if (hit := self.tape.get(key)) is not None:
            usage.add(hit["data"]["uth"])
            return hit["data"], hit["ms"]
        t0 = time.monotonic()
        data = await self.bridge.respond(body, operation, usage)
        self.live_cost_microusd += int(data["uth"]["cost_microusd"]["total"])
        self.tape.put(key, "respond", {"data": data, "ms": round((time.monotonic() - t0) * 1000)})
        return data, 0.0


def instructions_for(suite: str) -> str:
    tabular = "Use knowledge_tabular for SQL over the structured table when the question needs exact figures or aggregates." if suite in TABULAR else "Read enough of the source document to quote the exact relevant text."
    return INSTRUCTIONS.format(tabular=tabular)


async def doc_ids(bridge: Bridge, suite: str) -> dict[str, str]:
    return {} if suite in NO_DOC_IDS else await bridge.doc_ids(suite)


def _infra(exc: Exception) -> bool:
    """Transport failure or 429/5xx after `Bridge` retries: the backend was unavailable, not the request wrong."""
    return isinstance(exc, httpx.TransportError) or (isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in RETRY)


class Episode:
    """Per-question state: marker registry (objects actually shown to the agent) and tool dispatch."""

    def __init__(self, rec: Recorder, suite: str, doc_ids: dict[str, str]) -> None:
        self.rec, self.suite, self.doc_ids = rec, suite, doc_ids
        self.shown: dict[str, dict[str, Any]] = {}  # marker -> {ref, doc_id, text}
        self.by_id: dict[str, str] = {}
        self.retrieved: list[str] = []
        self.tool_profile: Counter[str] = Counter()
        self.tool_errors: list[str] = []
        self.infra_errors = 0
        self.round_replayed_ms: list[float] = []

    def _show(self, obj: dict[str, Any], max_chars: int) -> dict[str, Any]:
        ref = obj["reference"]
        key = ref["identity"]["id"]
        doc_id = self.doc_ids.get(ref["identity"]["id_datasource"], "")
        text = str(obj.get("content") or "")[:max_chars]
        if key not in self.by_id:
            self.by_id[key] = f"C{len(self.by_id) + 1}"
        marker = self.by_id[key]
        prev = self.shown.get(marker, {}).get("text", "")
        self.shown[marker] = {"ref": ref, "doc_id": doc_id, "text": text if len(text) > len(prev) else prev}
        if doc_id and doc_id not in self.retrieved:
            self.retrieved.append(doc_id)
        return {"marker": marker, "kind": ref["model"].rsplit(".", 1)[-1], "text": text}

    async def call(self, name: str, args: dict[str, Any]) -> Any:
        self.tool_profile[name] += 1
        try:
            if name == "knowledge_search":
                res = await self._knowledge("/knowledge/search", {
                    "database_id": self.suite, "query": args["query"], "mode": "hybrid", "limit": max(1, min(int(args["limit"]), 20))})
                return [self._show(o, 1200) for o in res["objects"]]
            if name == "knowledge_read":
                if args["marker"] not in self.shown:
                    return {"error": f"unknown marker {args['marker']}"}
                ident = self.shown[args["marker"]]["ref"]["identity"]
                res = await self._knowledge("/knowledge/search", {
                    "database_id": self.suite, "query": args["query"] or "*", "mode": "hybrid", "limit": 15, "model": ELEMENT,
                    "source": {"id_database": ident["id_database"], "id_datasource": ident["id_datasource"]}})
                objs = sorted(res["objects"], key=lambda o: o["serialized"].get("reading_order") or 0)
                return [self._show(o, 3000) for o in objs]
            res = await self._knowledge("/knowledge/tabular/query", {
                "database_id": self.suite, "sql": args["sql"], "parameters": [], "max_rows": 50})
            return {"columns": [c["name"] for c in res["columns"]], "rows": res["rows"], "truncated": res.get("truncated", False)}
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            detail = exc.response.text[:300] if isinstance(exc, httpx.HTTPStatusError) else repr(exc)[:300]
            self.tool_errors.append(f"{name}: {detail}")
            self.infra_errors += _infra(exc)
            return {"error": detail}

    async def _knowledge(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        res, replayed_ms = await self.rec.knowledge(path, body)
        self.round_replayed_ms.append(replayed_ms)
        return res


def _norm(text: str) -> str:
    return " ".join(text.split())


def grounding(ep: Episode, answer: str, citations: list[dict[str, str]]) -> dict[str, Any]:
    markers = set(re.findall(r"\[?(C\d+)\]?", " ".join(re.findall(r"\[[^\]]*\]", answer)))) | {c["marker"].strip("[]") for c in citations}
    excerpts = [c for c in citations if c["excerpt"].strip()]
    valid = sum(m in ep.shown for m in markers)
    verbatim = sum(c["marker"].strip("[]") in ep.shown and _norm(c["excerpt"]) in _norm(ep.shown[c["marker"].strip("[]")]["text"]) for c in excerpts)
    n = len(markers) + len(excerpts)
    return {"n_markers": len(markers), "valid_markers": valid, "n_excerpts": len(excerpts), "verbatim_excerpts": verbatim,
            "grounding": (valid + verbatim) / n if n else None}


async def run_sample(rec: Recorder, suite: str, sample: Sample, tools: list[dict[str, Any]], instructions: str) -> dict[str, Any]:
    bridge = rec.bridge
    usage, judge_usage = Usage(), Usage()
    ep = Episode(rec, suite, await doc_ids(bridge, suite))
    cache_key = "operad:BaselineA:" + hashlib.sha256((instructions + json.dumps(tools, sort_keys=True)).encode()).hexdigest()[:16]
    items: list[Any] = [{"role": "user", "content": sample.input["question"]}]
    final: dict[str, Any] = {"answer": "", "citations": []}
    errors: list[str] = []
    rounds = 0
    replayed_ms = 0.0  # recorded duration of cassette hits (tool calls in a round overlap: count the slowest)
    model_ms = 0.0  # gateway calls only (serial), live or recorded: comparable to the seeds' `model_latency_ms`
    start = time.monotonic()
    try:
        for turn in range(MAX_TOOL_ROUNDS + 1):
            t0 = time.monotonic()
            res, ms = await rec.respond({
                "model": MODEL, "instructions": instructions, "input": items, "tools": tools,
                "tool_choice": "auto" if turn < MAX_TOOL_ROUNDS else "none", "prompt_cache_key": cache_key,
                "include": ["reasoning.encrypted_content"],
                "text": {"format": {"type": "json_schema", "name": "answer", "schema": ANSWER_SCHEMA, "strict": True}},
            }, "foundry_bench_baseline_a", usage)
            replayed_ms += ms
            model_ms += ms or (time.monotonic() - t0) * 1000
            items += res["output"]
            calls = [o for o in res["output"] if o["type"] == "function_call"]
            if not calls:
                text = "".join(c["text"] for o in res["output"] if o["type"] == "message" for c in o["content"] if c["type"] == "output_text")
                final = json.loads(text)
                break
            rounds += 1
            outputs = await asyncio.gather(*(ep.call(c["name"], json.loads(c["arguments"])) for c in calls))
            replayed_ms += max(ep.round_replayed_ms, default=0.0)
            ep.round_replayed_ms.clear()
            items += [{"type": "function_call_output", "call_id": c["call_id"], "output": json.dumps(o, ensure_ascii=False)} for c, o in zip(calls, outputs)]
        else:
            errors.append("no final answer after forced last turn")
    except (httpx.HTTPError, json.JSONDecodeError, KeyError) as exc:
        errors.append((exc.response.text[:300] if isinstance(exc, httpx.HTTPStatusError) else repr(exc))[:300])
    latency_ms = (time.monotonic() - start) * 1000 + replayed_ms
    if ep.infra_errors:
        errors.append(f"knowledge unavailable on {ep.infra_errors} tool call(s)")

    cited = [{"marker": c["marker"].strip("[]"), "excerpt": c["excerpt"],
              "doc_id": ep.shown.get(c["marker"].strip("[]"), {}).get("doc_id", "")} for c in final["citations"]]
    answer_markers = re.findall(r"C\d+", " ".join(re.findall(r"\[[^\]]*\]", final["answer"])))
    cited_doc_ids = list(dict.fromkeys(d for d in [*(c["doc_id"] for c in cited), *(ep.shown.get(m, {}).get("doc_id", "") for m in answer_markers)] if d))
    record: dict[str, Any] = {
        "answer": final["answer"], "cited_doc_ids": cited_doc_ids, "retrieved_doc_ids": ep.retrieved,
        "cited_excerpts": [{"doc_id": c["doc_id"], "excerpt": c["excerpt"]} for c in cited if c["doc_id"]],
        "error": "; ".join(errors),
    }
    if suite in JUDGES and final["answer"].strip():
        try:
            respond = lambda body, op: bridge.respond(body, op, judge_usage)  # noqa: E731
            record["judge"] = vote(list(await asyncio.gather(*(JUDGES[suite](respond, sample, final["answer"], i) for i in range(JUDGE_VOTES)))))
        except (httpx.HTTPError, json.JSONDecodeError, KeyError, StopIteration, RuntimeError) as exc:
            errors.append(f"judge: {exc!r}"[:300])
    return {
        "id": sample.id, "suite": suite, "stratum": sample.stratum, **record, "citations": cited,
        "score": score(suite, sample, record), "grounding": grounding(ep, final["answer"], final["citations"]),
        "cost_microusd": usage.cost_microusd, "input_tokens": usage.input_tokens, "cached_tokens": usage.cached_tokens,
        "output_tokens": usage.output_tokens, "reasoning_tokens": usage.reasoning_tokens, "n_calls": usage.n_calls,
        "judge_cost_microusd": judge_usage.cost_microusd, "latency_ms": round(latency_ms), "model_latency_ms": round(model_ms), "tool_rounds": rounds,
        "tool_profile": dict(ep.tool_profile), "tool_errors": ep.tool_errors, "errors": errors, "judge_votes": JUDGE_VOTES,
    }


def _mean(xs: list[Any]) -> float | None:
    xs = [float(x) for x in xs if isinstance(x, (int, float)) and not isinstance(x, bool)]
    return round(statistics.fmean(xs), 4) if xs else None


def _rank(xs: list[float], p: float) -> float:
    s = sorted(xs)
    return s[max(0, math.ceil(p / 100 * len(s)) - 1)]


def summarize(suite: str, split: str, rows: list[dict[str, Any]]) -> dict[str, Any]:
    lat = [r["latency_ms"] for r in rows]
    commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=HERE, capture_output=True, text=True).stdout.strip()
    return {
        "split": split, "n": len(rows), "primary_metric": PRIMARY[suite],
        "primary_mean": _mean([r["score"]["primary"] for r in rows]),
        "secondary": {k: _mean([r["score"].get(k) for r in rows]) for k in SECONDARY[suite]},
        "by_stratum": {s: _mean([r["score"]["primary"] for r in rows if r["stratum"] == s]) for s in sorted({r["stratum"] for r in rows})},
        "citation_grounding_rate": _mean([r["grounding"]["grounding"] for r in rows]),
        "samples_without_citations": sum(r["grounding"]["grounding"] is None for r in rows),
        "mean_cost_microusd": _mean([r["cost_microusd"] for r in rows]), "total_cost_microusd": sum(r["cost_microusd"] for r in rows),
        "judge_total_cost_microusd": sum(r["judge_cost_microusd"] for r in rows),
        "tokens": {k: sum(r[k] for r in rows) for k in ("input_tokens", "cached_tokens", "output_tokens", "reasoning_tokens", "n_calls")},
        "mean_tool_rounds": _mean([r["tool_rounds"] for r in rows]),
        "p50_latency_ms": _rank(lat, 50), "p95_latency_ms": _rank(lat, 95),
        "errors": sum(bool(r["errors"]) for r in rows), "tool_errors": sum(len(r["tool_errors"]) for r in rows),
        "model": MODEL, "max_tool_rounds": MAX_TOOL_ROUNDS, "git_commit": commit,
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


async def main(suite: str, split: str, limit: int | None, retry_errors: bool, cassette: str | None = None) -> None:
    samples = load(suite, split)[:limit]
    out = HERE / "baselines"
    tag = f"{split}" if limit is None else f"{split}.limit{limit}"
    rows_path = out / f"day0_monolithic.{suite}.{tag}.jsonl"
    kept: dict[str, dict[str, Any]] = {}
    if retry_errors and rows_path.exists():
        kept = {r["id"]: r for r in map(json.loads, rows_path.read_text().splitlines()) if not r["errors"]}
    async with httpx.AsyncClient(timeout=httpx.Timeout(150.0)) as http:
        bridge = Bridge(http)
        rec = Recorder(bridge, cassette or f"baseline_a.{suite}.jsonl")
        await doc_ids(bridge, suite)
        tools = await tools_for(bridge, suite)
        instructions = instructions_for(suite)
        slots = asyncio.Semaphore(SAMPLE_CONCURRENCY)

        async def one(s: Sample) -> dict[str, Any]:
            async with slots:
                row = await run_sample(rec, suite, s, tools, instructions)
                print(f"{s.id} primary={row['score']['primary']} cost={row['cost_microusd']} rounds={row['tool_rounds']} "
                      f"ms={row['latency_ms']} grounding={row['grounding']['grounding']} errors={row['errors'][:1]} "
                      f"tool_errors={[e[:80] for e in row['tool_errors']]}", flush=True)
                return row

        fresh = {r["id"]: r for r in await asyncio.gather(*(one(s) for s in samples if s.id not in kept))}
        rec.tape.close()
    rows = [kept.get(s.id) or fresh[s.id] for s in samples]
    rows_path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
    summary = summarize(suite, split, rows)
    print(json.dumps(summary, indent=1))
    print(f"kept={len(kept)} rerun={len(fresh)} live_cost_microusd={rec.live_cost_microusd}", flush=True)
    if limit is None and summary["errors"] <= 0.25 * summary["n"]:
        path = out / ("day0_monolithic.json" if split == "val" else f"day0_monolithic.{split}.json")
        merged = json.loads(path.read_text()) if path.exists() else ({} if split == "val" else {"arm": "baseline_a"})
        path.write_text(json.dumps({**merged, suite: summary}, indent=1) + "\n")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", required=True, choices=("legalbench-rag", "t2-ragbench", "enterpriserag", "frames", "graphrag-medical"))
    ap.add_argument("--split", default="val", choices=("train", "val", "holdout"))
    ap.add_argument("--limit", type=int)
    ap.add_argument("--retry-errors", action="store_true")
    ap.add_argument("--cassette", help="cassette file under cassettes/ (default: baseline_a.<suite>.jsonl)")
    args = ap.parse_args()
    asyncio.run(main(args.suite, args.split, args.limit, args.retry_errors, args.cassette))
