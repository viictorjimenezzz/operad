"""Tools, the bounded native tool loop, cognitive leaves and decision scorers (offline, fake client)."""

from __future__ import annotations

import math

import pytest
from pydantic import BaseModel

from operad.agents import (
    BatchIn,
    Classifier,
    Critic,
    DecisionAgent,
    DecisionBatchScorer,
    EvidencePlanner,
    Extractor,
    FactFilter,
    Reasoner,
    RouteClassifier,
    Safeguard,
)
from operad.core import Agent, Configuration, Router
from operad.core.llm import DecisionResponse, LLMResponse, ToolCall
from operad.ir.spec import from_spec
from operad.runtime.effects import effect
from operad.tools import Tool, ToolNode, tool
from operad.utils.cassette import cassette_context
from operad.utils.errors import BuildError, CassetteMiss
from tests.engine.conftest import FakeLeaf


class Q(BaseModel):
    text: str


class A(BaseModel):
    answer: int


class Statute(BaseModel):
    code: str
    year: int


@tool
def add(a: int, b: int = 0) -> int:
    """Add two integers.

    Args:
        a: First addend.
        b (int): Second addend.

    Returns:
        The sum.
    """
    return a + b


@tool(name="lookup_statute", description="Find a statute.")
async def lookup(code: str) -> Statute:
    return Statute(code=code, year=1999)


AXES = {f"ax{k}": {"instructions": f"Axis {k}?", "criteria": {"yes": "y", "no": "n"}} for k in range(4)}


class FakeClient:
    def __init__(self, *responses: LLMResponse, confidence: float = 0.6) -> None:
        self.responses, self.confidence = list(responses), confidence
        self.requests: list = []
        self.decisions: list = []

    async def generate(self, req):  # through `effect`, like GatewaysAI: usage is stamped once per call
        self.requests.append(req)
        resp = self.responses.pop(0)
        return LLMResponse.model_validate(await effect("llm", {"i": len(self.requests)}, lambda: _dump(resp)))

    async def decide(self, state, questions, *, model="s1-decision", operation="operad"):
        self.decisions.append((state, questions))
        c = self.confidence
        answer = {"type": "choice", "choice": "yes", "confidence": c, "probabilities": {"yes": c, "no": 1 - c}}
        resp = DecisionResponse(answers={q: answer for q in questions}, model=model, input_tokens=7)
        return DecisionResponse.model_validate(await effect("decision", {"q": sorted(questions)}, lambda: _dump(resp)))


async def _dump(m: BaseModel) -> dict:
    return m.model_dump(mode="json")


def _calls(*args: tuple[int, int]) -> LLMResponse:
    tcs = [ToolCall(id=f"c{i}", name="add", arguments={"a": a, "b": b}) for i, (a, b) in enumerate(args)]
    return LLMResponse(tool_calls=tcs, model="m", input_tokens=10, output_tokens=2)


def _tool_agent(client: FakeClient, rounds: int = 4) -> Agent:
    agent = Agent(input=Q, output=A, task="Sum.", tools=[add], max_tool_rounds=rounds)
    agent.__dict__["_client"] = client
    return agent


async def test_tool_loop_two_rounds_then_answer():
    client = FakeClient(_calls((1, 2)), _calls((3, 4), (5, 6)), LLMResponse(text='{"answer": 21}', model="m", input_tokens=10, output_tokens=3))
    out = await _tool_agent(client).invoke(Q(text="go"))
    assert out.response.answer == 21 and len(client.requests) == 3
    assert all(r.tools == [add.schema] for r in client.requests)
    last = client.requests[-1].messages
    assert [m["role"] for m in last] == ["system", "user", "assistant", "tool", "assistant", "tool", "tool"]
    (frame,) = out.trace.frames
    assert [c["output"] for c in frame.tool_calls] == [{"result": 3}, {"result": 7}, {"result": 11}]
    assert frame.tool_calls[0] == {"name": "add", "arguments": {"a": 1, "b": 2}, "output": {"result": 3}}
    assert (frame.input_tokens, frame.output_tokens) == (30, 7) and out.input_tokens == 30
    assert len(frame.effect_keys) == 6  # 3 llm + one `tool` effect per call


async def test_repair_turn_keeps_tool_history_tools_and_the_raised_cap():
    bad, ok = LLMResponse(text='{"answer": "x"}', model="m"), LLMResponse(text='{"answer": 3}', model="m")
    client = FakeClient(LLMResponse(model="m", truncated=True), _calls((1, 2)), bad, ok)
    agent = Agent(input=Q, output=A, tools=[add], max_tool_rounds=1, config=Configuration(max_output_tokens=64))
    agent.__dict__["_client"] = client
    assert (await agent.invoke(Q(text="go"))).response.answer == 3
    assert [r.max_output_tokens for r in client.requests] == [64, 128, 128, 128]  # one 2x retry per invocation
    repair = client.requests[-1]  # through `_generate`: tools offered again, on the tool history
    assert repair.tools == [add.schema] and repair.messages[:-2] == client.requests[2].messages
    assert repair.messages[-1]["content"] == "That reply is not a valid A (answer: int_parsing). Reply with the corrected JSON object only."


@tool
def boom(a: int) -> int:
    raise ValueError("bad a")


async def test_tool_errors_feed_back_to_model():
    bad = [ToolCall(id="c0", name="nope", arguments={}), ToolCall(id="c1", name="add", arguments={"a": "x"}),
           ToolCall(id="c2", name="boom", arguments={"a": 1})]  # fmt: skip
    client = FakeClient(LLMResponse(tool_calls=bad, model="m"), LLMResponse(text='{"answer": 0}', model="m"))
    agent = Agent(input=Q, output=A, tools=[add, boom])
    agent.__dict__["_client"] = client
    out = await agent.invoke(Q(text="go"))
    errors = [c["output"]["error"] for c in out.trace.frames[0].tool_calls]
    assert errors[0].startswith("KeyError: unknown tool 'nope'") and errors[1].startswith("ValidationError:")
    assert errors[2] == "ValueError: bad a" and client.requests[-1].messages[-1]["content"] == '{"error":"ValueError: bad a"}'
    with pytest.raises(RuntimeError, match="bad a"):
        await boom.run({"a": 1})


def test_strict_output_rejects_open_mappings():
    class Loose(BaseModel):
        scores: dict[str, float]

    with pytest.raises(BuildError, match="cannot express Loose.scores"):
        Agent(input=Q, output=Loose).build()


async def test_tool_loop_bound_forces_tool_free_final_call():
    client = FakeClient(_calls((1, 1)), LLMResponse(text='{"answer": 2}', model="m"))
    out = await _tool_agent(client, rounds=1).invoke(Q(text="go"))
    assert out.response.answer == 2
    assert [bool(r.tools) for r in client.requests] == [True, False]


async def test_tool_schema_inference_and_run():
    props = add.args.model_json_schema()["properties"]
    assert add.description == "Add two integers." and add.name == "add"
    assert props["a"]["description"] == "First addend." and props["b"]["description"] == "Second addend."
    assert add.args.model_json_schema()["required"] == ["a"]
    assert list(add.output.model_fields) == ["result"]
    assert (await add.run({"a": 2, "b": 3})).result == 5
    assert lookup.name == "lookup_statute" and lookup.output is Statute
    assert await lookup.run({"code": "x"}) == Statute(code="x", year=1999)


async def test_tool_cassette_key_ignores_import_path(tmp_path):
    def double(a: int) -> int:
        return 2 * a

    def as_main(a: int) -> int:  # same tool run as `python script.py`: another module, same qualname
        raise AssertionError("replayed, never called")

    as_main.__module__, as_main.__qualname__ = "__main__", double.__qualname__
    with cassette_context(tmp_path / "c.jsonl", "record"):
        assert (await Tool(double).run({"a": 2})).result == 4
    with cassette_context(tmp_path / "c.jsonl", "replay"):
        assert (await Tool(as_main, name="double").run({"a": 2})).result == 4
        with pytest.raises(CassetteMiss):  # a schema change is a different tool
            await Tool(lambda a: str(a), name="double").run({"a": 2})
        def twice(a: int) -> int:
            return 2 * a

        for other in (Tool(double, description="Triples."), Tool(twice, name="double")):  # description, qualname
            with pytest.raises(CassetteMiss):
                await other.run({"a": 2})


async def test_tool_node_zero_params_and_serialization():
    node = ToolNode(lookup)
    assert node.parameters() == [] and node.node_kind == "platform"
    assert (await node.invoke({"code": "c"})).response.year == 1999
    assert from_spec(node.to_spec()).spec_digest == node.spec_digest
    with pytest.raises(BuildError, match="not_serializable"):
        ToolNode(Tool(lambda code: code)).to_spec()


async def test_decision_agent_params_escalation_entropy():
    d = DecisionAgent(pinned_rules=["Be literal."], confidence_threshold=0.7)
    assert {n for n, _ in d.named_parameters()} == {"task", "rules", "criteria", "confidence_threshold", "config"}
    assert not hasattr(d, "examples")
    with pytest.raises(AttributeError):
        d.pinned_rules = ()
    with pytest.raises(ValueError):
        d.confidence_threshold = 1.5
    d.__dict__["_client"] = client = FakeClient(confidence=0.6)
    out = await d.invoke({"text": "t"})
    y, frame = out.response, out.trace.frames[0]
    assert y.choice == "yes" and y.needs_escalation and y.entropy == pytest.approx(-(0.6 * math.log(0.6) + 0.4 * math.log(0.4)))
    assert "- Be literal." in client.decisions[0][1]["decision"]["instructions"] == frame.rendered_prompt
    assert frame.input_tokens == 7 and frame.model == "s1-decision"
    d.confidence_threshold = 0.5
    assert not (await d.invoke({"text": "t"})).response.needs_escalation


@pytest.mark.parametrize(("n", "calls"), [(16, 1), (20, 2)])
async def test_batch_scorer_packs_questions(n, calls):
    s = DecisionBatchScorer(axes=AXES)
    s.__dict__["_client"] = client = FakeClient(confidence=0.9)
    out = await s.invoke(BatchIn(items=[f"s{i}" for i in range(n)], context="ctx"))
    assert [len(q) for _, q in client.decisions] == [64, n * 4 - 64][:calls]
    assert "ax0:0" in client.decisions[0][1] and "i0" in client.decisions[0][1]["ax0:0"]["instructions"]
    assert set(client.decisions[-1][0]["items"]) == {f"i{i}" for i in range(16 * (calls - 1), n)}
    assert len(out.response.items) == n and set(out.response.items[-1].scores) == set(AXES)
    assert out.trace.frames[0].input_tokens == 7 * calls


def test_route_classifier_plugs_into_router():
    up = FakeLeaf(input=Q, output=A, fn=lambda x: {"answer": 1})
    down = FakeLeaf(input=Q, output=A, fn=lambda x: {"answer": 0})
    Router(RouteClassifier(routes=["up", "down"], input=Q), {"up": up, "down": down}).build()


@pytest.mark.parametrize(
    "leaf",
    [
        lambda: Reasoner(input=Q, output=A),
        lambda: Extractor(input=Q, output=A),
        lambda: Classifier(labels=["a", "b"], rules=["r"]),
        lambda: RouteClassifier(routes=["x", "y"]),
        FactFilter, EvidencePlanner, Critic, Safeguard,
        lambda: DecisionAgent(input=Q, criteria={"a": "A", "b": "B"}, pinned_rules=["p"]),
        lambda: DecisionBatchScorer(axes=AXES).mark_trainable("axes"),
        lambda: ToolNode(add),
        lambda: Agent(input=Q, output=A, tools=[add, lookup], max_tool_rounds=2),
    ],
)  # fmt: skip
def test_leaf_spec_round_trip(leaf):
    m = leaf()
    back = from_spec(m.to_spec())
    assert type(back) is type(m) and back.spec_digest == m.spec_digest
