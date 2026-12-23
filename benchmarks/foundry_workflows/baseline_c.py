"""Gate 2 Baseline C: a blind post-hoc LLM rewriter in place of the seed's `VerifiedSynthesizer` (enterpriserag).

    uv run --no-sync python -m benchmarks.foundry_workflows.gates baseline-c

Arm V = the Gate 1 enterprise seed arm: its writer runs inside `VerifiedSynthesizer` ($0 `DraftAuditor`, a patch
turn only when the draft fails it: fast-finalize). Arm C = `blind(seed)`: the same writer drafts once, then
`BlindRewriter` always rewrites it from question + draft, NOT the evidence, with no audit. `gates.baseline_c` runs C
in V's cassette (identical retrieval) and writes the paired comparison.

Gate 4 Baseline C (03-BENCHMARK-PROTOCOL §4: a blind prompt rewrite, no blame isolation, no pullback), t2 generic:

    uv run --no-sync python -m benchmarks.foundry_workflows.baseline_c

`blind_rewrite` = ONE `RewriteAgent` call (fit's helper config) that rewrites the generic writer's `task` and `rules`
from the seed's train runs only: (question, answer, gold, critique) per failure, (question, answer) per pass. No blame,
no node views, no val, no demos, no growth cap; `apply_rewrite` (LeakageGuard, pinned lock, rule cap) writes the
same value into both writers. `main` evaluates that arm once on locked holdout66 in `cassettes/w8.t2-ragbench.jsonl`
(a copy of W7's: frozen retrieval), replays W7's seed and fitted holdout runs there at $0 (they must match
`w7_holdout_gate4` per sample), and writes `results/w8_holdout_gate4.t2-ragbench.json` = W7's fields + `blind` +
`fit_vs_blind`.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from pydantic import BaseModel

from benchmarks.foundry_workflows import datasets
from benchmarks.foundry_workflows.workflows import enterprise as ent
from benchmarks.foundry_workflows.workflows import t2
from operad.core import Agent, Configuration, Workflow
from operad.eval.evaluate import evaluate
from operad.optim.blamer import PASS_THRESHOLD, gold_answer_text, passed
from operad.optim.rewrite import _RULES_HINT, LeakageGuard, PinnedLock, RewriteAgent, RewriteInput, RewriteOutput, apply_rewrite
from operad.utils.cassette import cassette_context


class RewriteIn(BaseModel):
    question: str
    draft: str


class BlindRewriter(Agent):
    input, output = RewriteIn, ent.Answer
    role = "You are an expert editor who improves answers to questions."
    task = "Rewrite `draft` into a better final answer to `question`: clearer, more complete and more precise."
    rules = (
        "Keep every factual claim and every [C#] citation marker that the draft already makes.",
        "Reply with the final answer text only.",
    )
    config = Configuration(model="gpt-6-luna")


class BlindRevise(Workflow[ent.SynthIn, ent.Answer]):
    def __init__(self, writer: Agent) -> None:
        super().__init__()
        self.draft, self.rewrite = writer, BlindRewriter()

    def forward(self, x):
        return self.rewrite(question=x.question, draft=self.draft(x).answer)


def blind(seed: ent.EnterprisePolicyWorkflow) -> ent.EnterprisePolicyWorkflow:
    """Arm C: `seed` with its `VerifiedSynthesizer` replaced by `BlindRevise` over the same writer."""
    seed.answer = BlindRevise(seed.answer.loop.body.writer)
    return seed


# -- Gate 4: blind whole-workflow prompt rewrite (t2-ragbench generic) -----------------------------------------
SUITE, W7 = "t2-ragbench", "w7_"
WRITERS = ("solve.loop.body.writer", "deepen.otherwise.solve.loop.body.writer")


async def blind_rewrite(fr: Any, wf: Workflow) -> dict[str, Any]:
    """Rewrite `wf`'s writers in place from the seed's replayed train runs; return the rewrite record."""
    train, answers = datasets.load(SUITE, "train"), {}

    def record(ctx: Any) -> dict[str, Any]:
        answers[ctx.sample_id] = "" if ctx.predicted is None else ctx.predicted.answer
        return t2.to_record(ctx)

    seed = await (await fr.seed(SUITE)).abuild()
    async with fr.criterion(SUITE, record) as crit:
        with cassette_context(fr._cassette(SUITE), "replay", replay_errors=True):  # W7 recorded the seed's train runs
            sc = await evaluate(seed, train, crit, concurrency=8)
    ok = {x.id: passed(sc.outcomes[x.id], PASS_THRESHOLD) for x in train}
    q = lambda x: f"question: {x.input['question']}\nanswer: {answers[x.id]}"  # noqa: E731
    params = dict(wf.named_parameters())
    x = RewriteInput(
        parameter="writer.task + writer.rules", kind="task_and_rules",
        current_value=json.dumps({"task": params[f"{WRITERS[0]}.task"].read(), "rules": list(params[f"{WRITERS[0]}.rules"].read())}),
        critique=f"The workflow answers {sum(ok.values())} of {len(train)} train questions correctly (numeric exact match "
                 "within 0.5%, scale and sign aware). Rewrite the answer writer's prompt so that more answers are correct.",
        constraint=f"Return the complete new task in `text` (plain text) and the complete new rule list in `rules`. {_RULES_HINT}",
        failures=[f"{q(s)}\ngold answer: {gold_answer_text(s.expected)}\ncritique: {sc.outcomes[s.id].gradient.message}"
                  for s in train if not ok[s.id]],
        anchors=[q(s) for s in train if ok[s.id]],
    )  # fmt: skip
    with cassette_context(fr._cassette(SUITE), "record_missing", replay_errors=True):
        env = await (await RewriteAgent(config=fr.HELPER).abuild())(x)
    out = RewriteOutput.model_validate(env.response)
    guard, lock = LeakageGuard.from_samples(train), PinnedLock.capture(wf)
    for w in WRITERS:
        apply_rewrite(wf, f"{w}.task", out.text, guard=guard, lock=lock)
        apply_rewrite(wf, f"{w}.rules", list(out.rules), guard=guard, lock=lock)
    return {"train_seed_mean": round(sc.mean, 4), "train_seed_errors": sum("error" in o.tags for o in sc.outcomes.values()),
            "failures": len(x.failures), "anchors": len(x.anchors), "rewriter_config": fr.HELPER.model_dump(mode="json"),
            "rewriter_cost_microusd": env.cost_microusd, "task": out.text, "rules": list(out.rules),
            "prompt_chars": {"task": len(out.text), "rules": len("\n".join(out.rules))}}  # fmt: skip


async def main() -> None:
    from benchmarks.foundry_workflows import fit_runs as fr
    from operad.runtime.slots import SLOTS

    fr.PREFIX, fr.CASSETTE, fr.VARIANT = "w8_", "w8.t2-ragbench.jsonl", "generic"
    SLOTS.limits["knowledge"] = 2
    w7 = json.loads((fr.RESULTS / f"{W7}holdout_gate4.{SUITE}.json").read_text())
    st = json.loads((fr.RESULTS / f"{W7}fit_quality.{SUITE}.json").read_text())
    seed_h, s_side = await fr.split_run(await fr.seed(SUITE), SUITE, "holdout", "replay_holdout_seed", concurrency=8, mode="replay")
    fit = fr.with_values(await fr.seed(SUITE), st["final_values"], st["spec_digest"])
    fit_h, f_side = await fr.split_run(fit, SUITE, "holdout", "replay_holdout_fit_quality", baseline=seed_h, concurrency=8, mode="replay")
    w7_scores = {k: json.loads((fr.RESULTS / f"{W7}{n}.{SUITE}.holdout.json").read_text())["scores"]
                 for k, n in (("seed", "holdout_seed"), ("fit", "holdout_fit_quality"))}  # fmt: skip
    same = {"seed": seed_h.scores == w7_scores["seed"], "fit": fit_h.scores == w7_scores["fit"],
            "fit_vs_seed": fr.boot(fit_h.scores, seed_h.scores) == w7["fit_vs_seed"]}  # fmt: skip
    spent = s_side["live_spend"]["microusd"] + f_side["live_spend"]["microusd"]
    if not all(same.values()) or spent:
        raise SystemExit(f"W7 holdout replay is not identical at $0: {same}, {spent} µUSD")
    wf = await fr.seed(SUITE)
    rewrite = await blind_rewrite(fr, wf)
    print(json.dumps(rewrite, indent=1), flush=True)
    blind_h, b_side = await fr.split_run(wf, SUITE, "holdout", "baseline_c_blind", baseline=seed_h, concurrency=2)
    fr._write(f"holdout_gate4.{SUITE}.json", {
        **w7, "blind": b_side["card"], "fit_vs_blind": fr.boot(fit_h.scores, blind_h.scores),
        "blind_vs_seed": fr.boot(blind_h.scores, seed_h.scores),
        "live_spend": {**w7["live_spend"], "blind": b_side["live_spend"]},
        "judge_cost_microusd": {**w7["judge_cost_microusd"], "blind": b_side["judge_cost_microusd"]},
        "model_latency_ms": {**w7["model_latency_ms"], "blind": b_side["model_latency_ms"]},
        "fit_quality_source": f"results/{W7}fit_quality.{SUITE}.json", "w7_replay_identical": same,
        "baseline_c": {"design": "one blind RewriteAgent rewrite of both writers' task + rules from the seed's train runs; "
                                 "no blame, no val, no demos, no growth cap", **rewrite,
                       "leak_check": {p: v for p, v in fr.leak_check(wf, datasets.load(SUITE, "train")).items() if "writer" in p},
                       "spec_digest": wf._digest()},
    })  # fmt: skip
    print((fr.RESULTS / f"w8_holdout_gate4.{SUITE}.json").read_text()[:3000])


if __name__ == "__main__":
    asyncio.run(main())
