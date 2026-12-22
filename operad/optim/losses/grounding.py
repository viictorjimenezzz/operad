"""`CitationGroundingLoss`: no fabricated `[C#]` markers, no quote drift against cited sources."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from pydantic import BaseModel

from operad.eval.grounding import FABRICATED_CITATION, QUOTE_MISMATCH, matches_quote
from operad.eval.seam import EvalContext, EvalOutcome, TextualGradient

_MARKER = r"\[\s*C\d+(?:\s*,\s*C\d+)*\s*\]"  # [C1] or [C2, C3]
_BRACKET_RE = re.compile(r"\[\s*C\d[^\]\[]*\]", re.I)  # anything C-like: unparseable ones are fabricated
_QUOTED_RE = re.compile(r"[\"“]([^\"“”]+)[\"”]\s*((?:" + _MARKER + r"\s*)+)", re.I)  # "..." [C1][C2]
_ID_RE = re.compile(r"C\d+", re.I)


def _strings(x: Any) -> Iterator[str]:
    if isinstance(x, str):
        yield x
    elif isinstance(x, BaseModel):
        yield from _strings(x.model_dump())
    elif isinstance(x, Mapping):
        for v in x.values():
            yield from _strings(v)
    elif isinstance(x, (list, tuple)):
        for v in x:
            yield from _strings(v)


def all_text(x: Any) -> str:
    """Every string leaf of `x`, newline-joined (default `text_of`)."""
    return "\n".join(_strings(x))


def _split(group: str) -> list[str]:
    """Upper-cased marker ids of a bracket group; `[C1–C9]`-style brackets yield their raw text."""
    inner = group.strip()[1:-1].strip()
    parts = [p.strip().upper() for p in inner.split(",")]
    return parts if all(_ID_RE.fullmatch(p) for p in parts) else [inner]


class CitationGroundingLoss:
    """Claims = marker references + attributed quotes; score = 1 - violations / max(1, claims).

    A reference to a marker absent from `ctx.citations` is fabricated; a quote attributed to
    real markers must `matches_quote` at least one of their source texts.
    """

    name = "citation_grounding"

    def __init__(self, *, veto: bool = True, text_of: Callable[[Any], str] = all_text) -> None:
        self.veto = veto
        self.text_of = text_of

    async def __call__(self, ctx: EvalContext) -> EvalOutcome:
        text = self.text_of(ctx.predicted)
        sources = {c.marker.strip("[]").upper(): c.text for c in ctx.citations}
        refs = [m for g in _BRACKET_RE.findall(text) for m in _split(g)]
        quotes = _QUOTED_RE.findall(text)
        fabricated = list(dict.fromkeys(m for m in refs if m not in sources))
        drifted = []
        for quote, group in quotes:
            cited = [sources[m] for g in _BRACKET_RE.findall(group) for m in _split(g) if m in sources]
            if cited and not any(matches_quote(quote, src) for src in cited):
                drifted.append(f'"{quote}" {group.strip()}')
        violations = sum(m not in sources for m in refs) + len(drifted)
        score = 1.0 - violations / max(1, len(refs) + len(quotes))
        tags, msgs = [], []
        if fabricated:
            tags.append(FABRICATED_CITATION)
            msgs.append(f"Fabricated citation markers {', '.join(f'[{m}]' for m in fabricated)}: cite only provided markers.")
        if drifted:
            tags.append(QUOTE_MISMATCH)
            msgs.append(f"Quotes not verbatim in their cited source: {'; '.join(drifted)}.")
        return EvalOutcome(
            score=score,
            gradient=TextualGradient(message=" ".join(msgs), severity=1.0 - score) if msgs else TextualGradient.null_gradient(),
            veto=self.veto and bool(msgs),
            tags=tags,
        )


__all__ = ["CitationGroundingLoss", "all_text"]
