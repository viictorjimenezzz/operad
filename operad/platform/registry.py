"""On-disk workflow registry: content-addressed JSON bundles plus movable `@alias` pointers (zero pickle)."""

from __future__ import annotations

import re
from pathlib import Path

from operad.core.module import Module
from operad.ir.spec import WorkflowBundle, WorkflowSpec, from_spec
from operad.utils.files import atomic_write

_NAME = re.compile(r"[\w.-]+")
_DIGEST = re.compile(r"[0-9a-f]{64}")


def _check(kind: str, value: str) -> str:
    """`value` as a single safe path segment (ValueError otherwise): names/aliases `[\\w.-]+` without `..`, digests sha256 hex."""
    ok = _DIGEST.fullmatch(value) if kind == "digest" else _NAME.fullmatch(value) and ".." not in value
    if not ok:
        raise ValueError(f"invalid {kind} {value!r}")
    return value


class WorkflowRegistry:
    """`<root>/<name>/<spec_digest>.json` bundles; `<root>/<name>/@<alias>` files hold a digest."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def publish(self, name: str, module_or_spec: Module | WorkflowSpec, *, alias: str = "draft") -> str:
        """Store the bundle (idempotent per digest), point `@alias` at it, return the digest.

        ValueError on an unsafe name/alias or a `spec_digest` that does not match the content.
        """
        spec = module_or_spec if isinstance(module_or_spec, WorkflowSpec) else module_or_spec.to_spec()
        if spec.spec_digest != spec.compute_digest():
            raise ValueError("spec_digest does not match content")
        folder = self.root / _check("name", name)
        folder.mkdir(parents=True, exist_ok=True)
        bundle = folder / f"{spec.spec_digest}.json"
        if not bundle.exists():
            atomic_write(bundle, WorkflowBundle(spec=spec).model_dump_json(indent=2))
        atomic_write(folder / f"@{_check('alias', alias)}", spec.spec_digest)
        return spec.spec_digest

    def promote(self, name: str, digest_or_alias: str = "draft", to: str = "stable") -> str:
        digest = self.resolve(name, digest_or_alias)
        atomic_write(self.root / name / f"@{_check('alias', to)}", digest)
        return digest

    def resolve(self, name: str, ref: str) -> str:
        """Alias or digest -> digest (KeyError if unknown)."""
        folder = self.root / _check("name", name)
        _check("alias", ref)
        pointer = folder / f"@{ref}"
        if pointer.is_file():
            return pointer.read_text(encoding="utf-8").strip()
        if (folder / f"{ref}.json").is_file():
            return ref
        raise KeyError(f"{name}@{ref}")

    def load(self, name: str, ref: str = "stable") -> Module:
        path = self.root / name / f"{self.resolve(name, ref)}.json"
        return from_spec(WorkflowBundle.load(path).spec)

    def versions(self, name: str) -> list[str]:
        """Published digests, oldest first."""
        bundles = sorted((self.root / _check("name", name)).glob("*.json"), key=lambda p: p.stat().st_mtime_ns)
        return [p.stem for p in bundles]
