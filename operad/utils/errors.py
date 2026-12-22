"""operad error types. One exception per failure family; `reason` literals for branching."""

from __future__ import annotations

from typing import Literal

BuildReason = Literal[
    "not_built",
    "payload_branch",
    "port_mismatch",
    "router_miss",
    "not_serializable",
    "schema_drift",
    "invalid_spec",
    "trace_failed",
]


class BuildError(Exception):
    """Raised by zero-token `build()` checks and spec (de)serialization."""

    def __init__(self, reason: BuildReason, message: str, *, path: str | None = None) -> None:
        self.reason = reason
        self.path = path
        where = f" {path}:" if path else ""
        super().__init__(f"[{reason}]{where} {message}")


class BudgetExceeded(RuntimeError):
    """Fail-closed: the run's `max_cost_microusd` is spent."""


class CassetteMiss(KeyError):
    """Replay-mode cassette has no recorded response for an effect key."""


class GatewayError(RuntimeError):
    """Non-retryable GatewaysAI failure."""

    def __init__(self, status: int, message: str) -> None:
        self.status = status
        super().__init__(f"gateways_ai {status}: {message}")


class KnowledgeError(RuntimeError):
    """Non-retryable Knowledge / Harness failure."""

    def __init__(self, status: int, message: str) -> None:
        self.status = status
        super().__init__(f"knowledge {status}: {message}")
