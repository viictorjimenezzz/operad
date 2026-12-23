"""`WorkflowClient` against the service-only app (offline, ASGI) and `WorkflowTrace` / `WorkflowClient.export_otlp`."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx
from operad_dashboard.app import create_app
from pydantic import BaseModel

from operad import WorkflowBundle, WorkflowClient, WorkflowTrace
from operad.core.build import Workflow
from operad.core.operators import ApprovalGate, Fn
from operad.ir.spec import allow_imports
from operad.platform import FoundryServiceError
from operad.platform import client as client_mod

allow_imports(__name__)
TP = "00-" + "a" * 32 + "-" + "b" * 16 + "-01"


class Note(BaseModel):
    text: str


def _shout(n: Note) -> Note:
    return Note(text=f"{n.text.upper()}!")


class Gated(Workflow[Note, Note]):
    def __init__(self) -> None:
        super().__init__()
        self.shout, self.gate, self.done = Fn(_shout, input=Note, output=Note), ApprovalGate(Note, prompt="Ship?"), Fn(_shout, input=Note, output=Note)

    def forward(self, x):
        return self.done(self.gate(self.shout(x)))


class Cut(httpx.AsyncByteStream):
    """A body that drops after `data`: a mid-stream disconnect."""

    def __init__(self, data: bytes) -> None:
        self.data = data

    async def __aiter__(self):
        yield self.data
        raise httpx.ReadError("dropped")


class Dropping(httpx.AsyncBaseTransport):
    """The app over ASGI; its first event stream drops inside its second frame. Records each `Last-Event-ID` sent."""

    def __init__(self, app) -> None:
        self.inner, self.cut, self.last_ids = httpx.ASGITransport(app=app), True, []

    async def handle_async_request(self, request):
        resp = await self.inner.handle_async_request(request)
        if not request.url.path.endswith("/events/stream"):
            return resp
        self.last_ids.append(request.headers["last-event-id"])
        if not self.cut or resp.status_code != 200:
            return resp
        self.cut, body = False, b"".join([chunk async for chunk in resp.stream])
        return httpx.Response(200, headers=resp.headers, stream=Cut(body[: body.index(b"\n\n") + 8]))


async def test_client_drives_the_service_end_to_end(tmp_path):
    drop = Dropping(create_app(tmp_path / "data", studio=False))
    c, who = WorkflowClient("http://t", transport=drop), {"tenant": "t-a", "caller_scope": "cortex"}
    assert ((await c.healthz()).status, (await c.readyz()).status) == ("ok", "ready")
    first, again = [await c.import_bundle(WorkflowBundle(spec=Gated().to_spec()), idempotency_key="k") for _ in range(2)]
    assert first == again and [w.digest for w in await c.list_workflows(tenant="t-a")] == [first.digest]

    paused = await c.invoke(first.digest, {"text": "go"}, traceparent=TP, **who)
    assert (paused.status, paused.checkpoint.node_path, paused.checkpoint.payload) == ("paused", "gate", {"text": "GO!"})
    before = [f async for f in c.stream_events(paused.run_id, **who)]  # dropped once, re-opened from seq 1
    assert drop.last_ids == ["0", "1"] and [s for s, _, _ in before] == list(range(1, len(before) + 1)) and before[-1][1] == "run_paused"
    done = await c.resume(paused.run_id, approved=True, traceparent=TP, **who)
    assert (done.run_id, done.status, done.output) == (paused.run_id, "ok", {"text": "GO!!"})
    after = [f async for f in c.stream_events(paused.run_id, after=before[-1][0], **who)]
    assert after[0][1] == "run_resumed" and after[-1][1] == "run_end"
    assert [s for s, _, _ in before + after] == list(range(1, len(before + after) + 1))
    assert [f async for f in c.stream_events(paused.run_id, after=after[-1][0], **who)] == []  # 204: nothing after it
    spans = (await c.get_otel(paused.run_id, **who))["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert spans and {s["traceId"] for s in spans} == {"a" * 32}  # joins the caller's trace
    with pytest.raises(FoundryServiceError) as e:
        await c.get_run(paused.run_id, tenant="t-b", caller_scope="cortex")
    assert (e.value.status, e.value.code, e.value.message) == (404, "not_found", f"unknown run {paused.run_id}")


async def test_bodyless_errors_bearer_token_and_no_reconnect():
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.headers.get("authorization"))
        if request.url.path == "/healthz":
            return httpx.Response(502, text="bad gateway")
        return httpx.Response(200, stream=Cut(b"id: 1\nevent: node_start\ndata: {}\n\n: keepalive\n\nid: 2\nev"))

    c = WorkflowClient("http://t/", token="tok", transport=httpx.MockTransport(handler))
    with pytest.raises(FoundryServiceError) as e:
        await c.healthz()
    assert (e.value.status, e.value.code, e.value.message, e.value.details) == (502, "upstream_unavailable", "bad gateway", None)
    assert [f async for f in c.stream_events("r", reconnect=False)] == [(1, "node_start", {})] and sent == ["Bearer tok"] * 2


async def test_stream_reconnects_back_off_and_give_up_and_drops_before_headers_raise(monkeypatch):
    plan, delays, timeouts = [b"id: 1\nevent: node_start\ndata: {}\n\n", b"id: 2\nevent: node_end\ndata: {}\n\n", *[b""] * 5], [], []

    async def sleep(s: float) -> None:
        delays.append(s)

    def handler(request: httpx.Request) -> httpx.Response:
        timeouts.append(request.extensions["timeout"])
        if request.url.path == "/workflows/v1/runs/early/events/stream":
            raise httpx.RemoteProtocolError("accepted, then dropped")
        return httpx.Response(200, content=plan.pop(0))

    monkeypatch.setattr(client_mod.asyncio, "sleep", sleep)
    async with WorkflowClient("http://t", transport=httpx.MockTransport(handler)) as c:
        got = []
        with pytest.raises(FoundryServiceError) as e:
            async for f in c.stream_events("r"):
                got.append(f[0])
        assert got == [1, 2] and (e.value.status, e.value.code) == (0, "upstream_unavailable") and not plan
        assert delays == [0.5, 0.5, 1.0, 2.0, 4.0, 8.0]  # reset by each event, doubled while none arrives
        with pytest.raises(httpx.RemoteProtocolError):
            [f async for f in c.stream_events("early")]
        assert len(timeouts) == 8 and timeouts[0] == {"connect": 10.0, "read": 30.0, "write": 30.0, "pool": 30.0}
    assert c._own.is_closed


async def test_who_keywords_are_validated_and_error_codes_mapped():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.extensions["timeout"] == {"connect": 10.0, "read": 300.0, "write": 300.0, "pool": 30.0}
        if request.url.path.endswith("/limited"):
            return httpx.Response(429, text="slow down")
        return httpx.Response(403, json={"code": "forbidden_scope", "message": "no", "details": {"scope": "x"}})

    c = WorkflowClient("http://t", transport=httpx.MockTransport(handler))
    with pytest.raises(TypeError, match="tennant"):
        await c.list_workflows(tennant="acme")
    with pytest.raises(ValueError, match="caller"):
        await c.list_workflows(caller="a\r\nX-Evil: 1")
    with pytest.raises(ValueError, match="tenant"):
        await c.list_workflows(tenant="a;b")
    with pytest.raises(FoundryServiceError) as e:
        await c.get_run("limited")
    assert (e.value.status, e.value.code) == (429, "upstream_unavailable")
    with pytest.raises(FoundryServiceError) as e:
        await c.list_workflows()
    assert (e.value.code, e.value.message, e.value.details) == ("forbidden_scope", "no", {"scope": "x"})
    await c.aclose()


async def test_export_otlp_posts_to_the_configured_collector_and_never_raises(monkeypatch):
    for k in ("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_TRACES_HEADERS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "x-key=env, x-tok=a%3Db")
    trace = WorkflowTrace(run_id="r", traceparent=TP)
    assert await trace.export_otlp() is False  # none configured
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://otel:4318/")
    with respx.mock:
        ok = respx.post("http://otel:4318/v1/traces").respond(200)
        respx.post("http://bad/v1/traces").respond(500)
        respx.post("http://down/v1/traces").mock(side_effect=httpx.ConnectError("down"))
        assert await trace.export_otlp(headers={"x-key": "v"}) is True
        req = ok.calls[0].request
        assert json.loads(req.content) == trace.to_otlp() and req.headers["x-key"] == "v" and "authorization" not in req.headers
        assert req.headers["x-tok"] == "a=b"  # the env headers, URL-decoded, under explicit `headers`
        assert [await trace.export_otlp(f"http://{h}/v1/traces") for h in ("bad", "down")] == [False, False]



async def test_client_export_otlp_forwards_a_run_s_otel_and_never_raises(tmp_path, monkeypatch):
    for k in ("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "OTEL_EXPORTER_OTLP_ENDPOINT"):
        monkeypatch.delenv(k, raising=False)
    c, who = WorkflowClient("http://t", transport=httpx.ASGITransport(create_app(tmp_path / "data", studio=False))), {"tenant": "t-a"}
    run = await c.invoke((await c.import_bundle(WorkflowBundle(spec=Gated().to_spec()))).digest, {"text": "go"}, **who)
    url = "http://otel:4318/v1/traces"
    with respx.mock:
        col = respx.post(url).respond(200)
        assert await c.export_otlp(run.run_id, url, **who) is True
        assert json.loads(col.calls[0].request.content) == await c.get_otel(run.run_id, **who)
        assert [await c.export_otlp(r, e, **who) for r, e in ((run.run_id, None), ("nope", url))] == [False, False]  # no endpoint; 404
        assert col.call_count == 1


async def test_client_erasures_round_trip(tmp_path):
    c = WorkflowClient("http://t", transport=httpx.ASGITransport(create_app(tmp_path / "data", studio=False)))
    await c.import_bundle(WorkflowBundle(spec=Gated().to_spec()), tenant="t-a")
    done = await c.create_erasure(tenant="t-a", idempotency_key="k")
    assert (done.status, done.deleted_runs, done.deleted_workflows) == ("completed", 0, 1)
    assert await c.create_erasure(tenant="t-a", idempotency_key="k") == done == await c.get_erasure(done.erasure_id, tenant="t-a")
    with pytest.raises(FoundryServiceError) as e:
        await c.get_erasure(done.erasure_id, tenant="t-b")
    assert (e.value.status, e.value.code) == (404, "not_found")
    await c.aclose()


async def test_an_evicted_pooled_client_is_closed_later(monkeypatch):
    from operad.platform import _http

    later = []
    monkeypatch.setattr(_http, "_POOLS_MAX", 1)
    monkeypatch.setattr(asyncio.get_running_loop(), "call_later", lambda delay, fn: later.append((delay, fn)))
    first = _http.pooled("otlp", "http://a")
    _http.pooled("otlp", "http://b")
    assert [d for d, _ in later] == [300.0] and not first.is_closed
    await later[0][1]()
    assert first.is_closed
    await _http.aclose_all()
