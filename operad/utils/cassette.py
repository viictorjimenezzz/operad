"""Content-addressed JSONL cassette for effects (`{"key", "kind", "response"}` per line).

A failed service effect's `response` is an error envelope `{"__error__", "message", "status"}` (`operad.runtime.effects`).
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Literal

from operad.utils.hashing import canonical_json

CassetteMode = Literal["record", "replay", "record_missing"]

_CASSETTE: ContextVar[CassetteSession | None] = ContextVar("operad_cassette", default=None)


_PREFIX = b'{"key":"'  # `canonical_json` sorts keys, so every line `put` writes starts with its key


class CassetteSession:
    """Indexes the file once (a line is parsed on its first `get`); `put` appends one line and flushes.

    Later lines win on reload; a torn line (crash mid-write) falls back to that key's previous line, else a
    miss. Lines split on b"\\n" only: raw U+2028/U+0085 inside JSON strings are data.
    """

    def __init__(self, path: str | Path, mode: CassetteMode = "record_missing") -> None:
        self.path = Path(path)
        self.mode: CassetteMode = mode
        self._lock = threading.Lock()
        self._entries: dict[str, dict[str, Any] | list[bytes]] = {}  # list: not-yet-parsed lines, latest last
        self._fh: Any = None
        self._sep = ""  # "\n" when the file ends mid-line: the next `put` must not extend a torn line
        if self.path.exists():
            data = self.path.read_bytes()
            self._sep = "\n" if data and not data.endswith(b"\n") else ""
            for line in data.split(b"\n"):
                end = line.find(b'"', 8) if line.startswith(_PREFIX) else -1
                if end > 0 and b"\\" not in line[8:end]:
                    self._entries.setdefault(line[8:end].decode(), []).append(line)  # type: ignore[union-attr]
                elif line.strip():
                    try:
                        self._entries.setdefault(json.loads(line)["key"], []).append(line)  # type: ignore[union-attr]
                    except ValueError:
                        continue  # torn line without a readable key

    def get(self, key: str) -> dict[str, Any] | None:
        with self._lock:  # a concurrent `put` of the same key must not be overwritten by the parsed older line
            hit = self._entries.get(key)
            if not isinstance(hit, list):
                return hit
            for line in reversed(hit):
                try:
                    response = self._entries[key] = json.loads(line)["response"]
                    return response
                except ValueError:
                    continue
            del self._entries[key]
            return None

    def put(self, key: str, kind: str, response: dict[str, Any]) -> None:
        line = canonical_json({"key": key, "kind": kind, "response": response}) + "\n"
        with self._lock:
            self._entries[key] = response
            if self._fh is None:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self._fh = self.path.open("a", encoding="utf-8")
            self._fh.write(self._sep + line)
            self._fh.flush()
            self._sep = ""

    def close(self) -> None:
        with self._lock:
            if self._fh is not None:
                self._fh.close()
                self._fh = None


def current_cassette() -> CassetteSession | None:
    return _CASSETTE.get()


@contextmanager
def cassette_context(path: str | Path, mode: CassetteMode = "record_missing") -> Iterator[CassetteSession]:
    """Activate a cassette for every `run_context` (and bare effect) opened inside this block."""
    session = CassetteSession(path, mode)
    token = _CASSETTE.set(session)
    try:
        yield session
    finally:
        _CASSETTE.reset(token)
        session.close()
