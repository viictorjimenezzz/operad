"""Prefix-stable prompt rendering: a cached static system prefix + the user message (README section 2, Prompt layout)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from functools import cache
from typing import TYPE_CHECKING, Any, get_args, get_origin

from pydantic import BaseModel

from operad.core.build import _strip_optional
from operad.core.llm import ImagePart
from operad.ir.spec import type_spec
from operad.utils.errors import BuildError
from operad.utils.hashing import REDACT, sha256_hex
from operad.utils.text import dump_json

if TYPE_CHECKING:
    from operad.core.agent import Agent


def _section(tag: str, body: str) -> str:
    return f"<{tag}>\n{body}\n</{tag}>" if body else ""


def _bullets(items: Any) -> str:
    return "\n".join(f"- {r}" for r in items)


def static_prefix(agent: Agent) -> tuple[str, str]:
    """(system prefix, prompt_cache_key); re-rendered only when this agent's `_version` moves."""
    version = agent._version
    if (cached := agent.__dict__.get("_prefix")) is not None and cached[0] == version:
        return cached[1], cached[2]
    schema = json.dumps(type_spec(agent.output).json_schema, sort_keys=True, separators=(",", ":"))
    examples = "\n".join(
        f"<example>\n<input>{dump_json(e.input)}</input>\n<output>{dump_json(e.output)}</output>\n</example>" for e in agent.examples
    )
    sections = {"role": agent.role, "pinned_rules": _bullets(agent.pinned_rules), "output_schema": schema,
                "style": agent.style, "context": agent.context, "task": agent.task, "rules": _bullets(agent.rules),
                "examples": examples}  # in prompt order; empty ones are left out
    prefix = "\n\n".join(_section(tag, body) for tag, body in sections.items() if body)
    tool_schemas = [t.schema for t in sorted(agent.tools, key=lambda t: t.name)] if agent.tools else None
    key_material = prefix if tool_schemas is None else f"{prefix}\n<tools>{dump_json(tool_schemas)}</tools>"
    key = f"operad:{type(agent).__name__}:{sha256_hex(key_material)[:16]}"
    agent.__dict__["_prefix"] = (version, prefix, key)
    return prefix, key


def _is_image(t: Any) -> bool:
    return isinstance(t, type) and issubclass(t, ImagePart)


def _is_images(t: Any) -> bool:
    args = get_args(t)
    return _is_image(t) or (get_origin(t) in (list, Sequence) and len(args) == 1 and _is_image(args[0]))


def has_image(t: Any, seen: frozenset[type] = frozenset()) -> bool:
    """`t` holds an `ImagePart` (subclasses too) anywhere: type args, unions, nested model fields."""
    if isinstance(t, type) and issubclass(t, BaseModel) and not _is_image(t):
        return t not in seen and any(has_image(f.annotation, seen | {t}) for f in t.model_fields.values())
    return _is_image(t) or any(has_image(a, seen) for a in get_args(t))


@cache
def image_fields(cls: type[BaseModel]) -> frozenset[str]:
    """The image input fields; any other shape holding an image: BuildError("port_mismatch") (README section 2, Images)."""
    out = set()
    for k, f in cls.model_fields.items():
        if _is_images(_strip_optional(f.annotation)):
            out.add(k)
        elif has_image(f.annotation):
            raise BuildError("port_mismatch", f"{cls.__name__}.{k}: an ImagePart input must be a top-level "
                             "`ImagePart` or `list[ImagePart]` field (optionally `| None`)")  # fmt: skip
    return frozenset(out)


def user_parts(agent: Agent, x: BaseModel) -> tuple[str, list[ImagePart], str]:
    """(text, images, turn): sorted input fields, `render_last` ones last, `"<image n>"` placeholders; a `render_last`
    field off its default renders at it in `text` and in `turn`'s `<update>` (else ""): README section 2, Prompt layout."""
    fields, last = type(x).model_fields, getattr(x, "render_last", ())
    default = lambda k: fields[k].get_default(call_default_factory=True)  # noqa: E731
    moved = [k for k in last if k in fields and not fields[k].is_required() and k not in image_fields(type(x))
             and getattr(x, k) != default(k)]  # fmt: skip
    turn = x.model_dump(mode="json", context=REDACT, include=set(moved))
    turn = _section("update", "{" + ",".join(f"{dump_json(k)}:{dump_json(turn[k])}" for k in moved) + "}") if moved else ""
    x = x.model_copy(update={k: default(k) for k in moved})
    data = x.model_dump(mode="json", context=REDACT)  # image data is replaced below: never dump the base64
    order = [*(k for k in sorted(data) if k not in last), *(k for k in last if k in data)]
    images: list[ImagePart] = []
    if fields := image_fields(type(x)):
        for k in (k for k in order if k in fields):
            v, n = getattr(x, k), len(images)
            if isinstance(v, ImagePart):
                images.append(v)
                data[k] = f"<image {n + 1}>"
            elif v is not None:
                images += v
                data[k] = [f"<image {n + i}>" for i in range(1, len(v) + 1)]
    text = _section("input", "{" + ",".join(f"{dump_json(k)}:{dump_json(data[k])}" for k in order) + "}")
    return text, images, turn
