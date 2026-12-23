"""PEP 562 lazy re-exports for package `__init__`s: names import on first access."""

from __future__ import annotations

import sys
from collections.abc import Callable
from importlib import import_module
from typing import Any


def lazy_exports(package: str, table: dict[str, str]) -> tuple[Callable[[str], Any], Callable[[], list[str]], list[str]]:
    """`{".submodule": "NameA NameB"}` -> (`__getattr__`, `__dir__`, `__all__`) for `package`.

    An export never shares a submodule's name: importing that submodule would bind it over the export.
    """
    where = {n: m for m, names in table.items() for n in names.split()}
    ns = sys.modules[package].__dict__

    def __getattr__(name: str) -> Any:
        if name not in where:
            raise AttributeError(f"module {package!r} has no attribute {name!r}")
        ns[name] = value = getattr(import_module(where[name], package), name)
        return value

    return __getattr__, lambda: sorted({*ns, *where}), sorted(where)
