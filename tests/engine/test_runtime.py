"""Runtime invariants: run isolation, fail-closed budget, cassette modes, observer gating, slots."""

from __future__ import annotations

import asyncio

import pytest

from operad.runtime import SLOTS, current_context, effect, node_frame, run_context
from operad.runtime.fanout import gather
from operad.utils.cassette import cassette_context
from operad.utils.errors import BudgetExceeded, CassetteMiss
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
