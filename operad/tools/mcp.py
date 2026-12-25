"""Zero-extra-dep MCP tool adapter: JSON Schema -> typed `Tool` (`MCPTool`, `tools_from_mcp_definitions`, `MCPClient`)."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field, create_model

from operad.runtime.effects import effect
from operad.tools import Tool
from operad.utils.hashing import sha256_hex

__all__ = ["MCPClient", "MCPTool", "tools_from_mcp_definitions"]

_SCALARS: dict[str, type] = {"string": str, "integer": int, "number": float, "boolean": bool}


def _py_type(prop: Mapping[str, Any], name: str) -> Any:
    if enum := prop.get("enum"):
        return Literal[tuple(enum)]  # type: ignore[valid-type]
    tp = prop.get("type")
    if isinstance(tp, list):  # JSON Schema nullable: ["string", "null"]
        non_null = [t for t in tp if t != "null"]
        inner = _py_type({**prop, "type": non_null[0]}, name) if len(non_null) == 1 else Any
        return inner | None if "null" in tp else inner
    if tp in _SCALARS:
        return _SCALARS[tp]
    if tp == "array":
        items = prop.get("items")
        return list[_py_type(items, f"{name}Item")] if isinstance(items, Mapping) else list[Any]  # type: ignore[misc]
    if tp == "object" and isinstance(prop.get("properties"), Mapping):
        return _json_schema_to_model(f"{name}Obj", prop)
    return dict[str, Any] if tp == "object" else Any


def _json_schema_to_model(name: str, schema: Mapping[str, Any]) -> type[BaseModel]:
    """Compile an MCP `inputSchema` JSON Schema object into a Pydantic `BaseModel`."""
    props = schema.get("properties") or {}
    required = set(schema.get("required") or ())
    fields: dict[str, Any] = {}
    for k, prop in props.items():
        if not isinstance(prop, Mapping):
            continue
        desc = prop.get("description")
        tp = _py_type(prop, f"{name}_{k}")
        if k in required and "default" not in prop:
            fields[k] = (tp, Field(..., description=desc))
        elif "default" in prop:
            default = prop["default"]
            fields[k] = (tp | None if default is None else tp, Field(default, description=desc))
        else:
            fields[k] = (tp | None, Field(None, description=desc))
    return create_model(name, **fields)


def _normalize_mcp_result(res: Any) -> Any:
    """Unwrap standard MCP `tools/call` responses (`structuredContent`, text `content` blocks, or raw value)."""
    if not isinstance(res, dict):
        return res
    if "structuredContent" in res and res["structuredContent"] is not None:
        return res["structuredContent"]
    blocks = res.get("content")
    if isinstance(blocks, list) and blocks and all(isinstance(b, dict) and b.get("type") == "text" for b in blocks):
        return "\n".join(str(b.get("text", "")) for b in blocks)
    return res


def _parse_rpc_body(text: str, content_type: str) -> dict[str, Any]:
    """Decode JSON or Streamable-HTTP SSE (`data: {...}`) MCP response body."""
    if "text/event-stream" in content_type.lower():
        for line in reversed(text.splitlines()):
            if line.startswith("data:"):
                payload = line[5:].strip()
                if payload:
                    return json.loads(payload)
    return json.loads(text)


class MCPClient:
    """HTTP JSON-RPC 2.0 MCP client with `effect("mcp", ...)` cassette recording (`httpx` imported lazily)."""

    def __init__(
        self, endpoint: str, *, headers: Mapping[str, str] | None = None, timeout_s: float = 30.0, transport: Any = None
    ) -> None:
        self.endpoint = endpoint.rstrip("/")
        self._headers = dict(headers or {})
        self.timeout_s = timeout_s
        self._transport = transport
        self._req_id = 0

    async def _rpc(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        payload_params = params or {}
        key = {"endpoint": self.endpoint, "method": method, "input_hash": sha256_hex(payload_params)}

        async def call() -> dict[str, Any]:
            import httpx

            self._req_id += 1
            body: dict[str, Any] = {"jsonrpc": "2.0", "id": self._req_id, "method": method}
            if params is not None:
                body["params"] = params
            hdrs = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json", **self._headers}
            async with httpx.AsyncClient(transport=self._transport, timeout=self.timeout_s) as client:
                resp = await client.post(self.endpoint, json=body, headers=hdrs)
                resp.raise_for_status()
            data = _parse_rpc_body(resp.text, resp.headers.get("content-type", ""))
            if "error" in data and data["error"] is not None:
                err = data["error"]
                raise RuntimeError(f"MCP error {err.get('code')}: {err.get('message')}")
            result = data.get("result")
            return result if isinstance(result, dict) else {"value": result}

        return await effect("mcp", {"endpoint": self.endpoint, "method": method, "params": payload_params}, call, key=key)

    async def list_tools(self) -> list[dict[str, Any]]:
        """Call `tools/list` and return the server's raw MCP tool definition dicts."""
        return list((await self._rpc("tools/list", {})).get("tools") or ())

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> Any:
        """Call `tools/call` for `name` with `arguments`; raises `RuntimeError` when `isError` is true."""
        res = await self._rpc("tools/call", {"name": name, "arguments": arguments or {}})
        if res.get("isError"):
            raise RuntimeError(f"MCP tool {name!r} error: {_normalize_mcp_result(res)}")
        return _normalize_mcp_result(res)

    async def tools(self) -> list[MCPTool]:
        """Discover server tools via `tools/list` and adapt them into typed `MCPTool`s."""
        return tools_from_mcp_definitions(await self.list_tools(), client=self)


class MCPTool(Tool):
    """An MCP server tool adapted into a typed `operad` `Tool` (works in `Agent`, `ToolNode`, `ReAct`, `from_intent`)."""

    def __init__(
        self, name: str, *, description: str = "", input_schema: Mapping[str, Any] | None = None,
        caller: Callable[[str, dict[str, Any]], Awaitable[Any]] | None = None, client: MCPClient | None = None,
    ) -> None:
        if caller is None and client is None:
            raise ValueError("MCPTool requires either `caller` or `client`")
        invoke_fn = caller or client.call_tool  # type: ignore[union-attr]
        self.name = name
        self.description = description
        self.input_schema = dict(input_schema or {"type": "object", "properties": {}})
        stem = "".join(w.capitalize() for w in name.replace("-", "_").split("_")) or "Mcp"
        self.args: type[BaseModel] = _json_schema_to_model(f"{stem}Args", self.input_schema)
        self._wrap = True
        self.output: type[BaseModel] = create_model(f"{stem}Result", result=(Any, ...))
        self.schema = {"name": self.name, "description": self.description, "parameters": self.args.model_json_schema()}
        self._schema_hash = sha256_hex({
            "args": self.schema["parameters"], "output": self.output.model_json_schema(),
            "description": self.description, "mcp_tool": self.name,
        })
        self.__module__, self.__qualname__ = type(self).__module__, f"{type(self).__qualname__}.{name}"

        async def _run(**kwargs: Any) -> Any:
            return _normalize_mcp_result(await invoke_fn(self.name, kwargs))

        self.fn = _run


def tools_from_mcp_definitions(
    definitions: Sequence[Mapping[str, Any]], *,
    caller: Callable[[str, dict[str, Any]], Awaitable[Any]] | None = None, client: MCPClient | None = None,
) -> list[MCPTool]:
    """Convert a list of MCP `tools/list` definitions into typed `MCPTool` instances."""
    return [
        MCPTool(
            str(d["name"]),
            description=str(d.get("description") or ""),
            input_schema=d.get("inputSchema") or d.get("input_schema") or {},
            caller=caller,
            client=client,
        )
        for d in definitions
    ]
