"""KnowledgeClient wire shapes, 503 retry, lanes, hybrid fallback, coalescing/LRU/disk cache, harness, cassettes (respx)."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import respx

from operad.platform import gateways, knowledge
from operad.platform._http import DEFAULT_TENANT
from operad.platform.knowledge import KnowledgeClient
from operad.runtime import SLOTS, SlotRegistry, run_context
from operad.utils.cassette import cassette_context
from operad.utils.errors import CassetteMiss, KnowledgeError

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
    assert headers["authorization"] == "Bearer tok-secret" and headers["x-uthereal-tenant"] == DEFAULT_TENANT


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


def test_per_source_groups_flatten_after_objects_deduped_by_reference():
    ref2, ref3 = ({**REF, "identity": {"id_datasource": f"ds-{i}", "id": f"knowledge-v1-{i}"}} for i in (2, 3))
    hit = {"reference": ref2, "record_kind": "element", "excerpt": "14.1 Notice.", "excerpt_complete": True}
    partial = [{**hit, "reference": ref3, "excerpt_complete": False}, {**hit, "reference": ref3, "excerpt": None}]
    groups = [{"source": "ds-1", "hits": [{**hit, "reference": REF}]}, {"source": "ds-2", "hits": [*partial, hit, hit]}]
    for objects, want in (([], [REF, ref2]), ([OBJ], [REF, ref2])):
        hits = knowledge.KnowledgeHits.from_wire({**HITS, "objects": objects, "groups": groups})
        assert [o.reference for o in hits.objects] == want and hits.objects[-1].content == "14.1 Notice."
    assert hits.objects[0].content.startswith("12.2") and hits.objects[-1].record_kind == "element"  # objects win


@respx.mock(base_url=URL)
async def test_503_retry_releases_slot_before_sleep(respx_mock, client, monkeypatch):
    route = respx_mock.post("/knowledge/read-objects").mock(
        side_effect=[respx.MockResponse(503), respx.MockResponse(503), respx.MockResponse(200, json=HITS)]
    )
    slept: list[tuple[float, int]] = []

    async def fake_sleep(delay: float) -> None:
        slept.append((delay, SLOTS.acquire("knowledge", URL, "knowledge-read")._value))

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    hits = await client.read_objects("legalbench-rag", [REF], publication_id="pub-1")
    assert route.call_count == 3 and hits.objects[0].reference == REF
    assert slept == [(2.0, 16), (5.0, 16)]  # every slot free while backing off
    assert body_of(route) == {"database_id": "legalbench-rag", "publication_id": "pub-1", "references": [REF]}


@respx.mock(base_url=URL)
async def test_non_503_errors_raise_without_retry(respx_mock, client):
    route = respx_mock.post("/knowledge/read-objects").respond(502, json={"detail": "upstream"})
    with pytest.raises(KnowledgeError) as err:
        await client.read_objects("legalbench-rag", [{"id_database": "d", "id_datasource": "s"}])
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


@respx.mock(base_url=URL)
async def test_tabular_values(respx_mock, client):
    payload = {"total_rows": 9, "null_count": 1, "distinct_count": 2, "snapshot_sha256": "t",
               "items": [{"value": "open", "count": 5}, {"value": "draft", "count": 3}]}  # fmt: skip
    route = respx_mock.post("/knowledge/tabular/values").respond(200, json=payload)
    res = await client.tabular_values("enterpriserag", "ops", "status", limit=5)
    assert body_of(route) == {"database_id": "enterpriserag", "target": {"table": "ops", "column": "status"}, "limit": 5}
    assert (res.values, res.counts, res.distinct_count, res.null_count) == (["open", "draft"], [5, 3], 2, 1)


@respx.mock(base_url=URL)
async def test_slow_hybrid_falls_back_to_one_lexical_retry(respx_mock, client):
    def answer(request):
        if json.loads(request.content)["mode"] == "hybrid":
            raise httpx.ReadTimeout("slow upstream")
        return respx.MockResponse(200, json=HITS)

    route = respx_mock.post("/knowledge/search").mock(side_effect=answer)
    hits = await client.search("legalbench-rag", "termination", publication_id="pub-1")
    assert route.call_count == 2 and body_of(route)["mode"] == "lexical" and hits.fallback_mode == "lexical"
    again = await client.search("legalbench-rag", "termination", publication_id="pub-1")
    assert route.call_count == 2 and again == hits  # the cached lexical answer, still marked as a fallback
    lexical = await client.search("legalbench-rag", "termination", mode="lexical", publication_id="pub-1")
    assert route.call_count == 2 and lexical.fallback_mode is None  # cached as the lexical answer it is


@respx.mock(base_url=URL)
async def test_identical_searches_share_one_call_and_pinned_hits_are_cached(respx_mock, client):
    async def slow(request):
        await asyncio.sleep(0.01)
        return respx.MockResponse(200, json=HITS)

    route = respx_mock.post("/knowledge/search").mock(side_effect=slow)
    a, b = await asyncio.gather(*(client.search("legalbench-rag", "t", publication_id="pub-1") for _ in range(2)))
    assert route.call_count == 1 and a == b
    await client.search("legalbench-rag", "t", publication_id="pub-1")
    assert route.call_count == 1  # pinned: served by the per-client LRU
    await client.search("legalbench-rag", "t")
    await client.search("legalbench-rag", "t")
    assert route.call_count == 3  # unpinned: always on the wire



async def test_cancelled_first_caller_does_not_cancel_waiters_and_results_are_private(client):
    async def fetch():
        await asyncio.sleep(0.01)
        return {"objects": [1]}

    first = asyncio.create_task(client._shared(("k", None), "pub-1", fetch))
    await asyncio.sleep(0)
    waiter = asyncio.create_task(client._shared(("k", None), "pub-1", fetch))
    await asyncio.sleep(0)
    first.cancel()
    got = await waiter
    assert first.cancelled() and got == {"objects": [1]} and not client._inflight
    got["objects"].append(2)
    assert await client._shared(("k", None), "pub-1", fetch) == {"objects": [1]}  # LRU hit is a fresh copy

@respx.mock(base_url=URL)
async def test_held_search_lane_does_not_block_reads(respx_mock, client):
    respx_mock.post("/knowledge/read-objects").respond(200, json=HITS)
    sem = SLOTS.acquire("knowledge", URL, "knowledge")
    held = sem._value
    for _ in range(held):
        await sem.acquire()
    try:
        hits = await asyncio.wait_for(client.read_objects("legalbench-rag", [REF], publication_id="pub-1"), 1)
    finally:
        for _ in range(held):
            sem.release()
    assert hits.objects[0].reference == REF


def test_shared_client_keys_on_env_identity(monkeypatch):
    monkeypatch.setattr(knowledge, "_CLIENTS", {})
    monkeypatch.setattr(gateways, "_MEMO_MAX", 2)  # bounded: the memo starts over beyond it
    monkeypatch.setenv("UTHEREAL_TENANT", "tenant-a")
    a = knowledge.knowledge_client(URL)
    assert knowledge.knowledge_client(URL) is a
    monkeypatch.setenv("UTHEREAL_TENANT", "tenant-b")
    b = knowledge.knowledge_client(URL)
    monkeypatch.setenv("KNOWLEDGE_TOKEN", "other-token")
    c = knowledge.knowledge_client(URL)
    assert len({id(a), id(b), id(c)}) == 3 and b._tenant == "tenant-b"
    assert not any("other-token" in part for key in knowledge._CLIENTS for part in key) and len(knowledge._CLIENTS) == 1


def _pinned_client(monkeypatch, tmp_path) -> KnowledgeClient:
    monkeypatch.setenv("OPERAD_KNOWLEDGE_CACHE_DIR", str(tmp_path / "kcache"))
    return KnowledgeClient(URL, token="tok-secret")  # a fresh client = a fresh process (empty LRU)


@respx.mock(base_url=URL)
async def test_disk_cache_serves_pinned_answers_across_clients(respx_mock, monkeypatch, tmp_path):
    respx_mock.get("/knowledge/databases/legalbench-rag/head").respond(200, json=HEAD)
    route = respx_mock.post("/knowledge/search").respond(200, json=HITS)
    for _ in range(2):
        client = _pinned_client(monkeypatch, tmp_path)
        await client.head("legalbench-rag")
        hits = await client.search("legalbench-rag", "t", publication_id="pub-1")
        assert hits.objects[0].reference == REF
    assert route.call_count == 1  # the second client was answered from disk
    await _pinned_client(monkeypatch, tmp_path).search("legalbench-rag", "t", publication_id="pub-1")
    assert route.call_count == 2  # no `head` yet: the release is unknown, so the disk is not consulted
    (file,) = (tmp_path / "kcache").rglob("*.json")
    assert file.parent.name == file.name[:2] and "tok-secret" not in file.read_text()
    file.write_text("{not json")  # corrupt -> ignored and rewritten
    client = _pinned_client(monkeypatch, tmp_path)
    await client.head("legalbench-rag")
    await client.search("legalbench-rag", "t", publication_id="pub-1")
    assert route.call_count == 3 and json.loads(file.read_text())["revision"] == "rev1"


@respx.mock(base_url=URL)
async def test_disk_cache_stores_fallback_answers_only_as_lexical(respx_mock, monkeypatch, tmp_path):
    respx_mock.get("/knowledge/databases/legalbench-rag/head").respond(200, json=HEAD)

    def answer(request):
        if json.loads(request.content)["mode"] == "hybrid":
            raise httpx.ReadTimeout("slow upstream")
        return respx.MockResponse(200, json=HITS)

    route = respx_mock.post("/knowledge/search").mock(side_effect=answer)
    client = _pinned_client(monkeypatch, tmp_path)
    await client.head("legalbench-rag")
    assert (await client.search("legalbench-rag", "t", publication_id="pub-1")).fallback_mode == "lexical"
    cached = list(tmp_path.rglob("*.json"))  # as the lexical answer and as this hybrid request's fallback
    assert route.call_count == 2 and len(cached) == 2 and not any("fallback_mode" in json.loads(f.read_text()) for f in cached)


@respx.mock(base_url=URL)
async def test_disk_cache_is_recorded_but_bypassed_in_replay(respx_mock, monkeypatch, tmp_path):
    respx_mock.get("/knowledge/databases/legalbench-rag/head").respond(200, json=HEAD)
    route = respx_mock.post("/knowledge/search").respond(200, json=HITS)
    warm, heads, full = _pinned_client(monkeypatch, tmp_path), tmp_path / "heads.jsonl", tmp_path / "full.jsonl"
    await warm.head("legalbench-rag")
    await warm.search("legalbench-rag", "t", publication_id="pub-1")
    with cassette_context(heads, "record"):
        await _pinned_client(monkeypatch, tmp_path).head("legalbench-rag")
    with cassette_context(heads, "replay"):  # replay never consults the disk cache: a cassette miss stays a miss
        client = _pinned_client(monkeypatch, tmp_path)
        await client.head("legalbench-rag")
        with pytest.raises(CassetteMiss):
            await client.search("legalbench-rag", "t", publication_id="pub-1")
    with cassette_context(full, "record"):  # a disk hit is still recorded by the effect
        client = _pinned_client(monkeypatch, tmp_path)
        await client.head("legalbench-rag")
        await client.search("legalbench-rag", "t", publication_id="pub-1")
    assert route.call_count == 1 and '"kind":"knowledge_query"' in full.read_text().splitlines()[-1]


def _legs(respx_mock, monkeypatch, hybrid, lexical, hedge_after=0.01) -> respx.Route:
    """Search route whose hybrid / lexical legs answer `(delay, response | exception)` after `delay` seconds."""
    monkeypatch.setattr(knowledge, "HEDGE_AFTER_S", hedge_after)
    seen: list[str] = []
    cancelled: list[str] = []

    async def answer(request):
        seen.append(mode := json.loads(request.content)["mode"])
        delay, out = hybrid if mode == "hybrid" else lexical
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            cancelled.append(mode)
            raise
        if isinstance(out, Exception):
            raise out
        return out or respx.MockResponse(200, json=HITS)

    route = respx_mock.post("/knowledge/search").mock(side_effect=answer)
    route.seen, route.cancelled = seen, cancelled  # respx records only completed calls
    return route


def slots_free(slots=SLOTS) -> bool:
    return all(slots.acquire("knowledge", URL, lane)._value == slots.limits.get(lane, 16) for lane in ("knowledge", "knowledge-hedge"))


@respx.mock(base_url=URL)
async def test_hedge_wins_over_slow_hybrid_and_is_never_cached_but_replays(respx_mock, monkeypatch, tmp_path):
    respx_mock.get("/knowledge/databases/legalbench-rag/head").respond(200, json=HEAD)
    route = _legs(respx_mock, monkeypatch, hybrid=(5, None), lexical=(0, None))
    client, path = _pinned_client(monkeypatch, tmp_path), tmp_path / "k.jsonl"
    with cassette_context(path, "record"):
        await client.head("legalbench-rag")
        hits = await client.search("legalbench-rag", "t", publication_id="pub-1")
    assert hits.fallback_mode == "lexical" and route.seen == ["hybrid", "lexical"]
    assert route.cancelled == ["hybrid"] and slots_free() and not client._inflight
    assert len(list(tmp_path.rglob("*.json"))) == 2  # cached as the lexical answer and as this request's fallback ...
    fresh = _pinned_client(monkeypatch, tmp_path)  # ... which a later identical hybrid search (any process) reads
    await fresh.head("legalbench-rag")
    assert await fresh.search("legalbench-rag", "t", publication_id="pub-1") == hits and len(route.seen) == 2
    with cassette_context(path, "replay"):  # replay returns the recorded winner, never racing
        client = _pinned_client(monkeypatch, tmp_path)
        await client.head("legalbench-rag")
        assert await client.search("legalbench-rag", "t", publication_id="pub-1") == hits
    assert len(route.seen) == 2


@respx.mock(base_url=URL)
async def test_hedge_joins_an_identical_in_flight_lexical_search(respx_mock, monkeypatch, client):  # `dual_search`
    route = _legs(respx_mock, monkeypatch, hybrid=(5, None), lexical=(0.05, None))
    hybrid, _ = await asyncio.gather(*(client.search("legalbench-rag", "t", mode=m, publication_id="pub-1") for m in ("hybrid", "lexical")))
    assert hybrid.fallback_mode == "lexical" and sorted(route.seen) == ["hybrid", "lexical"] and slots_free()


@respx.mock(base_url=URL)
async def test_a_cached_lexical_answer_never_answers_a_hybrid_search(respx_mock, monkeypatch, tmp_path):
    respx_mock.get("/knowledge/databases/legalbench-rag/head").respond(200, json=HEAD)
    route, client = _legs(respx_mock, monkeypatch, hybrid=(0, None), lexical=(0, None)), _pinned_client(monkeypatch, tmp_path)
    await client.head("legalbench-rag")
    await client.search("legalbench-rag", "t", mode="lexical", publication_id="pub-1")  # a `dual_search` lexical leg
    assert (await client.search("legalbench-rag", "t", publication_id="pub-1")).fallback_mode is None
    assert route.seen == ["lexical", "hybrid"]


@respx.mock(base_url=URL)
async def test_hybrid_answering_before_the_hedge_fires_sends_no_lexical(respx_mock, monkeypatch, client):
    route = _legs(respx_mock, monkeypatch, hybrid=(0, None), lexical=(0, None), hedge_after=0.05)
    hits = await client.search("legalbench-rag", "t", publication_id="pub-1")
    assert hits.fallback_mode is None and route.seen == ["hybrid"] and slots_free()


@pytest.mark.parametrize("failure", [respx.MockResponse(502), httpx.ReadTimeout("deadline")], ids=["error", "deadline"])
@respx.mock(base_url=URL)
async def test_failed_hybrid_waits_for_the_pending_hedge(respx_mock, monkeypatch, client, failure):
    route = _legs(respx_mock, monkeypatch, hybrid=(0.02, failure), lexical=(0.05, None))
    hits = await client.search("legalbench-rag", "t", publication_id="pub-1")
    assert hits.fallback_mode == "lexical" and route.seen == ["hybrid", "lexical"]  # no second lexical retry
    assert route.cancelled == [] and slots_free()


@respx.mock(base_url=URL)
async def test_hybrid_wins_over_a_slower_hedge_and_cancels_it(respx_mock, monkeypatch, client):
    route = _legs(respx_mock, monkeypatch, hybrid=(0.03, None), lexical=(5, None))
    hits = await client.search("legalbench-rag", "t", publication_id="pub-1")
    assert hits.fallback_mode is None and route.cancelled == ["lexical"] and slots_free()


@respx.mock(base_url=URL)
async def test_hybrid_client_error_is_raised_not_masked_by_the_hedge(respx_mock, monkeypatch, client):
    route = _legs(respx_mock, monkeypatch, hybrid=(0.02, respx.MockResponse(400)), lexical=(5, None))
    with pytest.raises(KnowledgeError) as err:
        await client.search("legalbench-rag", "t", publication_id="pub-1")
    assert err.value.status == 400 and route.cancelled == ["lexical"] and slots_free()


@respx.mock(base_url=URL)
async def test_a_busy_search_lane_is_never_hedged(respx_mock, monkeypatch, client):  # hedges never add queue depth
    route = _legs(respx_mock, monkeypatch, hybrid=(0.05, None), lexical=(0, None))
    async with run_context(slots=(one := SlotRegistry({"knowledge": 1}))):  # "t2" queues behind the slow "t1"
        hits = await asyncio.gather(*(client.search("legalbench-rag", q, publication_id="pub-1") for q in ("t1", "t2")))
    assert [h.fallback_mode for h in hits] == [None, None] and route.seen == ["hybrid", "hybrid"] and slots_free(one)


@pytest.mark.parametrize(("limit", "sent"), [(1, ["hybrid"]), (4, ["hybrid", "hybrid", "lexical", "lexical"])],
                         ids=["queued", "hedged"])
@respx.mock(base_url=URL, assert_all_called=False)  # respx records only completed calls
async def test_cancelled_or_timed_out_searches_free_every_slot(respx_mock, monkeypatch, client, limit, sent):
    route = _legs(respx_mock, monkeypatch, hybrid=(5, None), lexical=(5, None))
    async with run_context(slots=(mine := SlotRegistry({"knowledge": limit}))):
        with pytest.raises(TimeoutError):  # `wait_for` cancels both callers mid-flight
            await asyncio.wait_for(asyncio.gather(*(client.search("legalbench-rag", q) for q in ("t1", "t2"))), 0.03)
    assert sorted(route.seen) == sorted(route.cancelled) == sent and slots_free(mine) and not client._inflight


@pytest.mark.parametrize(("raw", "value"), [("nan", 7.0), ("-1", 7.0), ("inf", 7.0), ("x", 7.0), ("0", 0.0), ("2.5", 2.5)])
def test_seconds_env_is_validated(monkeypatch, raw, value):
    monkeypatch.setenv("OPERAD_X_S", raw)
    assert knowledge._env_seconds("OPERAD_X_S", 7.0) == value


@respx.mock(base_url=URL)
async def test_zero_deadline_sends_no_timeout(respx_mock, monkeypatch, client):
    monkeypatch.setattr(knowledge, "HYBRID_DEADLINE_S", 0.0)
    monkeypatch.setattr(knowledge, "HEDGE_AFTER_S", 0.0)
    route = respx_mock.post("/knowledge/search").respond(200, json=HITS)
    await client.search("legalbench-rag", "t")
    assert route.calls[0].request.extensions["timeout"] == {"connect": None, "read": None, "write": None, "pool": None}


@respx.mock(base_url=URL)
async def test_both_legs_failing_raise_the_hedge_error(respx_mock, monkeypatch, client):
    _legs(respx_mock, monkeypatch, hybrid=(0.02, httpx.ReadTimeout("deadline")), lexical=(0.03, respx.MockResponse(500)))
    with pytest.raises(KnowledgeError) as err:
        await client.search("legalbench-rag", "t", publication_id="pub-1")
    assert err.value.status == 500 and slots_free()


@respx.mock(base_url=URL)
async def test_tenants_never_share_headers_caches_or_effect_keys(respx_mock, client, tmp_path, monkeypatch):
    monkeypatch.setenv(knowledge.CACHE_DIR_ENV, str(tmp_path / "disk"))
    respx_mock.get("/knowledge/databases/legalbench-rag/head").respond(200, json=HEAD)
    route = respx_mock.post("/knowledge/search").respond(200, json=HITS)
    await client.head("legalbench-rag")  # the release pin enables the disk cache

    async def search(tenant: str | None) -> None:
        async with run_context(tenant=tenant):
            await client.search("legalbench-rag", "termination", mode="lexical", publication_id="pub-1")

    for tenant in ("t-a", "t-b", "t-a", None):  # t-a's repeat is an LRU hit
        await search(tenant)
    sent = [(c.request.headers["x-uthereal-tenant"], c.request.headers["x-uth-attribution"]) for c in route.calls]
    assert sent == [(t, f"tenant={t};operation=knowledge") for t in ("t-a", "t-b", DEFAULT_TENANT)]
    client._lru.clear()
    await search("t-b")  # disk hit, still per tenant
    assert route.call_count == 3 and len(list((tmp_path / "disk").rglob("*.json"))) == 3
    with cassette_context(tmp_path / "k.jsonl", "record"):
        await search("t-a")
    with cassette_context(tmp_path / "k.jsonl", "replay"):
        await search("t-a")
        with pytest.raises(CassetteMiss):  # per-request tenants key their knowledge effects
            await search("t-b")


TRACE = {"caller_scope": "scope-1", "caller": "cortex", "traceparent": "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01",
         "tracestate": "uth=1"}
OUTBOUND = ("x-uthereal-caller-scope", "x-uthereal-caller", "traceparent", "tracestate")


@respx.mock(base_url=URL)
async def test_outbound_headers_are_sent_but_never_key_caches(respx_mock, client, tmp_path):
    route = respx_mock.post("/knowledge/search").respond(200, json=HITS)

    async def search(**trace: str) -> None:
        async with run_context(**trace):
            await client.search("legalbench-rag", "termination", mode="lexical", publication_id="pub-1")

    await search(**TRACE)
    await search(**{**TRACE, "traceparent": "00-" + "1" * 32 + "-" + "2" * 16 + "-01"})  # LRU hit: trace context never keys
    assert [route.calls[0].request.headers.get(h) for h in OUTBOUND] == list(TRACE.values())
    await search(**{**TRACE, "caller_scope": "scope-2"})  # caller scopes never share in-process answers
    assert route.call_count == 2
    client._lru.clear()
    with cassette_context(tmp_path / "k.jsonl", "record"):
        await search()
    with cassette_context(tmp_path / "k.jsonl", "replay"):
        await search(**TRACE)  # same effect key: the cassette never keys on caller context
    assert route.call_count == 3 and all(h not in route.calls[2].request.headers for h in OUTBOUND)


@respx.mock(base_url=URL)
async def test_releases_are_bounded(respx_mock, client, monkeypatch):
    monkeypatch.setattr(knowledge, "RELEASES_MAX", 2)
    for i in range(3):
        pub = {**HEAD["scope"]["publication"], "publication_id": f"pub-{i}"}
        respx_mock.get(f"/knowledge/databases/db{i}/head").respond(200, json={**HEAD, "scope": {"publication": pub}})
        await client.head(f"db{i}")
    assert list(client._releases) == ["pub-1", "pub-2"]
