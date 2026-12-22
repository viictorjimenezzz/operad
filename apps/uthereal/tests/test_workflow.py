"""Artemis graph invariants: routing, the RAG fold chain, and cassette determinism."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from operad import cassette_context
from operad.optim.blamer import upstream

from apps_uthereal.schemas.workflow import ArtemisInput, DatasetEntry, WorkspaceMetadata
from apps_uthereal.workflow import build, leaf_paths
from tests.conftest import FakeRetrieval

RULES = [{"id": "r1", "intent_description": "implants"}, {"id": "r2", "intent_description": "billing"}]
PLAN = """reasoning: split by source
```json
[{"spec_id": "spec_b", "query": "beta protocol", "filter": {"labels": "beta"}},
 {"spec_id": "spec_a", "query": "alpha protocol", "satisfaction_criteria": "Find alpha."}]
```"""
RAG = {
    "ReasonerOutput": {"scratchpad": "", "rewritten_message": "What does the protocol say?", "route": "RAG_NEEDED",
                       "route_reasoning": "docs", "downstream_message": "implant protocol"},  # fmt: skip
    "RuleClassifierOutput": {"reason": "", "rule_ids": ["r1"]},
    "RetrievalOrchestratorOutput": {"text": PLAN},
    "EvidencePlannerOutput": {"claim_sequence": [{"claim_id": "c-0", "claim": "Torque is 35 Ncm.", "evidence": ["f-0", "f-1", "img-1"]}]},
    "FactFilterOutput": {"fact_ids": [0]},
    "RAGTalkerOutput": lambda x, _: {"text": f"Torque is 35 Ncm. {{{{c-0}}}} ({len(x['claim_sequences']['claims'])} claim)"},
}


def _input(message: str = "Hi", limit: int | None = 10000) -> ArtemisInput:
    entry = DatasetEntry(user_message=message, workspace_id="ws", id_tenant="t", context="Implant assistant.", character_limit=limit)
    return ArtemisInput(entry=entry, workspace=WorkspaceMetadata(rules=RULES, tags=["alpha", "beta"]))


def _facts(spec):
    return {"ds": [{"text": f"{spec.spec_id} fact"}, {"content": "second"}]}


def _ran(out) -> list[str]:
    return [f.node_path.rsplit(".", 1)[-1] for f in out.trace.frames if f.node_kind == "cognitive"]


@pytest.mark.parametrize(("safeguard", "message", "intent", "steps"), [
    ("yes", "Hi", "DIRECT_ANSWER", ["context_safeguard", "reasoner", "conv_talker"]),
    ("no", "Hi", "SAFEGUARD_REJECTED", ["context_safeguard", "safeguard_talker"]),
    ("exit", "Hi", "SAFEGUARD_REJECTED", ["context_safeguard", "safeguard_talker"]),
    ("yes", "x" * 20, "CHAR_LIMIT_REJECTED", []),
])  # fmt: skip
async def test_routing(root: Path, llm, safeguard: str, message: str, intent: str, steps: list[str]) -> None:
    llm.replies["ContextSafeguardResponse"] = {"reason": "r", "continue_field": safeguard, "category": "separate_domain"}
    out = await build(root)(_input(message, limit=10))
    a = out.response
    assert (a.intent_decision, _ran(out), a.references) == (intent, steps, None)
    assert a.final_step == (steps[-1] if steps else "char_limit")
    assert a.safeguard_category == ("separate_domain" if intent == "SAFEGUARD_REJECTED" else None)
    if not steps:
        assert a.utterance.startswith("Your message is too long (20/10 characters)")


async def test_rag_path_folds_specs_facts_and_references(root: Path, llm) -> None:
    llm.replies.update(RAG)
    retrieval = FakeRetrieval(_facts)
    wf = build(root, retrieval)
    out = await wf(_input("What does the protocol say?"))
    a = out.response
    assert _ran(out) == ["context_safeguard", "reasoner", "rule_classifier", "retrieval_orchestrator",
                         "evidence_planner", "fact_filter", "rag_talker"]  # fmt: skip
    assert (a.intent_decision, a.final_step, a.references) == ("RAG_NEEDED", "rag_talker", {"c-0": ["f-0", "img-1"]})
    assert a.utterance == "Torque is 35 Ncm. {{c-0}} (1 claim)"
    assert sorted(s.spec_id for s in retrieval.specs) == ["spec_a", "spec_b"]
    assert {s.spec_id: s.satisfaction_criteria for s in retrieval.specs}["spec_a"] == ["Find alpha."]
    paths = leaf_paths(wf)
    planner_in = out.trace.by_path(paths["evidence_planner"])[0].input_dump
    assert planner_in["query"] == "implant protocol" and "fact_id: f-0\ntext: spec_a fact" in planner_in["facts"]
    rules_in = out.trace.by_path(paths["retrieval_orchestrator"])[0].input_dump["rules"]
    assert json.loads(rules_in) == [RULES[0]]
    retrieve = next(f.node_path for f in out.trace.frames if f.node_kind == "platform")
    assert upstream(retrieve, out.trace, ("cognitive",)) == paths["retrieval_orchestrator"]  # blame credit flows back


async def test_cassette_replay_is_byte_stable(root: Path, llm, tmp_path: Path) -> None:
    llm.replies.update(RAG)
    path = tmp_path / "cassette.jsonl"
    with cassette_context(path, "record"):
        first = await build(root, FakeRetrieval(_facts))(_input("What does the protocol say?"))
    llm.replies.clear()  # any live LLM call now raises; retrieval has no client
    with cassette_context(path, "replay"):
        again = await build(root, None)(_input("What does the protocol say?"))
    assert again.response == first.response and again.hash_content == first.hash_content
    assert [(f.node_path, f.output_dump) for f in again.trace.frames] == [(f.node_path, f.output_dump) for f in first.trace.frames]
    kinds = [json.loads(line)["kind"] for line in path.read_text().splitlines()]
    assert kinds.count("llm") == 7 and kinds.count("knowledge_query") == 2
