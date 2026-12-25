"""Foundry Predict / Solve / Office platform nodes aligned with Foundry Vision PR #11878 (respx-mocked)."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from operad.ir.spec import from_spec
from operad.platform import OfficeNode, PredictNode, SolveNode
from operad.platform import foundry as foundry_mod
from operad.platform.sidecar import ArtifactSidecar, Pin
from operad.runtime.context import run_context
from operad.utils.cassette import cassette_context
from operad.utils.errors import CassetteMiss, GatewayError

URL = "http://foundry.test"
PIN = Pin(database_id="db", publication_id="pub-1", revision="rev1", source_snapshot_sha256="snap1")
TABLE = (PIN, "SELECT a FROM t", [[1], [2]], ["a"], "tab-snap")
REF = ArtifactSidecar().add_table(*TABLE)
COST = {"x-uth-cost-microusd": "250"}
TRACE = {"caller": "cortex", "traceparent": "00-" + "a" * 32 + "-" + "b" * 16 + "-01"}


@pytest.fixture
def fx(monkeypatch):
    monkeypatch.setenv("FOUNDRY_URL", URL)
    monkeypatch.setattr(foundry_mod, "POLL_INTERVAL_S", 0.0)
    with respx.mock(base_url=URL, assert_all_called=False) as mock:
        yield mock


async def test_predict_closed_schema_workspace_header_and_json_cost(fx):
    route = fx.post("/predict/endpoints/ep-1/predict").respond(
        200,
        json={"endpoint_id": "ep-1", "version": 3, "predictions": [{"headline": 0.7}], "spent_microusd": 250},
    )
    async with run_context(max_cost_microusd=10_000, tenant="Acme.Corp", **TRACE) as ctx:
        out = await PredictNode("ep-1").invoke({"inputs": [{"deal_id": "D-42"}], "tier": "fast", "explain": True})
    body, sent = json.loads(route.calls[0].request.content), route.calls[0].request.headers
    assert body == {"inputs": [{"deal_id": "D-42"}], "explain": True, "tier": "fast"}
    assert out.response.predictions == [{"headline": 0.7}] and out.response.version == 3
    assert out.response.cost_microusd == out.cost_microusd == ctx.budget.spent_microusd == 250
    assert ctx.trace.frames[0].node_kind == "platform" and ctx.trace.frames[0].cost_microusd == 250
    assert (sent["x-uthereal-tenant"], sent["x-uthereal-caller"], sent["traceparent"]) == ("Acme.Corp", "cortex", TRACE["traceparent"])
    assert sent["x-uthereal-workspace"] == "account"
    assert sent["x-uth-attribution"] == "tenant=acme_corp;operation=predict"
    assert sent["idempotency-key"] == ctx.trace.frames[0].effect_keys[0]


async def test_solve_unmetered_202_poll_and_cassette_replay(fx, tmp_path):
    post_route = fx.post("/solve/snapshots/snap-9/runs").respond(
        202, json={"run_id": "job-9", "state": "running"}
    )
    poll_route = fx.get("/solve/jobs/job-9")
    poll_route.side_effect = [
        httpx.Response(200, json={"run_id": "job-9", "state": "running"}),
        httpx.Response(200, json={"run_id": "job-9", "state": "succeeded",
                                  "result": {"status": "optimal", "objective": 42.0, "solution": {"x": 1}}}),
    ]
    node, x, path = SolveNode("snap-9"), {"inputs": {"demand": [3, 4]}, "async_run": True}, tmp_path / "c.jsonl"
    with cassette_context(path, "record"):
        async with run_context(tenant="acme", max_cost_microusd=100, **TRACE) as ctx:
            live = await node.invoke(x)
    with cassette_context(path, "replay"):
        async with run_context(tenant="acme", max_cost_microusd=1) as ctx2:
            again = await node.invoke(x)
        async with run_context(tenant="other"):
            with pytest.raises(CassetteMiss):
                await node.invoke(x)
    assert post_route.call_count == 1 and poll_route.call_count == 2
    assert json.loads(post_route.calls[0].request.content) == {"inputs": {"demand": [3, 4]}, "async_run": True}
    assert again.response == live.response and live.response.status == "optimal" and live.response.objective == 42.0
    assert live.cost_microusd == ctx.budget.spent_microusd == ctx2.budget.spent_microusd == 0
    assert "traceparent" not in path.read_text() and "Bearer" not in path.read_text()


async def test_office_strict_wire_handles_and_202_deliverable_poll(fx):
    post_route = fx.post("/office/v1/deliverables").respond(
        202, json={"build_id": "b1", "state": "queued"}
    )
    poll_route = fx.get("/office/v1/deliverables/b1")
    poll_route.side_effect = [
        httpx.Response(200, json={"build_id": "b1", "state": "running"}),
        httpx.Response(200, json={"build_id": "b1", "state": "succeeded", "doc_id": "doc-1",
                                  "provenance": {"cited": 1}, "spent_microusd": 180}),
    ]
    req = {"title": "Memo", "kind": "word", "brief": "Notice is 30 days [C2]."}
    async with run_context(max_cost_microusd=100_000) as ctx:
        c1, c2 = (ctx.sidecar.bind(PIN, {"id": i}, text=f"clause {i}") for i in (1, 2))
        t1 = ctx.sidecar.add_table(*TABLE)
        f1 = ctx.sidecar.add_file("file-1", "ver-1", "deadbeef", bucket_id="bkt-1")
        out = await OfficeNode().invoke({**req, "tables": [t1.alias], "files": [f1.alias]})
        fx.post("/office/v1/deliverables").respond(200, json={"build_id": "b2", "state": "succeeded", "spent_microusd": 50})
        await OfficeNode().invoke({**req, "evidence": ["C1", c1.handle]})
        for bad in ({"evidence": ["C1", "C7"]}, {"brief": "see [C9]"}):
            with pytest.raises(ValueError, match="unknown citations"):
                await OfficeNode().invoke({**req, **bad})
        with pytest.raises(ValueError, match="unknown table"):
            await OfficeNode().invoke({**req, "tables": ["T9"]})
        with pytest.raises(ValueError, match="differs"):
            await OfficeNode().invoke({**req, "tables": [{**REF.model_dump(), "rows": [[9]]}]})
    wire = json.loads(post_route.calls[0].request.content)
    assert wire["kind"] == "word" and wire["brief"] == "Notice is 30 days [C2]."
    assert wire["evidence"] == [c2.to_wire()] and "text" not in wire["evidence"][0] and "alias" not in wire["evidence"][0]
    assert wire["tables"] == [t1.to_wire(), f1.to_wire()]
    assert wire["tables"][0]["kind"] == "knowledge_table" and wire["tables"][0]["keyset_columns"] == ["a"]
    assert wire["tables"][1] == {"kind": "storage_file", "bucket_id": "bkt-1", "file_id": "file-1", "version_id": "ver-1", "sha256": "deadbeef"}
    assert out.response.build_id == "b1" and out.response.doc_id == "doc-1" and out.cost_microusd == 180 and poll_route.call_count == 2


async def test_fail_soft_and_per_service_url_env(fx, monkeypatch):
    fx.post("/predict/endpoints/ep-1/predict").respond(500, text="boom")
    async with run_context() as ctx:
        out = await PredictNode("ep-1", fail_soft=True).invoke({"inputs": []})
        with pytest.raises(GatewayError, match="gateways_ai 500"):
            await PredictNode("ep-1").invoke({"inputs": []})
    assert out.response.predictions == [] and out.response.error == "external_service: GatewayError: gateways_ai 500: boom"
    assert ctx.trace.frames[0].status == "error" and ctx.trace.frames[0].error == out.response.error
    fx.post("/predict/endpoints/ep-1/predict").respond(422, text="bad features")
    with pytest.raises(GatewayError, match="422"):
        await PredictNode("ep-1", fail_soft=True).invoke({"inputs": []})

    monkeypatch.setenv("FOUNDRY_PREDICT_URL", "http://predict-only.test")
    with respx.mock(base_url="http://predict-only.test") as pmock:
        proute = pmock.post("/predict/endpoints/ep-2/predict").respond(200, json={"predictions": [], "spent_microusd": 1})
        await PredictNode("ep-2").invoke({"inputs": []})
        assert proute.call_count == 1


def test_spec_round_trip():
    for node, attr in ((PredictNode("ep-1", workspace="ws-1", fail_soft=True), "endpoint_id"),
                       (SolveNode("snap-9"), "snapshot_id"), (OfficeNode(fail_soft=True), "fail_soft")):
        spec = node.to_spec()
        back = from_spec(spec)
        assert type(back) is type(node) and getattr(back, attr) == getattr(node, attr) and back.fail_soft == node.fail_soft
        assert back.spec_digest == node.spec_digest and spec.nodes[0].class_path.startswith("operad.platform.foundry:")


async def test_no_retry_after_processing_and_no_foreign_token(fx, monkeypatch):
    monkeypatch.setenv("GATEWAYS_AI_TOKEN", "gateway-secret")
    monkeypatch.delenv("FOUNDRY_TOKEN", raising=False)
    route = fx.post("/solve/snapshots/snap-9/runs").respond(503, text="busy")
    with pytest.raises(GatewayError, match="503"):
        await SolveNode("snap-9").invoke({"inputs": {}})
    assert route.call_count == 1 and "gateway-secret" not in route.calls[0].request.headers["authorization"]
