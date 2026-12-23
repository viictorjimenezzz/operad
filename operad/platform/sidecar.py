"""Per-run evidence ledger: verified Knowledge citations, receipts, windows, tables, read coalescing.

Pure Python, no network. One `ArtifactSidecar` per `ExecutionContext` (`ctx.sidecar`).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Hashable, Iterable
from typing import Any, Literal, TypeVar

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


def citation_handle(revision: str, source_snapshot_sha256: str, reference: dict[str, Any]) -> str:
    """Knowledge service handle formula (`knowledge-citations.v1`): sha256 of the canonical JSON, byte-identical."""
    payload = {"version": CITATION_VERSION, "revision": revision, "source_snapshot_sha256": source_snapshot_sha256,
               "reference": reference}  # fmt: skip
    return "knowledge-cite-" + sha256_hex(payload)[:24]


def typed_conflict(data: dict[str, Any] | list[dict[str, Any]] | None) -> str | None:
    """Conflict flag from typed causal edges only (object metadata or a bare relationships list); restatements count
    only when `same_period`, bare `linked`/sibling relations never."""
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


def matches_quote(quote: str, source_text: str) -> bool:
    """`operad.eval.grounding.matches_quote`, resolved on first call: keeps `operad.eval` off `import operad`."""
    from operad.eval.grounding import matches_quote as match

    return match(quote, source_text)


def _clip(text: str, n: int) -> str:
    """Whitespace-collapsed `text` cut to `n` chars. Collapsing a `2n` prefix gives a prefix of the full result, so
    the full text is collapsed only when that prefix comes out <= n chars."""
    head = " ".join(text[: 2 * n].split())
    if len(head) <= n and len(text) > 2 * n:
        head = " ".join(text.split())
    return head if len(head) <= n else head[: n - 1].rstrip() + "…"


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
    """A verified table passed by reference to sibling services (Predict / Solve / Office), never as CSV prose."""

    model_config = ConfigDict(frozen=True)
    handle: str
    alias: str
    pin: Pin
    sql: str
    columns: list[str]
    rows: list[list[Any]]
    source_mode: Literal["verified_tabular", "ko_projection"] = "verified_tabular"
    snapshot_sha256: str | None = None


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
    """Run-scoped ledger; aliases `C1..`/`T1..` follow first-bind order. Binding nodes take a `ticket()` at start and
    bind on their `turn()`, so aliases follow call-start order: live runs and replays mint the same aliases."""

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
        self, pin: Pin, reference: dict[str, Any], *, text: str, title: str = "", section_path: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> VerifiedCitationBinding:
        """Mint (or return the existing) binding for `reference` under `pin`."""
        handle = citation_handle(pin.revision, pin.source_snapshot_sha256, reference)
        if (found := self._citations.get(handle)) is not None:
            return found
        binding = VerifiedCitationBinding(
            handle=handle, alias=f"C{len(self._order) + 1}", **pin.model_dump(), reference=reference, title=title,
            section_path=section_path, text=text, metadata=metadata or {}, conflict=typed_conflict(metadata),
        )
        self._citations[handle] = self._citations[binding.alias] = binding
        self._order.append(binding)
        return binding

    def get(self, alias_or_handle: str) -> VerifiedCitationBinding:
        return self._citations[alias_or_handle]

    def is_bound(self, alias_or_handle: str) -> bool:
        """A `[C#]` alias or citation handle bound in this run."""
        return alias_or_handle in self._citations

    def citations(self) -> list[VerifiedCitationBinding]:
        return list(self._order)

    def receipt(self, alias: str) -> str:
        """Tier-1 CompactReceipt (<= RECEIPT_MAX chars): `title | section | authority/date | "quote" | ...`; alias-free
        (an alias is run-relative), so a screen's decision state, and its cassette key, never depends on bind order."""
        b = self.get(alias)
        meta = b.metadata
        authority = "/".join(str(meta[k]) for k in ("authority", "status", "date") if meta.get(k))
        head = [_clip(b.title, 48), _clip(b.section_path or "", 32), _clip(authority, 32)]
        tail = [_clip(str(meta.get("table_ref") or ""), 8), _clip(f"conflict: {b.conflict}" if b.conflict else "", 40)]
        head, tail = [p for p in head if p], [p for p in tail if p]
        budget = RECEIPT_MAX - len(" | ".join(head + tail)) - 5  # one more " | " plus the two quote marks
        return " | ".join([*head, f'"{_clip(b.text, min(QUOTE_MAX, budget))}"', *tail])

    def receipts(self, aliases: Iterable[str] | None = None) -> str:  # `[C#] | <receipt>` lines: citeable
        bs = self._order if aliases is None else map(self.get, aliases)
        return "\n".join(f"[{b.alias}] | {self.receipt(b.alias)}" for b in bs)

    def window(self, alias: str, focus: str | None = None, max_chars: int = 1200) -> FocusedVerbatimWindow:
        """Verbatim slice centered on `focus` (exact phrase, else highest-density query-token hit, else head)."""
        b = self.get(alias)
        start = 0
        if focus and len(b.text) > max_chars and (words := focus.split()):
            m = re.search(r"\s+".join(map(re.escape, words)), b.text, re.IGNORECASE)
            if m is not None:
                start = max(0, min(m.start() - (max_chars - (m.end() - m.start())) // 2, len(b.text) - max_chars))
            else:
                tokens = sorted({t for t in re.findall(r"[A-Za-z0-9]{3,}", focus.casefold())}, key=lambda t: (-len(t), t))[:12]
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

    def add_table(
        self, pin: Pin, sql: str, rows: list[list[Any]], columns: list[str], snapshot_sha256: str | None = None
    ) -> KnowledgeTableRef:
        handle = "knowledge-table-" + sha256_hex({"pin": pin.model_dump(), "sql": sql, "rows": rows})[:24]
        if (found := self._tables.get(handle)) is not None:
            return found
        ref = KnowledgeTableRef(
            handle=handle, alias=f"T{len(self._table_order) + 1}", pin=pin, sql=sql, columns=columns, rows=rows,
            snapshot_sha256=snapshot_sha256,
        )
        self._tables[handle] = self._tables[ref.alias] = ref
        self._table_order.append(ref)
        return ref

    def table(self, alias_or_handle: str) -> KnowledgeTableRef:
        if (ref := self._tables.get(alias_or_handle)) is None:
            raise ValueError(f"unknown table {alias_or_handle!r}: pass a [T#] alias or handle bound in this run")
        return ref

    def tables(self) -> list[KnowledgeTableRef]:
        return list(self._table_order)

    @staticmethod
    def markers(text: str) -> list[str]:
        seen = dict.fromkeys(p.strip() for m in _MARKERS.finditer(text) for p in m.group(1).split(","))
        return list(seen)

    def resolve_markers(self, text: str) -> list[VerifiedCitationBinding]:
        """Known `[C#]` bindings cited in `text`, in first-mention order (`[C1, C2]` lists allowed)."""
        return [self._citations[m] for m in self.markers(text) if m in self._citations]

    def unknown_markers(self, text: str) -> list[str]:
        """`[C#]`/`[T#]` markers in `text` that were never minted this run (fabricated citations)."""
        return [m for m in self.markers(text) if m not in self._citations and m not in self._tables]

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
