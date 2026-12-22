"""Atomic file writes: readers never observe a partial file."""

from __future__ import annotations

import os
import uuid
from pathlib import Path


def atomic_write(path: str | Path, text: str) -> Path:
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return path
