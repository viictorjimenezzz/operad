"""YAML <-> Leaf round trip: a prompt survives load -> edit -> dump -> load exactly."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from operad.core.render import static_prefix
from pydantic import BaseModel

from apps_uthereal.leaves import LoaderError, dump_leaf, load_leaf, load_leaves
from tests.conftest import YAMLS


class FakeIn(BaseModel):
    question: str = ""


class FakeOut(BaseModel):
    answer: str = ""


def test_yaml_round_trip_keeps_the_prompt_and_the_file(tmp_path: Path) -> None:
    src = tmp_path / "leaf.yaml"
    shutil.copy(YAMLS / "fake_leaf.yaml", src)
    leaf = load_leaf(src, FakeIn, FakeOut)
    assert (leaf.role, leaf.task, leaf.style, leaf.rules) == (
        "You are a fake.\n", "Do fake things.", "Output a fake answer.", ("Always be fake.", "Never be real."))
    assert leaf.config.model == "fast" and leaf.examples[0].input == FakeIn(question="What is fake?")

    before = src.read_bytes()
    dump_leaf(leaf)
    assert src.read_bytes() == before  # unchanged -> byte-identical

    leaf.task = "Do fake things.\nThen double-check."
    leaf.rules = ["Always be fake."]
    dump_leaf(leaf)
    back = load_leaf(src, FakeIn, FakeOut)
    assert static_prefix(back)[0] == static_prefix(leaf)[0]  # the exact system prompt round-trips
    text = src.read_text()
    assert "# fixture comment" in text and "# prompt comment" in text and "tracer_inputs:" in text
    assert "task: |-\n    Do fake things.\n    Then double-check." in text and 'closure: "Output a fake answer."' in text


def test_selfserve_leaves_load_with_typed_examples(root: Path) -> None:
    leaves = load_leaves(root)
    assert len(leaves) == 9 and all(leaf.source.is_file() for leaf in leaves.values())
    assert leaves["reasoner"].examples and leaves["conv_talker"].examples[0].output.text.startswith("Hello!")
    assert leaves["evidence_planner"].config.model == "thinking_high"


def test_unknown_tier_is_a_loader_error(tmp_path: Path) -> None:
    src = tmp_path / "leaf.yaml"
    src.write_text("config:\n  llm_tier: slow\nprompt:\n  role: r\n  task: t\n")
    with pytest.raises(LoaderError) as e:
        load_leaf(src, FakeIn, FakeOut)
    assert (e.value.reason, e.value.details) == ("unknown_tier", {"tier": "slow"})
