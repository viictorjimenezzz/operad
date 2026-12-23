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


REDACT = {"redact_blobs": True}  # `model_dump(context=REDACT)`: `ImagePart` data dumps as `redact_src(src)`


def blob_ref(data: str) -> str:
    """`sha256:<hex>` stand-in for a raw payload (image base64) in effect keys and trace dumps."""
    return f"sha256:{sha256_hex(data)}"


def redact_src(src: str) -> str:
    """An image source as effect keys and trace dumps hold it: a `data:` URL becomes `blob_ref(src)`, others stay."""
    return blob_ref(src) if src.startswith("data:") else src
