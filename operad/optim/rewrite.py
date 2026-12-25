"""Guarded parameter rewrites (04-SOTA-DESIGN §2.2.1, §2.4.1-2).

`apply_rewrite` is the only write path an optimizer uses: it rejects leaking or invalid values *before* writing,
writes via `Param.write` (a value the parameter itself rejects, `ValueError` / pydantic `ValidationError`, is a
`RewriteRejected`), re-verifies the `PinnedLock`, and rolls back on any failure. `propose` asks a `RewriteAgent` for a
contrastive edit (fix the failure cluster, keep the `bootstrap.hard_anchors` unchanged) of a `text`/`rules` value, or
a JSON value for `criteria` (keys and nesting must stay identical, only string leaves change) and constrained
`hyper`/`float` knobs (`proposable`). A `text`/`rules` proposal over `growth_cap` (a `text` value also over
`max(2 * len(current), 400)`) is a `RewriteRejected`; the rewriter's `constraint` states the cap.

`LeakageGuard` flags multi-token proper-noun spans from train inputs/expected (leading/trailing function words
stripped), hex/UUID-like IDs anywhere plus any other ID-like token seen in train, `gold_answer_text` numbers (bar
`_generic` ones), and any 5-word n-gram of a train input (read via `as_text`). It checks every string leaf of every
kind but `config` (model names are not leakage); an `examples` value instead needs a train `sample_id` on every item.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, Field

from operad.core.agent import Agent
from operad.core.parameters import ListConstraint, TextConstraint
from operad.eval.seam import Leaf, Param, Sample, Workflow, as_text
from operad.optim.blamer import STOPWORDS, gold_answer_text, numbers
from operad.optim.gradient import TextualGradient
from operad.utils.text import extract_strings

RULES_CONSTRAINT = ListConstraint(max_count=8, item=TextConstraint(max_length=280))
_TEXT_MIN_CAP = 400  # `propose` caps a `text` value at max(2 * its current length, this)
GROWTH, RULE_CHARS, RULES_GROWTH, RULES_MIN_CAP = 1.2, 280, 560, 840  # parsimony (`growth_cap`): +280 text, +560 (floor 840) rules
_RULES_HINT = "At most 8 rules, each at most 280 characters; general procedural rules only, no facts from the cases."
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


def _generic(n: str) -> bool:
    """Integers 0-12 (counts, months) and powers of ten (10, 100 = percent scale, 1000, ...)."""
    return n.isdigit() and (int(n) <= 12 or re.fullmatch(r"10+", n) is not None)


def _norm(text: str) -> str:
    return " " + " ".join(re.findall(r"[a-z0-9]+", text.lower())) + " "


def _grams(text: str) -> set[str]:
    toks = _norm(text).split()
    return {" ".join(toks[i : i + 5]) for i in range(len(toks) - 4)}


@dataclass(frozen=True)
class LeakageGuard:
    train_ids: frozenset[str] = frozenset()
    id_tokens: frozenset[str] = frozenset()
    entities: frozenset[str] = frozenset()
    gold_numbers: frozenset[str] = frozenset()
    ngrams: frozenset[str] = frozenset()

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
            if s.expected is not None:
                nums |= {n for n in numbers(gold_answer_text(s.expected)) if not _generic(n)}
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


@dataclass(frozen=True)
class PinnedLock:
    digest: str

    @classmethod
    def capture(cls, wf: Workflow) -> PinnedLock:
        return cls(wf.pinned_rules_digest())

    def verify(self, wf: Workflow) -> None:
        if wf.pinned_rules_digest() != self.digest:
            raise RewriteRejected("pinned_rules changed")


@dataclass(frozen=True)
class Rewrite:
    path: str
    old: Any
    new: Any


def _shape(x: Any) -> Any:
    return {k: _shape(v) for k, v in x.items()} if isinstance(x, dict) else type(x).__name__


def _checks(param: Param, value: Any) -> list[str]:
    """Constraint `.check`s (+ the rule cap) and, for `criteria`, an unchanged key/nesting shape."""
    out = ["criteria keys or nesting changed"] if param.kind == "criteria" and _shape(value) != _shape(param.read()) else []
    check_val = tuple(value) if isinstance(value, list) else value
    for c in filter(None, (param.constraint, RULES_CONSTRAINT if param.kind == "rules" else None)):
        try:
            c.check(check_val)
        except (TypeError, ValueError) as e:
            out.append(str(e))
    return out


def _violations(param: Param, value: Any, guard: LeakageGuard) -> list[str]:
    if param.kind == "examples":
        return [
            f"example from non-train sample {getattr(d, 'sample_id', None)!r}"
            for d in value
            if getattr(d, "sample_id", None) not in guard.train_ids
        ]
    leaks = [v for t in extract_strings(value) for v in guard.check(t)] if param.kind != "config" else []
    return leaks + _checks(param, value)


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
    except ValueError as e:  # pydantic `ValidationError` too: the parameter's own type/constraint rejected it
        raise RewriteRejected(f"{path}: {e}") from e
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
    contrasts: list[str] = Field(
        default_factory=list, description="Per failure: its critique, its output length and the anchors' mean output length."
    )


class RewriteOutput(BaseModel):
    text: str = Field(default="", description="New value: plain text for `text`, a JSON value for any other kind.")
    rules: list[str] = Field(default_factory=list, description="Complete new rule list for `rules` parameters.")


class RewriteAgent(Agent[RewriteInput, RewriteOutput]):
    """Default rewriter; build it with a `Configuration` and pass it to `propose`."""

    input = RewriteInput
    output = RewriteOutput
    role = "You revise one prompt parameter of a multi-node workflow."
    task = "Fix the failure cluster without altering behavior on the passing anchors."
    rules = (
        "Write general procedural or structural rules (how to search, read, compute, cite, format) that hold for any "
        "question; never state topic- or entity-specific facts, names, IDs, numbers or case details from the cases.",
        "Make the smallest edit that resolves the critique.",
        "Prefer tightening, replacing, or pruning existing rules over appending directives; when failures show false "
        "positives, verbosity, or over-looping, shorten instructions.",
        "For kind `rules` return the complete new list in `rules`; otherwise return the new value in `text`.",
        "Satisfy `constraint` exactly.",
    )


def prompt_chars(value: Any) -> int:
    """Characters of a `text` value, or of a `rules` value's items joined by newlines (not its JSON)."""
    return len("\n".join(value)) if isinstance(value, (list, tuple)) else len(as_text(value))


def growth_cap(chars: int, kind: str = "text") -> int:
    """Most characters a rewrite of a `chars`-long prompt value may have: +20% or +280 (`rules`: +560, floor 840 for
    empty/minimal seeds), whichever is more."""
    cap = max(int(GROWTH * chars), chars + (RULES_GROWTH if kind == "rules" else RULE_CHARS))
    return max(cap, RULES_MIN_CAP) if kind == "rules" else cap


def proposable(param: Param) -> bool:
    """Kinds `propose` can rewrite: not `examples`/`config`; `hyper`/`float` only with a constraint."""
    return param.kind not in ("examples", "config") and not (param.kind in ("hyper", "float") and param.constraint is None)


async def propose(
    rewriter: Leaf,
    param: Param,
    gradient: TextualGradient,
    *,
    failures: Sequence[Any],
    anchors: Sequence[Any],
    contrasts: Sequence[tuple[str, int, int]] = (),
    path: str | None = None,
) -> Any:
    """`contrasts`: `(critique, failure output chars, mean anchor output chars)` per failure."""
    kind, c, current = param.kind, param.constraint, as_text(param.read())
    param_path = path or param.name
    if not proposable(param):
        raise RewriteRejected(f"{param_path}: no rewrite for kind {kind!r}")
    size = prompt_chars(param.read())
    cap = growth_cap(size, "rules") if kind == "rules" else min(max(2 * size, _TEXT_MIN_CAP), growth_cap(size))
    hint = {
        "rules": f"{_RULES_HINT} At most {cap} characters in all rules together.",
        "text": f"Plain text, at most {cap} characters.",
        "criteria": "JSON object with exactly the current keys and nesting; rewrite only the description strings.",
    }.get(kind) or f"One JSON value satisfying {type(c).__name__} {c.model_dump(exclude_none=True)}."
    x = RewriteInput(
        parameter=param_path,
        kind=kind,
        current_value=current,
        critique=gradient.message,
        constraint=hint,
        failures=[as_text(f) for f in failures],
        anchors=[as_text(a) for a in anchors],
        contrasts=[f"{crit} | failure output {n} chars | anchors {m} chars" for crit, n, m in contrasts],
    )
    out = RewriteOutput.model_validate((await rewriter(x)).response)
    if kind in ("rules", "text"):
        new = list(out.rules) if kind == "rules" else out.text
        if (n := prompt_chars(new)) > cap:  # 1 automatic shrink-retry turn before rejecting
            shrink = x.model_copy(update={
                "current_value": as_text(new),
                "critique": (
                    f"Your previous draft had {n} characters, exceeding the limit of {cap} characters. "
                    f"Tighten, merge, or prune it to at most {cap} characters while keeping the fix for: {gradient.message}"
                ),
            })
            out = RewriteOutput.model_validate((await rewriter(shrink)).response)
            new = list(out.rules) if kind == "rules" else out.text
            if (n := prompt_chars(new)) > cap:
                raise RewriteRejected(f"{param_path}: prompt growth: {n} characters, over the cap of {cap}")
        return new
    try:
        new = json.loads(out.text)
    except ValueError:
        new = out.text  # a bare string choice, e.g. `lexical`
    if problems := _checks(param, new):
        raise RewriteRejected(f"{param_path}: " + "; ".join(problems))
    return new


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
    "proposable",
    "propose",
]
