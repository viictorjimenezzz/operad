"""KnowledgeClient wire shapes, 503 cold-start retry with slot release, harness flow, cassette reuse (respx)."""

from __future__ import annotations

import asyncio
import json

import pytest
import respx

from operad.platform import knowledge
from operad.platform.knowledge import KnowledgeClient
from operad.runtime import SLOTS
from operad.utils.cassette import cassette_context
from operad.utils.errors import KnowledgeError

URL = "http://kn.test"
REF = {"model": "m.GeneralStatement", "identity": {"id_datasource": "ds-1", "id": "knowledge-v1-abc"}}
RELEASE = {"revision": "rev1", "source_snapshot_sha256": "snap1"}
HEAD = {
    "number": 1,
    "release": RELEASE,
    "scope": {"publication": {"database_id": "uuid-1", "publication_id": "pub-1", "release": RELEASE}},
}
OBJ = {
    "reference": REF,
    "record_kind": "element",
    "content": "12.2 Termination for Convenience.",
    "serialized": {
        "section_path": "ds-1.0.3",
        "metadata": {"doc_start_char": 7},
        "source_context": {
            "renditions": ["12.2 Termination for Convenience. 12.3 Termination for Cause."],
            "context": [{"relation": "ancestor_header", "content": "Distributor Agreement"}],
        },
    },
}
HITS = {**RELEASE, "objects": [OBJ], "truncated": False, "warnings": []}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_HARNESS_URL", URL)
    return KnowledgeClient(URL, token="tok-secret")


def body_of(route: respx.Route, i: int = -1) -> dict:
    return json.loads(route.calls[i].request.content)


@respx.mock(base_url=URL)
async def test_head_pin_and_headers(respx_mock, client):
    route = respx_mock.get("/knowledge/databases/legalbench-rag/head").respond(200, json=HEAD)
    pin = await client.head("legalbench-rag")
    assert pin.model_dump() == {
        "database_id": "legalbench-rag",
        "publication_id": "pub-1",
        "revision": "rev1",
        "source_snapshot_sha256": "snap1",
    }
    headers = route.calls[0].request.headers
    assert headers["authorization"] == "Bearer tok-secret" and headers["x-uthereal-tenant"] == knowledge.DEFAULT_TENANT


@respx.mock(base_url=URL)
async def test_search_body_and_parse(respx_mock, client):
    route = respx_mock.post("/knowledge/search").respond(200, json=HITS)
    hits = await client.search("legalbench-rag", "termination", limit=3, publication_id="pub-1", per_source=1)
    assert body_of(route) == {
        "database_id": "legalbench-rag",
        "publication_id": "pub-1",
        "query": "termination",
        "mode": "hybrid",
        "limit": 3,
        "per_source": 1,
    }
    (obj,) = hits.objects
    assert (hits.revision, hits.source_snapshot_sha256) == ("rev1", "snap1")
    assert (obj.reference, obj.title, obj.section_path) == (REF, "Distributor Agreement", "ds-1.0.3")
    assert obj.content.startswith("12.2") and obj.context.endswith("Cause.") and obj.metadata == {"doc_start_char": 7}


@respx.mock(base_url=URL)
async def test_503_retry_releases_slot_before_sleep(respx_mock, client, monkeypatch):
    route = respx_mock.post("/knowledge/read-objects").mock(
        side_effect=[respx.MockResponse(503), respx.MockResponse(503), respx.MockResponse(200, json=HITS)]
    )
    slept: list[tuple[float, int]] = []

    async def fake_sleep(delay: float) -> None:
        slept.append((delay, SLOTS.acquire("knowledge", URL, "knowledge")._value))

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    hits = await client.read_objects("legalbench-rag", [REF], publication_id="pub-1")
    assert route.call_count == 3 and hits.objects[0].reference == REF
    assert slept == [(2.0, 4), (5.0, 4)]  # every slot free while backing off
    assert body_of(route) == {"database_id": "legalbench-rag", "publication_id": "pub-1", "references": [REF]}


@respx.mock(base_url=URL)
async def test_non_503_errors_raise_without_retry(respx_mock, client):
    route = respx_mock.post("/knowledge/read-source").respond(502, json={"detail": "upstream"})
    with pytest.raises(KnowledgeError) as err:
        await client.read_source("legalbench-rag", {"id_database": "d", "id_datasource": "s"})
    assert err.value.status == 502 and route.call_count == 1


@respx.mock(base_url=URL)
async def test_tabular_query(respx_mock, client):
    cols = [{"name": "company", "data_type": "VARCHAR"}, {"name": "fiscal_year", "data_type": "INTEGER"}]
    payload = {
        "sql": "SELECT ...",
        "columns": cols,
        "rows": [["Acme", 2019]],
        "truncated": False,
        "snapshot_sha256": "t",
    }
    route = respx_mock.post("/knowledge/tabular/query").respond(200, json=payload)
    res = await client.tabular_query("t2-ragbench", "SELECT ...", parameters=(2019,), max_rows=5)
    assert body_of(route) == {"database_id": "t2-ragbench", "sql": "SELECT ...", "parameters": [2019], "max_rows": 5}
    assert res.columns == ["company", "fiscal_year"] and res.rows == [["Acme", 2019]]


@respx.mock(base_url=URL)
async def test_ask_harness_flow(respx_mock, client, monkeypatch):
    monkeypatch.setattr(knowledge, "POLL_S", 0)
    resolution = {"marker": "C1", "status": "resolved", "binding": {"handle": "h", **RELEASE, "reference": REF}}
    sessions = respx_mock.post("/harness/sessions").respond(201, json={"session_id": "sess-1"})
    runs = respx_mock.post("/harness/runs").respond(202, json={"status": "queued"})
    respx_mock.get(url__regex=r"/harness/runs/\w+$").mock(
        side_effect=[
            respx.MockResponse(200, json={"status": "running"}),
            respx.MockResponse(200, json={"status": "completed"}),
        ]
    )
    respx_mock.get(url__regex=r"/harness/runs/\w+/result$").respond(
        200, json={"text": "Yes, 90 days [C1].", "citations": {"resolutions": [resolution]}}
    )
    ans = await client.ask("legalbench-rag", "Can it terminate?", publication_id="pub-1")
    assert ans.text == "Yes, 90 days [C1]." and ans.resolutions == [resolution]
    assert body_of(sessions) == {
        "database_id": "legalbench-rag",
        "tier": "quick",
        "publication": {"database_id": "legalbench-rag", "publication_id": "pub-1"},
    }
    assert body_of(runs) | {"run_id": ans.run_id} == {
        "run_id": ans.run_id,
        "session_id": "sess-1",
        "text": "Can it terminate?",
        "grounded": True,
    }


@respx.mock(base_url=URL)
async def test_cassette_reuses_pinned_response_and_never_stores_token(respx_mock, client, tmp_path):
    route = respx_mock.post("/knowledge/search").respond(200, json=HITS)
    path = tmp_path / "k.jsonl"
    with cassette_context(path):
        for _ in range(2):
            await client.search("legalbench-rag", "termination", publication_id="pub-1")
    assert route.call_count == 1 and "tok-secret" not in path.read_text()
