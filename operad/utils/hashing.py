"""Canonical JSON + SHA-256 helpers (the only hashing scheme in operad)."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def sha256_hex(obj: Any) -> str:
    data = obj if isinstance(obj, str) else canonical_json(obj)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


REDACT = {"redact_blobs": True}  # `model_dump(context=REDACT)`: blob fields (`ImagePart.data_base64`) dump as `blob_ref`


def blob_ref(data: str) -> str:
    """`sha256:<hex>` stand-in for a raw payload (image base64) in effect keys and trace dumps."""
    return f"sha256:{sha256_hex(data)}"
