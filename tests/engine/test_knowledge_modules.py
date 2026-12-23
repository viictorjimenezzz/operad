"""Knowledge platform nodes (respx-mocked) and WorkflowRegistry."""

from __future__ import annotations

import asyncio
import json

import pytest
import respx

from operad.agents.leaves import DecisionBatchScorer, ScoredBatchOut
from operad.core.build import Workflow
from operad.ir.spec import from_spec
from operad.platform import knowledge
from operad.platform.knowledge import (
    AskQuery,
    KnowledgeAsk,
    KnowledgeExpand,
    KnowledgeQuery,
    KnowledgeRead,
    KnowledgeRetrieve,
    KnowledgeSearch,
    KnowledgeTabular,
    ReadRequest,
)
from operad.platform.registry import WorkflowRegistry
from operad.platform.sidecar import citation_handle
from operad.runtime.context import run_context
from operad.utils.cassette import cassette_context
from operad.utils.errors import BuildError, KnowledgeError

URL, DB = "http://kn.test", "legalbench-rag"
RELEASE = {"revision": "rev1", "source_snapshot_sha256": "snap1"}
HEAD = {"scope": {"publication": {"database_id": "uuid-1", "publication_id": "pub-1", "release": RELEASE}}}


def ref(i: int) -> dict:
    return {"model": "m.Claim", "identity": {"id_datasource": "ds", "id": f"obj-{i}"}}


def obj(i: int) -> dict:
    return {"reference": ref(i), "content": f"Clause {i}: notice period is {i * 30} days. " + "Filler text. " * 40}


def hits(*ids: int) -> dict:
    return {**RELEASE, "objects": [obj(i) for i in ids]}


@pytest.fixture
def kn(monkeypatch):
    monkeypatch.setenv("KNOWLEDGE_QUERY_URL", URL)
    monkeypatch.setenv("KNOWLEDGE_HARNESS_URL", URL)
    monkeypatch.setattr(knowledge, "_CLIENTS", {})
    with respx.mock(base_url=URL, assert_all_called=False) as mock:
        mock.get(f"/knowledge/databases/{DB}/head").respond(200, json=HEAD)
        yield mock


async def test_search_binds_receipts_only_and_pins_once(kn):
    search = kn.post("/knowledge/search").mock(
        side_effect=[respx.MockResponse(200, json=hits(0, 1, 2)), respx.MockResponse(200, json=hits(2, 3))]
    )
    a, b = KnowledgeSearch(DB, mode="lexical"), KnowledgeSearch(DB, top_k=4)
    async with run_context() as ctx:
        ra, rb = await asyncio.gather(a.invoke(KnowledgeQuery(query="q1")), b.invoke(KnowledgeQuery(query="q2")))
    assert kn.calls.call_count == 3 and search.call_count == 2  # one head for two concurrent searches
    sc = ctx.sidecar
    assert [b.alias for b in sc.citations()] == ["C1", "C2", "C3", "C4"]  # obj-2 reused, not re-minted
    for b in sc.citations():
        assert b.handle == citation_handle("rev1", "snap1", b.reference) and sc.get(b.alias) is sc.get(b.handle)
    items = ra.response.items + rb.response.items
    assert all(len(e.receipt) <= 250 and e.alias not in e.receipt for e in items)  # alias-free receipts
    dumped = ra.response.model_dump_json() + rb.response.model_dump_json()
    assert not any(b.text in dumped for b in sc.citations())  # Tier-1 never carries the full text
    minted = {f.node_path: f.minted_citations for f in ctx.trace.frames}
    assert minted[""] and set(minted[""]) <= {b.handle for b in sc.citations()}
    assert json.loads(search.calls[0].request.content)["publication_id"] == "pub-1"


async def test_aliases_follow_call_start_order_not_completion(kn):
    async def slow_first(request):
        q = json.loads(request.content)["query"]
        await asyncio.sleep(0.05 if q == "first" else 0)
        return respx.MockResponse(200, json=hits(0) if q == "first" else hits(1))

    kn.post("/knowledge/search").mock(side_effect=slow_first)
    s = KnowledgeSearch(DB)
    async with run_context() as ctx:
        first, second = await asyncio.gather(*(s.invoke(KnowledgeQuery(query=q)) for q in ("first", "second")))
    assert [e.alias for e in first.response.items + second.response.items] == ["C1", "C2"]
    assert ctx.sidecar.get("C1").reference == ref(0) and first.response.receipts == [first.response.items[0].receipt]
    assert "receipts" not in first.response.model_dump()  # Tier-1 dumps carry each receipt once


def test_evidence_receipts_wire_into_batch_scorer():
    class Triage(Workflow):
        input, output = KnowledgeQuery, ScoredBatchOut

        def __init__(self) -> None:
            super().__init__()
            self.search, self.score = KnowledgeSearch(DB), DecisionBatchScorer()

        def forward(self, x):
            return self.score(items=self.search(x).receipts, context=x.query)

    Triage().build()


async def test_read_is_sidecar_only_and_retrieve_returns_windows(kn):
    kn.post("/knowledge/search").respond(200, json=hits(0, 1))
    async with run_context() as ctx:
        got = await KnowledgeRetrieve(DB).invoke(KnowledgeQuery(query="notice period"))
        n = kn.calls.call_count
        read = await KnowledgeRead(DB).invoke(ReadRequest(aliases=["C2", "C2", "C9"], focus="30 days"))
        handle = ctx.sidecar.get("C1").handle  # only aliases of this database are readable
        assert not (await KnowledgeRead(DB).invoke(ReadRequest(aliases=[handle]))).response.windows
        assert not (await KnowledgeRead("other-db").invoke(ReadRequest(aliases=["C1"]))).response.windows
    assert [w.alias for w in got.response.windows] == ["C1", "C2"]
    assert kn.calls.call_count == n  # bound aliases: zero network
    (w,) = read.response.windows
    assert w.text == ctx.sidecar.get("C2").text[w.offset : w.offset + len(w.text)] and "30 days" in w.text


def element(doc: str, i: int, order: int | None, model: str = knowledge.ELEMENT_MODEL, filler: int = 0) -> dict:
    ident = {"id_database": "db-1", "id_datasource": doc, "id": f"{doc}-{i}"}
    text = f"{doc} part {order}." + " Filler." * (120 if doc == "d1" else filler)  # d1: > one window of element text
    return {"reference": {"model": model, "identity": ident}, "content": text, "serialized": {"reading_order": order}}


async def test_expand_reads_around_approved_hits_per_document(kn, monkeypatch):
    seed = [element("d1", 0, 5), element("d2", 0, 1), element("d3", 0, 1)]
    by_doc = {"d1": [element("d1", 1, 9), element("d1", 0, 5), element("d1", 2, 2)], "d2": [element("d2", 1, 0), element("d2", 0, 1)]}
    record = element("d2", 9, None, model="m.Email", filler=600)  # d2 has FEW_ELEMENTS: a record source, re-read unfiltered

    def answer(request):
        body = json.loads(request.content)
        if "source" not in body:
            return respx.MockResponse(200, json={**RELEASE, "objects": seed})
        objects = by_doc[body["source"]["id_datasource"]] if body.get("model") else [record]  # merged, not replaced
        return respx.MockResponse(200, json={**RELEASE, "objects": objects})

    search = kn.post("/knowledge/search").mock(side_effect=answer)
    async with run_context() as ctx:
        await KnowledgeSearch(DB).invoke(KnowledgeQuery(query="q"))  # C1 d1, C2 d2, C3 d3
        out = await KnowledgeExpand(DB, max_docs=2).invoke(ReadRequest(aliases=["C1", "C2", "C3", "C9"], focus="part"))
    bodies = [json.loads(c.request.content) for c in search.calls[1:]]
    assert [b.get("model") for b in bodies] == [knowledge.ELEMENT_MODEL] * 2 + [None] and {b["limit"] for b in bodies} == {12}
    assert [b["source"] for b in bodies] == [{"id_database": "db-1", "id_datasource": d} for d in ("d1", "d2", "d2")]
    # new elements bound in document-then-rank order; windows per document in reading order; d3 (beyond max_docs) plain
    assert [(w.alias, w.text[:10]) for w in out.response.windows] == [
        ("C5", "d1 part 2."), ("C1", "d1 part 5."), ("C4", "d1 part 9."), ("C6", "d2 part 0."), ("C2", "d2 part 1."),
        ("C7", "d2 part No"), ("C3", "d3 part 1."),
    ]  # fmt: skip
    assert all(w.text == ctx.sidecar.get(w.alias).text[:2400] for w in out.response.windows)  # whole, <= window_chars
    assert len(out.response.windows[5].text) == 2400 < out.response.windows[5].total_chars
    monkeypatch.setattr(knowledge, "TOTAL_CHARS", 2500)  # the budget spans documents: d1 spends it, d2 gets none
    async with run_context():
        await KnowledgeSearch(DB).invoke(KnowledgeQuery(query="q"))
        capped = (await KnowledgeExpand(DB, max_docs=2).invoke(ReadRequest(aliases=["C1", "C2", "C3"], focus="part"))).response
    assert sum(len(w.text) for w in capped.windows[:-1]) <= 2500 and [w.text[:2] for w in capped.windows] == ["d1"] * 3 + ["d3"]


async def test_expand_failed_read_cancels_sibling_reads(kn):
    async def answer(request):  # d1 fails at once; d2's slow element search would be followed by a record re-read
        body = json.loads(request.content)
        if body["source"]["id_datasource"] == "d1":
            return respx.MockResponse(500, text="boom")
        await asyncio.sleep(0.05)
        return respx.MockResponse(200, json={**RELEASE, "objects": []})

    search = kn.post("/knowledge/search").mock(side_effect=answer)
    async with run_context() as ctx:
        pin = ctx.sidecar.set_pin(knowledge.Pin(database_id=DB, publication_id="pub-1", **RELEASE))
        for doc in ("d1", "d2"):
            ctx.sidecar.bind(pin, element(doc, 0, 0)["reference"], text=doc)
        out = await KnowledgeExpand(DB, fail_soft=True).invoke(ReadRequest(aliases=["C1", "C2"]))
    await asyncio.sleep(0.1)
    assert out.trace.frames[0].error.startswith("external_service: KnowledgeError: knowledge 500")
    assert all(json.loads(c.request.content).get("model") for c in search.calls)  # d2 never reached its re-read


async def test_ask_hydrates_once_and_remaps_markers(kn, monkeypatch):
    monkeypatch.setattr(knowledge, "POLL_S", 0)
    kn.post("/knowledge/search").respond(200, json=hits(0))
    kn.post("/harness/sessions").respond(201, json={"session_id": "s"})
    kn.post("/harness/runs").respond(202, json={"status": "completed"})
    resolutions = [
        {"marker": "C1", "status": "resolved", "binding": {"handle": "h", **RELEASE, "reference": ref(7)}},
        {"marker": "C2", "status": "unresolved", "binding": {"handle": "h2", **RELEASE, "reference": ref(8)}},
    ]
    result = {"text": "90 days [C1]; maybe [C2]. See [C1, C2].", "citations": {"resolutions": resolutions}}
    kn.get(url__regex=r"/harness/runs/\w+/result$").respond(200, json=result)
    read = kn.post("/knowledge/read-objects").respond(200, json=hits(7))
    ask = KnowledgeAsk(DB)
    async with run_context() as ctx:
        await KnowledgeSearch(DB).invoke(KnowledgeQuery(query="q"))  # takes C1: harness markers must shift
        outs = await asyncio.gather(*(ask.invoke(AskQuery(question="Notice?")) for _ in range(2)))
    assert read.call_count == 1  # concurrent duplicate hydration coalesced
    assert outs[0].response.text == "90 days [C2]; maybe . See [C2]." and outs[0].response.aliases == ["C2"]
    assert ctx.sidecar.get("C2").text == obj(7)["content"]  # bound with hydrated full text


async def test_tabular_registers_table(kn):
    payload = {"sql": "SELECT 1", "columns": [{"name": "x"}], "rows": [[1]], "truncated": False}
    kn.post("/knowledge/tabular/query").respond(200, json=payload)
    out = await KnowledgeTabular(DB, max_rows=50).invoke({"sql": "SELECT 1"})
    assert out.response.alias == "T1" and out.response.rows == [[1]] and not out.response.truncated
    kn.post("/knowledge/tabular/query").respond(200, json={**payload, "sql": "SELECT x FROM t ORDER BY x LIMIT 1;"})
    assert (await KnowledgeTabular(DB).invoke({"sql": "..."})).response.truncated  # LIMIT reached: rows may be missing
    kn.post("/knowledge/tabular/query").respond(422, json={"detail": "Parser Error: unterminated quoted string"})
    bad = (await KnowledgeTabular(DB).invoke({"sql": "SELECT * FROM t WHERE x = 'it's'"})).response
    assert bad.rows == [] and bad.alias == "" and "422" in bad.error  # rejected SQL never crashes the run


async def test_fail_soft_returns_empty_output_and_marks_frame(kn, monkeypatch):
    monkeypatch.setattr(knowledge, "COLD_START_BUDGET_S", 0.0)  # the 503 is terminal at once
    kn.post("/knowledge/search").respond(503, text="hydrating")
    kn.post("/knowledge/tabular/query").respond(503, text="hydrating")
    search, table = KnowledgeSearch(DB, mode="lexical", fail_soft=True), KnowledgeTabular(DB, fail_soft=True)
    assert from_spec(search.to_spec()).fail_soft and not from_spec(KnowledgeSearch(DB).to_spec()).fail_soft
    async with run_context() as ctx:
        found = await search.invoke(KnowledgeQuery(query="q"))
        rows = await table.invoke({"sql": "SELECT 1"})
        with pytest.raises(KnowledgeError):  # off by default
            await KnowledgeSearch(DB, mode="lexical").invoke(KnowledgeQuery(query="q"))
    msg = "external_service: KnowledgeError: knowledge 503: hydrating"  # a stable prefix for the Blamer
    assert found.response.items == [] and rows.response.rows == [] and rows.response.alias == ""
    assert rows.response.error == msg  # the synthesizer sees why the table is empty
    frames = ctx.trace.frames[:2]
    assert [f.status for f in frames] == ["error", "error"] and all(f.error == msg for f in frames)
    kn.post("/knowledge/search").respond(400, text="bad filter")
    with pytest.raises(KnowledgeError, match="knowledge 400"):  # a client error is a defect, never soft
        await search.invoke(KnowledgeQuery(query="q"))


async def test_record_missing_retries_a_recorded_error_unless_replay_errors(kn, monkeypatch, tmp_path):
    monkeypatch.setattr(knowledge, "COLD_START_BUDGET_S", 0.0)
    path, search = tmp_path / "c.jsonl", KnowledgeSearch(DB, mode="lexical", fail_soft=True)
    route = kn.post("/knowledge/search").mock(side_effect=[respx.MockResponse(503, text="hydrating"),
                                                           respx.MockResponse(200, json=hits(0))])  # fmt: skip
    with cassette_context(path, "record"):
        failed = await search.invoke(KnowledgeQuery(query="q"))
    recorded, calls = path.read_bytes(), route.call_count
    for _ in range(2):  # replay_errors: the recorded 503 replays deterministically, at $0, never written
        with cassette_context(path, "record_missing", replay_errors=True):
            again = await search.invoke(KnowledgeQuery(query="q"))
        assert again.response == failed.response and again.trace.frames[0].error == failed.trace.frames[0].error
    assert failed.trace.frames[0].error.startswith("external_service: KnowledgeError: knowledge 503")
    assert route.call_count == calls and path.read_bytes() == recorded
    with cassette_context(path, "record_missing"):  # default: retried live, the success becomes the key's line
        ok = await search.invoke(KnowledgeQuery(query="q"))
    assert ok.response.items and route.call_count == calls + 1 and path.read_bytes().startswith(recorded)
    with cassette_context(path, "record_missing", replay_errors=True):
        assert (await search.invoke(KnowledgeQuery(query="q"))).response == ok.response


def test_zero_prompt_params_and_spec_round_trip():
    nodes = [KnowledgeSearch(DB, top_k=16, mode="lexical"), KnowledgeRetrieve(DB), KnowledgeRead(DB),
             KnowledgeTabular(DB), KnowledgeAsk(DB, depth="standard"), KnowledgeExpand(DB, per_doc=6, max_docs=2)]  # fmt: skip
    for m in nodes:
        assert m.node_kind == "platform" and all(p.kind == "hyper" for p in m.parameters())
        back = from_spec(m.to_spec())
        assert type(back) is type(m) and back.database == DB and back.spec_digest == m.spec_digest
    assert KnowledgeRead(DB).parameters() == [] and from_spec(nodes[0].to_spec()).top_k == 16
    assert (from_spec(nodes[-1].to_spec()).per_doc, from_spec(nodes[-1].to_spec()).max_docs) == (6, 2)


def test_registry_publish_promote_load(tmp_path):
    reg = WorkflowRegistry(tmp_path)
    d1 = reg.publish("qa", KnowledgeSearch(DB))
    assert reg.promote("qa") == d1
    d2 = reg.publish("qa", KnowledgeSearch(DB, top_k=32).to_spec())
    assert reg.versions("qa") == [d1, d2] and reg.resolve("qa", "draft") == d2
    assert reg.load("qa").top_k == 8 and reg.load("qa", "draft").top_k == 32 and reg.load("qa", d1).spec_digest == d1
    assert not list(tmp_path.rglob("*.tmp")) and not list(tmp_path.rglob("*.pkl"))
    with pytest.raises(KeyError):
        reg.resolve("qa", "nope")
    for bad in ("..", "../qa", "qa/..", "/etc"):
        with pytest.raises(ValueError, match="invalid name"):
            reg.versions(bad)


async def test_search_source_kinds_filters_and_metadata_title(kn):
    titled = {**obj(0), "serialized": {"metadata": {"title": "Master Agreement"}}}
    search = kn.post("/knowledge/search").mock(
        side_effect=[respx.MockResponse(200, json={**RELEASE, "objects": [titled, obj(1)]}),
                     respx.MockResponse(200, json={**RELEASE, "objects": [obj(1), obj(2)]}),
                     respx.MockResponse(200, json=hits(3, 4, 6, 7)), respx.MockResponse(200, json=hits(5))]  # fmt: skip
    )
    node = KnowledgeSearch(DB, top_k=4, source=("db-1", "ds-7"), kinds=("m.A", "m.B"))
    out = (await node.invoke(KnowledgeQuery(query="q"))).response
    bodies = [json.loads(c.request.content) for c in search.calls]
    assert [b["model"] for b in bodies] == ["m.A", "m.B"] and all(b["source"] == {"id_database": "db-1", "id_datasource": "ds-7"} for b in bodies)
    assert [e.alias for e in out.items] == ["C1", "C2", "C3"] and out.items[1].title == "Master Agreement"  # RRF: obj-1 (both) first
    back = from_spec(node.to_spec())
    assert (back.source, back.kinds) == (("db-1", "ds-7"), ("m.A", "m.B")) and back.spec_digest == node.spec_digest
    full = (await KnowledgeSearch(DB, top_k=4, kinds=("m.A", "m.B")).invoke(KnowledgeQuery(query="q"))).response
    assert [e.receipt.split("Clause ")[1][0] for e in full.items] == list("3546")  # rank-interleaved: A never crowds B out
    for bad in ("db-1", ("db-1",), ("a", "b", "c")):
        with pytest.raises(BuildError, match="source must be"):
            KnowledgeSearch(DB, source=bad)


async def test_search_dual_search_rrf_fuses_modes_and_per_source_caps_sources(kn):
    a0, a1, a2, b0, c0 = (element(d, i, i) for d, i in (("A", 0), ("A", 1), ("A", 2), ("B", 0), ("C", 0)))
    group = {"source": {}, "hits": [{**b0, "excerpt": b0["content"], "excerpt_complete": True}]}
    by_mode = {"hybrid": {**RELEASE, "objects": [a0, a1, a2], "groups": [group]}, "lexical": {**RELEASE, "objects": [c0, a0]}}
    search = kn.post("/knowledge/search").mock(side_effect=lambda r: respx.MockResponse(200, json=by_mode[json.loads(r.content)["mode"]]))
    for per_source, want in ((None, ["A-0", "C-0", "A-1", "A-2"]), (1, ["A-0", "C-0", "B-0"])):  # RRF; <= 1 per source
        node = KnowledgeSearch(DB, top_k=4, dual_search=True, per_source=per_source)
        async with run_context() as ctx:
            out = (await node.invoke(KnowledgeQuery(query="q"))).response
        assert [ctx.sidecar.get(e.alias).reference["identity"]["id"] for e in out.items] == want
        back = from_spec(node.to_spec())
        assert (back.dual_search, back.per_source, back.spec_digest) == (True, per_source, node.spec_digest)
    bodies = [json.loads(c.request.content) for c in search.calls]
    assert sorted((b.get("per_source") or 0, b["mode"]) for b in bodies) == [(0, "hybrid"), (0, "lexical"), (1, "hybrid"), (1, "lexical")]
    assert KnowledgeSearch(DB).to_spec().nodes[0].attrs == {"database": DB}  # defaults: spec (digest) unchanged


async def test_per_source_over_fetches_so_top_k_hits_survive_the_cap(kn):
    ranked = lambda r: [element("ABCDEFGH"[i // 3], i, i) for i in range(json.loads(r.content)["limit"])]  # 3 hits per source
    search = kn.post("/knowledge/search").mock(side_effect=lambda r: respx.MockResponse(200, json={**RELEASE, "objects": ranked(r)}))
    async with run_context():
        out = (await KnowledgeSearch(DB, top_k=4, per_source=1).invoke(KnowledgeQuery(query="q"))).response
    assert len(out.items) == 4 and json.loads(search.calls[0].request.content)["limit"] == 12
