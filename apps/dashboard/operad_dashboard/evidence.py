"""Evidence view of a finished run: `[C#]` citations with receipts/windows and a grounding audit of the output."""

from __future__ import annotations

import re
from typing import Any

from operad import ArtifactSidecar, WorkflowOutput, matches_quote
from operad.platform.sidecar import Pin

_QUOTED = re.compile(r"[\"“]([^\"”\n]{8,})[\"”][^\[\n]{0,80}\[(C\d+(?:\s*,\s*C\d+)*)\]")
_CLAIM = re.compile(r"([^.\n\[\]]*)\[(C\d+(?:\s*,\s*C\d+)*)\]")
_PIN = ("database_id", "publication_id", "revision", "source_snapshot_sha256")


def output_text(x: Any) -> str:
    """Every string in the response, depth-first, one per line."""
    if isinstance(x, str):
        return x
    if isinstance(x, dict):
        return "\n".join(filter(None, map(output_text, x.values())))
    if isinstance(x, list):
        return "\n".join(filter(None, map(output_text, x)))
    return ""


def _aliases(group: str) -> list[str]:
    return [a.strip() for a in group.split(",")]


def evidence(out: WorkflowOutput) -> dict[str, Any]:
    """`{citations, grounding_audit, pinned_snapshots}` rebuilt from the persisted output (no network)."""
    sc = ArtifactSidecar()  # re-binding in the recorded order reproduces the run's aliases and handles
    for c in out.citations:
        c = c if isinstance(c, dict) else c.model_dump(mode="json")
        sc.bind(Pin(**{k: c[k] for k in _PIN}), c["reference"], text=c["text"], title=c.get("title", ""),
                section_path=c.get("section_path"), metadata=c.get("metadata"))  # fmt: skip
    for t in out.artifacts.get("tables", ()):
        sc.add_table(Pin(**t["pin"]), t["sql"], t["rows"], t["columns"])
    text = output_text(out.model_dump(mode="json")["response"])
    quotes: dict[str, list[str]] = {}
    for m in _QUOTED.finditer(text):
        for a in _aliases(m.group(2)):
            quotes.setdefault(a, []).append(m.group(1))
    focus = {a: m.group(1).strip() for m in _CLAIM.finditer(text) for a in _aliases(m.group(2))}
    citations, mismatches = [], []
    for b in sc.citations():
        bad = [q for q in quotes.get(b.alias, ()) if not matches_quote(q, b.text)]
        mismatches += [{"alias": b.alias, "quote": q} for q in bad]
        citations.append({
            "alias": b.alias, "handle": b.handle, "title": b.title, "section_path": b.section_path,
            "receipt": sc.receipt(b.alias),
            "window": sc.window(b.alias, focus=focus.get(b.alias) or None).model_dump(),
            "quote_verified": (not bad) if b.alias in quotes else None,
            "conflict": b.conflict,
        })  # fmt: skip
    verified = [b.alias for b in sc.resolve_markers(text)]
    unverified = sc.unknown_markers(text)
    pins = {c.database_id: Pin(**{k: getattr(c, k) for k in _PIN}).model_dump() for c in sc.citations()}
    audit = {
        "verified_markers": verified,
        "unverified_markers": unverified,
        "quote_mismatches": mismatches,
        "veto": bool(unverified or mismatches),
    }
    return {"citations": citations, "grounding_audit": audit, "pinned_snapshots": list(pins.values())}
