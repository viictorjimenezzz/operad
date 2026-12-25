"""Per-run evidence ledger (`ctx.sidecar`, no network): verified Knowledge citations, receipts, windows, tables."""

from __future__ import annotations

import asyncio
import re
from bisect import bisect_left
from collections.abc import Awaitable, Callable, Hashable, Iterable
from typing import Any, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from operad.utils.hashing import sha256_hex

T = TypeVar("T")

CITATION_VERSION = "knowledge-citations.v1"
QUOTE_MAX = 220
RECEIPT_MAX = 250
_MARKERS = re.compile(r"\s*\[([CTF][1-9]\d*(?:\s*[-–—,;]\s*[CTF]?\d+)*)\]")  # [C1], [C1, T2], [F1]; also [C1-C3], [C1; C2]
_CODE = re.compile(r"`[^`]*`")  # inline code spans: literals, never quote marks or range / list markers
_SPAN = re.compile(r"\s*([CTF])(\d+)\s*(?:[-–—]\s*\1(\d+)\s*)?")  # one list item: C27 or C33–C36 (one prefix)
_TYPED_EDGES = frozenset({"supersedes", "superseded_by", "replaces", "replaced_by", "amends", "amended_by", "restates",
                          "restated_by"})
_RESTATEMENTS = frozenset({"restates", "restated_by"})


def citation_handle(revision: str, source_snapshot_sha256: str, reference: dict[str, Any]) -> str:
    """Knowledge service handle formula (`knowledge-citations.v1`): sha256 of the canonical JSON, byte-identical."""
    payload = {"version": CITATION_VERSION, "revision": revision, "source_snapshot_sha256": source_snapshot_sha256,
               "reference": reference}  # fmt: skip
    return "knowledge-cite-" + sha256_hex(payload)[:24]


def typed_conflict(data: dict[str, Any] | list[dict[str, Any]] | None) -> str | None:
    """Conflict flag from typed causal edges only (object metadata or a bare relationships list); restatements count
    only when `same_period`, bare `linked`/sibling relations never."""
    flags = data if isinstance(data, dict) else {}
    edges = list(flags.get("relationships") or ()) if isinstance(data, dict) else data or ()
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

    def to_wire(self) -> dict[str, Any]:
        """Strict Foundry wire `VerifiedCitationBinding` (Office / Predict / Research)."""
        return {
            "handle": self.handle,
            "database_id": self.database_id,
            "publication_id": self.publication_id,
            "revision": self.revision,
            "source_snapshot_sha256": self.source_snapshot_sha256,
            "reference": self.reference,
        }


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

    def to_wire(self) -> dict[str, Any]:
        """Strict Foundry wire `KnowledgeTableRef` (Office / Predict)."""
        out: dict[str, Any] = {
            "kind": "knowledge_table",
            "database_id": self.pin.database_id,
            "publication_id": self.pin.publication_id,
            "source_mode": self.source_mode,
            "keyset_columns": list(self.columns),
        }
        if self.snapshot_sha256:
            out["snapshot_sha256"] = self.snapshot_sha256
        if self.sql:
            out["sql"] = self.sql
        return out


class StorageFileVersionRef(BaseModel):
    """A verified file version bound in this run (`[F#]` alias), passed by reference never raw bytes."""

    model_config = ConfigDict(frozen=True)
    handle: str
    alias: str
    file_id: str
    version_id: str
    sha256: str
    bucket_id: str = ""
    filename: str = ""
    content_type: str = ""
    size_bytes: int | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    def to_wire(self) -> dict[str, Any]:
        """Strict Foundry wire `StorageFileVersionRef` (Office)."""
        out: dict[str, Any] = {
            "kind": "storage_file",
            "bucket_id": self.bucket_id,
            "file_id": self.file_id,
            "version_id": self.version_id,
        }
        if self.sha256:
            out["sha256"] = self.sha256
        return out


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
    """Run-scoped ledger: aliases `C1..`/`T1..` follow call-start order (binds wait a `ticket()`): README section 10."""

    def __init__(self) -> None:
        self._citations: dict[str, VerifiedCitationBinding] = {}  # handle and alias -> binding
        self._order: list[VerifiedCitationBinding] = []
        self._tables: dict[str, KnowledgeTableRef] = {}
        self._table_order: list[KnowledgeTableRef] = []
        self._files: dict[str, StorageFileVersionRef] = {}
        self._file_order: list[StorageFileVersionRef] = []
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
        """Tier-1 CompactReceipt (<= RECEIPT_MAX chars), alias-free: keys never depend on bind order (README section 10)."""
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
            if (m := re.search(r"\s+".join(map(re.escape, words)), b.text, re.IGNORECASE)) is not None:
                start = max(0, min(m.start() - (max_chars - (m.end() - m.start())) // 2, len(b.text) - max_chars))
            else:
                tokens = sorted({t for t in re.findall(r"[A-Za-z0-9]{3,}", focus.casefold())}, key=lambda t: (-len(t), t))[:12]
                pat = re.compile("|".join(map(re.escape, tokens)), re.IGNORECASE)
                if tokens and (hits := [mm.start() for mm in pat.finditer(b.text)]):
                    ends = [bisect_left(hits, pos + max_chars) for pos in hits]  # hits[i:ends[i]] fit one window
                    i = max(range(len(hits)), key=lambda i: (ends[i] - i, -i))  # densest, first on ties
                    start = max(0, min((hits[i] + hits[ends[i] - 1]) // 2 - max_chars // 2, len(b.text) - max_chars))
        text = b.text[start : start + max_chars]
        return FocusedVerbatimWindow(alias=b.alias, handle=b.handle, offset=start, text=text, total_chars=len(b.text))

    def add_table(
        self, pin: Pin, sql: str, rows: list[list[Any]], columns: list[str], snapshot_sha256: str | None = None
    ) -> KnowledgeTableRef:
        handle = "knowledge-table-" + sha256_hex({"pin": pin.model_dump(), "sql": sql, "rows": rows})[:24]
        if (found := self._tables.get(handle)) is not None:
            return found
        ref = KnowledgeTableRef(handle=handle, alias=f"T{len(self._table_order) + 1}", pin=pin, sql=sql, columns=columns,
                                rows=rows, snapshot_sha256=snapshot_sha256)
        self._tables[handle] = self._tables[ref.alias] = ref
        self._table_order.append(ref)
        return ref

    def table(self, alias_or_handle: str) -> KnowledgeTableRef:
        if (ref := self._tables.get(alias_or_handle)) is None:
            raise ValueError(f"unknown table {alias_or_handle!r}: pass a [T#] alias or handle bound in this run")
        return ref

    def tables(self) -> list[KnowledgeTableRef]:
        return list(self._table_order)

    def add_file(
        self, file_id: str, version_id: str, sha256: str, *, bucket_id: str = "", filename: str = "", content_type: str = "",
        size_bytes: int | None = None, metadata: dict[str, Any] | None = None,
    ) -> StorageFileVersionRef:
        """Mint (or return existing) `[F#]` binding for a verified storage file version."""
        handle = "storage-file-" + sha256_hex({"bucket_id": bucket_id, "file_id": file_id, "version_id": version_id, "sha256": sha256})[:24]
        if (found := self._files.get(handle)) is not None:
            return found
        ref = StorageFileVersionRef(
            handle=handle, alias=f"F{len(self._file_order) + 1}", file_id=file_id, version_id=version_id,
            sha256=sha256, bucket_id=bucket_id, filename=filename, content_type=content_type, size_bytes=size_bytes,
            metadata=metadata or {},
        )
        self._files[handle] = self._files[ref.alias] = ref
        self._file_order.append(ref)
        return ref

    def file(self, alias_or_handle: str) -> StorageFileVersionRef:
        if (ref := self._files.get(alias_or_handle)) is None:
            raise ValueError(f"unknown file {alias_or_handle!r}: pass an [F#] alias or handle bound in this run")
        return ref

    def verify_file(self, ref: StorageFileVersionRef | str) -> StorageFileVersionRef:
        """Fail-closed verification: alias/handle must be bound, and a ref object must match the bound one."""
        bound = self.file(ref if isinstance(ref, str) else ref.handle)
        if not isinstance(ref, str) and ref != bound:
            raise ValueError(f"file {ref.handle!r} differs from the one bound in this run")
        return bound

    def files(self) -> list[StorageFileVersionRef]:
        return list(self._file_order)

    def is_file_bound(self, alias_or_handle: str) -> bool:
        return alias_or_handle in self._files

    @staticmethod
    def markers(text: str) -> list[str]:
        """Cited aliases, first-mention order. A range or `;` list (`[C1-C3]`) is one raw marker: it binds no alias."""
        groups = ([p.strip() for p in m[1].split(",")] for m in _MARKERS.finditer(text))
        return list(dict.fromkeys(a for g in groups for a in (g if all(p[1:].isdigit() for p in g) else [", ".join(g)])))

    def resolve_markers(self, text: str) -> list[VerifiedCitationBinding]:
        """Known `[C#]` bindings cited in `text`, in first-mention order (`[C1, C2]` lists allowed)."""
        return [self._citations[m] for m in self.markers(text) if m in self._citations]

    def unknown_markers(self, text: str) -> list[str]:
        """`[C#]`/`[T#]`/`[F#]` markers in `text` that were never minted this run (fabricated citations)."""
        return [m for m in self.markers(text) if m not in self._citations and m not in self._tables and m not in self._files]

    def expand(self, draft: BaseModel) -> BaseModel:  # bound range / list markers as one tag per alias (README section 10)
        def tags(m: re.Match[str]) -> str:  # a code span, an unbound alias, an inverted, mixed or > 11-alias range: as is
            spans = [(s[1], int(s[2]), int(s[3] or s[2])) if (s := _SPAN.fullmatch(p)) else ("", 1, 0) for p in re.split("[,;]", m[1] or "")]
            aliases = [f"{c}{i}" for c, a, b in spans for i in range(a, b + 1)] if all(0 <= b - a <= 10 for _, a, b in spans) else []
            bound = aliases and all(a in self._citations or a in self._tables or a in self._files for a in aliases)
            return m[0].replace(f"[{m[1]}]", " ".join(f"[{a}]" for a in aliases)) if bound else m[0]
        return type(draft).model_validate_json(re.sub(f"{_CODE.pattern}|{_MARKERS.pattern}", tags, draft.model_dump_json()))

    async def coalesce(self, key: Hashable, factory: Callable[[], Awaitable[T]]) -> T:
        """Share one in-flight/completed call per key within the run; failures reach all waiters, uncached."""
        if (fut := self._inflight.get(key)) is not None:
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
