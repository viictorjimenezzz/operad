"""Content-addressed JSONL cassette for effects (`{"key", "kind", "response"}` per line).

A failed service effect's `response` is an error envelope `{"__error__", "message", "status"}`, a trimmed straggler's
a tombstone `{"__trimmed__": true}` (`operad.runtime.effects`).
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
    """Indexes the file once (`record` mode never reads it); `put` appends one line and flushes. Entries are kept
    as their JSONL lines and parsed on every `get`: a caller mutating a response never changes the cassette.

    Later lines win on reload; a torn line (crash mid-write) falls back to that key's previous line, else a
    miss. Lines split on b"\\n" only: raw U+2028/U+0085 inside JSON strings are data.

    `replay_errors`: `record_missing` replays a recorded error envelope like `replay` does instead of retrying it
    live (deterministic reruns over transient failures); `replay` always does, `record` never reads.
    """

    def __init__(self, path: str | Path, mode: CassetteMode = "record_missing", *, replay_errors: bool = False) -> None:
        self.path = Path(path)
        self.mode: CassetteMode = mode
        self.replay_errors = replay_errors or mode == "replay"
        self._lock = threading.Lock()
        self._entries: dict[str, list[bytes | str]] = {}  # a key's lines, latest last
        self._fh: Any = None
        self._sep = ""  # "\n" when the file ends mid-line: the next `put` must not extend a torn line
        if not self.path.exists():
            return
        if mode == "record":  # append-only: only the last byte matters
            with self.path.open("rb") as fh:
                if fh.seek(0, 2):
                    fh.seek(-1, 2)
                    self._sep = "" if fh.read(1) == b"\n" else "\n"
            return
        data = self.path.read_bytes()
        self._sep = "\n" if data and not data.endswith(b"\n") else ""
        for line in data.split(b"\n"):
            end = line.find(b'"', 8) if line.startswith(_PREFIX) else -1
            if end > 0 and b"\\" not in line[8:end]:
                self._entries.setdefault(line[8:end].decode(), []).append(line)
            elif line.strip():
                try:
                    self._entries.setdefault(json.loads(line)["key"], []).append(line)
                except ValueError:
                    continue  # torn line without a readable key

    def get(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            lines = list(self._entries.get(key, ()))
        for line in reversed(lines):
            try:
                return json.loads(line)["response"]
            except ValueError:
                continue
        return None

    def put(self, key: str, kind: str, response: dict[str, Any]) -> None:
        line = canonical_json({"key": key, "kind": kind, "response": response}) + "\n"
        with self._lock:
            self._entries[key] = [line]  # never torn: older lines are no fallback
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
def cassette_context(path: str | Path, mode: CassetteMode = "record_missing", *,
                     replay_errors: bool = False) -> Iterator[CassetteSession]:
    """Activate a cassette for every `run_context` (and bare effect) opened inside this block."""
    session = CassetteSession(path, mode, replay_errors=replay_errors)
    token = _CASSETTE.set(session)
    try:
        yield session
    finally:
        _CASSETTE.reset(token)
        session.close()
