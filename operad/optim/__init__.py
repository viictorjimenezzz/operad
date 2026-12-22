"""Prompt-level training and optimization package."""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "BlameDecision": "blamer",
    "BlameInput": "blamer",
    "BlameVerdict": "blamer",
    "Blamer": "blamer",
    "BlamerAgent": "blamer",
    "BootstrapExampleMiner": "bootstrap",
    "FAILURE_TAGS": "blamer",
    "FailureTag": "blamer",
    "PASS_THRESHOLD": "blamer",
    "PROMPT_KINDS": "pullback",
    "TAG_KINDS": "pullback",
    "Demo": "bootstrap",
    "LeakageGuard": "rewrite",
    "PinnedLock": "rewrite",
    "RULES_CONSTRAINT": "rewrite",
    "Rewrite": "rewrite",
    "RewriteAgent": "rewrite",
    "RewriteInput": "rewrite",
    "RewriteOutput": "rewrite",
    "RewriteRejected": "rewrite",
    "TextualGradient": "gradient",
    "hard_anchors": "bootstrap",
    "apply_rewrite": "rewrite",
    "propose": "rewrite",
    "pullback": "pullback",
}


def __getattr__(name: str) -> Any:
    if name not in _EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod = import_module(f"{__name__}.{_EXPORTS[name]}")
    # Bind every export of `mod`; this also re-binds `pullback` (the function)
    # over the same-named submodule the import system just attached.
    globals().update({n: getattr(mod, n) for n, m in _EXPORTS.items() if m == _EXPORTS[name]})
    return globals()[name]


__all__ = sorted(_EXPORTS)
