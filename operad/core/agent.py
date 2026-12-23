"""`Agent[In, Out]`: the cognitive leaf (one structured LLM call per invocation)."""

from __future__ import annotations

import contextlib
import json
from collections.abc import Sequence
from importlib import import_module
from typing import TYPE_CHECKING, Any, ClassVar, Self

from pydantic import BaseModel, ValidationError

from operad.core.config import Configuration, check_reasoning, resolve_model
from operad.core.llm import LLMRequest, LLMResponse
from operad.core.module import In, Module, Out
from operad.core.parameters import config, examples, rules, text
from operad.core.render import has_image, image_fields, static_prefix, user_parts
from operad.ir.spec import NodeSpec, import_path, type_spec
from operad.runtime.context import current_context, current_frame
from operad.runtime.fanout import gather
from operad.utils.errors import BuildError, OutputTruncated

if TYPE_CHECKING:
    from operad.tools import Tool

class Leaf(Module[In, Out]):
    """Shared cognitive-leaf shape: `pinned_rules` copied onto the instance as an immutable tuple at init; a lazily
    bound model client, dropped when `config` is written."""

    node_kind = "cognitive"
    pinned_rules: tuple[str, ...] = ()
    _static: ClassVar[tuple[str, ...]] = ("input",)  # constructor kwargs that override class attributes
    _spec_paths = ("input", "output")

    def __init__(self, *, pinned_rules: Sequence[str] | None = None, **kw: Any) -> None:
        """`_static` kwargs set instance attributes, the others override parameter defaults; None keeps the default."""
        for k in self._static:
            if (v := kw.pop(k, None)) is not None:
                setattr(self, k, v)
        self.pinned_rules = type(self).pinned_rules if pinned_rules is None else pinned_rules
        super().__init__(**{k: v for k, v in kw.items() if v is not None})
        self.__dict__["_client"] = None
        self.__dict__["_sealed"] = True

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "pinned_rules":
            if self.__dict__.get("_sealed"):
                raise AttributeError("pinned_rules is immutable after construction")
            value = tuple(value)
        super().__setattr__(name, value)

    def _on_param_write(self, name: str) -> None:
        if name == "config":
            self.__dict__["_client"] = None

    def _spec_attrs(self) -> dict[str, Any]:
        """+ the ports set on the instance (class-level ports are code)."""
        own = {k: import_path(self.__dict__[k]) for k in ("input", "output") if k in self.__dict__}
        return {**super()._spec_attrs(), **own}

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        return super()._from_spec(node.model_copy(update={"attrs": {**node.attrs, "pinned_rules": node.pinned_rules}}), children)

    @property
    def _model_client(self) -> Any:
        if self._client is None:  # platform gateways import lazily (httpx)
            self.__dict__["_client"] = import_module("operad.platform.gateways").client_for(self.config)
        return self._client


class Agent(Leaf[In, Out]):
    """Kwargs: `input` / `output` / `role` / `style` / `context` / `tools` / `max_tool_rounds` (instance attributes),
    `pinned_rules`, and the parameters `task` / `rules` / `examples` / `config`; None keeps the class default."""

    role: str = ""
    style: str = ""
    context: str = ""
    task = text("")
    rules = rules(())
    examples = examples(())
    config = config(None)
    tools: Sequence[Tool] = ()
    max_tool_rounds: int = 4
    _static = ("input", "output", "role", "style", "context", "tools", "max_tool_rounds")
    _spec_paths = ("input", "output", "tools")

    def _build(self) -> None:
        try:  # also catches `model_copy` configs
            check_reasoning(self.config.model, self.config.reasoning_effort)
        except ValueError as exc:
            raise BuildError("invalid_spec", str(exc)) from exc
        image_fields(self.input)  # BuildError on an image shape the renderer would leak into the text
        if has_image(self.output):
            raise BuildError("port_mismatch", f"{self.output.__name__}: ImagePart is input-only")
        bad = import_module("operad.platform.gateways").strict_violation(type_spec(self.output).json_schema)
        if bad is not None:
            raise BuildError("port_mismatch", f"strict structured output cannot express {self.output.__name__}.{bad}; use list of pairs")

    def request(self, x: BaseModel) -> LLMRequest:
        """Render `x` into a provider-neutral request; stamps the prompt onto the current frame."""
        prefix, key = static_prefix(self)
        user, images, turn = user_parts(self, x)
        blocks = ({"type": "image", "url": i.src, "detail": i.detail} for i in images)  # neutral `LLMRequest` content
        content = [{"type": "text", "text": user}, *blocks] if images else user
        cfg: Configuration = self.config
        model = resolve_model(cfg.model)
        frame, ctx = current_frame(), current_context()
        if frame is not None:  # the prefix is stored once per run (`WorkflowTrace.prompt_registry`)
            if ctx is not None:
                ctx.trace.prompt_registry.setdefault(key, prefix)
            shown = f"{user}\n\n{turn}" if turn else user
            frame.rendered_prompt = shown if ctx is not None else f"{prefix}\n\n{shown}"
            frame.prompt_cache_key, frame.model = key, model
        # model_construct: no re-validation, and the cached schema dict keeps its identity (gateway memo keys)
        return LLMRequest.model_construct(
            model=model,
            messages=[{"role": "system", "content": prefix}, {"role": "user", "content": content},
                      *([{"role": "user", "content": turn}] if turn else [])],  # fmt: skip
            json_schema=type_spec(self.output).json_schema,
            schema_name=self.output.__name__,
            tools=[],  # explicit: model_construct resolving a default_factory costs an inspect.signature call
            prompt_cache_key=key,
            reasoning_effort=cfg.reasoning_effort,
            temperature=cfg.temperature,
            max_output_tokens=cfg.max_output_tokens,
        )

    async def forward(self, x: In) -> Out:
        """An unparsable reply gets one repair turn (its validation error types; a new effect key, charged) through
        `_generate`, on the request last sent (tool history, tools, a raised cap), then raises."""
        req, resp = await self._generate(self.request(x))
        if (frame := current_frame()) is not None:
            frame.model = resp.model
        try:
            return self._parse(resp.text)
        except ValidationError as exc:
            why = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'reply'}: {e['type']}" for e in exc.errors())
            fix = f"That reply is not a valid {self.output.__name__} ({why}). Reply with the corrected JSON object only."
            turns = [*req.messages, {"role": "assistant", "content": resp.text}, {"role": "user", "content": fix}]
            return self._parse((await self._generate(req.model_copy(update={"messages": turns})))[1].text)

    def _parse(self, text: str) -> Out:
        """The first JSON object (from the first `{` that decodes): fences, preamble and trailing text are ignored."""
        for start in (i for i, c in enumerate(text) if c == "{"):
            with contextlib.suppress(ValueError):
                text = text[start : json.JSONDecoder().raw_decode(text, start)[1]]
                break
        return self.output.model_validate_json(text)

    async def _generate(self, req: LLMRequest) -> tuple[LLMRequest, LLMResponse]:
        """Single provider hook -> (the last request sent, its response). With `tools`: <= `max_tool_rounds`
        concurrent tool rounds, then one tool-free call; tool failures come back as `{"error": "<Type>: <msg>"}`."""
        if not self.tools:
            return await self._complete(req)
        by_name, frame = {t.name: t for t in self.tools}, current_frame()

        async def run(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
            t = by_name.get(name)
            if t is None:
                return {"error": f"KeyError: unknown tool {name!r}; available: {sorted(by_name)}"}
            return await t.respond(arguments)

        req = req.model_copy(update={"tools": [t.schema for t in sorted(self.tools, key=lambda t: t.name)]})
        for i in range(self.max_tool_rounds + 1):
            if i == self.max_tool_rounds:
                req = req.model_copy(update={"tools": []})
            req, resp = await self._complete(req)
            if not resp.tool_calls or not req.tools:
                break
            calls = resp.tool_calls
            outs = await gather(run(c.name, c.arguments) for c in calls)
            turn = {"role": "assistant", "content": resp.text, "tool_calls": [c.model_dump() for c in calls]}
            dumps = [json.dumps(o, ensure_ascii=False, separators=(",", ":")) for o in outs]
            results = [{"role": "tool", "tool_call_id": c.id, "content": d} for c, d in zip(calls, dumps)]
            req = req.model_copy(update={"messages": [*req.messages, turn, *results]})
            if frame is not None:
                frame.tool_calls += [{"name": c.name, "arguments": c.arguments, "output": o} for c, o in zip(calls, outs)]
        return req, resp

    async def _complete(self, req: LLMRequest) -> tuple[LLMRequest, LLMResponse]:
        """One provider call -> (request sent, response). A truncated output at the config's `max_output_tokens`
        retries at 2x (a new effect key; later calls of the invocation keep that cap), then raises `OutputTruncated`.
        The truncated call is still charged."""
        resp = await self._model_client.generate(req)
        if resp.truncated and (cap := self.config.max_output_tokens) and req.max_output_tokens == cap:
            req = req.model_copy(update={"max_output_tokens": 2 * cap})
            resp = await self._model_client.generate(req)
        if resp.truncated:
            raise OutputTruncated(self.output.__name__, req.max_output_tokens, resp.output_tokens)
        return req, resp

    def _spec_attrs(self) -> dict[str, Any]:
        attrs = {**super()._spec_attrs(), "role": self.role, "style": self.style, "context": self.context}
        if self.tools:
            attrs |= {"tools": [import_path(t) for t in self.tools], "max_tool_rounds": self.max_tool_rounds}
        return attrs
