"""The 9 selfserve YAML prompts as operad `Agent` leaves, and their lossless YAML round trip.

`prompt.{role, task, rules, examples}` map 1:1 onto the `Agent`, `prompt.closure` (output instructions)
onto its static `style`, and `config.llm_tier` onto an operad tier alias. Only `task` and `rules` are
trainable, so `dump_leaf` writes just those back into the source YAML (comments and keys survive).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from io import StringIO
from pathlib import Path
from typing import Any

from operad import Agent, Configuration, Example
from operad.utils.files import atomic_write
from pydantic import BaseModel
from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap, CommentedSeq
from ruamel.yaml.error import YAMLError
from ruamel.yaml.scalarstring import LiteralScalarString

from apps_uthereal.schemas.evidence import EvidencePlannerInput, EvidencePlannerOutput, FactFilterInput, FactFilterOutput
from apps_uthereal.schemas.reasoner import ReasonerInput, ReasonerOutput
from apps_uthereal.schemas.rules import (
    RetrievalOrchestratorInput,
    RetrievalOrchestratorOutput,
    RuleClassifierInput,
    RuleClassifierOutput,
)
from apps_uthereal.schemas.safeguard import ContextSafeguardInput, ContextSafeguardResponse
from apps_uthereal.schemas.talker import (
    ConversationalTalkerInput,
    ConversationalTalkerOutput,
    RAGTalkerInput,
    RAGTalkerOutput,
    SafeguardTalkerInput,
    SafeguardTalkerOutput,
)

logger = logging.getLogger(__name__)

# uthereal `llm_tier` -> operad tier alias (`operad.core.config.TIERS`).
TIERS = {"fast": "fast", "fast_3.1": "fast", "thinking_low": "thinking_low", "thinking_high": "thinking_high"}
# step name -> (YAML path under the selfserve root, input, output)
LEAVES: dict[str, tuple[str, type[BaseModel], type[BaseModel]]] = {
    "context_safeguard": ("input/agents/agent_context_safeguard.yaml", ContextSafeguardInput, ContextSafeguardResponse),
    "safeguard_talker": ("input/agents/agent_safeguard_talker.yaml", SafeguardTalkerInput, SafeguardTalkerOutput),
    "reasoner": ("reasoner/agents/agent_reasoner.yaml", ReasonerInput, ReasonerOutput),
    "conv_talker": ("reasoner/agents/agent_conversational_talker.yaml", ConversationalTalkerInput, ConversationalTalkerOutput),
    "rule_classifier": ("retrieval/agents/agent_rule_classifier.yaml", RuleClassifierInput, RuleClassifierOutput),
    "retrieval_orchestrator": (
        "retrieval/agents/agent_retrieval_orchestrator.yaml",
        RetrievalOrchestratorInput,
        RetrievalOrchestratorOutput,
    ),
    "evidence_planner": ("retrieval/agents/agent_evidence_planner.yaml", EvidencePlannerInput, EvidencePlannerOutput),
    "fact_filter": ("retrieval/agents/agent_fact_filter.yaml", FactFilterInput, FactFilterOutput),
    "rag_talker": ("retrieval/agents/agent_talker.yaml", RAGTalkerInput, RAGTalkerOutput),
}
_TEMPLATE = re.compile(r"\[\[|\[%|\{%|\{\{")
_TAG = re.compile(r"<(?P<tag>[A-Za-z_][\w.-]*)>(?P<value>.*?)</(?P=tag)>", re.DOTALL)


class LoaderError(Exception):
    def __init__(self, path: Path, reason: str, **details: Any) -> None:
        self.path, self.reason, self.details = path, reason, details
        super().__init__(f"[{reason}] {path}: {details}")


class Leaf(Agent):
    """One selfserve prompt; `source` is the YAML file it was loaded from and dumps back to."""

    def __init__(self, *, source: Path, **kw: Any) -> None:
        self.source = source
        super().__init__(**kw)


def tier_to_config(tier: str) -> Configuration:
    return Configuration(model=TIERS[tier])


def load_leaves(root: Path) -> dict[str, Leaf]:
    return {step: load_leaf(root / rel, i, o) for step, (rel, i, o) in LEAVES.items()}


def load_leaf(path: Path, input: type[BaseModel], output: type[BaseModel]) -> Leaf:
    data = _parse(path)
    prompt, config = data.get("prompt"), data.get("config")
    if not isinstance(prompt, Mapping):
        raise LoaderError(path, "missing_field", field="prompt")
    tier = config.get("llm_tier") if isinstance(config, Mapping) else None
    if tier not in TIERS:
        raise LoaderError(path, "unknown_tier", tier=tier)
    return Leaf(
        source=path,
        input=input,
        output=output,
        role=str(prompt.get("role") or ""),
        style=str(prompt.get("closure") or ""),
        task=str(prompt.get("task") or ""),
        rules=[str(r) for r in prompt.get("rules") or ()],
        examples=_examples(prompt.get("examples") or (), input, output, path),
        config=tier_to_config(tier),
    )


def dump_leaf(leaf: Leaf) -> None:
    """Write `task` and `rules` into `leaf.source`; the file is untouched when neither changed."""
    data = _parse(leaf.source)
    prompt = data["prompt"]
    if str(prompt.get("task") or "") == leaf.task and [str(r) for r in prompt.get("rules") or ()] == list(leaf.rules):
        return
    prompt["task"] = _block(leaf.task)
    prompt["rules"] = CommentedSeq(_block(r) for r in leaf.rules)
    out = StringIO()
    _yaml().dump(data, out)
    atomic_write(leaf.source, out.getvalue())


def _block(text: str) -> str:
    return LiteralScalarString(text) if "\n" in text else text


def _yaml() -> YAML:
    y = YAML(typ="rt")
    y.preserve_quotes, y.width = True, 4096
    y.indent(mapping=2, sequence=4, offset=2)  # the selfserve house style
    return y


def _parse(path: Path) -> CommentedMap:
    try:
        data = _yaml().load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, YAMLError) as e:
        raise LoaderError(path, "yaml_parse_failed", error=str(e)) from e
    if not isinstance(data, CommentedMap):
        raise LoaderError(path, "yaml_parse_failed", error="root is not a mapping")
    return data


def _fields(v: Any, model: type[BaseModel]) -> Any:
    """A YAML example side as model fields: a string is `<field>` tags, else the only str field, else JSON."""
    if isinstance(v, str):
        names = model.model_fields
        if tags := {m["tag"]: m["value"] for m in _TAG.finditer(v) if m["tag"] in names}:
            return tags
        if len(names) == 1 and next(iter(names.values())).annotation is str:
            return {next(iter(names)): v}
        return json.loads(v) if v.lstrip().startswith("{") else {}
    return v[0] if isinstance(v, list) and len(v) == 1 else v  # `output: [- fact_ids: [...]]`


def _examples(raw: Any, input: type[BaseModel], output: type[BaseModel], path: Path) -> list[Example]:
    out: list[Example] = []
    for i, item in enumerate(raw):
        try:
            if _TEMPLATE.search(str(item)):  # Jinja-templated example slots are filled upstream, not here
                raise TypeError("templated example")
            x, y = (_fields(item.get(k), m) for k, m in (("input", input), ("output", output)))
            if not isinstance(x, Mapping) or not isinstance(y, Mapping):
                raise TypeError("example input/output must be mappings")
            out.append(Example[input, output](input=input.model_validate(dict(x)), output=output.model_validate(dict(y))))
        except (AttributeError, TypeError, ValueError) as e:
            logger.warning("Dropping YAML example %s of %s: %s", i, path.name, e)
    return out
