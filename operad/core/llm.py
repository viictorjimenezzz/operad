"""Provider-neutral LLM / decision wire types and the `ModelClient` protocol."""

from __future__ import annotations

import binascii
import re
from base64 import b64decode
from ipaddress import ip_address, ip_network
from typing import Any, Literal, Protocol, Self
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, SerializationInfo, ValidationInfo, field_serializer, field_validator, model_validator

from operad.utils.hashing import redact_src


def _is_base64(v: str) -> bool:
    try:
        return bool(b64decode(v, validate=True))
    except binascii.Error:
        return False


_DATA_URL = re.compile(r"data:image/[\w.+-]+(?:;[\w.+-]+=[\w.+-]+)*;base64,(.*)", re.S)  # images only
_TRANSLATED = (ip_network("64:ff9b::/96"), ip_network("::ffff:0:0:0/96"))  # NAT64, SIIT: is_global, yet reach the IPv4 host


def _public_https(v: str) -> bool:
    """SSRF guard, literal-host only (no DNS): https, no userinfo, a global IP literal (not NAT64) or a dotted name with
    a letters-only last label (never a short / octal / hex / decimal IPv4 form) outside `.localhost` / `.local` / `.internal`."""
    u = urlsplit(v)
    h, ok = (u.hostname or "").rstrip("."), u.scheme == "https" and "@" not in u.netloc
    try:
        return ok and (getattr(ip := ip_address(h), "ipv4_mapped", None) or ip).is_global and not any(ip in n for n in _TRANSLATED)
    except ValueError:
        return ok and "." in h and h.rsplit(".", 1)[-1].isalpha() and not h.endswith((".localhost", ".local", ".internal"))


class ImagePart(BaseModel):
    """An image in an `Agent` input (a top-level field, or a list of them): sent as an image content block, its
    place in the text JSON taking a `"<image n>"` placeholder. Exactly one of `url` / `data_base64` is set."""

    url: str | None = None
    data_base64: str | None = None
    media_type: str = "image/png"
    detail: Literal["low", "high", "auto"] = "auto"

    @field_validator("url", "data_base64")
    @classmethod
    def _not_redacted(cls, v: str | None, info: ValidationInfo) -> str | None:
        """A redacted trace dump (`sha256:<hex>`) fed back is an error, never an image the model cannot see. Base64
        (`data_base64`, a `data:` URL payload) may be whitespace-wrapped: it is stored unwrapped."""
        if v is None:
            return v
        if info.field_name == "data_base64":
            v = "".join(v.split())
        elif v.startswith("data:"):
            m = _DATA_URL.fullmatch(v)
            if m is None or not _is_base64(payload := "".join(m.group(1).split())):
                raise ValueError("ImagePart.url is a malformed data: URL (want data:image/<subtype>;base64,<data>)")
            v = v[: m.start(1)] + payload
        elif info.field_name == "url" and not v.startswith("sha256:") and not _public_https(v):
            raise ValueError("ImagePart.url must be a data:image URL or an https:// URL to a public host")
        if v.startswith("sha256:") or (info.field_name == "data_base64" and not _is_base64(v)):
            raise ValueError(f"ImagePart.{info.field_name} is not image data (a redacted trace `input_dump`? "
                             "re-run from the raw input)")  # fmt: skip
        return v

    @model_validator(mode="after")
    def _one_source(self) -> Self:
        if (self.url is None) == (self.data_base64 is None):
            raise ValueError("ImagePart needs exactly one of url / data_base64")
        if not re.fullmatch(r"image/[\w.+-]+", self.media_type):  # as `url`: images only (a validator: the schema stays)
            raise ValueError(f"ImagePart.media_type {self.media_type!r} is not image/<subtype>")
        return self

    @field_serializer("url", "data_base64")
    def _redact(self, v: str | None, info: SerializationInfo) -> str | None:
        return redact_src(self.src) if v is not None and (info.context or {}).get("redact_blobs") else v

    @property
    def src(self) -> str:
        """`url`, or a `data:` URL of the base64 payload."""
        return self.url or f"data:{self.media_type};base64,{self.data_base64}"


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class LLMRequest(BaseModel):
    """`messages` are provider-neutral; a user `content` with images is a block list:
    `{"type": "text", "text"}` and `{"type": "image", "url": <URL or data: URL>, "detail"}`."""

    model: str
    messages: list[dict[str, Any]]
    json_schema: dict[str, Any] | None = None
    schema_name: str = "Output"
    tools: list[dict[str, Any]] = Field(default_factory=list)
    prompt_cache_key: str | None = None
    reasoning_effort: str | None = None
    temperature: float | None = None
    max_output_tokens: int | None = None
    operation: str = "operad"


class LLMResponse(BaseModel):
    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    model: str
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    cost_microusd: int = 0
    latency_ms: float = 0.0
    truncated: bool = False  # cut at the output-token cap: `text` may be partial JSON, `tool_calls` are dropped


class DecisionResponse(BaseModel):
    answers: dict[str, dict[str, Any]]
    model: str
    input_tokens: int = 0
    cost_microusd: int = 0
    latency_ms: float = 0.0


class ModelClient(Protocol):
    async def generate(self, req: LLMRequest) -> LLMResponse: ...

    async def decide(
        self, state: dict[str, Any], questions: dict[str, Any], *, model: str = "s1-decision", operation: str = "operad"
    ) -> DecisionResponse: ...


MAX_QUESTIONS = 64  # per `/v1/decisions` request (`ModelClient.decide`)
_SCHEMA_KEYS = frozenset({"type", "anyOf", "oneOf", "allOf", "$ref", "enum", "const"})


def strict_violation(schema: dict[str, Any]) -> str | None:
    """Dotted path of the first node strict mode cannot express (open mapping or untyped/`Any`), else None."""

    def walk(node: Any, path: str) -> str | None:
        if not isinstance(node, dict):
            return None
        if not _SCHEMA_KEYS & node.keys() or node.get("additionalProperties") not in (None, False):
            return path or "<root>"
        subs = [(f"{path}.{k}" if path else k, v) for k, v in node.get("properties", {}).items()]
        subs += [(f"{path}[]", node["items"])] if "items" in node else []
        subs += [(path, v) for k in ("anyOf", "oneOf", "allOf") for v in node.get(k, ())]
        subs += [(k, v) for k, v in node.get("$defs", {}).items()]
        return next((bad for p, v in subs if (bad := walk(v, p)) is not None), None)

    return walk(schema, "")
