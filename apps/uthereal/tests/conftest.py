"""Offline harness: real YAML leaves + the real GatewaysAI effect path, with only `_post` faked."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from operad.platform.gateways import GatewaysAI

from apps_uthereal.leaves import LEAVES
from apps_uthereal.schemas.retrieval import RetrievalResult, RetrievalSpecification

YAMLS = Path(__file__).parent / "fixtures" / "yamls"
DIRECT = {
    "ContextSafeguardResponse": {"reason": "fine", "continue_field": "yes", "category": "in_scope"},
    "ReasonerOutput": {"scratchpad": "", "rewritten_message": "Hi there", "route": "DIRECT_ANSWER",
                       "route_reasoning": "greeting", "downstream_message": "Hi there"},  # fmt: skip
    "ConversationalTalkerOutput": {"text": "Hello! Great question, let me unpack that."},
    "SafeguardTalkerOutput": {"text": "Sorry, I can't help with that."},
}


class FakeLLM:
    """`replies[schema_name]`: an output dict or `fn(input_dict, system_prompt) -> dict`; `calls` logs names."""

    def __init__(self) -> None:
        self.replies: dict[str, Any] = dict(DIRECT)
        self.calls: list[str] = []

    async def post(self, _client: Any, path: str, body: dict[str, Any], lane: str, operation: str) -> httpx.Response:
        name = body["text"]["format"]["name"]
        self.calls.append(name)
        system, user = (m["content"] for m in body["input"])
        reply = self.replies[name]
        out = reply(json.loads(user.removeprefix("<input>\n").removesuffix("\n</input>")), system) if callable(reply) else reply
        return httpx.Response(200, json={"output": [{"type": "message", "content": [{"type": "output_text", "text": json.dumps(out)}]}]})


class FakeRetrieval:
    def __init__(self, fn: Callable[[RetrievalSpecification], dict[str, Any]]) -> None:
        self.fn, self.specs = fn, []

    async def retrieve(self, spec: RetrievalSpecification, **ids: str) -> RetrievalResult:
        self.specs.append(spec)
        return RetrievalResult(**spec.model_dump(by_alias=True), text_rag_results=self.fn(spec))


@pytest.fixture
def llm(monkeypatch: pytest.MonkeyPatch) -> FakeLLM:
    fake = FakeLLM()
    monkeypatch.setattr(GatewaysAI, "_post", lambda self, *a: fake.post(self, *a))
    return fake


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A selfserve root holding copies of the fixture YAMLs at their real relative paths."""
    root = tmp_path / "selfserve"
    for step, (rel, _, _) in LEAVES.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(YAMLS / f"{step}.yaml", root / rel)
    return root
