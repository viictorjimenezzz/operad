"""Package exports stay the exported objects after every submodule is imported (no submodule shadows one)."""

from __future__ import annotations

import subprocess
import sys

_CHECK = """
import importlib, pkgutil, types
pkgs = [importlib.import_module(p) for p in ("operad.eval", "operad.optim", "operad.train")]
for pkg in pkgs:
    for m in pkgutil.walk_packages(pkg.__path__, pkg.__name__ + "."):
        importlib.import_module(m.name)
# `vars`, not `getattr`: resolving a lazy export would re-bind the shadowed name and hide the bug.
bad = [f"{p.__name__}.{n}" for p in pkgs for n in p.__all__ if isinstance(vars(p).get(n), types.ModuleType)]
assert not bad, bad
"""


def test_no_export_is_shadowed_by_a_submodule() -> None:
    # A fresh interpreter: an earlier `from operad.optim import pullback` in this process would mask the bug.
    r = subprocess.run([sys.executable, "-c", _CHECK], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def test_draft_loss_exported_from_eval_and_optim() -> None:
    import operad.eval
    import operad.optim
    import operad.optim.losses
    from operad.optim.losses.judge import draft_loss, draft_rubric_loss

    assert draft_loss is draft_rubric_loss
    assert operad.eval.draft_loss is draft_rubric_loss
    assert operad.optim.draft_loss is draft_rubric_loss
    assert operad.optim.losses.draft_loss is draft_rubric_loss
