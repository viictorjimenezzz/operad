"""ArtifactSidecar invariants: handle formula, alias bijection, receipts, windows, coalescing, quotes."""

from __future__ import annotations

import asyncio

import pytest

from operad.platform.sidecar import RECEIPT_MAX, ArtifactSidecar, Pin, citation_handle, matches_quote, typed_conflict

PIN = Pin(database_id="legalbench-rag", publication_id="pub-1", revision="rev1", source_snapshot_sha256="snap1")
REF = {"model": "m.GeneralStatement", "identity": {"id": "knowledge-v1-abc", "id_datasource": "ds-1"}}


def ref(i: int) -> dict:
    return {"model": "m", "identity": {"id": f"ko-{i}"}}


def test_handle_formula_vector():
    assert citation_handle("rev1", "snap1", REF) == "knowledge-cite-d2cf924c2056dd41a26c3e3e"
    assert citation_handle("rev1", "snap1", {"model": "m", "identity": {"id": "é"}}) == (
        "knowledge-cite-ab3c399b920ad911dae3d069"  # ensure_ascii=False, as the service/bridge
    )


def test_alias_bijection_and_idempotent_bind():
    sc = ArtifactSidecar()
    a = sc.bind(PIN, ref(1), text="alpha")
    b = sc.bind(PIN, ref(2), text="beta")
    assert sc.bind(PIN, ref(1), text="ignored") is a
    assert (a.alias, b.alias) == ("C1", "C2")
    assert sc.get("C2") is sc.get(b.handle) is b
    assert [c.handle for c in sc.citations()] == [a.handle, b.handle]
    assert a.handle == citation_handle("rev1", "snap1", ref(1)) and a.publication_id == "pub-1"


def test_markers_resolve_and_fabricated():
    sc = ArtifactSidecar()
    sc.bind(PIN, ref(1), text="x")
    sc.bind(PIN, ref(2), text="y")
    sc.add_table(PIN, "SELECT 1", [[1]], ["one"])
    text = "Yes [C2]. Also [C1, C2] and [T1]; but [C9], [T4] and [C1-C2] are made up. [C0] [c1] are not markers."
    assert [b.alias for b in sc.resolve_markers(text)] == ["C2", "C1"]  # a range binds no alias
    assert sc.unknown_markers(text) == ["C9", "T4", "C1-C2"]


@pytest.mark.parametrize(("text", "expanded"), [
    ("Rates [C33–C36, C27].", "Rates [C33] [C34] [C35] [C36] [C27]."),
    ("Fees [C51, C56–C58].", "Fees [C51] [C56] [C57] [C58]."),
    ("[C1; C2] [C1,T1] [C2—C4]", "[C1] [C2] [C1] [T1] [C2] [C3] [C4]"),
    ("[C1-C11]", " ".join(f"[C{i}]" for i in range(1, 12))),  # 11 aliases: the cap
    *[(m, m) for m in ("[C59-C61]", "[C1-C99]", "[C5-C2]", "[C1-C12]", "[C1-C50]", "[C1-T3]", "[C1-3]", "[C1, T2]", "`[C1-C3]`")],
])  # fmt: skip
def test_expand_only_bound_sane_markers(text, expanded):  # an unbound, inverted, huge or mixed marker stays (audit flags it)
    sc = ArtifactSidecar()
    for i in range(60):
        sc.bind(PIN, ref(i), text="x")
    sc.add_table(PIN, "SELECT 1", [[1]], ["one"])
    assert sc.expand(Pin(database_id=text, publication_id="p", revision="r", source_snapshot_sha256="s")).database_id == expanded


def test_receipts_bounded_and_deterministic():
    sc = ArtifactSidecar()
    meta = {"authority": "Board", "status": "active", "date": "2024-01-02", "supersedes": "ko-0"}
    sc.bind(PIN, ref(1), text="word " * 400, title="T" * 200, section_path="1.2.3" * 30, metadata=meta)
    sc.bind(PIN, ref(2), text="Short clause.", title="Doc")
    r1 = sc.receipt("C1")
    assert len(r1) <= RECEIPT_MAX and r1.startswith("T" * 47) and "Board/active/2024-01-02" in r1
    assert "conflict: supersedes:ko-0" in r1
    assert sc.receipt("C2") == 'Doc | "Short clause."'  # alias-free: a screen's decision key never depends on bind order
    assert sc.receipts() == sc.receipts(["C1", "C2"]) == f"[C1] | {r1}\n[C2] | {sc.receipt('C2')}"


def test_window_focus_is_verbatim_slice():
    sc = ArtifactSidecar()
    text = "a" * 3000 + " Termination  for\nConvenience applies " + "b" * 3000
    b = sc.bind(PIN, ref(1), text=text)
    w = sc.window("C1", focus="termination for convenience", max_chars=200)
    assert w.text == text[w.offset : w.offset + 200] and "Termination  for\nConvenience" in w.text
    assert (w.alias, w.handle, w.total_chars) == ("C1", b.handle, len(text))
    head = sc.window("C1", focus="absent phrase", max_chars=50)
    assert head.offset == 0 and head.text == text[:50]


async def test_coalesce_dedups_and_propagates_errors():
    sc = ArtifactSidecar()
    calls = 0

    async def ok():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        return {"v": 1}

    results = await asyncio.gather(*(sc.coalesce("k", ok) for _ in range(5)))
    assert calls == 1 and all(r == {"v": 1} for r in results)
    assert await sc.coalesce("k", ok) == {"v": 1} and calls == 1

    async def boom():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.01)
        raise RuntimeError("down")

    outs = await asyncio.gather(*(sc.coalesce("e", boom) for _ in range(3)), return_exceptions=True)
    assert calls == 2 and all(isinstance(o, RuntimeError) for o in outs)
    with pytest.raises(RuntimeError):
        await sc.coalesce("e", boom)  # failures are not cached
    assert calls == 3


@pytest.mark.parametrize(
    ("quote", "source", "expected"),
    [
        ("$10", "a fee of $100 applies", False),
        ("$10", "costs $100, or $10 if early", True),  # tries every occurrence
        ("1.5", "rate of 1.55%", False),
        ("1.5", "rate of 21.5%", False),
        ("1.5", "rate of 1.5%.", True),
        ("10", "about 10,000 units", False),
        ("10", "within 10 days", True),
        ("(1,234)", "net loss (1,234) thousand", True),
        ("1,234", "total 21,234", False),
        ("ninety (90) days", "ninety  (90)\n days in advance", True),
        ("“Agreement” — terminated", '"agreement" - Terminated', True),
        ("", "anything", False),
        ("   ", "anything", False),
    ],
)
def test_matches_quote(quote, source, expected):
    assert matches_quote(quote, source) is expected


def test_typed_conflict_ignores_linked_noise():
    assert typed_conflict(None) is None
    assert typed_conflict({"relationships": [{"relation": "linked", "target": "x"}, {"relation": "sibling"}]}) is None
    assert typed_conflict([{"relation": "superseded_by", "target": "ko-9"}]) == "superseded_by:ko-9"
    assert typed_conflict({"is_retracted": True}) == "retracted"
    assert typed_conflict([{"relation": "restates", "target": "a"}]) is None
    assert typed_conflict([{"relation": "restates", "target": "a", "same_period": True}]) == "restates:a"
    sc = ArtifactSidecar()
    assert sc.bind(PIN, ref(1), text="t", metadata={"relationships": [{"relation": "linked"}]}).conflict is None
