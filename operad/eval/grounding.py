"""Deterministic quote verification shared by `CitationGroundingLoss` and the engine's sidecar.

Stdlib-only on purpose so platform code can import it without pulling in the optimizer.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

FABRICATED_CITATION = "fabricated_citation"
QUOTE_MISMATCH = "quote_mismatch"
GROUNDING_TAGS = frozenset({FABRICATED_CITATION, QUOTE_MISMATCH})

_CHARS = str.maketrans(
    {
        **dict.fromkeys("‘’‚‛′", "'"),
        **dict.fromkeys("“”„‟″", '"'),
        **dict.fromkeys("‐‑‒–—―−", "-"),
        "…": "...",
    }
)
_NUMBER = re.compile(r"\d+(?:,\d{3}(?!\d))*(?:\.\d+)?")


@lru_cache(maxsize=4096)
def _canon(text: str) -> str:
    # NFKC + case/whitespace/quote-char folding; each number becomes "\0<digits>\0" (thousands
    # separators dropped) so substring tests only match whole numbers: "$10" never hits "$100".
    folded = " ".join(unicodedata.normalize("NFKC", text).translate(_CHARS).casefold().split())
    return _NUMBER.sub(lambda m: "\0" + m.group().replace(",", "") + "\0", folded)


def matches_quote(quote: str, source_text: str) -> bool:
    """True iff `quote` occurs verbatim in `source_text` modulo case, whitespace and quote chars.

    `...`/`…` in the quote elides text: the pieces must occur in order.
    """
    src, start = _canon(source_text), 0
    pieces = [_canon(p.strip(" \t\n.,;:'\"“”")) for p in quote.translate(_CHARS).split("...")]
    pieces = [p for p in pieces if p]
    for piece in pieces:
        at = src.find(piece, start)
        if at < 0:
            return False
        start = at + len(piece)
    return bool(pieces)


__all__ = ["FABRICATED_CITATION", "GROUNDING_TAGS", "QUOTE_MISMATCH", "matches_quote"]
