"""Trace-bootstrapped few-shot mining (04-SOTA-DESIGN §2.2.2).

Harvests real `(input_dump, output_dump)` pairs of one node from passing train
runs only (zero synthetic examples). Demos over `max_tokens` (~ len(json) / 4)
are dropped, identical inputs are de-duplicated, and `k` demos are picked greedily
by new-tag coverage, ties broken by fewer tokens then `(sample_id, input)`.
Offering a sample id outside `train_ids` raises: holdout/val data never becomes
an example. Path conventions are documented in `operad.optim.blamer`.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import cached_property
from typing import Any

from pydantic import BaseModel, ConfigDict

from operad.eval.seam import EvalOutcome, Sample, WorkflowTrace
from operad.optim.blamer import passed


class Demo(BaseModel):
    model_config = ConfigDict(frozen=True)

    sample_id: str
    input: dict[str, Any]
    output: dict[str, Any]
    tags: tuple[str, ...] = ()

    @cached_property
    def tokens(self) -> int:
        return len(json.dumps({"input": self.input, "output": self.output}, default=str)) // 4


@dataclass(frozen=True)
class BootstrapExampleMiner:
    k: int = 3
    max_tokens: int = 350
    threshold: float = 1.0

    def mine(
        self,
        node_path: str,
        runs: Iterable[tuple[Sample, WorkflowTrace, EvalOutcome]],
        *,
        train_ids: set[str],
    ) -> list[Demo]:
        pool: dict[str, Demo] = {}
        for sample, trace, outcome in runs:
            if sample.id not in train_ids:
                raise ValueError(f"sample {sample.id!r} is not in train_ids")
            if not passed(outcome, self.threshold):
                continue
            for f in trace.frames:
                if f.node_path != node_path or f.error:
                    continue
                if not isinstance(f.input_dump, Mapping) or not isinstance(f.output_dump, Mapping):
                    continue
                demo = Demo(sample_id=sample.id, input=dict(f.input_dump), output=dict(f.output_dump), tags=sample.tags)
                key = json.dumps(demo.input, sort_keys=True, default=str)
                if demo.tokens <= self.max_tokens and (key not in pool or sample.id < pool[key].sample_id):
                    pool[key] = demo
        candidates = [pool[key] for key in sorted(pool, key=lambda key: (pool[key].sample_id, key))]
        chosen: list[Demo] = []
        covered: set[str] = set()
        while candidates and len(chosen) < self.k:
            best = min(candidates, key=lambda d: (-len(set(d.tags) - covered), d.tokens))
            candidates.remove(best)
            chosen.append(best)
            covered |= set(best.tags)
        return chosen


__all__ = ["BootstrapExampleMiner", "Demo"]
