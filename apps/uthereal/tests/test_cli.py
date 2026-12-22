"""The CLI loop end to end on the demo entry: run -> show -> feedback -> blame -> fix -> verify."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from operad.optim import BlameVerdict

from apps_uthereal.cli import Feedback, main
from apps_uthereal.leaves import LEAVES, load_leaves

DEMO = Path(__file__).parents[1] / "fixtures" / "entries" / "demo_entry.json"
CHATTY, TERSE = "Hello! Great question, let me unpack that.", "I answer maintenance and safety questions."
NEW_TASK = "Answer in one plain sentence. Never flatter the user."


def test_help_and_usage_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["--help"]) == 0
    out = capsys.readouterr().out
    assert all(c in out for c in ("run", "show", "feedback", "blame", "fix", "verify"))
    assert main(["run", "--entry", str(tmp_path / "missing.json")]) == 2
    assert "entry not found" in capsys.readouterr().err
    assert main(["show"]) == 2 and main(["show", "--run", "nope"]) == 2


@pytest.fixture
def demo(root: Path, llm, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A recorded DIRECT_ANSWER run whose conv_talker obeys its (patchable) task prompt."""
    monkeypatch.chdir(tmp_path)
    llm.replies["ConversationalTalkerOutput"] = lambda x, system: {"text": TERSE if NEW_TASK in system else CHATTY}
    llm.replies["JudgeOutput"] = lambda x, _: {"score": 0.2 if "Great question" in x["predicted"] else 1.0, "critique": "flattery"}
    llm.replies["RewriteOutput"] = {"text": NEW_TASK}
    assert main(["run", "--entry", str(DEMO), "--selfserve-root", str(root)]) == 0
    d = next((tmp_path / ".uthereal-runs").iterdir())
    assert main(["feedback", "--run", d.name, "--no-editor"]) == 0  # writes the template
    assert main(["blame", "--run", d.name]) == 2  # the template has no critique yet
    (d / "feedback.json").write_text(Feedback(critique="Too chatty; it flatters the user.", severity=0.8).model_dump_json())
    return d


def _yaml(root: Path) -> str:
    return (root / LEAVES["conv_talker"][0]).read_text()


def test_loop_blames_patches_writes_yaml_and_verifies_at_zero_cost(demo: Path, root: Path, llm, capsys) -> None:
    run, live = ["--run", demo.name[:6]], ["--selfserve-root", str(root)]
    assert main(["show", *run, "--frame", "conv_talker"]) == 0
    assert CHATTY in capsys.readouterr().out
    llm.replies["BlameDecision"] = lambda x, _: {
        "kind": "node", "node_path": next(n["path"] for n in x["nodes"] if n["path"].endswith("conv_talker")),
        "critique": "Be brief and never flatter.",
    }  # fmt: skip
    assert main(["blame", *run]) == 0
    verdict = BlameVerdict.model_validate_json((demo / "blame.json").read_text())
    assert verdict.kind == "node" and verdict.target_paths[0].endswith(".conv_talker")

    assert main(["fix", *run, *live, "--dry-run"]) == 0 and NEW_TASK not in _yaml(root)
    assert main(["fix", *run, *live]) == 0
    fix = json.loads((demo / "fix.json").read_text())
    assert fix["accepted"] and [d["path"] for d in fix["diff"]] == [f"{verdict.target_paths[0]}.task"]
    assert (fix["before_answer"], fix["after_answer"], fix["canary_mean"]) == (CHATTY, TERSE, 1.0)
    assert load_leaves(root)["conv_talker"].task == NEW_TASK

    calls = len(llm.calls)
    assert main(["verify", *run, *live]) == 0
    v = json.loads((demo / "verify.json").read_text())
    assert (v["before_answer"], v["after_answer"], v["rerecorded_steps"]) == (CHATTY, TERSE, [])
    assert len(llm.calls) == calls  # the reloaded YAML reproduces the patched prompt: pure replay


@pytest.mark.parametrize("case", ["abstain", "not_improved"])
def test_fix_leaves_yaml_untouched_without_an_improving_patch(demo: Path, root: Path, llm, case: str) -> None:
    before, run, live = _yaml(root), ["--run", demo.name], ["--selfserve-root", str(root)]
    if case == "abstain":
        (demo / "blame.json").write_text(BlameVerdict(kind="data_gap", rationale="evidence lacks it").model_dump_json())
    else:
        llm.replies["JudgeOutput"] = {"score": 0.2, "critique": "still bad"}
        assert main(["blame", *run, "--target", "conv_talker"]) == 0
    assert main(["fix", *run, *live]) == 1
    assert _yaml(root) == before and ("RewriteOutput" in llm.calls) is (case == "not_improved")
