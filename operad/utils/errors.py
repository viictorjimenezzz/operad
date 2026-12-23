"""operad error types. One exception per failure family; `reason` literals for branching."""

from __future__ import annotations

from typing import Literal

BuildReason = Literal[
    "payload_branch",
    "port_mismatch",
    "router_miss",
    "not_serializable",
    "schema_drift",
    "invalid_spec",
    "trace_failed",
]


def error_text(e: BaseException) -> str:
    """`Type: message`, the one rendering of a failure in run summaries, stream events and transport errors."""
    return f"{type(e).__name__}: {e}"


# The Foundry `ErrorResponse.code` set (`/workflows/v1`); `error_code` maps a failed run onto it.
ErrorCode = Literal["invalid_request", "not_found", "conflict", "budget_exceeded", "upstream_unavailable", "internal_error"]
_RUN_CODES: dict[str, ErrorCode] = {"BudgetExceeded": "budget_exceeded", "GatewayError": "upstream_unavailable",
                                    "KnowledgeError": "upstream_unavailable", "OutputTruncated": "upstream_unavailable"}  # fmt: skip


def error_code(e: BaseException | str) -> ErrorCode:
    """Foundry code of a failed run (its request already validated), from the exception or its `error_text`:
    budget_exceeded, upstream_unavailable (any Gateways / Knowledge failure, subclasses by their message) or
    internal_error."""
    name, _, msg = (e if isinstance(e, str) else error_text(e)).partition(": ")
    if name in _RUN_CODES:
        return _RUN_CODES[name]
    return "upstream_unavailable" if msg.startswith(("gateways_ai ", "knowledge ")) else "internal_error"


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


class OutputTruncated(GatewayError):
    """A structured output still hit `max_output_tokens` after one retry at twice the cap."""

    def __init__(self, schema: str, max_output_tokens: int | None, output_tokens: int) -> None:
        self.schema, self.max_output_tokens, self.output_tokens = schema, max_output_tokens, output_tokens
        super().__init__(0, f"{schema} output truncated at max_output_tokens={max_output_tokens} "
                            f"(output_tokens={output_tokens}); raise the agent's config.max_output_tokens")


class KnowledgeError(RuntimeError):
    """Non-retryable Knowledge / Harness failure."""

    def __init__(self, status: int, message: str) -> None:
        self.status = status
        super().__init__(f"knowledge {status}: {message}")
