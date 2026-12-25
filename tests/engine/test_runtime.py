"""Runtime invariants: run isolation, fail-closed budget, cassette modes, observer gating, slots."""

from __future__ import annotations

import asyncio
import gc

import httpx
import pytest

from operad.runtime import SLOTS, SlotRegistry, WorkflowTrace, current_context, current_slots, effect, node_frame, run_context
from operad.runtime.fanout import gather
from operad.runtime.context import FIRST_RESERVE_MICROUSD, outbound_headers
from operad.utils import cassette
from operad.utils.cassette import CassetteSession, cassette_context
from operad.utils.errors import (ApprovalRejected, BudgetExceeded, BuildError, CassetteMiss, GatewayError, KnowledgeError,
                                 OutputTruncated, WorkflowPaused, is_external_error)  # fmt: skip
from operad.utils.hashing import canonical_json


class Leaf:
    node_kind = "cognitive"


def counted(cost: int = 3):
    calls: list[int] = []

    async def call() -> dict:
        calls.append(1)
        await asyncio.sleep(0)
        return {"text": f"r{len(calls)}", "cost_microusd": cost, "input_tokens": 2}

    return call, calls


async def test_concurrent_runs_isolated_and_children_share_trace():
    async def run(name: str):
        async with run_context(max_cost_microusd=1000) as ctx:

            async def child(i: int):
                with node_frame(f"{name}.c", Leaf(), None, index=i):
                    await effect("llm", {"run": name, "i": i}, counted()[0])

            with node_frame(name, Leaf(), None):
                await asyncio.gather(*(child(i) for i in range(3)))
            assert current_context() is ctx
            return ctx

    a, b = await asyncio.gather(run("a"), run("b"))
    assert a.run_id != b.run_id and len(a.run_id) == 32
    for ctx, name in ((a, "a"), (b, "b")):
        assert {f.node_path for f in ctx.trace.frames} == {name, f"{name}.c"}
        assert sorted(f.iteration_or_item_index for f in ctx.trace.by_path(f"{name}.c")) == [0, 1, 2]
        assert ctx.budget.spent_microusd == 9 == ctx.trace.cost_microusd
    assert current_context() is None


async def test_budget_fails_closed_before_call():
    call, calls = counted(cost=10)
    async with run_context(max_cost_microusd=10) as ctx:
        await effect("llm", {"q": 1}, call)
        with pytest.raises(BudgetExceeded):
            await effect("llm", {"q": 2}, call)
    assert len(calls) == 1 and ctx.budget.spent_microusd == 10


async def test_budget_reservations_bound_concurrent_overspend():
    call, calls = counted(cost=100)
    async with run_context(max_cost_microusd=250) as ctx:
        with pytest.raises(BudgetExceeded):
            await gather(effect("llm", {"q": i}, call) for i in range(10))
    assert ctx.budget.spent_microusd <= 300 and len(calls) <= 3 and ctx.budget.reserved_microusd == 0

    async def unpriced() -> dict:
        return {"text": "no cost key"}

    async with run_context(max_cost_microusd=250):
        with pytest.raises(BudgetExceeded, match="cost not reported"):  # fail closed
            await effect("llm", {"q": 0}, unpriced)


async def test_foundry_first_call_reserves_seed_then_learned_cost():
    call, calls = counted(cost=100)
    async with run_context(max_cost_microusd=FIRST_RESERVE_MICROUSD["predict"] - 1):
        with pytest.raises(BudgetExceeded):  # fails closed before the first (probe) call
            await effect("predict", {"q": 0}, call)
    async with run_context(max_cost_microusd=FIRST_RESERVE_MICROUSD["office"]) as ctx:
        await gather(effect("office", {"q": i}, call) for i in range(3))  # the learned 100 replaces the seed
    assert len(calls) == 3 and ctx.budget.spent_microusd == 300 and ctx.budget.reserved_microusd == 0
    free, costless = counted(cost=0)[0], lambda: asyncio.sleep(0, {"text": "no cost key"})
    async with run_context(max_cost_microusd=10**6) as ctx:
        with pytest.raises(BudgetExceeded, match="cost not reported"):
            await effect("predict", {"q": 0}, costless)
        assert ctx.budget.spent_microusd == FIRST_RESERVE_MICROUSD["predict"]  # charged its reservation, never dropped
        await effect("office", {"q": 0}, free)  # a learned 0 keeps the seeded reservation
        assert (await ctx.budget.reserve("office"))[1] == FIRST_RESERVE_MICROUSD["office"]
        assert await effect("solve", {"q": 0}, costless) == {"text": "no cost key"}  # Solve uses_gateways=False: unmetered


async def test_effect_without_context():
    call, calls = counted()
    assert (await effect("tool", {"x": 1}, call))["text"] == "r1" and calls == [1]


async def test_record_then_replay_byte_identical(tmp_path):
    path = tmp_path / "c.jsonl"
    call, calls = counted()
    with cassette_context(path, "record"):
        async with run_context():
            recorded = [await effect("llm", {"q": i}, call, key={"model": "m", "q": i}) for i in range(2)]
    replay_call, replay_calls = counted()
    with cassette_context(path, "replay"):
        async with run_context() as ctx:
            with node_frame("leaf", Leaf(), None) as frame:
                replayed = [
                    await effect("llm", {"other": i}, replay_call, key={"model": "m", "q": i}) for i in range(2)
                ]
            with pytest.raises(CassetteMiss):
                await effect("llm", {"q": 9}, replay_call)
    assert canonical_json(replayed) == canonical_json(recorded)
    assert replay_calls == [] and len(calls) == 2
    assert ctx.budget.spent_microusd == 0 and frame.cost_microusd == 6 and len(frame.effect_keys) == 2
    assert frame.input_tokens == 4  # usage is stamped once per (replayed) effect


async def test_identical_effects_in_one_run_replay_distinctly(tmp_path):
    call, calls = counted()
    for _ in range(2):  # second pass replays: occurrence n keeps the 3 identical calls apart
        with cassette_context(tmp_path / "c.jsonl"):
            async with run_context():
                outs = [(await effect("llm", {"q": 1}, call))["text"] for _ in range(3)]
        assert outs == ["r1", "r2", "r3"] and len(calls) == 3


async def test_record_missing_calls_only_on_miss(tmp_path):
    call, calls = counted()
    with cassette_context(tmp_path / "c.jsonl") as session:
        assert session.mode == "record_missing"
        for q in (1, 2, 1, 2, 3):
            await effect("decision", {"q": q}, call)
    assert len(calls) == 3


async def test_failed_effects_record_envelope_replay_reraises_record_missing_retries(tmp_path):
    path, attempts = tmp_path / "c.jsonl", []

    async def flaky() -> dict:
        attempts.append(1)
        if len(attempts) == 1:
            raise KnowledgeError(503, "hydrating")
        return {"text": "ok", "cost_microusd": 5}

    class Throttled(GatewayError):  # a subclass records (and replays) as its base RECORDED_ERRORS type
        pass

    async def fails() -> dict:
        raise Throttled(429, "slow down")

    with cassette_context(path, "record"):
        async with run_context(max_cost_microusd=100) as ctx:
            for call in (flaky, fails):
                with pytest.raises(RuntimeError):
                    await effect("llm", {"q": call.__name__}, call)
    assert ctx.budget.spent_microusd == 0 and ctx.budget.reserved_microusd == 0  # failures are never charged
    assert '"__error__":"KnowledgeError"' in path.read_text() and '"__error__":"GatewayError"' in path.read_text()
    for _ in range(2):  # replay re-raises the recorded error (same type, status and message), never calls
        with cassette_context(path, "replay"):
            async with run_context():
                with pytest.raises(KnowledgeError, match="^knowledge 503: hydrating$") as err:
                    await effect("llm", {"q": "flaky"}, flaky)
                with pytest.raises(GatewayError, match="^gateways_ai 429: slow down$"):
                    await effect("llm", {"q": "fails"}, fails)
    assert err.value.status == 503 and len(attempts) == 1
    for _ in range(2):  # record_missing retries a recorded error live once; the success then replays
        with cassette_context(path, "record_missing"):
            async with run_context():
                assert (await effect("llm", {"q": "flaky"}, flaky))["text"] == "ok"
    assert len(attempts) == 2
    with cassette_context(path, "replay"):  # later lines win
        async with run_context():
            assert (await effect("llm", {"q": "flaky"}, flaky))["text"] == "ok"


def test_cassette_lines_split_on_newline_only_and_later_lines_win(tmp_path):
    path = tmp_path / "c.jsonl"
    with cassette_context(path, "record") as session:
        session.put("a", "llm", {"text": "x\u2028y\x85z"})  # raw Unicode line separators are JSON string data
        session.put("b", "llm", {"text": "old"})
    with path.open("a", encoding="utf-8") as fh:  # hand-written, non-canonical key order
        fh.write('{"response": {"text": "new"}, "kind": "llm", "key": "b"}\n')
    with cassette_context(path, "replay") as session:
        assert session.get("a") == {"text": "x\u2028y\x85z"} and session.get("b") == {"text": "new"}


async def test_observer_bus_gates_events():
    events: list[dict] = []
    async with run_context() as ctx:
        assert not ctx.bus.active
        with node_frame("quiet", Leaf(), None):
            pass
    async with run_context(observers=[events.append]):
        with pytest.raises(ValueError), node_frame("loud", Leaf(), None):
            raise ValueError("boom")
    assert [e["type"] for e in events] == ["node_start", "node_end"]
    assert events[1]["frame"].status == "error" and "boom" in events[1]["frame"].error


def test_slots_survive_multiple_event_loops():
    async def use():
        async with SLOTS.acquire("gateways_ai", "h", "unknown-lane"):
            return SLOTS.acquire("gateways_ai", "h", "unknown-lane")

    first, second = asyncio.run(use()), asyncio.run(use())
    assert first is not second and first._value == 16


async def test_run_context_slots_override(monkeypatch):
    for raw, n in (("12", 12), ("0", 8), ("-3", 8), ("x", 8), ("", 8)):  # `OPERAD_KNOWLEDGE_SLOTS`: an int >= 1
        monkeypatch.setenv("OPERAD_KNOWLEDGE_SLOTS", raw)
        assert SlotRegistry().limits["knowledge"] == n
    mine = SlotRegistry({"knowledge": 1})  # explicit limits ignore the env
    assert mine.limits == {"knowledge": 1} and current_slots() is SLOTS
    async with run_context(slots=mine) as ctx:
        assert ctx.slots is current_slots() is mine
    async with run_context() as ctx:
        assert ctx.slots is SLOTS


async def test_prompt_prefix_stored_once_and_reconstructed():
    from pydantic import BaseModel

    from operad.core import Map
    from operad.core.operators import MapIn
    from tests.engine.conftest import FakeLeaf

    class T(BaseModel):
        text: str

    class Prompted(FakeLeaf):
        input, output, task = T, T, "static " * 1000

        async def forward(self, x):
            self.request(x)
            return x

    leaf = Prompted()
    out = await Map(leaf).invoke(MapIn[T](items=[T(text="a"), T(text="b")]))
    tr = out.trace
    (key,) = tr.prompt_registry
    frames = [f for f in tr.frames if f.prompt_cache_key]
    assert len(frames) == 2 and all("static" not in f.rendered_prompt for f in frames)
    req = leaf.request(T(text="b"))
    assert tr.full_prompt(frames[1]) == "\n\n".join(m["content"] for m in req.messages)
    back = WorkflowTrace.model_validate_json(tr.model_dump_json())
    assert back.prompt_registry == tr.prompt_registry and back.full_prompt(back.frames[2]) == tr.full_prompt(frames[1])


def test_new_frame_keeps_caller_values_field_order_and_fresh_defaults():
    from operad.runtime.trace import TraceFrame, new_frame

    kw = {"node_path": "a", "node_kind": "transform", "node_class": "X", "tool_calls": [{"name": "t"}], "cost_microusd": 3}
    frame = new_frame(**kw)
    assert frame.tool_calls == [{"name": "t"}] and frame.model_dump_json() == TraceFrame(**kw).model_dump_json()
    assert new_frame(**kw).effect_keys is not frame.effect_keys


async def test_cassette_isolates_dicts_and_replays_truncation_and_unknown_errors(tmp_path):
    path = tmp_path / "c.jsonl"

    async def truncated() -> dict:
        raise OutputTruncated("Out", 100, 100)

    async def fails() -> dict:
        raise GatewayError(7, "boom")

    with cassette_context(path, "record"):
        async with run_context():
            for call in (truncated, fails):
                with pytest.raises(GatewayError):
                    await effect("tool", {"q": call.__name__}, call)
    path.write_text(path.read_text().replace('"__error__":"GatewayError"', '"__error__":"Weird"'))
    with cassette_context(path, "replay"):
        async with run_context():
            with pytest.raises(GatewayError, match="truncated at max_output_tokens=100") as cut:
                await effect("tool", {"q": "truncated"}, truncated)  # a subclass replays as its recorded base
            with pytest.raises(GatewayError, match="^Weird: gateways_ai 7: boom$") as err:
                await effect("tool", {"q": "fails"}, fails)
    assert type(err.value) is type(cut.value) is GatewayError and err.value.status == 7
    s = CassetteSession(path, "record_missing")
    resp = {"text": "r", "items": [1]}
    s.put("k", "llm", resp)
    resp["items"].append(2)  # neither the stored nor a returned dict aliases a caller's
    s.get("k")["items"].append(3)
    assert s.get("k") == {"text": "r", "items": [1]}
    s.close()
    path.write_bytes(path.read_bytes() + b'{"key":"torn"')
    s = CassetteSession(path, "record")  # append-only: nothing is loaded, a torn tail still gets its own line
    s.put("k2", "llm", {"text": "x"})
    s.close()
    assert not s._entries.keys() - {"k2"} and path.read_text().endswith('{"key":"torn"\n{"key":"k2","kind":"llm","response":{"text":"x"}}\n')


def test_cassette_file_lock_lives_while_a_session_holds_it(tmp_path):
    a, b = CassetteSession(tmp_path / "c.jsonl"), CassetteSession(tmp_path / "x" / ".." / "c.jsonl")
    assert a._lock is b._lock and cassette._LOCKS[(tmp_path / "c.jsonl").resolve()] is a._lock
    del a, b
    gc.collect()  # weak values: no session, no entry
    assert (tmp_path / "c.jsonl").resolve() not in cassette._LOCKS


async def test_caller_identity_is_inherited_sent_as_headers_and_validated():
    assert outbound_headers() == {}
    tp = "00-0af7651916cd43dd8448eb211c80319c-b7ad6b7169203331-01"
    async with run_context(caller_scope="svc:predict", caller="u-1", traceparent=tp, tenant="t"):
        async with run_context(tracestate="k=v,a=b") as inner:
            assert outbound_headers() == {"X-Uthereal-Caller-Scope": "svc:predict", "x-uthereal-caller": "u-1",
                                          "traceparent": tp, "tracestate": "k=v,a=b"}  # fmt: skip
            assert inner.tenant == inner.trace.tenant == "t"
    for bad in ("u\r\nX-Evil: 1", "u\n", "\x00"):
        with pytest.raises(ValueError, match="invalid caller"):
            async with run_context(caller=bad):
                pass


def test_extract_strings_and_dump_json():
    from operad.core.llm import ImagePart
    from operad.utils import dump_json, extract_strings

    x = {"a": ["s", 1, True, (2.5, {"b": "t"})], "img": ImagePart(url="data:image/png;base64,AAAA")}
    assert list(extract_strings(x)) == ["s", "t", "data:image/png;base64,AAAA", "image/png", "auto"]
    assert dump_json({"é": 1, "a": None}) == '{"a":null,"é":1}'


def test_prime_once_is_true_once_per_key_and_records_it():
    from operad.runtime import prime_once
    from operad.runtime.context import _WARM

    assert prime_once(("m", "prime-once-test")) and not prime_once(("m", "prime-once-test"))
    assert ("m", "prime-once-test") in _WARM  # the process-wide set `prime_once` records keys in


@pytest.mark.parametrize(("exc", "external"), [
    (GatewayError(503, "x"), True), (GatewayError(500, "x"), True), (KnowledgeError(429, "x"), True),
    (KnowledgeError(408, "x"), True), (GatewayError(0, "ConnectError: refused"), True), (TimeoutError(), True),
    (httpx.ReadError("peer closed"), True), (httpx.ConnectTimeout("t"), True),
    (GatewayError(400, "x"), False), (KnowledgeError(404, "x"), False), (OutputTruncated("S", 10, 10), False),
    (CassetteMiss("k"), False), (ValueError("x"), False), (BuildError("invalid_spec", "x"), False),
    (BudgetExceeded("x"), False), (ApprovalRejected("n"), False), (WorkflowPaused("c", "n", None, "p"), False),
])  # fmt: skip
def test_is_external_error_truth_table(exc, external):
    assert is_external_error(exc) is external


def test_error_code_reads_through_the_fail_soft_note():  # OTLP uthereal.error.code of a fail-soft frame
    from operad.utils.errors import error_code

    assert error_code("external_service: KnowledgeError: knowledge 503: warming") == "upstream_unavailable"
    assert error_code("ValueError: bad") == "internal_error"


def test_caller_scope_header_cap_matches_foundry():
    from operad.runtime.context import _check_header

    assert _check_header("caller_scope", "s" * 16384) and _check_header("caller", "c" * 4096)
    for name, n in (("caller_scope", 16385), ("caller", 4097)):
        with pytest.raises(ValueError):
            _check_header(name, "x" * n)
