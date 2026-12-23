"""Text views of JSON-like values: every string leaf, and the compact sorted JSON dump prompts and audits share."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from pydantic import BaseModel

from operad.utils.hashing import canonical_json


def extract_strings(x: Any) -> Iterator[str]:
    """Every string leaf of `x` (models, mappings, lists, tuples), depth-first."""
    if isinstance(x, str):
        yield x
    elif isinstance(x, BaseModel):
        yield from extract_strings(x.model_dump(mode="json"))
    elif isinstance(x, Mapping | list | tuple):
        for v in x.values() if isinstance(x, Mapping) else x:
            yield from extract_strings(v)


def dump_json(x: Any) -> str:
    """Compact sorted-key JSON of `x` (a model dumps in JSON mode)."""
    return canonical_json(x.model_dump(mode="json") if isinstance(x, BaseModel) else x)
