"""Deterministic quote verification shared by `CitationGroundingLoss` and the engine's sidecar.

Stdlib-only on purpose so platform code can import it without pulling in the optimizer.
"""

from __future__ import annotations

import re

FABRICATED_CITATION = "fabricated_citation"
QUOTE_MISMATCH = "quote_mismatch"
GROUNDING_TAGS = frozenset({FABRICATED_CITATION, QUOTE_MISMATCH})

_CHARS = str.maketrans({"“": '"', "”": '"', "„": '"', "‘": "'", "’": "'",
                        "–": "-", "—": "-"})  # fmt: skip
_NUMBER = re.compile(r"\d+(?:,\d{3}(?!\d))*(?:\.\d+)?")


def _canon(text: str) -> str:
    # Case/whitespace/quote-char folding; each number becomes "\0<digits>\0" (thousands
    # separators dropped) so substring tests only match whole numbers: "$10" never hits "$100".
    folded = " ".join(text.translate(_CHARS).casefold().split())
    return _NUMBER.sub(lambda m: "\0" + m.group().replace(",", "") + "\0", folded)


def matches_quote(quote: str, source_text: str) -> bool:
    """True iff `quote` occurs verbatim in `source_text` modulo case, whitespace and quote chars."""
    q = _canon(quote.strip(" \t\n.,;:'\"“”"))
    return bool(q) and q in _canon(source_text)


__all__ = ["FABRICATED_CITATION", "GROUNDING_TAGS", "QUOTE_MISMATCH", "matches_quote"]
