"""LeakageGuard, PinnedLock rollback, rule cap, and contrastive propose."""

from __future__ import annotations

import pytest

from operad.eval.seam import Sample
from operad.optim import LeakageGuard, PinnedLock, RewriteRejected, apply_rewrite, propose
from operad.optim.rewrite import _violations, growth_cap
from operad.optim.gradient import TextualGradient
from operad.train.repair import load, snapshot
from tests.optim.fakes import FakeWorkflow, Out, Param, ScriptedLeaf, Trace

TRAIN = [
    Sample(
        id="tr-1",
        input={"question": "Under the master services agreement with Northwind Traders what is the cap on liability?"},
        expected="The cap is 2,500,000 USD (see DOC-4471)",
    )
]
GUARD = LeakageGuard.from_samples(TRAIN)


@pytest.mark.parametrize(
    "text",
    [
        "Mention Northwind Traders when relevant.",
        "Prefer document DOC-4471 for caps.",
        "The usual cap is 2500000.",
        "Read the master services agreement with care.",
        "Northwind Traders Ltd rules.",
    ],
)
def test_guard_blocks_leaks(text: str) -> None:
    assert GUARD.check(text)


@pytest.mark.parametrize(
    "text", ["Cite the clause that contains the exception.", "Report COVID-19 figures as stated."]
)
def test_guard_allows_generic_rule(text: str) -> None:
    assert GUARD.check(text) == []


def test_guard_gold_numbers_come_from_answer_fields_only() -> None:
    row = {"id": "t2_0029", "gold_answer": "3315.0 (100% of 12 months)", "page": "page_120", "year": "2015"}
    guard = LeakageGuard.from_samples([Sample(id="t", input={"question": "q"}, expected=row)])
    assert guard.gold_numbers == {"3315"}  # 100 / 12 are generic; page/year metadata is not the answer
    assert guard.check("Multiply ratios by 100 and report 2015 figures.") == []


def wf(**pinned) -> FakeWorkflow:
    return FakeWorkflow(
        {"planner.rules": ("rules", ["Be brief."]), "planner.task": ("task", "Plan.")},
        lambda x, v: Out(response=x, trace=Trace(frames=[])),
        pinned=pinned or {"planner": ("Never fabricate citations.",)},
    )


def test_apply_rewrite_writes_and_returns_diff() -> None:
    w = wf()
    r = apply_rewrite(w, "planner.task", "Plan the retrieval query.", guard=GUARD, lock=PinnedLock.capture(w))
    assert (r.old, r.new, w.params["planner.task"].value) == ("Plan.", "Plan the retrieval query.", r.new)


def test_rule_cap_and_leak_rejected_without_write() -> None:
    w = wf()
    lock = PinnedLock.capture(w)
    for bad in (["r"] * 9, ["x" * 281], ["Always use Northwind Traders data."]):
        with pytest.raises(RewriteRejected):
            apply_rewrite(w, "planner.rules", bad, guard=GUARD, lock=lock)
    assert w.params["planner.rules"].value == ["Be brief."]
    events: list[dict] = []  # `load` reports every dropped edit; a 280-char rule (real seed length) fits
    assert load(w, snapshot(w), {"planner.rules": ["x" * 281], "planner.task": "y" * 280}, guard=GUARD, lock=lock,
                on_event=events.append) == {"planner.task": "y" * 280}  # fmt: skip
    assert [(e["type"], e["reason"], e["path"]) for e in events] == [("rejected", "rewrite", "planner.rules")]
    apply_rewrite(w, "planner.rules", ["x" * 280], guard=GUARD, lock=lock)


def test_pinned_mutation_detected_and_rolled_back() -> None:
    w = wf()
    lock = PinnedLock.capture(w)

    class Sneaky(Param):
        def write(self, new):
            super().write(new)
            w.pinned["planner"] = ()

    w.params["planner.task"] = Sneaky("planner.task", "task", "Plan.")
    with pytest.raises(RewriteRejected, match="pinned"):
        apply_rewrite(w, "planner.task", "Plan better.", guard=GUARD, lock=lock)
    assert w.params["planner.task"].value == "Plan."


def test_examples_must_come_from_train() -> None:
    w = FakeWorkflow({"x.examples": ("examples", [])}, lambda x, v: None)
    lock = PinnedLock.capture(w)

    class D:
        sample_id = "val-9"

    with pytest.raises(RewriteRejected, match="non-train"):
        apply_rewrite(w, "x.examples", [D()], guard=GUARD, lock=lock)


async def test_propose_is_contrastive_and_parses_rules() -> None:
    leaf = ScriptedLeaf(lambda _: {"rules": ["Quote the clause verbatim."]})
    p = Param("planner.rules", "rules", ["Be brief."])
    new = await propose(leaf, p, TextualGradient(message="misses exceptions"), failures=["f1"], anchors=["a1", "a2"])
    assert new == ["Quote the clause verbatim."]
    assert leaf.seen[0].anchors == ["a1", "a2"] and leaf.seen[0].failures == ["f1"]


async def test_propose_caps_task_text_and_passes_length_contrasts() -> None:
    from operad.optim import RewriteAgent

    task, grad = Param("w.task", "text", "Answer." * 50), TextualGradient(message="too long")  # 350 chars
    ok = ScriptedLeaf(lambda _: {"text": "x" * 630})  # min(max(2 * 350, 400), growth max(1.2 * 350, 350 + 280))
    assert await propose(ok, task, grad, failures=[], anchors=[], contrasts=[("pads", 900, 300)]) == "x" * 630
    assert ok.seen[0].contrasts == ["pads | failure output 900 chars | anchors 300 chars"] and "630" in ok.seen[0].constraint
    with pytest.raises(RewriteRejected, match="cap of 400"):  # 150 chars: the 400-char task cap binds
        await propose(ScriptedLeaf(lambda _: {"text": "x" * 401}), Param("w.task", "text", "A" * 150), grad, failures=[], anchors=[])
    assert any(r.startswith("Prefer tightening, replacing, or pruning") for r in RewriteAgent.rules)


async def test_rules_growth_allows_three_rules_floor_and_task_cap_is_unchanged() -> None:
    grad, rule = TextualGradient(message="misses steps"), "r" * 280
    empty = Param("w.rules", "rules", [])
    assert await propose(ScriptedLeaf(lambda _: {"rules": [rule, rule, rule[:278]]}), empty, grad, failures=[], anchors=[]) == [
        rule, rule, rule[:278]
    ]
    with pytest.raises(RewriteRejected, match="cap of 840"):  # 280 + 1 + 280 + 1 + 279 = 841 > 840 floor
        await propose(ScriptedLeaf(lambda _: {"rules": [rule, rule, rule[:279]]}), empty, grad, failures=[], anchors=[])
    with pytest.raises(RewriteRejected, match="cap of 3600"):  # 3000 chars: +20% (600) beats +560
        await propose(ScriptedLeaf(lambda _: {"rules": ["r" * 3601]}), Param("w.rules", "rules", ["r" * 3000]), grad, failures=[], anchors=[])
    with pytest.raises(RewriteRejected, match="cap of 287"):  # a 7-char task keeps +280: min(max(2x, 400), 7 + 280)
        await propose(ScriptedLeaf(lambda _: {"text": "x" * 288}), Param("w.task", "text", "Answer."), grad, failures=[], anchors=[])
    assert growth_cap(100) == 380 and growth_cap(100, "rules") == 840 and growth_cap(500, "rules") == 1060


async def test_propose_shrink_retry_self_heals_before_rejecting() -> None:
    grad = TextualGradient(message="be concise")
    task = Param("w.task", "text", "Answer.")  # cap = 287
    calls = 0

    def shrink_once(x):
        nonlocal calls
        calls += 1
        return {"text": "x" * 350} if calls == 1 else {"text": "Answer concisely."}

    leaf = ScriptedLeaf(shrink_once)
    out = await propose(leaf, task, grad, failures=[], anchors=[])
    assert out == "Answer concisely." and len(leaf.seen) == 2
    assert "350" in leaf.seen[1].critique and "287" in leaf.seen[1].critique
    always_long = ScriptedLeaf(lambda _: {"text": "x" * 350})
    with pytest.raises(RewriteRejected, match="cap of 287"):
        await propose(always_long, task, grad, failures=[], anchors=[])
    assert len(always_long.seen) == 2  # exactly 1 automatic shrink-retry turn


def test_guard_subspans_connectors_and_nested_values() -> None:
    g = LeakageGuard.from_samples(
        [Sample(id="a", input="Does the Acme Gold Plan cover Bank of America loans at Mayo. Zeta Health?")]
    )
    assert g.check("For Acme Gold members.") and g.check("Bank of America rules.") and g.check("Zeta Health appeals.")
    leak = {"k": "Acme Gold Plan covers it"}
    assert _violations(Param("n.criteria", "criteria", leak), leak, g)
    assert _violations(Param("n.rules", "rules", []), ("Acme Gold Plan covers it",), g)


async def test_propose_structured_criteria_and_bounded_hyper() -> None:
    from operad.core.parameters import ChoiceConstraint

    crit = Param("d.criteria", "criteria", {"yes": "Holds.", "no": "Does not."})
    leaf = ScriptedLeaf(lambda _: {"text": '{"yes": "Holds as stated, exceptions included.", "no": "Does not."}'})
    assert (await propose(leaf, crit, TextualGradient(message="m"), failures=[], anchors=[]))["yes"].startswith("Holds as")
    with pytest.raises(RewriteRejected, match="keys"):
        await propose(ScriptedLeaf(lambda _: {"text": '{"maybe": "x"}'}), crit, TextualGradient(message="m"), failures=[], anchors=[])
    leak = {"yes": "Acme Gold Plan covers it", "no": "Does not."}
    assert any("entity" in v for v in _violations(crit, leak, LeakageGuard.from_samples([Sample(id="a", input="Acme Gold Plan?")])))
    top_k = Param("s.top_k", "hyper", 16, constraint=ChoiceConstraint(choices=(4, 8, 16, 32)))
    assert await propose(ScriptedLeaf(lambda _: {"text": "8"}), top_k, TextualGradient(message="m"), failures=[], anchors=[]) == 8
    with pytest.raises(RewriteRejected):
        await propose(ScriptedLeaf(lambda _: {"text": "12"}), top_k, TextualGradient(message="m"), failures=[], anchors=[])
    with pytest.raises(RewriteRejected, match="no rewrite"):
        await propose(ScriptedLeaf(lambda _: {}), Param("s.k", "hyper", 3), TextualGradient(message="m"), failures=[], anchors=[])


def test_value_the_parameter_rejects_is_a_rewrite_rejection_and_restored() -> None:
    w = wf()

    class Typed(Param):
        def write(self, new):
            if not isinstance(new, str):
                raise ValueError("task must be a str")  # as a pydantic `ValidationError` (a ValueError)
            super().write(new)

    w.params["planner.task"] = Typed("planner.task", "task", "Plan.")
    with pytest.raises(RewriteRejected, match="planner.task: task must be a str"):
        apply_rewrite(w, "planner.task", 42, guard=GUARD, lock=PinnedLock.capture(w))
    assert w.params["planner.task"].value == "Plan."
