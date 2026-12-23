"""`Agent[In, Out]`: the cognitive leaf (one structured LLM call per invocation)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Self

from pydantic import BaseModel

from operad.core.config import Configuration, check_reasoning, resolve_model
from operad.core.llm import ImagePart, LLMRequest, LLMResponse
from operad.core.module import In, Module, Out
from operad.core.parameters import config, examples, rules, text
from operad.core.render import static_prefix, user_parts
from operad.ir.spec import NodeSpec, import_path, load, type_spec
from operad.runtime.context import current_context, current_frame
from operad.runtime.fanout import gather
from operad.utils.errors import BuildError, OutputTruncated

if TYPE_CHECKING:
    from operad.tools import Tool

_TYPE_ATTRS = ("input", "output")


def _content(text: str, images: list[ImagePart]) -> str | list[dict[str, Any]]:
    """Neutral user content (`LLMRequest`): the text alone, or text + image blocks."""
    if not images:
        return text
    return [{"type": "text", "text": text}, *({"type": "image", "url": i.src, "detail": i.detail} for i in images)]


class Leaf(Module[In, Out]):
    """Shared cognitive-leaf shape: instance-owned immutable `pinned_rules`, lazily bound model client.

    The class-level `pinned_rules` are copied onto the instance as a tuple at init (later class mutation
    cannot leak in); writing `config` drops the bound client so the next call re-binds.
    """

    node_kind = "cognitive"
    pinned_rules: tuple[str, ...] = ()

    def __init__(self, *, pinned_rules: Sequence[str] | None = None, **params: Any) -> None:
        self.pinned_rules = type(self).pinned_rules if pinned_rules is None else pinned_rules
        super().__init__(**params)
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

    @property
    def _model_client(self) -> Any:
        if self._client is None:
            from operad.platform.gateways import client_for

            self.__dict__["_client"] = client_for(self.config)
        return self._client


class Agent(Leaf[In, Out]):
    role: str = ""
    style: str = ""
    context: str = ""
    task = text("")
    rules = rules(())
    examples = examples(())
    config = config(None)
    tools: Sequence[Tool] = ()
    max_tool_rounds: int = 4

    def __init__(
        self,
        *,
        input: type[BaseModel] | None = None,
        output: type[BaseModel] | None = None,
        role: str | None = None,
        style: str | None = None,
        context: str | None = None,
        pinned_rules: Sequence[str] | None = None,
        task: str | None = None,
        rules: Sequence[str] | None = None,
        examples: Sequence[Any] | None = None,
        config: Configuration | dict[str, Any] | None = None,
        tools: Sequence[Tool] | None = None,
        max_tool_rounds: int | None = None,
    ) -> None:
        static = dict(input=input, output=output, role=role, style=style, context=context, tools=tools,
                      max_tool_rounds=max_tool_rounds)  # fmt: skip
        for k, v in static.items():
            if v is not None:
                setattr(self, k, v)
        params = dict(task=task, rules=rules, examples=examples, config=config)
        super().__init__(pinned_rules=pinned_rules, **{k: v for k, v in params.items() if v is not None})

    def _build(self) -> None:
        from operad.platform.gateways import strict_violation

        try:  # also catches `model_copy` configs
            check_reasoning(self.config.model, self.config.reasoning_effort)
        except ValueError as exc:
            raise BuildError("invalid_spec", str(exc)) from exc
        schema = type_spec(self.output).json_schema
        if self.output is ImagePart or "ImagePart" in schema.get("$defs", ()):
            raise BuildError("port_mismatch", f"{self.output.__name__}: ImagePart is input-only")
        bad = strict_violation(schema)
        if bad is not None:
            msg = f"strict structured output cannot express {self.output.__name__}.{bad}; use list of pairs"
            raise BuildError("port_mismatch", msg)

    def request(self, x: BaseModel) -> LLMRequest:
        """Render `x` into a provider-neutral request; stamps the prompt onto the current frame."""
        prefix, key = static_prefix(self)
        user, images = user_parts(self, x)
        cfg: Configuration = self.config
        model = resolve_model(cfg.model)
        frame, ctx = current_frame(), current_context()
        if frame is not None:  # the prefix is stored once per run (`WorkflowTrace.prompt_registry`)
            if ctx is not None:
                ctx.trace.prompt_registry.setdefault(key, prefix)
            frame.rendered_prompt = user if ctx is not None else f"{prefix}\n\n{user}"
            frame.prompt_cache_key, frame.model = key, model
        # model_construct: no re-validation, and the cached schema dict keeps its identity (gateway memo keys)
        return LLMRequest.model_construct(
            model=model,
            messages=[{"role": "system", "content": prefix}, {"role": "user", "content": _content(user, images)}],
            json_schema=type_spec(self.output).json_schema,
            schema_name=self.output.__name__,
            tools=[],  # explicit: model_construct resolving a default_factory costs an inspect.signature call
            prompt_cache_key=key,
            reasoning_effort=cfg.reasoning_effort,
            temperature=cfg.temperature,
            max_output_tokens=cfg.max_output_tokens,
        )

    async def forward(self, x: In) -> Out:
        resp = await self._generate(self.request(x))
        frame = current_frame()
        if frame is not None:
            frame.model = resp.model
        return self.output.model_validate_json(resp.text)

    async def _generate(self, req: LLMRequest) -> LLMResponse:
        """Single provider hook. With `tools`: up to `max_tool_rounds` tool rounds, then one tool-free call.

        Each round's calls run concurrently. Unknown tools, invalid arguments and failing tool bodies come
        back to the model as `{"error": "<Type>: <msg>"}` outputs. Usage is stamped per effect, not here.
        """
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
            resp = await self._complete(req)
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
        return resp

    async def _complete(self, req: LLMRequest) -> LLMResponse:
        """One provider call; a truncated output retries once at 2x `max_output_tokens` (a new effect key), then
        raises `OutputTruncated`. The truncated call is still charged."""
        resp = await self._model_client.generate(req)
        if resp.truncated and req.max_output_tokens:
            req = req.model_copy(update={"max_output_tokens": 2 * req.max_output_tokens})
            resp = await self._model_client.generate(req)
        if resp.truncated:
            raise OutputTruncated(self.output.__name__, req.max_output_tokens, resp.output_tokens)
        return resp

    def _spec_attrs(self) -> dict[str, Any]:
        attrs: dict[str, Any] = {"role": self.role, "style": self.style, "context": self.context}
        for k in _TYPE_ATTRS:
            if k in self.__dict__:
                attrs[k] = import_path(self.__dict__[k])
        if self.tools:
            attrs["tools"] = [import_path(t) for t in self.tools]
            attrs["max_tool_rounds"] = self.max_tool_rounds
        return attrs

    @classmethod
    def _from_spec(cls, node: NodeSpec, children: dict[str, Module]) -> Self:
        attrs = {k: load(v) if k in _TYPE_ATTRS else v for k, v in node.attrs.items()}
        if "tools" in attrs:
            attrs["tools"] = [load(p) for p in attrs["tools"]]
        m = cls(**attrs, pinned_rules=node.pinned_rules)
        for n, c in children.items():
            setattr(m, n, c)
        return m
