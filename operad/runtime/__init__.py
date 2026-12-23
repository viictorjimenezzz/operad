"""Execution runtime: scoped context, trace, effects, slots (lazy re-exports)."""

from operad.utils.lazy import lazy_exports

__getattr__, __dir__, __all__ = lazy_exports(__name__, {
    ".context": "BudgetMeter ExecutionContext ObserverBus current_context current_frame current_slots node_frame "
                "prime_once run_context",
    ".effects": "EffectKind effect", ".slots": "DEFAULT_LIMITS SLOTS SlotRegistry",
    ".trace": "CompositeKind NodeKind TraceFrame WorkflowTrace",
})  # fmt: skip
