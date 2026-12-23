"""`apps-uthereal`: run -> show -> feedback -> blame -> fix -> verify, one directory per entry.

    .uthereal-runs/<entry_id>/
        input.json      ArtemisInput (entry + workspace metadata)
        run.json        operad WorkflowOutput (answer + WorkflowTrace)
        cassette.jsonl  every LLM and retrieval effect (operad cassette)
        feedback.json   human critique          blame.json  operad BlameVerdict
        fix.json        repair outcome + diff   verify.json re-run from the YAMLs on disk

`blame` is `operad.optim.Blamer`; `fix` is `operad.train.repair` (patch only the blamed leaf's
`task`, keep it only if a judge scores the patched answer higher), then writes the YAML back.
"""

from __future__ import annotations

import argparse
import asyncio
import difflib
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from operad import CassetteMiss, WorkflowOutput, cassette_context
from operad.eval import EvalContext, EvalOutcome, Sample
from operad.optim import Blamer, BlamerAgent, BlameVerdict, LeakageGuard, RewriteAgent, TextualGradient
from operad.optim.losses import RubricJudge, RubricJudgeLoss
from operad.train import repair
from operad.utils.errors import GatewayError, error_text
from operad.utils.files import atomic_write
from operad.utils.text import dump_json
from pydantic import BaseModel, Field

from apps_uthereal.leaves import LEAVES, LoaderError, dump_leaf, tier_to_config
from apps_uthereal.retrieval import HttpRetrieval, RetrievalError, workspace_metadata
from apps_uthereal.schemas.workflow import ArtemisFinalAnswer, ArtemisInput, DatasetEntry, WorkspaceMetadata
from apps_uthereal.workflow import build

DEFAULT_ROOT = Path.home() / "Documents/uthereal/uthereal-src/uthereal_workflow/agentic_workflows/chat/selfserve"
# Domain routing knowledge appended to the library BlamerAgent rules.
BLAME_RULES = (
    "Step names are the last segment of node_path.",
    "Wrong route (a greeting sent to retrieval, a document question answered directly): blame `reasoner`.",
    "Wrongful refusal or wrongful pass: blame `context_safeguard`; right refusal, poor wording: `safeguard_talker`.",
    "Right route but poor direct-answer wording or style: blame `conv_talker`.",
    "Wrong rules selected: blame `rule_classifier`; wrong retrieval query or filter: `retrieval_orchestrator`.",
    "Relevant facts dropped or bad facts kept: blame `fact_filter`; claims not backed by facts: `evidence_planner`.",
    "Plausible evidence but broken citations or unsupported wording in the answer: blame `rag_talker`.",
)
Output = WorkflowOutput[ArtemisFinalAnswer]


class UsageError(Exception):
    pass


class Feedback(BaseModel):
    critique: str = Field(description="What is wrong with the answer (required).")
    desired_behavior: str = ""
    target: str | None = Field(default=None, description="Step to blame; null lets the Blamer decide.")
    severity: float = Field(default=1.0, ge=0.0, le=1.0)

    @property
    def text(self) -> str:
        return self.critique + (f"\nDesired behavior: {self.desired_behavior}" if self.desired_behavior else "")


@dataclass(frozen=True)
class StoredVerdict(Blamer):
    """`repair` blamer seam: replay the verdict `blame` already wrote (human-reviewable, editable)."""

    verdict: BlameVerdict | None = None

    async def blame(self, *_: Any, **__: Any) -> BlameVerdict:
        return self.verdict  # type: ignore[return-value]


# -- helpers ------------------------------------------------------------------------------------
def _runs() -> Path:
    return Path.cwd() / ".uthereal-runs"


def _run_dir(prefix: str) -> Path:
    hits = [p.parent for p in sorted(_runs().glob("*/run.json")) if prefix and p.parent.name.startswith(prefix)]
    if len(hits) != 1:
        raise UsageError(f"{'ambiguous' if hits else 'no'} run for {prefix!r}")
    return hits[0]


def _root(a: argparse.Namespace) -> Path:
    root = (a.selfserve_root or Path(os.environ.get("UTHEREAL_SELFSERVE_ROOT") or DEFAULT_ROOT)).expanduser()
    if not root.exists():
        raise UsageError("selfserve root not found; pass --selfserve-root")
    return root


def _client(a: argparse.Namespace) -> HttpRetrieval | None:
    url = a.rag_base_url or os.environ.get("UTHEREAL_RAG_URL")
    return HttpRetrieval(url) if url else None


def _write(path: Path, data: Any) -> None:
    text = data.model_dump_json(indent=2) if isinstance(data, BaseModel) else json.dumps(data, ensure_ascii=False, indent=2)
    atomic_write(path, text + "\n")


def _output(d: Path) -> Output:
    return Output.model_validate_json((d / "run.json").read_text(encoding="utf-8"))


def _input(d: Path) -> ArtemisInput:
    return ArtemisInput.model_validate_json((d / "input.json").read_text(encoding="utf-8"))


def _feedback(d: Path) -> Feedback:
    path = d / "feedback.json"
    if not path.exists():
        raise UsageError(f"no feedback; run `apps-uthereal feedback --run {d.name}` first")
    fb = Feedback.model_validate_json(path.read_text(encoding="utf-8"))
    if not fb.critique.strip():
        raise UsageError(f"{path}: critique is required")
    if fb.target is not None and fb.target not in LEAVES:
        raise UsageError(f"{path}: unknown target {fb.target!r}; steps: {', '.join(LEAVES)}")
    return fb


def _step(path: str) -> str:
    return path.rsplit(".", 1)[-1]


def _clip(v: Any, n: int = 600) -> str:
    s = dump_json(v)
    return s if len(s) <= n else f"{s[:n]}...[{len(s)} chars]"


# -- commands -----------------------------------------------------------------------------------
async def cmd_run(a: argparse.Namespace) -> int:
    if not a.entry.exists():
        raise UsageError(f"entry not found: {a.entry}")
    raw = json.loads(a.entry.read_text(encoding="utf-8"))
    entry = DatasetEntry.model_validate(raw)
    client, d = _client(a), _runs() / str(entry.entry_id)
    wf = build(_root(a), client)
    d.mkdir(parents=True, exist_ok=True)
    ids = {"workspace_id": entry.workspace_id, "id_tenant": entry.id_tenant, "id_assistant": entry.id_assistant}
    with cassette_context(d / "cassette.jsonl", a.cassette_mode):
        if isinstance(raw.get("workspace"), dict):
            workspace = WorkspaceMetadata.model_validate({**ids, **raw["workspace"]})
        else:
            try:  # rules + tags for the retrieval leaves; a stub when no service (or recording) has them
                workspace = await workspace_metadata(client, entry)
            except (RetrievalError, CassetteMiss):
                workspace = WorkspaceMetadata(**ids)
        x = ArtemisInput(entry=entry, workspace=workspace)
        out = await wf(x)
    _write(d / "input.json", x)
    _write(d / "run.json", out)
    print(f"entry_id={entry.entry_id} run_id={out.run_id}\n{out.response.utterance}")
    return 0


def cmd_show(a: argparse.Namespace) -> int:
    d = _run_dir(a.run)
    out = _output(d)
    r = out.response
    lines = [f"entry_id: {d.name}", f"run_id: {out.run_id}", f"intent_decision: {r.intent_decision}",
             f"final_step: {r.final_step}", f"answer: {r.utterance}"]  # fmt: skip
    for f in out.trace.frames:
        if f.node_kind in ("cognitive", "platform") and a.frame in (None, _step(f.node_path)):
            lines += ["", f"[{f.node_path}] {f.node_class} {f.latency_ms:.0f}ms",
                      f"input: {_clip(f.input_dump)}", f"output: {_clip(f.output_dump)}"]  # fmt: skip
    print("\n".join(lines))
    return 0


def cmd_feedback(a: argparse.Namespace) -> int:
    d = _run_dir(a.run)
    path = d / "feedback.json"
    print(_output(d).response.utterance)
    created = not path.exists()
    if created:
        _write(path, Feedback(critique=""))
        if a.no_editor:
            return 0
    if not a.no_editor:
        subprocess.run([os.environ.get("EDITOR", "vi"), str(path)], check=False)
    _feedback(d)
    return 0


async def cmd_blame(a: argparse.Namespace) -> int:
    d = _run_dir(a.run)
    out, fb = _output(d), _feedback(d)
    target = a.target or fb.target
    if target:
        ran = {_step(f.node_path): f.node_path for f in out.trace.frames if f.node_kind == "cognitive"}
        if target not in ran:
            raise UsageError(f"{target!r} did not run; ran: {', '.join(ran)}")
        p = ran[target]
        verdict = BlameVerdict(kind="node", target_paths=[p], targeted_critiques={p: fb.text},
                               rationale=f"human target {target}", severity=fb.severity)  # fmt: skip
    else:
        ctx = EvalContext(sample_id=d.name, input=_input(d), predicted=out.response, trace=out.trace)
        outcome = EvalOutcome(score=1.0 - fb.severity, gradient=TextualGradient(message=fb.text, severity=fb.severity))
        llm = BlamerAgent(config=tier_to_config("thinking_high"), rules=(*BlamerAgent.rules, *BLAME_RULES))
        with cassette_context(d / "cassette.jsonl"):
            verdict = await Blamer(llm=llm).blame(ctx, outcome, critique=fb.text)
    _write(d / "blame.json", verdict)
    print(verdict.model_dump_json(indent=2))
    return 0


async def cmd_fix(a: argparse.Namespace) -> int:
    d = _run_dir(a.run)
    fb, x = _feedback(d), _input(d)
    if not (d / "blame.json").exists():
        raise UsageError(f"no blame; run `apps-uthereal blame --run {d.name}` first")
    verdict = BlameVerdict.model_validate_json((d / "blame.json").read_text(encoding="utf-8"))
    if verdict.kind != "node":
        print(f"blame abstained ({verdict.kind}): {verdict.rationale}", file=sys.stderr)
        return 1
    wf = build(_root(a), _client(a)).mark_trainable("*.task")  # rules: selfserve lists exceed operad's 8 x 160-char rule cap
    sample, cfg = Sample(id=d.name, input=x), tier_to_config("thinking_low")
    judge = RubricJudgeLoss(RubricJudge(config=cfg), f"The answer must resolve this human critique:\n{fb.text}")
    rep = await repair(  # upstream of the patched leaf replays from the run's cassette at $0
        wf, sample, criterion=judge, blamer=StoredVerdict(verdict=verdict), rewriter=RewriteAgent(config=cfg),
        guard=LeakageGuard.from_samples([Sample(id=d.name, input=x.entry.user_message)]), canary=[sample],
        cassette_path=d / "cassette.jsonl",
    )  # fmt: skip
    modules = dict(wf.named_modules())
    leaves = {r.path.rpartition(".")[0]: modules[r.path.rpartition(".")[0]] for r in rep.diff}
    if not a.dry_run:
        for leaf in leaves.values():
            dump_leaf(leaf)
    _write(d / "fix.json", {
        "target_paths": verdict.target_paths,
        "accepted": bool(rep.diff),
        "diff": [{"path": r.path, "old": r.old, "new": r.new} for r in rep.diff],
        "before_answer": rep.before_out.predicted.utterance if rep.before_out else None,
        "after_answer": rep.after_out.predicted.utterance if rep.after_out else None,
        "canary_mean": rep.canary_scorecard.mean if rep.canary_scorecard else None,
        "yaml": [] if a.dry_run else [str(m.source) for m in leaves.values()],
    })  # fmt: skip
    for r in rep.diff:
        print("".join(difflib.unified_diff(str(r.old).splitlines(True), str(r.new).splitlines(True), f"{r.path}:before",
                                           f"{r.path}:after")))  # fmt: skip
    if not rep.diff:
        print("no accepted patch (rejected, not improved, or no viable edit)", file=sys.stderr)
    return 0 if rep.diff else 1


async def cmd_verify(a: argparse.Namespace) -> int:
    d = _run_dir(a.run)
    before, x, cassette = _output(d), _input(d), d / "cassette.jsonl"
    known = {json.loads(line)["key"] for line in cassette.read_text(encoding="utf-8").splitlines() if line.strip()}
    with cassette_context(cassette):
        after = await build(_root(a), _client(a))(x)
    b, f = before.response, after.response
    payload = {
        "before_answer": b.utterance, "after_answer": f.utterance,
        "before_intent": b.intent_decision, "after_intent": f.intent_decision,
        "before_final_step": b.final_step, "after_final_step": f.final_step,
        "rerecorded_steps": sorted({_step(fr.node_path) for fr in after.trace.frames if set(fr.effect_keys) - known}),
    }  # fmt: skip
    _write(d / "verify.json", payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


# -- argparse -----------------------------------------------------------------------------------
def _parser() -> argparse.ArgumentParser:
    run_id = argparse.ArgumentParser(add_help=False)
    run_id.add_argument("--run", required=True, help="entry id (prefix) under .uthereal-runs/")
    live = argparse.ArgumentParser(add_help=False)
    live.add_argument("--selfserve-root", type=Path, help="selfserve YAML root ($UTHEREAL_SELFSERVE_ROOT)")
    live.add_argument("--rag-base-url", help="retrieval service ($UTHEREAL_RAG_URL); none = cassette only")

    p = argparse.ArgumentParser(prog="apps-uthereal")
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("run", parents=[live], help="run one DatasetEntry and record its cassette")
    s.add_argument("--entry", type=Path, required=True)
    s.add_argument("--cassette-mode", choices=("record", "replay", "record_missing"), default="record_missing")
    s.set_defaults(func=cmd_run)
    s = sub.add_parser("show", parents=[run_id], help="print the stored answer and leaf frames")
    s.add_argument("--frame", help="only this step")
    s.set_defaults(func=cmd_show)
    s = sub.add_parser("feedback", parents=[run_id], help="write feedback.json in $EDITOR")
    s.add_argument("--no-editor", action="store_true")
    s.set_defaults(func=cmd_feedback)
    s = sub.add_parser("blame", parents=[run_id], help="localize the critique to one leaf")
    s.add_argument("--target", choices=tuple(LEAVES), help="skip the Blamer and blame this step")
    s.set_defaults(func=cmd_blame)
    s = sub.add_parser("fix", parents=[run_id, live], help="repair the blamed leaf and write its YAML")
    s.add_argument("--dry-run", action="store_true", help="do not write the YAML")
    s.set_defaults(func=cmd_fix)
    s = sub.add_parser("verify", parents=[run_id, live], help="re-run from the YAMLs on disk and diff")
    s.set_defaults(func=cmd_verify)
    return p


def main(argv: list[str] | None = None) -> int:
    try:
        a = _parser().parse_args(argv)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 2
    try:
        rc = a.func(a)
        return asyncio.run(rc) if asyncio.iscoroutine(rc) else rc
    except (UsageError, LoaderError, ValueError, OSError) as e:
        print(e, file=sys.stderr)
        return 2
    except (CassetteMiss, RetrievalError, GatewayError) as e:
        print(error_text(e), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
