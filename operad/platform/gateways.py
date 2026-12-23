"""GatewaysAI `ModelClient` over the loopback bridge: /v1/responses, /v1/chat/completions, /v1/decisions.

Transport is one pooled HTTP/1.1 keep-alive `httpx.AsyncClient` per (event loop, base_url). The bridge
is a plaintext aiohttp server: h2c is not negotiated over http://, so HTTP/2 would buy nothing here.
Tokens live only in request headers; they never enter effect keys, cassettes, or logs.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Literal, TypeVar

from operad.core.config import supports_reasoning
from operad.core.llm import DecisionResponse, LLMRequest, LLMResponse, ToolCall
from operad.platform._http import credentials, pool, tenant_headers
from operad.runtime.context import current_slots
from operad.runtime.effects import effect
from operad.utils.errors import GatewayError
from operad.utils.hashing import sha256_hex

if TYPE_CHECKING:
    import httpx  # imported on first request (`_post`)

Api = Literal["responses", "chat"]
T = TypeVar("T")

DEFAULT_URL = "http://127.0.0.1:18443"
MAX_QUESTIONS = 64
_RETRY_DELAYS = (0.5, 1.0)  # 3 attempts total
_LIMITS = {"max_connections": 256, "max_keepalive_connections": 128, "keepalive_expiry": 60.0}  # `httpx.Limits`
_CLIENTS: dict[tuple[str, ...], GatewaysAI] = {}
_MEMO_MAX = 1024
_STRICT: dict[Any, tuple[Any, Any]] = {}
_PROMPT_HASH: dict[Any, tuple[Any, Any]] = {}
_SCHEMA_KEYS = frozenset({"type", "anyOf", "oneOf", "allOf", "$ref", "enum", "const"})


def _memo(cache: dict[Any, tuple[Any, Any]], key: Any, anchor: Any, compute: Callable[[], T]) -> T:
    """Identity memo: `anchor` (whose `id()` is in `key`) is held by the entry, so the id cannot be reused."""
    hit = cache.get(key)
    if hit is None:
        if len(cache) >= _MEMO_MAX:
            cache.clear()
        hit = cache[key] = (anchor, compute())
    return hit[1]


def _resolve(model: str) -> str:
    from operad.core.config import resolve_model

    return resolve_model(model)


def strict_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Make a JSON schema acceptable to strict structured outputs.

    Every object gets `additionalProperties: false` and all properties required (Optional fields stay
    nullable via their `anyOf: [..., null]`); `$ref` nodes drop sibling keywords (rejected by the API).
    """

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            return [walk(n) for n in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            return {"$ref": node["$ref"]}
        out = {
            k: {n: walk(s) for n, s in v.items()} if k in ("properties", "$defs") else walk(v) for k, v in node.items()
        }
        if out.get("type") == "object":
            out["additionalProperties"] = False
            out["required"] = list(out.get("properties", {}))
        return out

    return walk(schema)


def _strict(schema: dict[str, Any]) -> dict[str, Any]:
    """`strict_schema` memoized per schema object (shared result: never mutate it)."""
    return _memo(_STRICT, id(schema), schema, lambda: strict_schema(schema))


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


def _wire_content(content: Any, api: Api) -> Any:
    """Neutral content (text, or `text` / `image` blocks: `LLMRequest`) in `api`'s wire form."""
    if isinstance(content, str):
        return content
    return [_wire_block(b, api) for b in content]


def _wire_block(b: dict[str, Any], api: Api) -> dict[str, Any]:
    if b["type"] == "text":
        return {"type": "input_text" if api == "responses" else "text", "text": b["text"]}
    if api == "responses":
        return {"type": "input_image", "image_url": b["url"], "detail": b["detail"]}
    return {"type": "image_url", "image_url": {"url": b["url"], "detail": b["detail"]}}


def _input_material(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Non-system messages; image `data:` URLs become `sha256:<hex>`, so key material never holds raw base64."""

    def block(b: dict[str, Any]) -> dict[str, Any]:
        return {**b, "url": f"sha256:{sha256_hex(b['url'])}"} if b.get("url", "").startswith("data:") else b

    return [
        {**m, "content": [block(b) for b in m["content"]]} if isinstance(m.get("content"), list) else m
        for m in messages
        if m["role"] != "system"
    ]


def _responses_body(req: LLMRequest, model: str) -> dict[str, Any]:
    items: list[dict[str, Any]] = []
    for m in req.messages:
        if m["role"] == "tool":
            items.append({"type": "function_call_output", "call_id": m["tool_call_id"], "output": m["content"]})
            continue
        if m.get("content"):
            items.append({"role": m["role"], "content": _wire_content(m["content"], "responses")})
        for tc in m.get("tool_calls", ()):
            items.append(
                {
                    "type": "function_call",
                    "call_id": tc["id"],
                    "name": tc["name"],
                    "arguments": json.dumps(tc["arguments"]),
                }
            )
    body: dict[str, Any] = {"model": model, "input": items, "store": False}
    if req.json_schema is not None:
        body["text"] = {
            "format": {
                "type": "json_schema",
                "name": req.schema_name,
                "strict": True,
                "schema": _strict(req.json_schema),
            }
        }
    if req.tools:
        body["tools"] = [
            {
                "type": "function",
                "name": t["name"],
                "description": t.get("description", ""),
                "parameters": _strict(t["parameters"]),
                "strict": True,
            }
            for t in req.tools
        ]
    if req.reasoning_effort is not None:
        body["reasoning"] = {"effort": req.reasoning_effort}
    if req.max_output_tokens is not None:
        body["max_output_tokens"] = req.max_output_tokens
    return body


def _chat_body(req: LLMRequest, model: str) -> dict[str, Any]:
    messages: list[dict[str, Any]] = []
    for m in req.messages:
        m = dict(m)
        if isinstance(m.get("content"), list):
            m["content"] = _wire_content(m["content"], "chat")
        if m.get("tool_calls"):
            m["tool_calls"] = [
                {
                    "id": tc["id"],
                    "type": "function",
                    "function": {"name": tc["name"], "arguments": json.dumps(tc["arguments"])},
                }
                for tc in m["tool_calls"]
            ]
        messages.append(m)
    body: dict[str, Any] = {"model": model, "messages": messages}
    if req.json_schema is not None:
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": req.schema_name, "strict": True, "schema": _strict(req.json_schema)},
        }
    if req.tools:
        body["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description", ""),
                    "parameters": _strict(t["parameters"]),
                    "strict": True,
                },
            }
            for t in req.tools
        ]
    if req.reasoning_effort is not None:
        body["reasoning_effort"] = req.reasoning_effort
    if req.max_output_tokens is not None:
        body["max_completion_tokens"] = req.max_output_tokens
    return body


def _truncated(data: dict[str, Any]) -> bool:
    """Output cut short: responses `status == "incomplete"` / `incomplete_details.reason`, chat `finish_reason == "length"`."""
    if choices := data.get("choices"):
        return choices[0].get("finish_reason") == "length"
    return data.get("status") == "incomplete" or bool((data.get("incomplete_details") or {}).get("reason"))


def _parse_responses(data: dict[str, Any]) -> dict[str, Any]:
    """Truncated outputs keep their (partial) text but drop tool calls (their arguments may be partial JSON)."""
    text, calls, cut = [], [], _truncated(data)
    for item in data.get("output", ()):
        if item["type"] == "message":
            text += [c["text"] for c in item["content"] if c["type"] == "output_text"]
        elif item["type"] == "function_call" and not cut:
            calls.append(
                ToolCall(id=item["call_id"], name=item["name"], arguments=json.loads(item["arguments"] or "{}"))
            )
    usage = data.get("usage") or {}
    return {
        "text": "".join(text),
        "tool_calls": calls,
        "input_tokens": usage.get("input_tokens", 0),
        "cached_input_tokens": (usage.get("input_tokens_details") or {}).get("cached_tokens", 0),
        "output_tokens": usage.get("output_tokens", 0),
        "truncated": cut,
    }


def _parse_chat(data: dict[str, Any]) -> dict[str, Any]:
    message, usage, cut = data["choices"][0]["message"], data.get("usage") or {}, _truncated(data)
    return {
        "text": message.get("content") or "",
        "tool_calls": [
            ToolCall(
                id=tc["id"], name=tc["function"]["name"], arguments=json.loads(tc["function"]["arguments"] or "{}")
            )
            for tc in (() if cut else message.get("tool_calls") or ())
        ],
        "input_tokens": usage.get("prompt_tokens", 0),
        "cached_input_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0),
        "output_tokens": usage.get("completion_tokens", 0),
        "truncated": cut,
    }


def _with_cost(out: LLMResponse | DecisionResponse, resp: httpx.Response, data: dict[str, Any]) -> dict[str, Any]:
    """Effect response; `cost_microusd` only when the bridge reported it (budgeted runs fail closed otherwise)."""
    dumped = out.model_dump(mode="json", exclude={"cost_microusd"})
    total = ((data.get("uth") or {}).get("cost_microusd") or {}).get("total")
    if total is None:
        total = resp.headers.get("x-uth-cost-microusd")
    if total is not None:
        dumped["cost_microusd"] = int(total)
    return dumped


def _prompt_hash(req: LLMRequest) -> str:
    """Static-prompt hash; memoized per (system texts, schema name, schema object) for tool-free requests."""
    system = [m for m in req.messages if m["role"] == "system"]

    def digest() -> str:
        return sha256_hex({"system": system, "schema_name": req.schema_name, "schema": req.json_schema, "tools": req.tools})

    if req.tools:
        return digest()
    key = (tuple(m["content"] for m in system), req.schema_name, id(req.json_schema))
    return _memo(_PROMPT_HASH, key, req.json_schema, digest)


class GatewaysAI:
    """`ModelClient` for backend="gateways_ai". Construction is offline; the pool opens on first call."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        token: str | None = None,
        tenant: str | None = None,
        api: Api = "responses",
        timeout_s: float = 120.0,
    ) -> None:
        self.base_url = (base_url or os.environ.get("GATEWAYS_AI_URL") or DEFAULT_URL).rstrip("/")
        self.api: Api = api
        self.timeout_s = timeout_s
        self._token, self._tenant = credentials(token, "GATEWAYS_AI_TOKEN", tenant)

    def __repr__(self) -> str:
        return f"GatewaysAI({self.base_url!r}, api={self.api!r})"

    async def generate(self, req: LLMRequest) -> LLMResponse:
        model = _resolve(req.model)
        if req.reasoning_effort is not None and not supports_reasoning(model):  # others reject the parameter
            req = req.model_copy(update={"reasoning_effort": None})
        temp = req.temperature if (req.temperature is not None and not model.startswith("gpt-6-luna")) else None
        key = {
            "model": model,
            "config_hash": sha256_hex(
                {
                    "api": self.api,
                    "reasoning_effort": req.reasoning_effort,
                    "max_output_tokens": req.max_output_tokens,
                    "temperature": temp,
                }
            ),
            "prompt_hash": _prompt_hash(req),
            "input_hash": sha256_hex(_input_material(req.messages)),
        }

        async def call() -> dict[str, Any]:
            t0 = time.perf_counter()
            body = (_responses_body if self.api == "responses" else _chat_body)(req, model)
            if req.prompt_cache_key is not None:
                body["prompt_cache_key"] = req.prompt_cache_key
            if temp is not None:
                body["temperature"] = temp
            path = "/v1/responses" if self.api == "responses" else "/v1/chat/completions"
            resp = await self._post(path, body, model, req.operation)
            data = resp.json()
            parsed = (_parse_responses if self.api == "responses" else _parse_chat)(data)
            cache_read = ((data.get("uth") or {}).get("usage") or {}).get("cache_read")
            if cache_read is not None:
                parsed["cached_input_tokens"] = cache_read
            out = LLMResponse(model=model, latency_ms=(time.perf_counter() - t0) * 1000, **parsed)
            return _with_cost(out, resp, data)

        return LLMResponse.model_validate(await effect("llm", {}, call, key=key))

    async def decide(
        self,
        state: dict[str, Any],
        questions: dict[str, Any],
        *,
        model: str = "s1-decision",
        operation: str = "operad",
    ) -> DecisionResponse:
        if len(questions) > MAX_QUESTIONS:
            raise ValueError(f"/v1/decisions accepts at most {MAX_QUESTIONS} questions, got {len(questions)}")
        model = _resolve(model)
        body = {"model": model, "state": state, "questions": questions}
        key = {"model": model, "prompt_hash": sha256_hex(questions), "input_hash": sha256_hex(state)}

        async def call() -> dict[str, Any]:
            t0 = time.perf_counter()
            resp = await self._post("/v1/decisions", body, model, operation)
            data = resp.json()
            out = DecisionResponse(
                answers=data["answers"],
                model=model,
                input_tokens=(data.get("usage") or {}).get("input_tokens", 0),
                latency_ms=(time.perf_counter() - t0) * 1000,
            )
            return _with_cost(out, resp, data)

        return DecisionResponse.model_validate(await effect("decision", body, call, key=key))

    async def _post(self, path: str, body: dict[str, Any], lane: str, operation: str) -> httpx.Response:
        """POST with 429/5xx/connect retries; the lane slot is released before every backoff sleep."""
        import httpx

        headers = {
            "Authorization": f"Bearer {self._token.get()}",
            "Content-Type": "application/json",
            **tenant_headers(self._tenant, operation),
        }
        delays = iter(_RETRY_DELAYS)
        while True:
            error: httpx.TransportError | None = None
            async with current_slots().acquire("gateways_ai", self.base_url, lane):
                try:
                    http = pool(self.base_url, _LIMITS)
                    resp = await http.post(path, json=body, headers=headers, timeout=self.timeout_s)
                except httpx.TransportError as exc:
                    resp, error = None, exc
            if resp is not None and resp.status_code < 400:
                return resp
            retryable = (
                isinstance(error, (httpx.ConnectError, httpx.RemoteProtocolError))
                if resp is None
                else resp.status_code == 429 or resp.status_code >= 500
            )
            delay = next(delays, None) if retryable else None
            if delay is None:
                if resp is None:
                    raise GatewayError(0, f"{type(error).__name__}: {error}") from error
                raise GatewayError(resp.status_code, resp.text[:500])
            await asyncio.sleep(delay)


def client_for(config: Any) -> GatewaysAI:
    """Shared client per (host, api, timeout, tenant, token fingerprint): env changes never reuse a stale client."""
    host = (config.host or os.environ.get("GATEWAYS_AI_URL") or DEFAULT_URL).rstrip("/")
    token, tenant = credentials(None, "GATEWAYS_AI_TOKEN")
    key = (host, config.api, str(config.timeout_s), tenant, token.fingerprint())
    client = _CLIENTS.get(key)
    if client is None:
        client = _CLIENTS[key] = GatewaysAI(host, token=token.get(), tenant=tenant, api=config.api, timeout_s=config.timeout_s)
    return client
