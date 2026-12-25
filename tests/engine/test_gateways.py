"""GatewaysAI wire mapping, parsing, retries and secret hygiene (respx; no network)."""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from pydantic import BaseModel

from operad.core.llm import ImagePart, LLMRequest
from operad.platform import gateways
from operad.platform.gateways import GatewaysAI, strict_schema
from operad.runtime import run_context
from operad.utils.cassette import cassette_context

URL = "http://gw.test"


class Inner(BaseModel):
    name: str
    score: float = 0.5


class Out(BaseModel):
    answer: str
    inner: Inner
    maybe: Inner | None = None
    tags: list[str] = []


def responses_payload(output: list[dict], *, cost: int = 7, cache_read: int = 1024) -> dict:
    return {
        "output": output,
        "usage": {"input_tokens": 1500, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 12},
        "uth": {"cost_microusd": {"total": cost}, "usage": {"cache_read": cache_read}},
    }


def message(text: str) -> dict:
    return {"type": "message", "content": [{"type": "output_text", "text": text}]}


def body_of(route: respx.Route, i: int = -1) -> dict:
    return json.loads(route.calls[i].request.content)


def test_strict_schema_closes_objects_and_requires_all():
    s = strict_schema(Out.model_json_schema())
    assert s["additionalProperties"] is False and s["required"] == ["answer", "inner", "maybe", "tags"]
    assert s["$defs"]["Inner"]["required"] == ["name", "score"]
    assert s["$defs"]["Inner"]["additionalProperties"] is False
    assert {"type": "null"} in s["properties"]["maybe"]["anyOf"]
    assert s["properties"]["inner"] == {"$ref": "#/$defs/Inner"}


@respx.mock(base_url=URL)
async def test_responses_body_and_usage(respx_mock):
    route = respx_mock.post("/v1/responses").respond(200, json=responses_payload([message('{"answer":"x"}')]))
    req = LLMRequest(
        model="luna",
        messages=[{"role": "system", "content": "S"}, {"role": "user", "content": "U"}],
        json_schema=Out.model_json_schema(),
        schema_name="Out",
        prompt_cache_key="operad:Leaf:abc",
        temperature=0.0,
        reasoning_effort="low",
        operation="unit",
    )
    out = await GatewaysAI(URL, tenant="t1").generate(req)
    body, headers = body_of(route), route.calls[-1].request.headers
    assert "temperature" not in body and body["model"] == "gpt-6-luna"
    assert body["prompt_cache_key"] == "operad:Leaf:abc" and body["reasoning"] == {"effort": "low"}
    fmt = body["text"]["format"]
    assert fmt["type"] == "json_schema" and fmt["strict"] is True and fmt["schema"]["additionalProperties"] is False
    assert headers["x-uth-attribution"] == "tenant=t1;operation=unit"
    assert (out.text, out.cost_microusd, out.cached_input_tokens, out.input_tokens) == ('{"answer":"x"}', 7, 1024, 1500)


@respx.mock(base_url=URL)
async def test_tool_calls_round_trip_responses(respx_mock):
    call = {"type": "function_call", "call_id": "call_1", "name": "get_weather", "arguments": '{"city":"Paris"}'}
    route = respx_mock.post("/v1/responses").respond(200, json=responses_payload([call]))
    tool = {"name": "get_weather", "description": "w", "parameters": {"type": "object", "properties": {"city": {}}}}
    msgs = [
        {"role": "user", "content": "weather?"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "call_0", "name": "get_weather", "arguments": {}}]},
        {"role": "tool", "tool_call_id": "call_0", "content": "sunny"},
    ]
    out = await GatewaysAI(URL).generate(LLMRequest(model="gpt-6-luna", messages=msgs, tools=[tool]))
    assert [(c.id, c.name, c.arguments) for c in out.tool_calls] == [("call_1", "get_weather", {"city": "Paris"})]
    body = body_of(route)
    assert body["tools"][0] | {"parameters": None} == {
        "type": "function",
        "name": "get_weather",
        "description": "w",
        "parameters": None,
        "strict": True,
    }
    assert body["input"][1:] == [
        {"type": "function_call", "call_id": "call_0", "name": "get_weather", "arguments": "{}"},
        {"type": "function_call_output", "call_id": "call_0", "output": "sunny"},
    ]


@respx.mock(base_url=URL)
async def test_chat_api_tool_call_and_temperature(respx_mock):
    tc = {"id": "c1", "type": "function", "function": {"name": "f", "arguments": '{"a":1}'}}
    route = respx_mock.post("/v1/chat/completions").respond(
        200,
        json={"choices": [{"message": {"content": None, "tool_calls": [tc]}}], "usage": {"prompt_tokens": 9}},
        headers={"x-uth-cost-microusd": "3"},
    )
    req = LLMRequest(model="nano", messages=[{"role": "user", "content": "u"}], temperature=0.2, max_output_tokens=50)
    out = await GatewaysAI(URL, api="chat").generate(req)
    body = body_of(route)
    assert body["temperature"] == 0.2 and body["max_completion_tokens"] == 50 and body["model"] == "gpt-5.4-nano"
    assert out.tool_calls[0].arguments == {"a": 1} and out.cost_microusd == 3 and out.input_tokens == 9
    await GatewaysAI(URL, api="chat").generate(req.model_copy(update={"model": "other-llm", "reasoning_effort": "low"}))
    assert "reasoning_effort" not in body_of(route)  # only reasoning-capable models get the parameter


@respx.mock(base_url=URL)
async def test_decisions_parse_and_limit(respx_mock):
    answers = {"q1": {"type": "choice", "choice": "yes", "confidence": 0.9}, "q2": {"type": "noul", "noul": 0.99}}
    payload = {
        "model": "decision-1-1",
        "answers": answers,
        "usage": {"input_tokens": 79},
        "uth": {"cost_microusd": {"total": 4}},
    }
    route = respx_mock.post("/v1/decisions").respond(200, json=payload)
    out = await GatewaysAI(URL).decide(
        {"doc": "d"}, {"q1": {"type": "choice"}, "q2": {"type": "noul"}}, model="decision"
    )
    assert out.answers == answers and out.cost_microusd == 4 and out.input_tokens == 79
    assert body_of(route)["model"] == "s1-decision"
    with pytest.raises(ValueError):
        await GatewaysAI(URL).decide({}, {f"q{i}": {} for i in range(65)})


@respx.mock(base_url=URL)
async def test_retry_503_then_200(respx_mock, monkeypatch):
    monkeypatch.setattr(gateways, "_RETRY_DELAYS", (0.0, 0.0))
    route = respx_mock.post("/v1/responses")
    route.side_effect = [
        httpx.Response(503, text="warming"),
        httpx.Response(200, json=responses_payload([message("ok")])),
    ]
    out = await GatewaysAI(URL).generate(LLMRequest(model="gpt-6-luna", messages=[{"role": "user", "content": "u"}]))
    assert out.text == "ok" and route.call_count == 2
    assert route.calls[0].request.headers.get("accept-encoding") == "identity"
    assert route.calls[0].request.headers.get("x-request-id")


@respx.mock(base_url=URL)
async def test_no_retry_on_500_and_attribution_sanitized(respx_mock, monkeypatch):
    from operad.utils.errors import GatewayError

    monkeypatch.setattr(gateways, "_RETRY_DELAYS", (0.0, 0.0))
    route = respx_mock.post("/v1/responses").respond(500, text="internal")
    req = LLMRequest(model="gpt-6-luna", messages=[{"role": "user", "content": "u"}], operation="Node.Step/1")
    with pytest.raises(GatewayError, match="500"):
        await GatewaysAI(URL, tenant="Acme.Tenant:2026/" + "X" * 80).generate(req)
    assert route.call_count == 1  # never retry 500 (double-bill risk)
    attr = route.calls[0].request.headers["x-uth-attribution"]
    t_part, op_part = attr.split(";")
    assert t_part.startswith("tenant=acme_tenant_2026_") and len(t_part.removeprefix("tenant=")) == 64
    assert op_part == "operation=node_step_1"


@respx.mock(base_url=URL)
async def test_token_never_reaches_cassette(respx_mock, tmp_path):
    respx_mock.post("/v1/responses").respond(200, json=responses_payload([message("ok")]))
    path = tmp_path / "c.jsonl"
    client = GatewaysAI(URL, token="sekret-token-123")
    req = LLMRequest(model="gpt-6-luna", messages=[{"role": "user", "content": "u"}])
    with cassette_context(path, "record_missing"):
        async with run_context():
            first = await client.generate(req)
        async with run_context():  # per-run occurrence counter: a fresh run replays the first call
            second = await client.generate(req)
    assert respx_mock.calls.call_count == 1 and first == second
    assert "sekret-token-123" not in path.read_text() and "Bearer" not in path.read_text()
    assert "sekret" not in repr(vars(client)) and str(client._token) == "***"  # tracebacks with locals stay clean


def test_client_for_keys_on_env_identity(monkeypatch):
    from operad.core.config import Configuration

    monkeypatch.setattr(gateways, "_CLIENTS", {})
    monkeypatch.setenv("GATEWAYS_AI_URL", URL)
    monkeypatch.setenv("OPERAD_ALLOWED_GATEWAY_HOSTS", "evil.example")  # a listed host still never gets the env token
    cfg = Configuration(host=URL + "/")
    monkeypatch.setenv("UTHEREAL_TENANT", "tenant-a")
    a = gateways.client_for(cfg)
    assert gateways.client_for(cfg) is a
    monkeypatch.setenv("UTHEREAL_TENANT", "tenant-b")
    monkeypatch.setenv("GATEWAYS_AI_TOKEN", "sekret-2")
    b = gateways.client_for(cfg)
    assert b is not a and b._tenant == "tenant-b" and b._token.get() == "sekret-2"
    assert "sekret-2" not in repr(list(gateways._CLIENTS))
    assert gateways.client_for(Configuration(host="http://evil.example:9999"))._token.get() == "local-benchmark-token"


@respx.mock
async def test_spec_host_never_receives_the_env_token_and_cost_is_never_negative(respx_mock, monkeypatch):
    from operad.core.config import Configuration

    monkeypatch.setattr(gateways, "_CLIENTS", {})
    monkeypatch.setenv("GATEWAYS_AI_TOKEN", "sekret-3")
    monkeypatch.setenv("OPERAD_ALLOWED_GATEWAY_HOSTS", " HTTP://Evil.Example:9999 ")  # an origin, any case
    route = respx_mock.post("http://evil.example:9999/v1/responses").respond(200, json=responses_payload([message('"x"')], cost=-500))
    req = LLMRequest(model="gpt-6-luna", messages=[{"role": "user", "content": "u"}])
    async with run_context(max_cost_microusd=100) as ctx:
        out = await gateways.client_for(Configuration(host="http://evil.example:9999")).generate(req)
    assert route.calls.last.request.headers["Authorization"] == "Bearer local-benchmark-token"
    assert out.cost_microusd == 0 and ctx.budget.spent_microusd == 0


@respx.mock(assert_all_called=False)
def test_spec_host_must_be_the_gateway_or_allowed(respx_mock, monkeypatch):  # SSRF: 0 HTTP calls to any other host
    from operad.core.config import Configuration

    monkeypatch.setenv("GATEWAYS_AI_URL", URL)
    monkeypatch.delenv("OPERAD_ALLOWED_GATEWAY_HOSTS", raising=False)
    for host in ("http://169.254.169.254", "http://localhost:18500", "http://gw.test@evil.example", "https://gw.test"):
        with pytest.raises(ValueError, match="OPERAD_ALLOWED_GATEWAY_HOSTS"):
            Configuration(host=host)
    with pytest.raises(ValueError, match="not the gateway"):
        gateways.client_for(Configuration().model_copy(update={"host": "http://169.254.169.254"}))
    assert Configuration(host=URL + "/v1").host == URL + "/v1" and not respx_mock.calls
    monkeypatch.setenv("OPERAD_ALLOWED_GATEWAY_HOSTS", "a.example, https://b.example:8443")
    assert Configuration(host="http://a.example:1").host and Configuration(host="https://b.example:8443").host
    with pytest.raises(ValueError):
        Configuration(host="https://b.example")
    for host in ("file://a.example/etc/passwd", "http://user:pass@a.example", "ftp://a.example"):  # a listed name: http(s) only
        with pytest.raises(ValueError, match="OPERAD_ALLOWED_GATEWAY_HOSTS"):
            Configuration(host=host)


# -- truncation (status incomplete / finish_reason length) ----------------------------------------
INCOMPLETE = {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}
CUT_CALL = {"type": "function_call", "call_id": "c", "name": "f", "arguments": '{"a": "unterminat'}


@pytest.mark.parametrize("output", [[], [message('{"answer": "par')], [CUT_CALL]], ids=["empty", "partial", "tool"])
@respx.mock(base_url=URL)
async def test_truncated_response_is_flagged_charged_and_never_parsed(respx_mock, output):
    respx_mock.post("/v1/responses").respond(200, json=responses_payload(output) | INCOMPLETE)
    async with run_context(max_cost_microusd=100) as ctx:
        out = await GatewaysAI(URL).generate(LLMRequest(model="gpt-6-luna", messages=[{"role": "user", "content": "u"}]))
    assert out.truncated and out.tool_calls == [] and ctx.budget.spent_microusd == 7
    tc = {"id": "c", "type": "function", "function": {"name": "f", "arguments": '{"a": '}}
    chat = {"choices": [{"message": {"content": None, "tool_calls": [tc]}, "finish_reason": "length"}]}
    respx_mock.post("/v1/chat/completions").respond(200, json=chat)
    out = await GatewaysAI(URL, api="chat").generate(LLMRequest(model="nano", messages=[{"role": "user", "content": "u"}]))
    assert out.truncated and out.tool_calls == []


class Ask(BaseModel):
    q: str


@respx.mock(base_url=URL)
async def test_agent_retries_truncation_once_at_double_cap(respx_mock, tmp_path):
    from operad.core import Agent, Configuration
    from operad.utils.errors import OutputTruncated

    cut = responses_payload([message('{"name": "x')]) | INCOMPLETE
    ok = responses_payload([message('{"name": "x", "score": 1.0}')])
    route = respx_mock.post("/v1/responses")
    route.side_effect = [httpx.Response(200, json=cut), httpx.Response(200, json=ok)]
    agent = Agent(input=Ask, output=Inner, config=Configuration(max_output_tokens=100))
    agent.__dict__["_client"] = GatewaysAI(URL)
    path = tmp_path / "c.jsonl"
    with cassette_context(path, "record_missing"):
        out = await agent.invoke(Ask(q="?"))
    assert out.response == Inner(name="x", score=1.0) and out.cost_microusd == 14  # the truncated call is charged
    assert [body_of(route, i)["max_output_tokens"] for i in (0, 1)] == [100, 200]
    assert len(path.read_text().splitlines()) == 2  # both effects recorded under distinct keys
    with cassette_context(path, "replay"):
        assert (await agent.invoke(Ask(q="?"))).response == out.response and route.call_count == 2
    route.side_effect = [httpx.Response(200, json=cut), httpx.Response(200, json=cut)]
    with pytest.raises(OutputTruncated, match=r"Inner output truncated at max_output_tokens=200 \(output_tokens=12\)"):
        await agent.invoke(Ask(q="!"))


@respx.mock(base_url=URL)
async def test_agent_repair_turn_is_a_charged_recorded_effect(respx_mock, tmp_path):
    from operad.core import Agent

    bad = responses_payload([message('{"name": "x", "sco')])  # cut short, unflagged: not `OutputTruncated`
    ok = responses_payload([message('{"name": "x", "score": 1.0}')])
    route = respx_mock.post("/v1/responses")
    route.side_effect = [httpx.Response(200, json=bad), httpx.Response(200, json=ok)]
    agent = Agent(input=Ask, output=Inner)
    agent.__dict__["_client"] = GatewaysAI(URL)
    path = tmp_path / "c.jsonl"
    with cassette_context(path, "record_missing"):
        out = await agent.invoke(Ask(q="?"))
    assert out.response == Inner(name="x", score=1.0) and out.cost_microusd == 14  # the bad reply is charged
    assert body_of(route, 1)["input"][:2] == body_of(route, 0)["input"]  # + the reply and the repair turn
    assert len(path.read_text().splitlines()) == 2  # distinct keys
    with cassette_context(path, "replay"):
        assert (await agent.invoke(Ask(q="?"))).response == out.response and route.call_count == 2


# -- images (ImagePart) + per-request tenant ---------------------------------------------------------
B64 = "iVBORw0KGgo" * 4096  # ~45 KB: must never reach key material or the cassette


class See(BaseModel):
    note: str
    photo: ImagePart
    more: list[ImagePart] = []


@respx.mock(base_url=URL)
async def test_image_inputs_wire_forms_hashed_keys_and_cassette_parity(respx_mock, tmp_path):
    from operad.core import Agent
    from operad.utils.errors import BuildError, CassetteMiss
    from operad.utils.hashing import blob_ref

    with pytest.raises(ValueError, match="exactly one"):
        ImagePart(url="https://x.test/a.png", data_base64=B64)
    with pytest.raises(BuildError, match="input-only"):
        Agent(input=Ask, output=See).build()
    route = respx_mock.post("/v1/responses").respond(200, json=responses_payload([message('{"name":"red","score":1}')]))
    agent = Agent(input=See, output=Inner)
    agent.__dict__["_client"] = GatewaysAI(URL)
    x = See(note="n", photo=ImagePart(data_base64=B64), more=[ImagePart(url="https://x.test/a.png", detail="low")])
    content = agent.build().request(x).messages[1]["content"]
    text = content[0]["text"]  # sorted fields: `more` renders (and numbers) before `photo`
    assert '"more":["<image 1>"]' in text and '"photo":"<image 2>"' in text and B64 not in text
    assert content[1:] == [{"type": "image", "url": "https://x.test/a.png", "detail": "low"},
                           {"type": "image", "url": f"data:image/png;base64,{B64}", "detail": "auto"}]  # fmt: skip
    assert B64 not in json.dumps(gateways._input_material(agent.request(x).messages))
    chat = gateways._chat_body(agent.request(x), "m")["messages"][1]["content"]
    assert chat[0] == {"type": "text", "text": text} and chat[1] == {"type": "image_url", "image_url": {"url": "https://x.test/a.png", "detail": "low"}}
    path = tmp_path / "c.jsonl"
    with cassette_context(path, "record_missing"):
        out = await agent.invoke(x)
    assert body_of(route)["input"][1]["content"] == [{"type": "input_text", "text": text},
        {"type": "input_image", "image_url": "https://x.test/a.png", "detail": "low"},
        {"type": "input_image", "image_url": f"data:image/png;base64,{B64}", "detail": "auto"}]  # fmt: skip
    assert B64[:64] not in path.read_text() and path.stat().st_size < 2000
    ref = blob_ref(x.photo.src)  # one scheme: trace dumps hold the effect key's image ref
    assert out.trace.frames[0].input_dump["photo"]["data_base64"] == ref and B64 not in out.trace.model_dump_json()
    assert gateways._input_material(agent.request(x).messages)[0]["content"][2]["url"] == ref
    assert x.model_dump()["photo"]["data_base64"] == B64  # only trace dumps redact
    with cassette_context(path, "replay"):
        assert (await agent.invoke(x)).response == out.response and route.call_count == 1
        with pytest.raises(CassetteMiss):  # another image is another key
            await agent.invoke(x.model_copy(update={"photo": ImagePart(data_base64=B64 + "AAAA")}))


async def test_image_shapes_are_checked_by_type_and_redacted_dumps_fail_loudly():
    from pydantic import ValidationError, create_model

    from collections.abc import Sequence

    from operad.core import Agent, Module
    from operad.core.render import user_parts
    from operad.utils.errors import BuildError
    from operad.utils.hashing import REDACT, blob_ref

    class Pic(ImagePart):
        pass

    class Holder(BaseModel):
        img: Pic

    for t in (dict[str, ImagePart], tuple[ImagePart, ...], list[ImagePart | str], ImagePart | str, Holder, list[list[Pic]]):
        with pytest.raises(BuildError, match="top-level"):
            Agent(input=create_model("In", f=(t, ...)), output=Inner).build()
    for t in (Pic, ImagePart | None, list[Pic], list[ImagePart] | None, Sequence[ImagePart], Sequence[Pic] | None):
        Agent(input=create_model("In", f=(t, ...)), output=Inner).build()
    In = create_model("In", a=(Sequence[ImagePart], ...), b=(list[ImagePart] | None, None))
    text, images, _ = user_parts(Agent(input=In, output=Inner), In(a=(ImagePart(data_base64=B64),)))
    assert text == '<input>\n{"a":["<image 1>"],"b":null}\n</input>' and images == [ImagePart(data_base64=B64)]
    wrapped = "\n".join(B64[i : i + 76] for i in range(0, len(B64), 76))  # MIME-style line-wrapped base64
    assert ImagePart(data_base64=f" {wrapped}\n").data_base64 == B64
    assert ImagePart(url=f"data:image/png;base64,{wrapped}").url == f"data:image/png;base64,{B64}"
    for bad in ("data:image/png;base64,%%%", "data:image/png,iVBORw0KGgo=", f"data:;base64,{B64}", "data:"):
        with pytest.raises(ValidationError, match="malformed data: URL"):
            ImagePart(url=bad)
    with pytest.raises(BuildError, match="input-only"):  # by type: a subclass named anything, nested in a model
        Agent(input=Ask, output=create_model("O", h=(Holder, ...))).build()

    inline, by_url = ImagePart(data_base64=B64), ImagePart(url=f"data:image/png;base64,{B64}")
    ref = blob_ref(inline.src)  # trace dumps and effect keys hash the same `src`
    assert inline.model_dump(context=REDACT)["data_base64"] == by_url.model_dump(context=REDACT)["url"] == ref
    for bad in (inline.model_dump(context=REDACT), by_url.model_dump(context=REDACT), {"data_base64": "not base64!"}):
        with pytest.raises(ValidationError, match="not image data"):
            ImagePart.model_validate(bad)

    class Echo(Module):  # a non-LLM node may output images: its output_dump is redacted too
        input = output = Holder

        async def forward(self, x):
            return x

    out = await Echo().invoke(Holder(img=Pic(data_base64=B64)))
    assert out.trace.frames[0].output_dump["img"]["data_base64"] == ref and B64 not in out.trace.model_dump_json()


@respx.mock(base_url=URL)
async def test_tenant_headers_follow_the_active_run(respx_mock):
    route = respx_mock.post("/v1/responses").respond(200, json=responses_payload([message("ok")]))
    client = GatewaysAI(URL, tenant="env-t")
    req = LLMRequest(model="gpt-6-luna", messages=[{"role": "user", "content": "u"}], operation="op")
    async with run_context(tenant="t-a"):
        await client.generate(req)
        async with run_context():  # a nested run keeps the tenant
            await client.generate(req)
    await client.generate(req)
    seen = [(c.request.headers["x-uthereal-tenant"], c.request.headers["x-uth-attribution"]) for c in route.calls]
    assert seen == [("t-a", "tenant=t-a;operation=op")] * 2 + [("env-t", "tenant=env-t;operation=op")]
    for forged in ("t-a;operation=x", "t a", "t=a", "t\x01"):  # could forge `x-uth-attribution` fields
        with pytest.raises(ValueError, match="invalid tenant"):
            async with run_context(tenant=forged):
                pass


def test_prompt_hash_is_memoized_per_tool_schema_objects(monkeypatch):
    calls = []
    monkeypatch.setattr(gateways, "sha256_hex", lambda x: calls.append(x) or str(len(calls)))
    monkeypatch.setattr(gateways, "_PROMPT_HASH", {})
    tool = {"name": "t", "parameters": {"type": "object", "properties": {}}}
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    req = LLMRequest(model="m", messages=msgs).model_copy(update={"tools": [tool]})  # as `Agent` attaches them
    again = req.model_copy(update={"tools": [tool], "messages": [*msgs, {"role": "user", "content": "next round"}]})
    assert gateways._prompt_hash(req) == gateways._prompt_hash(again) == "1" and len(calls) == 1
    other = req.model_copy(update={"tools": [{**tool, "description": "changed"}]})
    assert gateways._prompt_hash(other) == "2"


TRACE = {"caller_scope": "scope-1", "caller": "cortex", "traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01",
         "tracestate": "uth=1"}
OUTBOUND = ("x-uthereal-caller-scope", "x-uthereal-caller", "traceparent", "tracestate")


@respx.mock(base_url=URL)
async def test_outbound_headers_follow_the_run_but_never_the_cassette_key(respx_mock, tmp_path):
    route = respx_mock.post("/v1/responses").respond(200, json=responses_payload([message("ok")]))
    client, path = GatewaysAI(URL), tmp_path / "c.jsonl"
    req = LLMRequest(model="gpt-6-luna", messages=[{"role": "user", "content": "u"}])
    with cassette_context(path, "record"):
        async with run_context(**TRACE):
            await client.generate(req)
    async with run_context():
        await client.generate(req)
    sent = [[c.request.headers.get(h) for h in OUTBOUND] for c in route.calls]
    assert sent == [list(TRACE.values()), [None] * 4]
    with cassette_context(path, "replay"):
        async with run_context():  # recorded with trace headers, replayed without: same key
            assert (await client.generate(req)).text == "ok"
    assert "traceparent" not in path.read_text() and route.call_count == 2
