"""Per-run evidence ledger: verified Knowledge citations, receipts, windows, tables, read coalescing.

Pure Python, no network. One `ArtifactSidecar` per `ExecutionContext` (`ctx.sidecar`).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import unicodedata
from collections.abc import Awaitable, Callable, Hashable, Iterable
from functools import lru_cache
from typing import Any, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from operad.utils.hashing import sha256_hex

T = TypeVar("T")

CITATION_VERSION = "knowledge-citations.v1"
QUOTE_MAX = 220
RECEIPT_MAX = 250
_MARKERS = re.compile(r"\[([CT][1-9]\d*(?:\s*,\s*[CT][1-9]\d*)*)\]")
_TYPED_EDGES = frozenset(
    {"supersedes", "superseded_by", "replaces", "replaced_by", "amends", "amended_by", "restates", "restated_by"}
)
_RESTATEMENTS = frozenset({"restates", "restated_by"})
_ASCII = str.maketrans(
    {
        **dict.fromkeys("‘’‚‛′", "'"),
        **dict.fromkeys("“”„‟″", '"'),
        **dict.fromkeys("‐‑‒–—―−", "-"),
    }
)


def citation_handle(revision: str, source_snapshot_sha256: str, reference: dict[str, Any]) -> str:
    """Knowledge service handle formula (`knowledge-citations.v1`), byte-identical to the service."""
    payload = {
        "version": CITATION_VERSION,
        "revision": revision,
        "source_snapshot_sha256": source_snapshot_sha256,
        "reference": reference,
    }
    data = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "knowledge-cite-" + hashlib.sha256(data.encode("utf-8")).hexdigest()[:24]


@lru_cache(maxsize=4096)
def normalize_text(text: str) -> str:
    """NFKC, ascii quotes/dashes, collapsed whitespace, casefolded (cached: sources are re-checked often)."""
    return " ".join(unicodedata.normalize("NFKC", text).translate(_ASCII).split()).casefold()


def _numeric_edge(s: str, i: int, step: int) -> bool:
    """True if `s[i]` continues a number: a digit, or `.`/`,` followed (in `step` direction) by a digit."""
    if not 0 <= i < len(s):
        return False
    if s[i].isdigit():
        return True
    j = i + step
    return s[i] in ".," and 0 <= j < len(s) and s[j].isdigit()


def matches_quote(quote: str, source_text: str) -> bool:
    """Normalized substring match that never lets a number match inside a longer number."""
    q, s = normalize_text(quote), normalize_text(source_text)
    if not q:
        return False
    i = s.find(q)
    while i >= 0:
        end = i + len(q)
        head_ok = not (q[0].isdigit() and _numeric_edge(s, i - 1, -1))
        tail_ok = not (q[-1].isdigit() and _numeric_edge(s, end, 1))
        if head_ok and tail_ok:
            return True
        i = s.find(q, i + 1)
    return False


def typed_conflict(data: dict[str, Any] | list[dict[str, Any]] | None) -> str | None:
    """Conflict flag from typed causal edges only; bare `linked`/sibling relations are noise.

    Accepts object metadata (flags + optional `relationships` list) or a bare relationships list.
    Restatement edges count only when marked `same_period`.
    """
    if not data:
        return None
    flags = data if isinstance(data, dict) else {}
    edges = list(flags.get("relationships") or ()) if isinstance(data, dict) else data
    found = ["retracted"] if flags.get("is_retracted") is True else []
    found += [f"{k}:{flags[k]}" for k in sorted(_TYPED_EDGES) if flags.get(k)]
    for edge in edges:
        rel = str(edge.get("relation") or edge.get("type") or "").lower()
        if rel not in _TYPED_EDGES or (rel in _RESTATEMENTS and not edge.get("same_period")):
            continue
        target = edge.get("target") or edge.get("id")
        found.append(f"{rel}:{target}" if target else rel)
    return "; ".join(found) or None


def _clip(text: str, n: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


class Pin(BaseModel):
    """Immutable publication pin for one database within a run."""

    model_config = ConfigDict(frozen=True)
    database_id: str
    publication_id: str
    revision: str
    source_snapshot_sha256: str


class VerifiedCitationBinding(BaseModel):
    model_config = ConfigDict(frozen=True)
    handle: str
    alias: str
    database_id: str
    publication_id: str
    revision: str
    source_snapshot_sha256: str
    reference: dict[str, Any]
    title: str = ""
    section_path: str | None = None
    text: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    conflict: str | None = None


class FocusedVerbatimWindow(BaseModel):
    """Tier-2 verbatim slice `text == binding.text[offset:offset + len(text)]`."""

    alias: str
    handle: str
    offset: int
    text: str
    total_chars: int


class KnowledgeTableRef(BaseModel):
    model_config = ConfigDict(frozen=True)
    handle: str
    alias: str
    pin: Pin
    sql: str
    columns: list[str]
    rows: list[list[Any]]


class BindTicket:
    """A place in the sidecar's bind order, taken synchronously when a binding node starts."""

    def __init__(self, sidecar: ArtifactSidecar, seq: int) -> None:
        self._sc, self.seq = sidecar, seq

    async def turn(self) -> None:
        """Wait until every earlier ticket has been released (committed its binds or failed)."""
        sc = self._sc
        if sc._turn < self.seq:
            await sc._waiters.setdefault(self.seq, asyncio.get_running_loop().create_future())

    def release(self) -> None:
        sc = self._sc
        sc._released.add(self.seq)
        while sc._turn in sc._released:
            sc._released.discard(sc._turn)
            sc._turn += 1
        if (fut := sc._waiters.pop(sc._turn, None)) is not None and not fut.done():
            fut.set_result(None)


class ArtifactSidecar:
    """Run-scoped ledger. Aliases `C1..`/`T1..` are assigned in first-bind order (alias <-> handle bijection).

    Binding nodes take a `ticket()` when they start and bind only on their `turn()`, so aliases follow
    call-start order, not network completion order: live runs and cassette replays mint the same aliases.
    """

    def __init__(self) -> None:
        self._citations: dict[str, VerifiedCitationBinding] = {}  # handle and alias -> binding
        self._order: list[VerifiedCitationBinding] = []
        self._tables: dict[str, KnowledgeTableRef] = {}
        self._table_order: list[KnowledgeTableRef] = []
        self._pins: dict[str, Pin] = {}
        self._inflight: dict[Hashable, asyncio.Future[Any]] = {}
        self._next_seq = self._turn = 0
        self._released: set[int] = set()
        self._waiters: dict[int, asyncio.Future[None]] = {}

    def ticket(self) -> BindTicket:
        seq, self._next_seq = self._next_seq, self._next_seq + 1
        return BindTicket(self, seq)

    def pin(self, database_id: str) -> Pin | None:
        return self._pins.get(database_id)

    def set_pin(self, pin: Pin) -> Pin:
        self._pins[pin.database_id] = pin
        return pin

    def bind(
        self,
        pin: Pin,
        reference: dict[str, Any],
        *,
        text: str,
        title: str = "",
        section_path: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> VerifiedCitationBinding:
        """Mint (or return the existing) binding for `reference` under `pin`."""
        handle = citation_handle(pin.revision, pin.source_snapshot_sha256, reference)
        if (found := self._citations.get(handle)) is not None:
            return found
        binding = VerifiedCitationBinding(
            handle=handle,
            alias=f"C{len(self._order) + 1}",
            **pin.model_dump(),
            reference=reference,
            title=title,
            section_path=section_path,
            text=text,
            metadata=metadata or {},
            conflict=typed_conflict(metadata),
        )
        self._citations[handle] = self._citations[binding.alias] = binding
        self._order.append(binding)
        return binding

    def get(self, alias_or_handle: str) -> VerifiedCitationBinding:
        return self._citations[alias_or_handle]

    def citations(self) -> list[VerifiedCitationBinding]:
        return list(self._order)

    def receipt(self, alias: str) -> str:
        """Tier-1 CompactReceipt (<= RECEIPT_MAX chars): `[C#] | title | section | authority/date | "quote" | ...`."""
        b = self.get(alias)
        meta = b.metadata
        authority = "/".join(str(meta[k]) for k in ("authority", "status", "date") if meta.get(k))
        head = [f"[{b.alias}]", _clip(b.title, 48), _clip(b.section_path or "", 32), _clip(authority, 32)]
        tail = [_clip(str(meta.get("table_ref") or ""), 8), _clip(f"conflict: {b.conflict}" if b.conflict else "", 40)]
        head, tail = [p for p in head if p], [p for p in tail if p]
        budget = RECEIPT_MAX - len(" | ".join(head + tail)) - 5  # one more " | " plus the two quote marks
        return " | ".join([*head, f'"{_clip(b.text, min(QUOTE_MAX, budget))}"', *tail])

    def receipts(self, aliases: Iterable[str] | None = None) -> str:
        return "\n".join(self.receipt(a) for a in (aliases if aliases is not None else (b.alias for b in self._order)))

    def window(self, alias: str, focus: str | None = None, max_chars: int = 1200) -> FocusedVerbatimWindow:
        """Verbatim slice centered on `focus` (exact phrase, else highest-density query-token hit, else head)."""
        b = self.get(alias)
        start = 0
        if focus and len(b.text) > max_chars and (words := focus.split()):
            m = re.search(r"\s+".join(map(re.escape, words)), b.text, re.IGNORECASE)
            if m is not None:
                start = max(0, min(m.start() - (max_chars - (m.end() - m.start())) // 2, len(b.text) - max_chars))
            else:
                tokens = sorted({t for t in re.findall(r"[A-Za-z0-9]{3,}", focus.casefold())}, key=len, reverse=True)[:12]
                if tokens:
                    pat = re.compile("|".join(map(re.escape, tokens)), re.IGNORECASE)
                    hits = [mm.start() for mm in pat.finditer(b.text)]
                    if hits:
                        best_pos, best_count, j = hits[0], 0, 0
                        for i, pos in enumerate(hits):
                            while j < len(hits) and hits[j] - pos < max_chars:
                                j += 1
                            if j - i > best_count:
                                best_count, best_pos = j - i, (pos + hits[j - 1]) // 2
                        start = max(0, min(best_pos - max_chars // 2, len(b.text) - max_chars))
        text = b.text[start : start + max_chars]
        return FocusedVerbatimWindow(alias=b.alias, handle=b.handle, offset=start, text=text, total_chars=len(b.text))

    def add_table(self, pin: Pin, sql: str, rows: list[list[Any]], columns: list[str]) -> KnowledgeTableRef:
        handle = "knowledge-table-" + sha256_hex({"pin": pin.model_dump(), "sql": sql, "rows": rows})[:24]
        if (found := self._tables.get(handle)) is not None:
            return found
        ref = KnowledgeTableRef(
            handle=handle, alias=f"T{len(self._table_order) + 1}", pin=pin, sql=sql, columns=columns, rows=rows
        )
        self._tables[handle] = self._tables[ref.alias] = ref
        self._table_order.append(ref)
        return ref

    def table(self, alias_or_handle: str) -> KnowledgeTableRef:
        return self._tables[alias_or_handle]

    def tables(self) -> list[KnowledgeTableRef]:
        return list(self._table_order)

    @staticmethod
    def _markers(text: str) -> list[str]:
        seen = dict.fromkeys(p.strip() for m in _MARKERS.finditer(text) for p in m.group(1).split(","))
        return list(seen)

    def resolve_markers(self, text: str) -> list[VerifiedCitationBinding]:
        """Known `[C#]` bindings cited in `text`, in first-mention order (`[C1, C2]` lists allowed)."""
        return [self._citations[m] for m in self._markers(text) if m in self._citations]

    def unknown_markers(self, text: str) -> list[str]:
        """`[C#]`/`[T#]` markers in `text` that were never minted this run (fabricated citations)."""
        return [m for m in self._markers(text) if m not in self._citations and m not in self._tables]

    async def coalesce(self, key: Hashable, factory: Callable[[], Awaitable[T]]) -> T:
        """Share one in-flight/completed call per key within the run; failures reach all waiters, uncached."""
        fut = self._inflight.get(key)
        if fut is not None:
            return await asyncio.shield(fut)
        fut = self._inflight[key] = asyncio.get_running_loop().create_future()
        try:
            result = await factory()
        except BaseException as exc:
            del self._inflight[key]
            if isinstance(exc, asyncio.CancelledError):
                fut.cancel()
            else:
                fut.set_exception(exc)
                fut.exception()  # mark retrieved: the owner re-raises, waiters still receive it
            raise
        fut.set_result(result)
        return result
