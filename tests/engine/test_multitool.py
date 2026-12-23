"""Two tools + schema repair + OTel spans + budget cap + $0 cassette replay, end to end over a respx gateway."""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from pydantic import BaseModel

from operad.core import Agent
from operad.platform.gateways import GatewaysAI
from operad.runtime import run_context
from operad.tools import tool
from operad.tools.calc import calculate
from operad.utils.cassette import cassette_context
from operad.utils.errors import BudgetExceeded

URL = "http://gw.test"
COSTS = (7, 6, 5)  # round 1, round 2 (schema-invalid), repair; non-increasing so the max-seen reservation bounds spend


class Q(BaseModel):
    text: str


class Ans(BaseModel):
    total: str
    shout: str


def _payload(output: list[dict], cost: int) -> dict:
    usage = {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 10}
    return {"output": output, "usage": usage, "uth": {"cost_microusd": {"total": cost}}}


def _text(s: str) -> list[dict]:
    return [{"type": "message", "content": [{"type": "output_text", "text": s}]}]


def _call(i: str, name: str, args: dict) -> dict:
    return {"type": "function_call", "call_id": i, "name": name, "arguments": json.dumps(args)}


def _script() -> list[httpx.Response]:
    r1 = [_call("c1", "calculate", {"expression": "2+3*4"}), _call("c2", "shout", {"word": "hi"})]
    bodies = [(r1, COSTS[0]), (_text('{"total": 14}'), COSTS[1]), (_text('{"total": "14", "shout": "HI!"}'), COSTS[2])]
    return [httpx.Response(200, json=_payload(o, c)) for o, c in bodies]


@respx.mock(base_url=URL)
async def test_multitool_repair_otel_budget_and_cassette_replay(respx_mock, tmp_path):
    ran: list[str] = []

    @tool
    def shout(word: str) -> str:
        """Upper-case a word and add an exclamation mark.

        Args:
            word: The word.
        """
        ran.append(word)
        return word.upper() + "!"

    route = respx_mock.post("/v1/responses")
    route.side_effect = _script()
    agent = Agent(input=Q, output=Ans, tools=(calculate, shout), max_tool_rounds=3)
    agent.__dict__["_client"] = GatewaysAI(URL)
    path = tmp_path / "c.jsonl"
    with cassette_context(path, "record"):
        out = await agent.invoke(Q(text="go"))

    assert out.response == Ans(total="14", shout="HI!") and ran == ["hi"]
    (frame,) = out.trace.frames
    assert [(c["name"], c["arguments"]) for c in frame.tool_calls] == [
        ("calculate", {"expression": "2+3*4"}), ("shout", {"word": "hi"})]
    assert [c["output"] for c in frame.tool_calls] == [{"result": "14"}, {"result": "HI!"}]
    bodies = [json.loads(route.calls[i].request.content) for i in range(3)]
    assert route.call_count == 3  # exactly one repair call, after the invalid round-2 reply
    assert {t["name"] for t in bodies[2]["tools"]} == {"calculate", "shout"}  # tools offered again on the repair
    assert bodies[2]["input"][: len(bodies[1]["input"])] == bodies[1]["input"]
    kinds = [m.get("type") or m.get("role") for m in bodies[2]["input"]]
    assert kinds.count("function_call") == 2 and kinds.count("function_call_output") == 2
    assert frame.cost_microusd == out.cost_microusd == sum(COSTS)

    spans = out.trace.to_otel_spans()
    ids = {s["spanId"] for s in spans}
    (span,) = [s for s in spans if s["name"] == (frame.node_path or frame.node_class)]
    attrs = {a["key"]: a["value"] for a in span["attributes"]}
    assert attrs["operad.cost_microusd"] == {"intValue": str(sum(COSTS))} and "operad.model" in attrs
    assert len(ids) == len(spans) and all(s.get("parentSpanId", s["spanId"]) in ids for s in spans)

    with cassette_context(path, "replay"):  # HTTP blocked: respx would count any live call
        again = await agent.invoke(Q(text="go"))
    assert route.call_count == 3 and again.response == out.response
    assert again.cost_microusd == again.trace.frames[0].replayed_cost_microusd == sum(COSTS)  # all of it replayed: $0 live
    assert again.trace.frames[0].tool_calls == frame.tool_calls and ran == ["hi"]  # tool results replayed, not rerun
    assert [json.loads(r.request.content) for r in route.calls] == bodies

    route.side_effect = _script()
    with pytest.raises(BudgetExceeded):
        async with run_context(max_cost_microusd=sum(COSTS) - 1) as ctx:
            await agent.invoke(Q(text="capped"))
    assert ctx.budget.spent_microusd <= sum(COSTS) - 1
