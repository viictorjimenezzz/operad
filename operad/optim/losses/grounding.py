"""`CitationGroundingLoss`: no fabricated `[C#]` / `[T#]` markers, no quote drift against cited sources."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from operad.eval.grounding import FABRICATED_CITATION, QUOTE_MISMATCH, markers, matches_quote, quoted
from operad.eval.seam import EvalContext, EvalOutcome, TextualGradient, all_text


class CitationGroundingLoss:
    """Claims = marker references + attributed quotes; score = 1 - violations / max(1, claims).

    A reference to a marker absent from `ctx.citations` (`[C#]`) or `ctx.tables` (`[T#]`, one source per row as
    `" | "`-joined cells) is fabricated; a quote attributed to real markers must `matches_quote` at least one of their
    sources. With `ctx.tables` None (not recorded), `[T#]` markers are not checked.
    """

    name = "citation_grounding"

    def __init__(self, *, veto: bool = True, text_of: Callable[[Any], str] = all_text) -> None:
        self.veto = veto
        self.text_of = text_of

    async def __call__(self, ctx: EvalContext) -> EvalOutcome:
        text = self.text_of(ctx.predicted)
        sources = {c.alias.strip("[]").upper(): [c.text] for c in ctx.citations}
        sources |= {t.alias.upper(): [" | ".join(map(str, r)) for r in t.rows] for t in ctx.tables or ()}
        skip = () if ctx.tables is not None else ("T",)  # `startswith(())` is False: check every marker
        refs = [m for m in markers(text) if not m.startswith(skip)]
        quotes = [(q, g) for q, g in quoted(text) if any(not m.startswith(skip) for m in markers(g))]
        fabricated = list(dict.fromkeys(m for m in refs if m not in sources))
        drifted = []
        for quote, group in quotes:
            cited = [src for m in markers(group) if m in sources for src in sources[m]]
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


__all__ = ["CitationGroundingLoss"]
