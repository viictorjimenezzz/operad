"""CLI: inspect / replay over a saved bundle and a cassette recorded in-test."""

from __future__ import annotations

import asyncio
import json

from pydantic import BaseModel

from operad.cli import main
from operad.runtime import effect
from operad.utils.cassette import cassette_context
from tests.engine.conftest import FakeLeaf


class Q(BaseModel):
    text: str


class A(BaseModel):
    text: str


class Fetch(FakeLeaf):
    input, output = Q, A
    task = "Fetch."

    async def forward(self, x):
        async def call():
            return {"text": x.text.upper(), "cost_microusd": 7}

        return A(text=(await effect("llm", {"q": x.text}, call))["text"])


def test_inspect_and_tamper(tmp_path, capsys):
    wf = Fetch()
    path = wf.save(tmp_path / "wf.json")
    assert main(["inspect", str(path), "--mermaid"]) == 0
    out = capsys.readouterr().out
    assert wf.summary() in out and wf.spec_digest in out and "pinned_rules:" in out and "mermaid" in out
    assert '"max_llm_calls": 2' in out.partition("envelope: ")[2]
    path.write_text(path.read_text().replace("Fetch.", "Evil.", 1))
    assert main(["inspect", str(path)]) == 1
    assert "schema_drift" in capsys.readouterr().err


def test_replay_and_miss(tmp_path, capsys):
    path, cas = tmp_path / "wf.json", tmp_path / "c.jsonl"
    wf = Fetch()
    wf.save(path)
    with cassette_context(cas, "record"):
        asyncio.run(wf.invoke({"text": "hi"}))
    assert main(["replay", str(path), str(cas), "--input", '{"text": "hi"}', "--json"]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["response"] == {"text": "HI"} and got["spec_digest"] == wf.spec_digest
    assert got["replayed_cost_microusd"] == 7  # the recorded spend, served at $0
    assert main(["replay", str(path), str(cas), "--input", '{"text": "other"}']) == 1
    assert "cassette miss" in capsys.readouterr().err


def test_replay_bad_input_and_missing_files_exit_2(tmp_path, capsys):
    path, cas = Fetch().save(tmp_path / "wf.json"), tmp_path / "c.jsonl"
    cas.touch()
    for args, err in (([str(path), str(cas), "--input", "{bad"], "not valid JSON"),
                      ([str(path), str(tmp_path / "none.jsonl"), "--input", "{}"], "cassette file not found"),
                      ([str(tmp_path / "none.json"), str(cas), "--input", "{}"], "No such file"),
                      ([str(path), str(cas), "--input", '{"txt": 1}'], "validation error")):  # fmt: skip
        assert main(["replay", *args]) == 2
        assert err in capsys.readouterr().err
