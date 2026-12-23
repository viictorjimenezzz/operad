"""`import operad` is lazy (PEP 562): no heavy module loads until a name is used, and every export resolves."""

from __future__ import annotations

import pkgutil
import subprocess
import sys
from importlib import import_module
from types import ModuleType

import operad

HEAVY = ("pydantic", "asyncio", "fastapi", "httpx", "operad.core", "operad.platform.knowledge", "operad.ir.intent",
         "operad.agents.retrieval")  # fmt: skip


def test_import_operad_loads_nothing_heavy() -> None:
    code = f"import sys, operad; print([m for m in {HEAVY!r} if m in sys.modules])"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "[]"


def test_every_export_resolves_past_submodule_imports() -> None:
    pkgs = [import_module(f"operad.{p}") for p in ("agents", "ir", "platform", "runtime", "utils")]
    for pkg in (operad, *pkgs):  # bind every submodule first: none may shadow a same-named export
        for m in pkgutil.iter_modules(pkg.__path__):
            import_module(f"{pkg.__name__}.{m.name}")
    assert operad.Scratchpad is operad.agents.Scratchpad
    assert {"ApprovalGate", "ApprovalRejected", "WorkflowPaused"} <= set(operad.__all__)
    assert operad.core.ApprovalGate is operad.ApprovalGate and operad.utils.WorkflowPaused is operad.WorkflowPaused
    for pkg in (operad, *pkgs):
        assert set(pkg.__all__) <= set(dir(pkg))
        assert not [n for n in pkg.__all__ if isinstance(getattr(pkg, n), ModuleType)], pkg.__name__
