"""`WorkflowClient` against the service-only app (offline, ASGI) and `WorkflowTrace.export_otlp`."""

from __future__ import annotations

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


async def test_export_otlp_posts_to_the_configured_collector_and_never_raises(monkeypatch):
    for k in ("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "OTEL_EXPORTER_OTLP_ENDPOINT"):
        monkeypatch.delenv(k, raising=False)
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
        assert [await trace.export_otlp(f"http://{h}/v1/traces") for h in ("bad", "down")] == [False, False]
