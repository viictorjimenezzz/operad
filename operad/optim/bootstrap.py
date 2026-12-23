"""Trace-bootstrapped few-shot mining and hard contrastive anchors (04-SOTA-DESIGN §2.2.2, B4).

`BootstrapExampleMiner` harvests real `(input_dump, output_dump)` pairs of one node from
passing train runs only (zero synthetic examples). A demo over `max_tokens` (~ len(json) / 4)
whose output cites evidence (`[C#]`/`[T#]` aliases: a RAG writer) is first projected onto its
cited evidence (`cited_projection`) and then budgeted at `writer_max_tokens` (writer inputs carry
whole evidence sets, 400-5,000 tokens); any other demo over `max_tokens` is dropped. Identical
inputs are de-duplicated, and `k` demos are picked greedily by
`new stratum/tag coverage + 0.5 * hardness`, ties broken by fewer tokens then
`(sample_id, input)`. `hardness = min(1, (1 - score) + max decision entropy)` rewards
near-boundary passes, so coverage always dominates. Offering a sample id outside
`train_ids` raises: holdout/val data never becomes an example. A frame whose input holds an
`ImagePart` (a top-level field or list of them, as `render.image_fields` allows) is never mined: its
dump carries a redacted `sha256:` ref, which is no image a demo could show.

`hard_anchors` pairs each failing stratum at a node with its `k` hardest passing runs: same
stratum first (other strata fill in, so anchors exist whenever a passing run has a view at the
node), then lowest score, then highest decision entropy (`DecisionOut.entropy`, nested allowed),
then highest token Jaccard of the node input to the failures' inputs. `fit` passes every passing
train run seen so far (all steps and parents), not only the current minibatch's.
Path conventions are documented in `operad.optim.blamer`.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from functools import cached_property
from typing import Any

from pydantic import BaseModel, ConfigDict

from operad.core.llm import ImagePart
from operad.eval.seam import EvalOutcome, Sample, WorkflowTrace, all_text, as_text
from operad.optim.blamer import PASS_THRESHOLD, passed

Run = tuple[Sample, WorkflowTrace, EvalOutcome]
_ALIAS = re.compile(r"(?<![A-Za-z0-9])[CT]\d+(?![A-Za-z0-9])")
_BLOCK = re.compile(r"\n\n(?=\[[CT]\d+\])")  # rendered evidence text: "[C3] title\n..." blocks
_IMAGE_KEYS = ImagePart.model_fields.keys()  # an `ImagePart` dump has exactly these keys


class Demo(BaseModel):
    model_config = ConfigDict(frozen=True)

    sample_id: str
    input: dict[str, Any]
    output: dict[str, Any]
    tags: tuple[str, ...] = ()

    @cached_property
    def tokens(self) -> int:
        return len(json.dumps({"input": self.input, "output": self.output}, default=str)) // 4


def decisions(x: Any) -> Iterator[Mapping[str, Any]]:
    """Every `DecisionOut`-shaped dict (has `probabilities`) nested anywhere in an output dump."""
    if isinstance(x, Mapping):
        if isinstance(x.get("probabilities"), Mapping):
            yield x
        for v in x.values():
            yield from decisions(v)
    elif isinstance(x, list):
        for v in x:
            yield from decisions(v)


def entropy(x: Any) -> float:
    return max((float(d.get("entropy", 0.0)) for d in decisions(x)), default=0.0)


def cited_projection(x: Any, cited: set[str]) -> Any:
    """`x` keeping only cited evidence: list items with an uncited `alias` are dropped (and a list item
    whose non-empty list this empties, e.g. a document left without passages); in rendered evidence
    text, `[alias]`-headed blocks are kept only when cited."""
    if isinstance(x, str):
        blocks = _BLOCK.split(x)
        heads = [_ALIAS.match(b[1:]) if b.startswith("[") else None for b in blocks]
        return "\n\n".join(b for b, h in zip(blocks, heads) if h is None or h.group() in cited)
    if isinstance(x, Mapping):
        return {k: cited_projection(v, cited) for k, v in x.items()}
    if not isinstance(x, list):
        return x
    out = []
    for v in x:
        if isinstance(v, Mapping) and isinstance(v.get("alias"), str) and v["alias"] not in cited:
            continue
        p = cited_projection(v, cited)
        if isinstance(v, Mapping) and any(isinstance(w, list) and w and not p[k] for k, w in v.items()):
            continue
        out.append(p)
    return out


def _has_image(dump: Mapping[str, Any]) -> bool:
    image = lambda v: isinstance(v, Mapping) and v.keys() == _IMAGE_KEYS  # noqa: E731
    return any(image(v) or (isinstance(v, list) and any(map(image, v))) for v in dump.values())


def _tokens(x: Any) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", as_text(x).lower()))


def _jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def _views(trace: WorkflowTrace, node: str) -> list[dict[str, Any]]:
    return [{"input": f.input_dump, "output": f.output_dump} for f in trace.frames if f.node_path == node]


def hard_anchors(node: str, passing: Iterable[Run], failing: Iterable[Run], *, k: int = 3) -> list[dict[str, Any]]:
    """`(input, output)` views at `node` of the `k` hardest passing runs per failing stratum, same stratum first; a run
    is listed once."""
    fails: dict[str, list[set[str]]] = defaultdict(list)
    for s, t, _ in failing:
        fails[s.stratum] += [_tokens(v["input"]) for v in _views(t, node)]
    passing = [(s, o, vs) for s, t, o in passing if (vs := _views(t, node))]
    chosen: dict[str, list[dict[str, Any]]] = {}
    for stratum, ftoks in sorted(fails.items()):
        ranked = sorted(
            (s.stratum != stratum, o.score, -entropy([v["output"] for v in vs]),
             -max((_jaccard(_tokens(v["input"]), f) for v in vs for f in ftoks), default=0.0), s.id, vs)
            for s, o, vs in passing
        )  # fmt: skip
        chosen.update((sid, vs) for *_, sid, vs in ranked[:k] if sid not in chosen)
    return [v for vs in chosen.values() for v in vs]


@dataclass(frozen=True)
class BootstrapExampleMiner:
    k: int = 3
    max_tokens: int = 350
    writer_max_tokens: int = 1600
    pass_threshold: float = PASS_THRESHOLD

    def mine(self, node_path: str, runs: Iterable[Run], *, train_ids: set[str]) -> list[Demo]:
        pool: dict[str, tuple[Demo, frozenset[str], float]] = {}
        for sample, trace, outcome in runs:
            if sample.id not in train_ids:
                raise ValueError(f"sample {sample.id!r} is not in train_ids")
            if not passed(outcome, self.pass_threshold):
                continue
            cover = frozenset({f"stratum:{sample.stratum}", *sample.tags})
            for f in trace.frames:
                if f.node_path != node_path or f.error:
                    continue
                if not isinstance(f.input_dump, Mapping) or not isinstance(f.output_dump, Mapping) or _has_image(f.input_dump):
                    continue
                demo = Demo(sample_id=sample.id, input=dict(f.input_dump), output=dict(f.output_dump), tags=sample.tags)
                budget = self.max_tokens
                if demo.tokens > budget and (cited := set(_ALIAS.findall(all_text(demo.output)))):
                    demo = Demo(sample_id=sample.id, input=cited_projection(demo.input, cited), output=demo.output, tags=sample.tags)
                    budget = self.writer_max_tokens
                hard = min(1.0, max(0.0, 1.0 - outcome.score) + entropy(demo.output))
                key = json.dumps(demo.input, sort_keys=True, default=str)
                if demo.tokens <= budget and (key not in pool or sample.id < pool[key][0].sample_id):
                    pool[key] = (demo, cover, hard)
        candidates = [pool[key] for key in sorted(pool, key=lambda key: (pool[key][0].sample_id, key))]
        chosen: list[Demo] = []
        covered: set[str] = set()
        while candidates and len(chosen) < self.k:
            best = min(candidates, key=lambda c: (-(len(c[1] - covered) + 0.5 * c[2]), c[0].tokens))
            candidates.remove(best)
            chosen.append(best[0])
            covered |= best[1]
        return chosen


__all__ = ["BootstrapExampleMiner", "Demo", "cited_projection", "decisions", "entropy", "hard_anchors"]
