"""`import operad` is lazy (PEP 562): no heavy module loads until a name is used, and every export resolves."""

from __future__ import annotations

import ast
import pkgutil
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from types import ModuleType

import operad

HEAVY = ("pydantic", "asyncio", "fastapi", "httpx", "operad.core", "operad.platform.knowledge", "operad.ir.intent",
         "operad.agents.retrieval")  # fmt: skip


def test_import_operad_loads_nothing_heavy() -> None:
    code = f"import sys, operad; print([m for m in {HEAVY!r} if m in sys.modules])"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "[]"


def test_check_of_a_plain_agent_bundle_loads_no_platform_or_intent_module(tmp_path) -> None:
    from operad.agents.leaves import Critique, TextIn  # leaves too: no `operad.platform` import

    path = operad.Agent(input=TextIn, output=Critique).save(tmp_path / "wf.json")
    lazy = ("httpx", "fastapi", "operad.platform", "operad.ir.intent", "operad.agents.retrieval")
    code = f"import sys; from operad.cli import main; main(['check', {str(path)!r}]); print([m for m in sys.modules if m.startswith({lazy!r})])"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.splitlines()[-1] == "[]"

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


def test_portable_py312_and_no_type_checking_only_annotations() -> None:
    root = Path(__file__).parents[2]
    for f in [*(root / "operad").rglob("*.py"), *(root / "apps/dashboard/operad_dashboard").rglob("*.py")]:
        src = f.read_text()
        tree = ast.parse(src, feature_version=(3, 12))
        if "from __future__ import annotations" in src:
            continue
        tc = {(a.asname or a.name).split(".")[0] for n in tree.body if isinstance(n, ast.If) and "TYPE_CHECKING" in ast.dump(n.test)
              for m in ast.walk(n) if isinstance(m, (ast.Import, ast.ImportFrom)) for a in m.names}  # fmt: skip
        for n in ast.walk(tree):  # annotations evaluated at definition time must not need TYPE_CHECKING-only names
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                anns = [x.annotation for x in ast.walk(n.args) if isinstance(x, ast.arg)] + [n.returns]
            else:
                anns = [getattr(n, "annotation", None)] if isinstance(n, ast.AnnAssign) else []
            used = {m.id for a in anns if a for m in ast.walk(a) if isinstance(m, ast.Name)}
            assert not used & tc, f"{f}:{n.lineno} uses TYPE_CHECKING-only {used & tc} without the __future__ import"
