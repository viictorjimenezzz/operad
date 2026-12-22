"""Atomic file writes: readers never observe a partial file."""

from __future__ import annotations

import os
import uuid
from pathlib import Path


def atomic_write(path: str | Path, text: str) -> Path:
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)  # a failed write leaves no stray temp file
        raise
    return path
