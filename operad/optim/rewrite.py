"""Guarded parameter rewrites (04-SOTA-DESIGN §2.2.1, §2.4.1-2).

`apply_rewrite` is the only write path an optimizer uses: it rejects leaking or
over-long values *before* writing, writes via `Param.write`, re-verifies the
`pinned_rules` SHA-256 lock, and rolls back on any failure. `propose` asks a
`RewriteAgent` for a contrastive edit (fix the failure cluster, keep 2-3 passing
anchors unchanged). Path conventions are documented in `operad.optim.blamer`.

`LeakageGuard` flags: multi-token proper-noun spans from train inputs/expected
(leading/trailing function words stripped), hex/UUID-like IDs anywhere plus any other ID-like token seen in train,
gold numbers of >= 2 digits (single digits are too generic to signal leakage), and
any 5-word n-gram of a train input. `examples` values skip text checks but every
item must carry a `sample_id` from the train split (see `bootstrap.Demo`).
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field

from operad.core.agent import Agent
from operad.core.parameters import ListConstraint, TextConstraint
from operad.eval.seam import Leaf, Param, Sample, Workflow
from operad.optim.blamer import STOPWORDS, as_text, numbers
from operad.optim.gradient import TextualGradient
from operad.optim.losses.grounding import _strings

RULES_CONSTRAINT = ListConstraint(max_count=8, item=TextConstraint(max_length=160))
_RULES_HINT = "At most 8 rules, each at most 160 characters; general instructions only."
_CAP = r"[A-Z][\w&'-]*"
_ENTITY = re.compile(rf"{_CAP}(?:\s+(?:(?:of|de|&)\s+)?{_CAP})+")  # connectors: of, de, &
_ID = re.compile(
    r"\b(?:(?=[0-9a-f]*\d)[0-9a-f]{8,}"
    r"|(?=[\w-]*\d)(?=[\w-]*[A-Za-z])[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)+"
    r"|[A-Za-z]+\d{3,})\b"
)
_WEAK = STOPWORDS | {"&", "de"}
_HEX = re.compile(r"(?=[0-9a-f]*\d)[0-9a-f]{8,}")


class RewriteRejected(Exception):
    pass


def _norm(text: str) -> str:
    return " " + " ".join(re.findall(r"[a-z0-9]+", text.lower())) + " "


def _grams(text: str) -> set[str]:
    toks = _norm(text).split()
    return {" ".join(toks[i : i + 5]) for i in range(len(toks) - 4)}


@dataclass(frozen=True)
class LeakageGuard:
    train_ids: frozenset[str]
    id_tokens: frozenset[str]
    entities: frozenset[str]
    gold_numbers: frozenset[str]
    ngrams: frozenset[str]

    @classmethod
    def from_samples(cls, train: Iterable[Sample]) -> LeakageGuard:
        ids, toks, ents, nums, grams = set(), set(), set(), set(), set()
        for s in train:
            question = as_text(s.input)
            gold = "" if s.expected is None else as_text(s.expected)
            ids.add(s.id)
            toks |= {s.id, *_ID.findall(f"{question}\n{gold}")}
            for span in _ENTITY.findall(f"{question}\n{gold}"):
                words = span.split()
                # every contiguous >=2-word sub-span not starting/ending on a function word
                for i in range(len(words)):
                    for j in range(i + 2, len(words) + 1):
                        if words[i].lower() not in _WEAK and words[j - 1].lower() not in _WEAK:
                            ents.add(_norm(" ".join(words[i:j])))
            nums |= {n for n in numbers(gold) if len(n.replace(".", "")) >= 2}
            grams |= _grams(question)
        return cls(frozenset(ids), frozenset(toks), frozenset(ents), frozenset(nums), frozenset(grams))

    def check(self, text: str) -> list[str]:
        norm = _norm(text)
        return (
            [f"train entity {e.strip()!r}" for e in sorted(self.entities) if e in norm]
            + [f"id-like token {m!r}" for m in _ID.findall(text) if m in self.id_tokens or _HEX.fullmatch(m)]
            + [f"gold number {n!r}" for n in sorted(numbers(text) & self.gold_numbers)]
            + [f"train question 5-gram {g!r}" for g in sorted(_grams(text) & self.ngrams)]
        )


def _digest(wf: Workflow) -> str:
    pinned = {k: list(v) for k, v in sorted(wf.all_pinned_rules().items())}
    return hashlib.sha256(json.dumps(pinned, ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True)
class PinnedLock:
    digest: str

    @classmethod
    def capture(cls, wf: Workflow) -> PinnedLock:
        return cls(_digest(wf))

    def verify(self, wf: Workflow) -> None:
        if _digest(wf) != self.digest:
            raise RewriteRejected("pinned_rules changed")


@dataclass(frozen=True)
class Rewrite:
    path: str
    old: Any
    new: Any


def _violations(param: Param, value: Any, guard: LeakageGuard) -> list[str]:
    if param.kind == "examples":
        return [
            f"example from non-train sample {getattr(d, 'sample_id', None)!r}"
            for d in value
            if getattr(d, "sample_id", None) not in guard.train_ids
        ]
    out: list[str] = []
    if param.kind not in ("config", "float", "hyper"):
        out.extend(v for t in _strings(value) for v in guard.check(t))
    check_val = tuple(value) if isinstance(value, list) else value
    for c in (param.constraint, RULES_CONSTRAINT if param.kind == "rules" else None):
        if c is None:
            continue
        try:
            if hasattr(c, "check"):
                c.check(check_val)
            elif c.validate(value) != value:
                out.append(f"exceeds {getattr(c, 'kind', type(c).__name__)} constraint")
        except ValueError as e:
            out.append(str(e))
    return out


def apply_rewrite(wf: Workflow, path: str, new_value: Any, *, guard: LeakageGuard, lock: PinnedLock) -> Rewrite:
    param = dict(wf.named_parameters()).get(path)
    if param is None:
        raise RewriteRejected(f"unknown parameter {path!r}")
    problems = _violations(param, new_value, guard)
    if problems:
        raise RewriteRejected(f"{path}: " + "; ".join(problems))
    old, ok = copy.deepcopy(param.read()), False
    try:
        param.write(new_value)
        lock.verify(wf)
        ok = True
    finally:
        if not ok:
            param.write(old)
    return Rewrite(path, old, new_value)


class RewriteInput(BaseModel):
    parameter: str = Field(description="Dotted parameter path, e.g. `planner.rules`.")
    kind: str
    current_value: str
    critique: str
    constraint: str
    failures: list[str] = Field(description="Failing cases at this node: what went wrong.")
    anchors: list[str] = Field(description="Passing cases at this node whose behavior must not change.")


class RewriteOutput(BaseModel):
    text: str = Field(default="", description="New value for text parameters.")
    rules: list[str] = Field(default_factory=list, description="Complete new rule list for `rules` parameters.")


class RewriteAgent(Agent[RewriteInput, RewriteOutput]):
    """Default rewriter; build it with a `Configuration` and pass it to `propose`."""

    input = RewriteInput
    output = RewriteOutput
    role = "You revise one prompt parameter of a multi-node workflow."
    task = "Fix the failure cluster without altering behavior on the passing anchors."
    rules = (
        "Write general instructions; never copy names, IDs, numbers or question text from the cases.",
        "Make the smallest edit that resolves the critique.",
        "For kind `rules` return the complete new list in `rules`; otherwise return the new value in `text`.",
        "Satisfy `constraint` exactly.",
    )


async def propose(
    rewriter: Leaf,
    param: Param,
    gradient: TextualGradient,
    *,
    failures: Sequence[Any],
    anchors: Sequence[Any],
    path: str | None = None,
) -> Any:
    current, is_rules = param.read(), param.kind == "rules"
    param_path = path or getattr(param, "path", getattr(param, "name", ""))
    if not is_rules and not isinstance(current, str):
        raise RewriteRejected(f"{param_path}: no textual rewrite for kind {param.kind!r}")
    x = RewriteInput(
        parameter=param_path,
        kind=param.kind,
        current_value=as_text(current),
        critique=gradient.message,
        constraint=_RULES_HINT if is_rules else "Plain text.",
        failures=[as_text(f) for f in failures],
        anchors=[as_text(a) for a in anchors],
    )
    out = RewriteOutput.model_validate((await rewriter(x)).response)
    return list(out.rules) if is_rules else out.text


__all__ = [
    "RULES_CONSTRAINT",
    "LeakageGuard",
    "PinnedLock",
    "Rewrite",
    "RewriteAgent",
    "RewriteInput",
    "RewriteOutput",
    "RewriteRejected",
    "apply_rewrite",
    "propose",
]
