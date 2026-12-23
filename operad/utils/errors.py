"""operad error types. One exception per failure family; `reason` literals for branching."""

from __future__ import annotations

from typing import Any, Literal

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
                                    "KnowledgeError": "upstream_unavailable", "OutputTruncated": "upstream_unavailable",
                                    "ApprovalRejected": "conflict"}  # fmt: skip


def error_code(e: BaseException | str) -> ErrorCode:
    """Foundry code of a failed run (its request already validated), from the exception or its `error_text`:
    budget_exceeded, upstream_unavailable (any Gateways / Knowledge failure, subclasses by their message), conflict
    (`ApprovalRejected`) or internal_error. A `WorkflowPaused` run has not failed: it has no code."""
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


class WorkflowPaused(BaseException):
    """Control flow, not a failure (a BaseException, as `CancelledError`: no `except Exception` swallows it): the
    `ApprovalGate` at `node_path` has no decision. `payload`: its input's trace dump; `checkpoint_id`: sha256 of
    `{node_path, payload}`, so a replayed resume reaches the same id. `partial`: the run so far as a `WorkflowOutput`
    (`response` None: trace, cost, citations, artifacts), set by `Module.invoke`."""

    def __init__(self, checkpoint_id: str, node_path: str, payload: Any, prompt: str) -> None:
        self.checkpoint_id, self.node_path, self.payload, self.prompt = checkpoint_id, node_path, payload, prompt
        self.partial: Any = None
        super().__init__(f"paused at {node_path or '(root)'}: {prompt}")


class ApprovalRejected(RuntimeError):
    """A human rejected the `ApprovalGate` at `node_path`: the run fails closed (nothing downstream runs)."""

    def __init__(self, node_path: str, comment: str | None = None) -> None:
        self.node_path, self.comment = node_path, comment
        super().__init__(f"{node_path or '(root)'} rejected" + (f": {comment}" if comment else ""))
