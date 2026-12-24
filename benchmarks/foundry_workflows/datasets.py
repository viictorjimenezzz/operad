"""Leakage-free `"Benchmark"` splits (03-BENCHMARK-PROTOCOL §3, brief §3.5) for the flagship suites + `frames` +
`graphrag-medical`.

Manifests under `splits/<suite>.json` hold question IDs only; gold rows are read at runtime from the
read-only sources below. `python -m benchmarks.foundry_workflows.datasets` regenerates the manifests and
prints counts + pairwise disjointness.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import random
import re
from collections import Counter, defaultdict
from functools import cache
from pathlib import Path
from typing import Any

from operad.eval.seam import Sample

U = Path(os.environ.get("UTHEREAL_ROOT", "/Users/viictorjimenezzz/Documents/uthereal"))
HERE = Path(__file__).resolve().parent
SUITES = ("legalbench-rag", "t2-ragbench", "enterpriserag", "frames", "graphrag-medical")
SPLITS = ("train", "val", "holdout")
SEED = 42

LBR_EXPORT = U / "bench-hub/exports/legalbench-rag/raw/questions.jsonl"
LBR_DATASET = U / "bench-import/evals/legalbench-rag/dataset"  # official corpus/ + benchmarks/
LBR_MINI = U / "bench-import/analysis/legalbench-rag/wave11-full6889q/official_legalbench_rag_mini_776.json"
T2_EXPORT = U / "bench-hub/exports/t2-ragbench/raw/questions.jsonl"
T2_POOL = U / "bench-import/analysis/t2-ragbench/wave12-full23088q/questions_23088.jsonl"
T2_FULL300 = U / "bench-import/evals/t2-ragbench/full300/questions.jsonl"
ENT_FULL = U / "bench-import/evals/enterpriserag/full/questions.jsonl"
ENT_DEV100 = U / "bench-research/archive/eng232v2-terra-solo-8f4383f2a1/dev100/ENG232V2-STOCK-terra-solo/answers.jsonl"
FRAMES_TSV = U / "bench-import/evals/frames/dataset/test.tsv"  # google/frames-benchmark test: Prompt, Answer, reasoning_types
FRAMES_W11 = U / "bench-import/analysis/frames/wave11-full-100pct/evals/full_824q_v1/single-luna/answers.jsonl"  # gold_doc_ids
FRAMES_EXPORT = U / "bench-hub/exports/frames/raw/frozen/questions.jsonl"  # export90 (dev24 + engine Waves 4-7 dev ids)
FRAMES_FULL300 = U / "bench-import/evals/frames/full300/sample.json"  # = ab-arm-{a,b,b-fill,c,c2} panels
FRAMES_HOPGATE = U / "bench-import/analysis/frames/wave11-full-100pct/gates/FramesHopGate-150.json"
GRB_QUESTIONS = U / "bench-import/evals/medical/dataset/medical_questions.json"  # official GraphRAG-Bench Medical (2,062 Q)
GRB_EXPORT = U / "bench-hub/exports/graphrag-bench-med/raw/questions.jsonl"  # hard90 (holds dev24)
GRB_FULL300 = U / "bench-import/evals/medical/full300/sample.txt"  # `med_all_*` ids
GRB_PANELS = (U / "bench-import/evals/medical/questions.jsonl", U / "bench-import/evals/medical/luna/questions.jsonl")
GRB_NAMED = (U / "bench-hub/audits/w11-med-retrieval-gate200-manifest.json", U / "bench-hub/audits/w11-graphrag-orch-forensics.md",
             U / "bench-hub/audits/w11-graphrag-final-verify.md", U / "bench-hub/designs/w12-medical-retrieval-breakthrough.md")  # fmt: skip
SOURCE_DESCRIPTIONS = U / "bench-import/prod/{suite}-single/source-descriptions.json"


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _dev24(suite: str) -> list[str]:
    return json.loads((U / f"bench-hub/splits/{suite}_dev24.json").read_text())["question_ids"]


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def _stratified(ids_by_stratum: dict[str, list[str]], quotas: dict[str, int], tag: str) -> list[str]:
    rng = random.Random(f"{SEED}:{tag}")
    out: list[str] = []
    for stratum in sorted(quotas):
        pool = sorted(ids_by_stratum[stratum])
        assert len(pool) >= quotas[stratum], (tag, stratum, len(pool))
        out += sorted(rng.sample(pool, quotas[stratum]))
    return out


def _proportional(ids_by_stratum: dict[str, list[str]], n: int) -> dict[str, int]:
    """Largest-remainder allocation of `n` across strata (ties broken by stratum name)."""
    total = sum(len(v) for v in ids_by_stratum.values())
    exact = {s: n * len(v) / total for s, v in ids_by_stratum.items()}
    quotas = {s: int(x) for s, x in exact.items()}
    for s in sorted(exact, key=lambda s: (quotas[s] - exact[s], s))[: n - sum(quotas.values())]:
        quotas[s] += 1
    return quotas


# ---------------------------------------------------------------------------------------------- legalbench-rag


def lbr_doc_id(rel_path: str) -> str:
    """Doc ID formula of `bench-hub/exports/legalbench-rag/raw/build_dataset.py` (byte-identical docs)."""
    slug = re.sub(r"[^a-z0-9]+", "_", Path(rel_path).stem.lower()).strip("_")[:42].rstrip("_")
    return f"{rel_path.split('/')[0]}__{slug}_{hashlib.sha256(rel_path.encode()).hexdigest()[:6]}"


def lbr_header(rel_path: str) -> str:
    stem = Path(rel_path).stem.replace(".pdf||", " — ").replace(".pdf", "").replace("~", " - ")
    title = re.sub(r"\s+", " ", stem.replace("%20", " ").replace("_", " ")).strip()
    return f"# {title}\n\n"


@cache
def lbr_rel_paths() -> dict[str, str]:
    root = LBR_DATASET / "corpus"
    return {lbr_doc_id(rel): rel for rel in (p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())}


def lbr_doc_text(doc_id: str) -> str:
    rel = lbr_rel_paths()[doc_id]
    return lbr_header(rel) + (LBR_DATASET / "corpus" / rel).read_text(encoding="utf-8")


@cache
def _lbr_official(stratum: str) -> list[dict[str, Any]]:
    return json.loads((LBR_DATASET / f"benchmarks/{stratum}.json").read_text())["tests"]


def _lbr_official_row(qid: str) -> dict[str, Any]:
    stratum, idx = re.fullmatch(r"lbr_(.+)_(\d+)_[0-9a-f]+", qid).groups()
    test = _lbr_official(stratum)[int(idx)]
    spans = [
        {"doc_id": lbr_doc_id(s["file_path"]), "start": s["span"][0] + len(lbr_header(s["file_path"])),
         "end": s["span"][1] + len(lbr_header(s["file_path"]))}
        for s in sorted(test["snippets"], key=lambda s: s["span"][0])
    ]
    return {"id": qid, "stratum": stratum, "question": test["query"], "gold_spans": spans,
            "gold_doc_ids": list(dict.fromkeys(s["doc_id"] for s in spans))}


def _lbr_splits() -> tuple[dict[str, list[str]], dict[str, dict[str, Any]]]:
    export = {r["id"]: r for r in _jsonl(LBR_EXPORT)}
    dev = _dev24("legalbench-rag")
    taken = {tuple(r["original_id"].rsplit("_", 1)) for r in export.values()}
    taken_q = {_norm(r["question"]) for r in export.values()}
    by_stratum: dict[str, list[str]] = defaultdict(list)
    for qid in json.loads(LBR_MINI.read_text())["question_ids"]:
        stratum, idx = re.fullmatch(r"lbr_(.+)_(\d+)_[0-9a-f]+", qid).groups()
        if (stratum, idx) not in taken and _norm(_lbr_official(stratum)[int(idx)]["query"]) not in taken_q:
            by_stratum[stratum].append(qid)
    train = _stratified(by_stratum, dict.fromkeys(("cuad", "maud", "contractnli", "privacy_qa"), 16), "legalbench-rag:train")
    return {"train": train, "val": dev, "holdout": [q for q in export if q not in set(dev)]}, export


# ---------------------------------------------------------------------------------------------- t2-ragbench


def _t2_splits() -> tuple[dict[str, list[str]], dict[str, dict[str, Any]]]:
    export = {r["id"]: r for r in _jsonl(T2_EXPORT)}
    dev = _dev24("t2-ragbench")
    full300 = _jsonl(T2_FULL300)
    taken_ids = {r["question_id"] for r in full300}
    taken_q = {_norm(r["question"]) for r in [*export.values(), *full300]}
    taken_orig = {r["original_id"] for r in export.values()}
    by_stratum: dict[str, list[str]] = defaultdict(list)
    for r in _t2_pool().values():
        if r["id"] not in taken_ids and r["original_id"] not in taken_orig and _norm(r["question"]) not in taken_q:
            by_stratum[r["hardness_signals"]["sub_dataset"]].append(r["id"])
    train = _stratified(by_stratum, dict.fromkeys(("FinQA", "TAT-DQA", "ConvFinQA"), 20), "t2-ragbench:train")
    train = [q for q in train if not _t2_gold_anomaly(_t2_pool()[q])]
    return {"train": train, "val": dev, "holdout": [q for q in export if q not in set(dev)]}, export


def _t2_gold_anomaly(row: dict[str, Any]) -> bool:
    """Train-only label hygiene: a gold the official scorer cannot parse (lists, dates, prose: 0 for any answer), or
    an unscaled-decimal ConvFinQA percent gold (`0.23` for a percentage question that is not a proportion/ratio)."""
    from benchmarks.foundry_workflows.scorers import _official  # lazy: scorers imports this module

    t2 = _official("t2-ragbench")
    gold, q = t2.parse_gold(row["gold_answer"]), row["question"]
    if gold is None:
        return True
    value, pct, _ = gold
    return (row["hardness_signals"]["sub_dataset"] == "ConvFinQA" and not pct and 0 < abs(value) < 1
            and re.search(r"percent|%", q, re.I) is not None and t2.PROPORTION_Q.search(q) is None)


@cache
def _t2_pool() -> dict[str, dict[str, Any]]:
    return {r["id"]: r for r in _jsonl(T2_POOL)}


@cache
def _t2_live_doc_ids() -> dict[str, list[str]]:
    """normalized question -> live-Cloud `t2full_*`/`t2p2doc_*` gold docs (export90 uses retired `t2doc_*`)."""
    out: dict[str, list[str]] = defaultdict(list)
    for r in _t2_pool().values():
        out[_norm(r["question"])] += [d for d in r["gold_doc_ids"] if d not in out[_norm(r["question"])]]
    return out


# ---------------------------------------------------------------------------------------------- enterpriserag


def _ent_splits() -> tuple[dict[str, list[str]], dict[str, dict[str, Any]]]:
    full = {r["question_id"]: r for r in _jsonl(ENT_FULL)}
    dev100 = sorted({r["question_id"] for r in _jsonl(ENT_DEV100)})
    dev_by: dict[str, list[str]] = defaultdict(list)
    rest_by: dict[str, list[str]] = defaultdict(list)
    for qid, r in full.items():
        (dev_by if qid in set(dev100) else rest_by)[r["question_type"]].append(qid)
    val = _stratified(dev_by, _proportional(dev_by, 30), "enterpriserag:val")
    holdout = _stratified(rest_by, _proportional(rest_by, 60), "enterpriserag:holdout")
    pool_by = {k: [q for q in v if q not in set(holdout)] for k, v in rest_by.items()}  # untouched: full - dev100 - holdout
    val60 = _stratified(pool_by, _proportional(pool_by, 60), "enterpriserag:val60")
    ids = {"train": [q for q in dev100 if q not in set(val)], "val": val, "holdout": holdout, "val60": val60}
    # W6 fresh splits from the still-untouched pool (full - dev100 - holdout - val60 = 280); locked holdout drawn first
    fresh_by = {k: [q for q in v if q not in set(val60)] for k, v in pool_by.items()}
    for split, n in (("holdout_fresh", 80), ("val100", 100)):
        ids[split] = _stratified(fresh_by, _proportional(fresh_by, n), f"enterpriserag:{split}")
        fresh_by = {k: [q for q in v if q not in set(ids[split])] for k, v in fresh_by.items()}
    return ids, full


# ---------------------------------------------------------------------------------------------- frames


FRAMES_TYPES = (("Tabular reasoning", "tabular"), ("Post processing", "postprocessing"),
                ("Temporal reasoning", "temporal"), ("Numerical reasoning", "numerical"))  # fmt: skip


def _frames_stratum(reasoning_types: str) -> str:
    """Primary reasoning type: the first of FRAMES_TYPES the row carries, else `multiple_constraints`."""
    tags = {t.strip() for t in reasoning_types.split("|")}
    return next((name for tag, name in FRAMES_TYPES if tag in tags), "multiple_constraints")


def _frames_rows() -> dict[str, dict[str, Any]]:
    """`frames_full_<original_id>` (W11 naming) -> gold row: test.tsv text/answer + W11 gold docs (06 §3 doc ids)."""
    csv.field_size_limit(10**9)
    with FRAMES_TSV.open(encoding="utf-8", newline="") as f:
        tsv = {r[""]: r for r in csv.DictReader(f, delimiter="\t")}
    rows = {}
    for a in _jsonl(FRAMES_W11):
        t = tsv[a["original_id"]]
        rows[a["question_id"]] = {
            "id": a["question_id"], "original_id": a["original_id"], "question": t["Prompt"].strip(),
            "gold_answer": t["Answer"].strip(), "gold_doc_ids": a["gold_doc_ids"],
            "stratum": _frames_stratum(t["reasoning_types"]), "reasoning_types": t["reasoning_types"],
            "hardness_signals": {"num_gold_docs": len(a["gold_doc_ids"])}, "w11_stratum": a["stratum"],
        }  # fmt: skip
    return rows


def frames_excluded() -> dict[str, set[str]]:
    """`original_id`s of every earlier frames panel: export90 (holds dev24 and the engine dev ids), full300 (= the
    A/B arms), FramesHopGate-150 and the W11 hard strata (180 rows labelled other than `full_824`)."""
    export = _jsonl(FRAMES_EXPORT)
    assert set(_dev24("frames")) <= {r["id"] for r in export}
    rows = _frames_rows().values()
    return {
        "export90": {r["original_id"] for r in export},
        "full300": {r["original_id"] for r in json.loads(FRAMES_FULL300.read_text())},
        "hopgate150": {str(int(q.rsplit("_", 1)[1])) for q in json.loads(FRAMES_HOPGATE.read_text())["question_ids"]},
        "w11_strata180": {r["original_id"] for r in rows if r["w11_stratum"] != "full_824"},
    }


def _frames_splits() -> tuple[dict[str, list[str]], dict[str, dict[str, Any]]]:
    rows = _frames_rows()
    taken = set().union(*frames_excluded().values())
    taken_q = {_norm(r["question"]) for r in rows.values() if r["original_id"] in taken}
    docs = set(source_doc_ids("frames").values())
    by: dict[str, list[str]] = defaultdict(list)
    for qid, r in rows.items():
        if r["original_id"] not in taken and _norm(r["question"]) not in taken_q and r["gold_doc_ids"] and set(r["gold_doc_ids"]) <= docs:
            by[r["stratum"]].append(qid)
    ids: dict[str, list[str]] = {}
    for split, n in (("holdout", 40), ("val", 20), ("train", 40)):  # locked holdout drawn first
        ids[split] = _stratified(by, _proportional(by, n), f"frames:{split}")
        by = {k: [q for q in v if q not in set(ids[split])] for k, v in by.items()}
    return {s: ids[s] for s in SPLITS}, rows


# ---------------------------------------------------------------------------------------------- graphrag-medical


GRB_TYPES = {"Fact Retrieval": "fact_retrieval", "Complex Reasoning": "complex_reasoning",
             "Contextual Summarize": "contextual_summarization", "Creative Generation": "creative_generation"}  # fmt: skip


def _grb_rows() -> dict[str, dict[str, Any]]:
    """`med_all_<index>` (W12 naming: position in the official file) -> official question, gold answer and type."""
    return {
        f"med_all_{i:04d}": {"id": f"med_all_{i:04d}", "original_id": q["id"], "question": q["question"].strip(),
                             "gold_answer": q["answer"].strip(), "stratum": GRB_TYPES[q["question_type"]]}
        for i, q in enumerate(json.loads(GRB_QUESTIONS.read_text()))
    }  # fmt: skip


def _grb_splits() -> tuple[dict[str, list[str]], dict[str, dict[str, Any]]]:
    """Equal quotas per official question type, drawn from the 2,062 minus every earlier panel (hard90 = dev24 +
    export, full300, the 14 + 15 hand-checked questions) and minus any question whose text occurs twice.
    `holdout_fresh` (W9, 15 per type) comes from what is left after train, val and holdout, also minus the
    `med_all_*` ids that earlier retrieval audits name (`GRB_NAMED`: the gate200 panel, W11/W12 forensics)."""
    rows, export = _grb_rows(), _jsonl(GRB_EXPORT)
    assert set(_dev24("graphrag-bench-med")) <= {r["id"] for r in export}
    taken = {r["original_id"] for r in [*export, *(r for p in GRB_PANELS for r in _jsonl(p))]}
    taken |= {rows[q]["original_id"] for q in GRB_FULL300.read_text().split()}
    n_text = Counter(_norm(r["question"]) for r in rows.values())
    by: dict[str, list[str]] = defaultdict(list)
    for qid, r in rows.items():
        if r["original_id"] not in taken and n_text[_norm(r["question"])] == 1:
            by[r["stratum"]].append(qid)
    ids: dict[str, list[str]] = {}
    for split, n in (("holdout", 15), ("val", 10), ("train", 10)):  # per type; locked holdout drawn first
        ids[split] = _stratified(by, dict.fromkeys(by, n), f"graphrag-medical:{split}")
        by = {k: [q for q in v if q not in set(ids[split])] for k, v in by.items()}
    named = {q for p in GRB_NAMED for q in re.findall(r"med_all_\d{4}", p.read_text())}
    by = {k: [q for q in v if q not in named] for k, v in by.items()}
    ids["holdout_fresh"] = _stratified(by, dict.fromkeys(by, 15), "graphrag-medical:holdout_fresh")
    used = [rows[q] for s in SPLITS for q in ids[s]]
    fresh = [rows[q] for q in ids["holdout_fresh"]]
    assert not {r["original_id"] for r in fresh} & (taken | {r["original_id"] for r in used}), "holdout_fresh: original_id reused"
    assert not {_norm(r["question"]) for r in fresh} & {_norm(r["question"]) for r in used}, "holdout_fresh: question reused"
    return {**{s: ids[s] for s in SPLITS}, "holdout_fresh": ids["holdout_fresh"]}, rows


# ---------------------------------------------------------------------------------------------- public API


@cache
def regenerate(suite: str) -> tuple[dict[str, list[str]], dict[str, dict[str, Any]]]:
    """Deterministic `{split: [ids]}` plus the export/full gold rows keyed by id."""
    return {"legalbench-rag": _lbr_splits, "t2-ragbench": _t2_splits, "enterpriserag": _ent_splits, "frames": _frames_splits,
            "graphrag-medical": _grb_splits}[suite]()


@cache
def source_doc_ids(suite: str) -> dict[str, str]:
    """`id_datasource -> doc_id` (06 §3) from `source-descriptions.json` (enterpriserag: see `bridge.doc_ids`)."""
    docs = json.loads(Path(str(SOURCE_DESCRIPTIONS).format(suite=suite)).read_text())["documents"]
    return {d["root_source"]["id_datasource"]: d["filename"].removesuffix(".md") for d in docs}


def manifest_path(suite: str) -> Path:
    return HERE / "splits" / f"{suite}.json"


def _gold_row(suite: str, qid: str, rows: dict[str, dict[str, Any]]) -> dict[str, Any]:
    if suite == "legalbench-rag":
        return rows[qid] if qid in rows else _lbr_official_row(qid)
    if suite == "t2-ragbench":
        row = rows.get(qid) or _t2_pool()[qid]
        return {**row, "live_gold_doc_ids": _t2_live_doc_ids()[_norm(row["question"])]}
    return rows[qid]


def load(suite: str, split: str) -> list[Sample]:
    ids, rows = regenerate(suite)
    assert json.loads(manifest_path(suite).read_text()) == ids, f"{suite}: manifest drifted from regeneration"
    samples = []
    for qid in ids[split]:
        row = _gold_row(suite, qid, rows)
        stratum = row.get("question_type") or (row.get("hardness_signals") or {}).get("sub_dataset") or row["stratum"]
        samples.append(Sample(id=qid, input={"question": row["question"]}, expected=row, stratum=stratum, tags=(suite, split)))
    return samples


def main() -> None:
    from operad.eval.stats import assert_disjoint

    for suite in SUITES:
        ids, _ = regenerate(suite)
        manifest_path(suite).write_text(json.dumps(ids, indent=1) + "\n")
        assert all(len(set(v)) == len(v) for v in ids.values()), f"{suite}: duplicate ids"
        assert_disjoint(**ids)
        strata = {s: dict(sorted(Counter(x.stratum for x in load(suite, s)).items())) for s in ids}
        print(suite, {s: len(v) for s, v in ids.items()}, "disjoint", strata)


if __name__ == "__main__":
    main()
