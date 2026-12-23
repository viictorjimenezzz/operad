"""Foundry Predict / Solve / Office platform nodes (respx-mocked)."""

from __future__ import annotations

import json

import pytest
import respx

from operad.ir.spec import from_spec
from operad.platform import OfficeNode, PredictNode, SolveNode
from operad.platform.sidecar import ArtifactSidecar, Pin
from operad.runtime.context import run_context
from operad.utils.cassette import cassette_context
from operad.utils.errors import CassetteMiss, GatewayError

URL = "http://foundry.test"
PIN = Pin(database_id="db", publication_id="pub-1", revision="rev1", source_snapshot_sha256="snap1")
TABLE = (PIN, "SELECT a FROM t", [[1], [2]], ["a"], "tab-snap")
REF = ArtifactSidecar().add_table(*TABLE)  # each run binds the identical ref (`ctx.sidecar.add_table(*TABLE)`)
COST = {"x-uth-cost-microusd": "250"}
TRACE = {"caller": "cortex", "traceparent": "00-" + "a" * 32 + "-" + "b" * 16 + "-01"}


@pytest.fixture
def fx(monkeypatch):
    monkeypatch.setenv("FOUNDRY_URL", URL)
    with respx.mock(base_url=URL, assert_all_called=False) as mock:
        yield mock


async def test_predict_sends_table_by_reference_and_charges_header_cost(fx):
    route = fx.post("/predict/endpoints/ep-1/predict").respond(
        200, json={"predictions": [{"headline": 0.7}], "model_version": "v3"}, headers=COST
    )
    async with run_context(max_cost_microusd=10_000, tenant="acme", **TRACE) as ctx:
        ctx.sidecar.add_table(*TABLE)
        out = await PredictNode("ep-1").invoke({"inputs": [{"deal_id": "D-42"}], "table_ref": REF})
    body, sent = json.loads(route.calls[0].request.content), route.calls[0].request.headers
    assert body == {"inputs": [{"deal_id": "D-42"}], "table_ref": REF.model_dump(mode="json")}
    assert body["table_ref"]["source_mode"] == "verified_tabular" and "a\n1" not in route.calls[0].request.content.decode()
    assert out.response.predictions == [{"headline": 0.7}] and out.response.model_version == "v3"
    assert out.response.cost_microusd == out.cost_microusd == ctx.budget.spent_microusd == 250
    assert ctx.trace.frames[0].node_kind == "platform" and ctx.trace.frames[0].cost_microusd == 250
    assert (sent["x-uthereal-tenant"], sent["x-uthereal-caller"], sent["traceparent"]) == ("acme", "cortex", TRACE["traceparent"])
    assert sent["x-uth-attribution"] == "tenant=acme;operation=predict"
    assert sent["idempotency-key"] == ctx.trace.frames[0].effect_keys[0]  # a retried POST never runs twice


async def test_solve_records_then_replays_at_zero_without_network(fx, tmp_path):
    route = fx.post("/solve/snapshots/snap-9/runs").respond(
        200, json={"status": "optimal", "objective": 42.0, "solution": {"x": 1}, "run_id": "r1"}, headers=COST
    )
    node, x, path = SolveNode("snap-9"), {"payload": {"demand": [3, 4]}, "table_refs": [REF]}, tmp_path / "c.jsonl"
    with cassette_context(path, "record"):
        async with run_context(tenant="acme", **TRACE) as ctx:
            ctx.sidecar.add_table(*TABLE)
            live = await node.invoke(x)
    with cassette_context(path, "replay"):
        async with run_context(tenant="acme", max_cost_microusd=1) as ctx:  # no trace headers: same key
            ctx.sidecar.add_table(*TABLE)
            again = await node.invoke(x)
        async with run_context(tenant="other") as other:
            other.sidecar.add_table(*TABLE)
            with pytest.raises(CassetteMiss):  # tenants never share a recorded answer
                await node.invoke(x)
    assert route.call_count == 1 and json.loads(route.calls[0].request.content)["table_refs"][0]["handle"] == REF.handle
    assert again.response == live.response and live.response.status == "optimal" and live.response.objective == 42.0
    assert ctx.budget.spent_microusd == 0 and again.trace.replayed_cost_microusd == again.cost_microusd == 250
    assert "traceparent" not in path.read_text() and "Bearer" not in path.read_text()


async def test_office_resolves_cited_bindings_from_the_sidecar(fx):
    route = fx.post("/office/v1/deliverables").respond(
        200, json={"deliverable_id": "d1", "download_url": "https://x/d1.docx", "citation_count": 1}, headers=COST
    )
    memo = {"title": "Memo", "kind": "docx", "sections": [{"heading": "Terms", "body": "Notice is 30 days [C2]."}]}
    async with run_context() as ctx:
        c1, c2 = (ctx.sidecar.bind(PIN, {"id": i}, text=f"clause {i}") for i in (1, 2))
        out = await OfficeNode().invoke(memo)
        await OfficeNode().invoke({**memo, "citations": ["C1", c1.handle]})
        for bad in ({"citations": ["C1", "C7"]}, {"sections": [{"heading": "T", "body": "see [C9]"}]}):  # fail closed
            with pytest.raises(ValueError, match="unknown citations"):
                await OfficeNode().invoke({**memo, **bad})
    auto, explicit = (json.loads(c.request.content) for c in route.calls)
    assert [c["handle"] for c in auto["citations"]] == [c2.handle] and auto["citations"][0]["text"] == "clause 2"
    assert [c["handle"] for c in explicit["citations"]] == [c1.handle] and route.call_count == 2  # deduplicated
    assert out.response.deliverable_id == "d1" and out.response.citation_count == 1 and auto["table_refs"] == []


async def test_fail_soft_returns_typed_error_output(fx):
    fx.post("/predict/endpoints/ep-1/predict").respond(500, text="boom")
    async with run_context() as ctx:
        out = await PredictNode("ep-1", fail_soft=True).invoke({"inputs": []})
        with pytest.raises(GatewayError, match="gateways_ai 500"):  # off by default
            await PredictNode("ep-1").invoke({"inputs": []})
    assert out.response.predictions == [] and out.response.error == "external_service: GatewayError: gateways_ai 500: boom"
    assert ctx.trace.frames[0].status == "error" and ctx.trace.frames[0].error == out.response.error
    fx.post("/predict/endpoints/ep-1/predict").respond(422, text="bad features")
    with pytest.raises(GatewayError, match="422"):  # a client error is a defect, never soft
        await PredictNode("ep-1", fail_soft=True).invoke({"inputs": []})


def test_spec_round_trip():
    for node, attr in ((PredictNode("ep-1", fail_soft=True), "endpoint_id"), (SolveNode("snap-9"), "snapshot_id"),
                       (OfficeNode(fail_soft=True), "fail_soft")):  # fmt: skip
        spec = node.to_spec()
        back = from_spec(spec)
        assert type(back) is type(node) and getattr(back, attr) == getattr(node, attr) and back.fail_soft == node.fail_soft
        assert back.spec_digest == node.spec_digest and spec.nodes[0].class_path.startswith("operad.platform.foundry:")


async def test_table_alias_resolves_to_the_bound_ref_and_unknown_alias_fails(fx):
    route = fx.post("/solve/snapshots/snap-9/runs").respond(200, json={"status": "optimal"})
    async with run_context() as ctx:
        ref = ctx.sidecar.add_table(*TABLE)  # as KnowledgeTabular binds it
        await SolveNode("snap-9").invoke({"payload": {}, "table_refs": [ref.alias]})
        with pytest.raises(ValueError, match="unknown table"):
            await SolveNode("snap-9").invoke({"payload": {}, "table_refs": ["T9"]})
        with pytest.raises(ValueError, match="unknown table"):  # an unbound ref object (JSON input, LLM output)
            await SolveNode("snap-9").invoke({"payload": {}, "table_refs": [{**REF.model_dump(), "handle": "knowledge-table-x"}]})
        with pytest.raises(ValueError, match="differs"):  # the bound handle with forged rows
            await SolveNode("snap-9").invoke({"payload": {}, "table_refs": [{**REF.model_dump(), "rows": [[9]]}]})
    sent = json.loads(route.calls[0].request.content)["table_refs"]
    assert sent == [ref.model_dump(mode="json")] and sent[0]["snapshot_sha256"] == "tab-snap" and route.call_count == 1


async def test_no_retry_after_processing_malformed_cost_and_no_foreign_token(fx, monkeypatch):
    monkeypatch.setenv("GATEWAYS_AI_TOKEN", "gateway-secret")
    monkeypatch.delenv("FOUNDRY_TOKEN", raising=False)
    route = fx.post("/solve/snapshots/snap-9/runs").respond(503, text="busy")
    with pytest.raises(GatewayError, match="503"):
        await SolveNode("snap-9").invoke({"payload": {}})
    assert route.call_count == 1 and "gateway-secret" not in route.calls[0].request.headers["authorization"]
    fx.post("/solve/snapshots/snap-9/runs").respond(200, json={"status": "optimal"}, headers={"x-uth-cost-microusd": "1.5"})
    async with run_context() as ctx:
        out = await SolveNode("snap-9").invoke({"payload": {}})
    assert out.response.status == "optimal" and out.cost_microusd == ctx.budget.spent_microusd == 0  # as a missing cost
