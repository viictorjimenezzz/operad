"""Deterministic `[C#]` / `[T#]` marker parsing and quote verification, shared by `CitationGroundingLoss` and the
engine's sidecar (`matches_quote`).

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
_GROUP = r"\[\s*[CT]\d+(?:\s*,\s*[CT]\d+)*\s*\]"  # [C1], [T1] or [C2, T3]
_BRACKET = re.compile(r"\[\s*[CT]\d[^\]\[]*\]", re.I)  # anything marker-like: an unparseable one is fabricated
_QUOTED = re.compile(r"[\"“]([^\"“”]+)[\"”]\s*((?:" + _GROUP + r"\s*)+)", re.I)  # "..." [C1][T2]
_ID = re.compile(r"[CT]\d+", re.I)


@lru_cache(maxsize=4096)
def _canon(text: str) -> str:
    # NFKC + case/whitespace/quote-char folding; each number becomes "\0<digits>\0" (thousands
    # separators dropped) so substring tests only match whole numbers: "$10" never hits "$100".
    folded = " ".join(unicodedata.normalize("NFKC", text).translate(_CHARS).casefold().split())
    return _NUMBER.sub(lambda m: "\0" + m.group().replace(",", "") + "\0", folded)


def markers(text: str) -> list[str]:
    """Upper-cased marker ids of every `[C#]`/`[T#]` bracket in `text`, in order, repeats kept. A marker-like bracket
    that is no clean id list (`[C1–C9]`) yields its raw inner text, which never names a real source."""
    out = []
    for group in _BRACKET.findall(text):
        inner = group.strip()[1:-1].strip()
        parts = [p.strip().upper() for p in inner.split(",")]
        out += parts if all(_ID.fullmatch(p) for p in parts) else [inner]
    return out


def quoted(text: str) -> list[tuple[str, str]]:
    """`(quote, markers)` of every quote attributed to markers: `"..." [C1]` or `"..." [C1][T2]`."""
    return _QUOTED.findall(text)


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


__all__ = ["FABRICATED_CITATION", "GROUNDING_TAGS", "QUOTE_MISMATCH", "markers", "matches_quote", "quoted"]
