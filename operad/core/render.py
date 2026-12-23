"""Prefix-stable prompt rendering: static system prefix (cached) + mutable user message.

Provider prompt caches need a >= 1024-token identical prefix. Agent static prefixes are usually shorter, so a
leaf's first call per input is uncached; its later calls on the same input (tool rounds, patch turns) reuse
the whole earlier prompt, which `user_message` keeps byte-identical up to the per-turn fields.
"""

from __future__ import annotations

import json
from functools import cache
from typing import TYPE_CHECKING, Any, get_args

from pydantic import BaseModel

from operad.core.llm import ImagePart
from operad.ir.spec import type_spec
from operad.utils.hashing import sha256_hex

if TYPE_CHECKING:
    from operad.core.agent import Agent


def _section(tag: str, body: str) -> str:
    return f"<{tag}>\n{body}\n</{tag}>" if body else ""


def _bullets(items: Any) -> str:
    return "\n".join(f"- {r}" for r in items)


def _json(v: Any) -> str:
    data = v.model_dump(mode="json") if isinstance(v, BaseModel) else v
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def static_prefix(agent: Agent) -> tuple[str, str]:
    """(system prefix, prompt_cache_key); re-rendered only when this agent's `_version` moves."""
    cached = agent.__dict__.get("_prefix")
    version = agent._version
    if cached is not None and cached[0] == version:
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
        _section("context", agent.context),
        _section("task", agent.task),
        _section("rules", _bullets(agent.rules)),
        _section("examples", examples),
    )
    prefix = "\n\n".join(p for p in parts if p)
    tool_schemas = [t.schema for t in sorted(agent.tools, key=lambda t: t.name)] if agent.tools else None
    key_material = prefix if tool_schemas is None else f"{prefix}\n<tools>{_json(tool_schemas)}</tools>"
    key = f"operad:{type(agent).__name__}:{sha256_hex(key_material)[:16]}"
    agent.__dict__["_prefix"] = (version, prefix, key)
    return prefix, key


def prompt_cache_key(agent: Agent) -> str:
    return static_prefix(agent)[1]


@cache
def _image_fields(cls: type[BaseModel]) -> frozenset[str]:
    """Top-level fields whose annotation mentions `ImagePart` (`ImagePart`, `list[ImagePart]`, optionals)."""

    def has(t: Any) -> bool:
        return t is ImagePart or any(has(a) for a in get_args(t))

    return frozenset(k for k, f in cls.model_fields.items() if has(f.annotation))


def user_message(agent: Agent, x: BaseModel) -> str:
    return user_parts(agent, x)[0]


def user_parts(agent: Agent, x: BaseModel) -> tuple[str, list[ImagePart]]:
    """(text, images): sorted input fields, except `type(x).render_last` (per-turn fields) at the end: turns that
    differ only there share the cached prefix through every other field. Top-level `ImagePart` / `list[ImagePart]`
    values leave the text as `"<image n>"` placeholders (numbered in render order) and come back as `images`."""
    last = getattr(x, "render_last", ())
    data = x.model_dump(mode="json")
    order = [*(k for k in sorted(data) if k not in last), *(k for k in last if k in data)]
    images: list[ImagePart] = []
    if fields := _image_fields(type(x)):
        for k in (k for k in order if k in fields):
            v, n = getattr(x, k), len(images)
            if isinstance(v, ImagePart):
                images.append(v)
                data[k] = f"<image {n + 1}>"
            elif isinstance(v, list):
                images += v
                data[k] = [f"<image {n + i}>" for i in range(1, len(v) + 1)]
    text = _section("input", "{" + ",".join(f"{_json(k)}:{_json(data[k])}" for k in order) + "}")
    return text, images
