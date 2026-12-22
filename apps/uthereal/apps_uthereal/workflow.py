"""Artemis (uthereal selfserve chat) as one declarative operad graph.

    start -> Guard(over_limit: reject_long
                  | context_safeguard -> Guard(continue == "yes":
                        reasoner -> Guard(route == DIRECT_ANSWER: conv_talker
                                         | rule_classifier -> retrieval_orchestrator -> Retrieve
                                           -> evidence_planner -> fact_filter -> rag_talker)
                      | safeguard_talker)) -> finish

Every step reads and returns the shared `Turn` state: a `Step` renders the leaf's typed input
from the turn (`Fn`), calls the YAML leaf, and folds its output back (`Fn`). The leaf is the
Step's child named after its step, so trace paths end in the step name (`...0.reasoner`).
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from operad import Fn, Guard, Module, Sequential, Workflow
from pydantic import BaseModel

from apps_uthereal.leaves import Leaf, load_leaves
from apps_uthereal.retrieval import RetrievalClient, retrieve
from apps_uthereal.schemas.evidence import EvidencePlannerInput, FactFilterInput
from apps_uthereal.schemas.reasoner import ReasonerInput
from apps_uthereal.schemas.retrieval import RetrievalResult, RetrievalSpecification
from apps_uthereal.schemas.rules import RetrievalOrchestratorInput, RuleClassifierInput
from apps_uthereal.schemas.safeguard import ContextSafeguardInput
from apps_uthereal.schemas.talker import (
    ConversationalTalkerInput,
    InteractionContext,
    RAGTalkerInput,
    SafeguardTalkerInput,
)
from apps_uthereal.schemas.workflow import ArtemisFinalAnswer, ArtemisInput

_DEFAULT_RULE = {
    "id": "default",
    "intent_description": "Retrieve relevant information and provide an accurate answer.",
    "knowhow": "Retrieve relevant information and provide an accurate answer.",
}
_DEFAULT_CRITERIA = ["Answer the user question accurately."]
_JSON_BLOCK = re.compile(r"```json\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)
_INTERACTION = "\n".join(f"{n}: {f.description or ''}" for n, f in InteractionContext.model_fields.items())
_SESSION = "\n".join([
    "user_information: Structured facts about the user from earlier turns.",
    "belief_summary: Narrative digest of claims previously shared.",
    "beliefs: Serialized active belief items from the conversation.",
])  # fmt: skip


class Turn(BaseModel):
    """Workflow state: the entry, then each step's contribution."""

    input_message: str = ""
    id_tenant: str = ""
    workspace_id: str = ""
    id_assistant: str = ""
    context: str = ""
    workspace_guide: str = ""
    exit_strategy: str = ""
    target_language: str = ""
    chat_history: str = ""
    session_memory_context: str = ""
    prior_beliefs_context: str = ""
    character_limit: int | None = None
    over_limit: bool = False
    workspace_rules: list[dict[str, Any]] = []
    workspace_tags: list[str] = []
    safeguard_decision: Literal["yes", "no", "exit"] | None = None
    safeguard_reason: str = ""
    safeguard_category: str = ""
    rewritten_message: str = ""
    downstream_message: str = ""
    route: Literal["DIRECT_ANSWER", "RAG_NEEDED"] | None = None
    route_reasoning: str = ""
    reasoner_scratchpad: str = ""
    matched_rules: list[dict[str, Any]] = []
    retrieval_specs: list[RetrievalSpecification] = []
    rag_results: list[RetrievalResult] = []
    collected_claims: dict[str, list[dict[str, Any]]] = {}
    references: dict[str, Any] | None = None
    utterance: str = ""
    final_step: str = ""
    intent_decision: Literal["DIRECT_ANSWER", "RAG_NEEDED", "SAFEGUARD_REJECTED", "CHAR_LIMIT_REJECTED"] | None = None

    @property
    def message(self) -> str:  # what talkers answer
        return self.rewritten_message or self.input_message

    @property
    def query(self) -> str:  # what retrieval searches for
        return self.downstream_message or self.rewritten_message or self.input_message

    def but(self, **update: Any) -> Turn:
        return self.model_copy(update=update)


class Fold(BaseModel):
    turn: Turn
    out: Any


# -- start / finish ---------------------------------------------------------------------------
def start(x: ArtemisInput) -> Turn:
    e, w = x.entry, x.workspace
    return Turn(
        input_message=e.user_message,
        id_tenant=e.id_tenant or w.id_tenant,
        workspace_id=e.workspace_id or w.workspace_id,
        id_assistant=e.id_assistant or w.id_assistant,
        context=e.context,
        workspace_guide=e.workspace_guide,
        exit_strategy=e.exit_strategy,
        target_language=e.target_language,
        chat_history=e.chat_history,
        session_memory_context=e.session_memory_context,
        prior_beliefs_context=e.prior_beliefs_context,
        character_limit=e.character_limit,
        over_limit=e.character_limit is not None and len(e.user_message) > e.character_limit,
        workspace_rules=[dict(r) for r in w.rules],
        workspace_tags=list(w.tags),
    )


def reject_long(t: Turn) -> Turn:
    n, limit = len(t.input_message), t.character_limit
    text = (f"Your message is too long ({n}/{limit} characters). "
            f"Please shorten it to {limit} characters or fewer and try again.")  # fmt: skip
    return t.but(utterance=text, intent_decision="CHAR_LIMIT_REJECTED", final_step="char_limit")


def finish(t: Turn) -> ArtemisFinalAnswer:
    intent = t.intent_decision or "DIRECT_ANSWER"
    return ArtemisFinalAnswer(
        utterance=t.utterance,
        references=t.references if intent == "RAG_NEEDED" else None,
        intent_decision=intent,
        safeguard_category=t.safeguard_category if intent == "SAFEGUARD_REJECTED" else None,
        final_step=t.final_step,
    )


# -- renders: Turn -> leaf input --------------------------------------------------------------
def _json(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _facts(results: Sequence[RetrievalResult]) -> list[tuple[int, str, str]]:
    """(fact index, datasource id, text) in deterministic spec/datasource order."""
    out: list[tuple[int, str, str]] = []
    for r in sorted(results, key=lambda r: r.spec_id):
        for ds in sorted(r.text_rag_results):
            for fact in r.text_rag_results[ds]:
                texts = [v.strip() for k in ("text", "content", "body", "value") if isinstance(v := fact.get(k), str) and v.strip()]
                out.append((len(out), ds, texts[0] if texts else _json(fact)))
    return out


def in_context_safeguard(t: Turn) -> ContextSafeguardInput:
    return ContextSafeguardInput(context=t.context, recent_chat_history=t.chat_history, exit_strategy=t.exit_strategy,
                                 message=t.input_message)  # fmt: skip


def in_safeguard_talker(t: Turn) -> SafeguardTalkerInput:
    reason = f"{t.safeguard_reason or 'request is not allowed'} ({t.safeguard_category or 'generic_off_topic'})"
    return SafeguardTalkerInput(
        target_language=t.target_language, context=t.context, workspace_guide=t.workspace_guide,
        interaction_context=_INTERACTION, recent_chat_history=t.chat_history, exit_strategy=t.exit_strategy,
        safeguard_reason=reason, message=t.input_message,
    )  # fmt: skip


def in_reasoner(t: Turn) -> ReasonerInput:
    return ReasonerInput(
        context=t.context, interaction_context=_INTERACTION, session_context=_SESSION, workspace_guide=t.workspace_guide,
        user_information=t.session_memory_context, beliefs_json=t.prior_beliefs_context,
        belief_summary=t.prior_beliefs_context, chat_history=t.chat_history, user_message=t.input_message,
    )  # fmt: skip


def in_conv_talker(t: Turn) -> ConversationalTalkerInput:
    return ConversationalTalkerInput(
        target_language=t.target_language, workspace_guide=t.workspace_guide, context=t.context,
        interaction_context=_INTERACTION, session_context=_SESSION, user_information=t.session_memory_context,
        beliefs=t.prior_beliefs_context, belief_summary=t.prior_beliefs_context, message=t.message,
    )  # fmt: skip


def in_rule_classifier(t: Turn) -> RuleClassifierInput:
    return RuleClassifierInput(rules_list=_json(t.workspace_rules), query=t.query)


def in_retrieval_orchestrator(t: Turn) -> RetrievalOrchestratorInput:
    return RetrievalOrchestratorInput(all_labels=_json(t.workspace_tags), query=t.query, rules=_json(t.matched_rules))


def in_evidence_planner(t: Turn) -> EvidencePlannerInput:
    by_ds: dict[str, list[str]] = {}
    for i, ds, text in _facts(t.rag_results):
        by_ds.setdefault(ds, []).append(f"fact_id: f-{i}\ntext: {text}\n")
    facts = "\n\n".join("\n".join([f"datasource_id: {ds}", "datasource_summary: ", "", *by_ds[ds]]).strip() for ds in sorted(by_ds))
    return EvidencePlannerInput(query=t.query, facts=facts)


def in_fact_filter(t: Turn) -> FactFilterInput:
    return FactFilterInput(facts="\n".join(f"fact_id: {i}\ntext: {text}\n" for i, _, text in _facts(t.rag_results)).strip(),
                           query=t.query)  # fmt: skip


def in_rag_talker(t: Turn) -> RAGTalkerInput:
    return RAGTalkerInput(
        interaction_context=_INTERACTION, session_context=_SESSION, context=t.context, workspace_guide=t.workspace_guide,
        target_language=t.target_language, user_information=t.session_memory_context,
        belief_summary=t.prior_beliefs_context, beliefs=t.prior_beliefs_context, message=t.message,
        matched_rules=_json(t.matched_rules), claim_sequences=t.collected_claims,
    )  # fmt: skip


# -- folds: (Turn, leaf output) -> Turn -------------------------------------------------------
def out_context_safeguard(f: Fold) -> Turn:
    o = f.out
    return f.turn.but(safeguard_decision=o.continue_field, safeguard_reason=o.reason, safeguard_category=o.category)


def out_safeguard_talker(f: Fold) -> Turn:
    return f.turn.but(utterance=f.out.text, intent_decision="SAFEGUARD_REJECTED", final_step="safeguard_talker")


def out_reasoner(f: Fold) -> Turn:
    o = f.out
    return f.turn.but(reasoner_scratchpad=o.scratchpad, rewritten_message=o.rewritten_message,
                      downstream_message=o.downstream_message, route=o.route, route_reasoning=o.route_reasoning)  # fmt: skip


def out_conv_talker(f: Fold) -> Turn:
    return f.turn.but(utterance=f.out.text, intent_decision="DIRECT_ANSWER", final_step="conv_talker")


def out_rule_classifier(f: Fold) -> Turn:
    rules, ids = f.turn.workspace_rules, {str(i) for i in f.out.rule_ids}
    matched = [r for n, r in enumerate(rules, 1) if str(r.get("id", r.get("rule_id", ""))) in ids or str(n) in ids]
    return f.turn.but(intent_decision="RAG_NEEDED", matched_rules=matched or [dict(_DEFAULT_RULE)])


def _spec(i: int, item: Mapping[str, Any], query: str) -> RetrievalSpecification:
    crit = item.get("satisfaction_criteria")
    crit = [crit] if isinstance(crit, str) else crit if isinstance(crit, list) else []
    filt = item.get("metadata_filter", item.get("filter"))
    return RetrievalSpecification(
        spec_id=str(item.get("spec_id") or f"spec_{i}"),
        intent=str(item.get("intent") or item.get("query") or query),
        satisfaction_criteria=[str(c).strip() for c in crit if str(c).strip()] or _DEFAULT_CRITERIA,
        filter=dict(filt) if isinstance(filt, Mapping) else {},
    )


def out_retrieval_orchestrator(f: Fold) -> Turn:
    """Parse the orchestrator's JSON plan (optionally fenced) into specs; one default spec if none parse."""
    text = f.out.text.strip()
    if m := _JSON_BLOCK.search(text):
        text = m.group(1).strip()
    try:
        plan = json.loads(text)
    except json.JSONDecodeError:
        plan = []
    items = [plan] if isinstance(plan, Mapping) else plan if isinstance(plan, list) else []
    specs = [_spec(i, x, f.turn.query) for i, x in enumerate(x for x in items if isinstance(x, Mapping))]
    return f.turn.but(retrieval_specs=specs or [_spec(0, {}, f.turn.query)])


def out_evidence_planner(f: Fold) -> Turn:
    claims = [c.model_dump(mode="json") for c in f.out.claim_sequence]
    refs = {c["claim_id"]: list(c["evidence"]) for c in claims if c["claim_id"]}
    return f.turn.but(collected_claims={"claims": claims}, references=refs)


def out_fact_filter(f: Fold) -> Turn:
    """Drop `f-<id>` evidence the filter did not keep (other evidence stays); keep everything if it kept none."""
    keep = {f"f-{i}" for i in f.out.fact_ids}
    if not keep:
        return f.turn

    def ok(evidence: list[str]) -> list[str]:
        return [e for e in evidence if not e.startswith("f-") or e in keep]

    t = f.turn
    claims = {g: [{**c, "evidence": ok(c["evidence"])} for c in cs] for g, cs in t.collected_claims.items()}
    return t.but(collected_claims=claims, references=None if t.references is None else {k: ok(v) for k, v in t.references.items()})


def out_rag_talker(f: Fold) -> Turn:
    return f.turn.but(utterance=f.out.text, final_step="rag_talker")


# -- composites --------------------------------------------------------------------------------
class Step(Workflow[Turn, Turn]):
    """`render(turn) -> leaf -> fold(turn, out)`; the leaf is the child named `name`."""

    def __init__(self, name: str, leaf: Module, render: Callable[[Turn], BaseModel], fold: Callable[[Fold], Turn]) -> None:
        super().__init__()
        self.render = Fn(render, input=Turn, output=leaf.input)
        setattr(self, name, leaf)
        self.fold = Fn(fold, input=Fold, output=Turn)
        self._leaf = name

    def forward(self, t):
        return self.fold(turn=t, out=getattr(self, self._leaf)(self.render(t)))


class Retrieve(Module[Turn, Turn]):
    """Platform node: run every planned spec concurrently through the injectable `RetrievalClient`."""

    node_kind = "platform"

    def __init__(self, client: RetrievalClient | None) -> None:
        super().__init__()
        self.client = client

    async def forward(self, t: Turn) -> Turn:
        ids = {"id_tenant": t.id_tenant, "id_workspace": t.workspace_id, "id_assistant": t.id_assistant}
        results = await asyncio.gather(*(retrieve(self.client, s, ids) for s in t.retrieval_specs))
        return t.but(rag_results=sorted(results, key=lambda r: r.spec_id))


class Artemis(Workflow[ArtemisInput, ArtemisFinalAnswer]):
    def __init__(self, leaves: Mapping[str, Module], retrieval: RetrievalClient | None = None) -> None:
        super().__init__()
        ns = globals()  # each leaf binds to `in_<name>` / `out_<name>` above

        def step(name: str) -> Step:
            return Step(name, leaves[name], ns[f"in_{name}"], ns[f"out_{name}"])

        rag = Sequential(step("rule_classifier"), step("retrieval_orchestrator"), Retrieve(retrieval),
                         step("evidence_planner"), step("fact_filter"), step("rag_talker"))  # fmt: skip
        answer = Sequential(step("reasoner"), Guard(lambda t: t.route == "DIRECT_ANSWER", then=step("conv_talker"), otherwise=rag))
        chat = Sequential(step("context_safeguard"),
                          Guard(lambda t: t.safeguard_decision == "yes", then=answer, otherwise=step("safeguard_talker")))  # fmt: skip
        self.start = Fn(start, input=ArtemisInput, output=Turn)
        self.gate = Guard(lambda t: t.over_limit, then=Fn(reject_long, input=Turn, output=Turn), otherwise=chat)
        self.finish = Fn(finish, input=Turn, output=ArtemisFinalAnswer)

    def forward(self, x):
        return self.finish(self.gate(self.start(x)))


def build(root: Path, retrieval: RetrievalClient | None = None) -> Artemis:
    return Artemis(load_leaves(root), retrieval).build()


def leaf_paths(wf: Module) -> dict[str, str]:
    """Step name -> node path of every YAML leaf (`reasoner` -> `gate.otherwise.1.then.0.reasoner`)."""
    return {p.rsplit(".", 1)[-1]: p for p, m in wf.named_modules() if isinstance(m, Leaf)}
