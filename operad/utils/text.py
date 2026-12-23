"""Text views of JSON-like values: every string leaf, and the compact sorted JSON dump prompts and audits share."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from typing import Any

from pydantic import BaseModel

from operad.utils.hashing import REDACT, canonical_json


def extract_strings(x: Any, *, include_numbers: bool = False) -> Iterator[str]:
    """Every string leaf of `x` (models, mappings, lists, tuples), depth-first; numbers too (not bools) when asked."""
    if isinstance(x, str):
        yield x
    elif isinstance(x, BaseModel):
        yield from extract_strings(x.model_dump(mode="json"), include_numbers=include_numbers)
    elif isinstance(x, Mapping):
        for v in x.values():
            yield from extract_strings(v, include_numbers=include_numbers)
    elif isinstance(x, list | tuple):
        for v in x:
            yield from extract_strings(v, include_numbers=include_numbers)
    elif include_numbers and isinstance(x, int | float) and not isinstance(x, bool):
        yield str(x)


def dump_json(x: Any, *, redact: bool = False) -> str:
    """Compact sorted-key JSON of `x` (a model dumps in JSON mode; `redact`: `ImagePart` data as `blob_ref`s)."""
    if isinstance(x, BaseModel):
        x = x.model_dump(mode="json", context=REDACT if redact else None)
    return canonical_json(x)
