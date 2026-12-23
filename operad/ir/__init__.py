"""Zero-pickle workflow IR: expressions, `WorkflowSpec`, and views (lazy re-exports)."""

from operad.utils.lazy import lazy_exports

__getattr__, __dir__, __all__ = lazy_exports(__name__, {
    ".expr": "Const FieldMap PredicateExpr RefExpr evaluate resolve",
    ".spec": "EdgeSpec NodeSpec TypeSpec WorkflowBundle WorkflowSpec from_spec to_spec",
    ".views": "to_io_graph to_mermaid",
})  # fmt: skip
