"""Prefix-stable prompt rendering: static system prefix (cached) + mutable user message."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from operad.core.parameters import param_epoch
from operad.ir.spec import type_spec
from operad.utils.hashing import sha256_hex

if TYPE_CHECKING:
    from operad.core.agent import Agent


def _section(tag: str, body: str) -> str:
    return f"<{tag}>\n{body}\n</{tag}>" if body else ""


def _bullets(items: Any) -> str:
    return "\n".join(f"- {r}" for r in items)


def _json(v: Any) -> str:
    return v.model_dump_json() if isinstance(v, BaseModel) else json.dumps(v, ensure_ascii=False)


def static_prefix(agent: Agent) -> tuple[str, str]:
    """(system prefix, prompt_cache_key); re-rendered only when `param_epoch()` moves."""
    cached = agent.__dict__.get("_prefix")
    epoch = param_epoch()
    if cached is not None and cached[0] == epoch:
        return cached[1], cached[2]
    schema = json.dumps(type_spec(agent.output).json_schema, sort_keys=True, separators=(",", ":"))
    examples = "\n".join(
        f"<example>\n<input>{_json(e.input)}</input>\n<output>{_json(e.output)}</output>\n</example>" for e in agent.examples
    )
    parts = (
        _section("role", agent.role),
        _section("pinned_rules", _bullets(agent.pinned_rules)),
        _section("output_schema", schema),
        _section("style", agent.style),
        _section("task", agent.task),
        _section("rules", _bullets(agent.rules)),
        _section("examples", examples),
    )
    prefix = "\n\n".join(p for p in parts if p)
    key = f"operad:{type(agent).__name__}:{sha256_hex(prefix)[:16]}"
    agent.__dict__["_prefix"] = (epoch, prefix, key)
    return prefix, key


def prompt_cache_key(agent: Agent) -> str:
    return static_prefix(agent)[1]


def user_message(agent: Agent, x: BaseModel) -> str:
    parts = (_section("context", agent.context), _section("input", x.model_dump_json()))
    return "\n\n".join(p for p in parts if p)
