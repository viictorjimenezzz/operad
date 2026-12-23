"""operad: typed, compiled, self-improving cognitive workflows over Uthereal Knowledge.
Every export imports on first access (PEP 562), so `import operad` stays cheap."""

from typing import TYPE_CHECKING

from operad.utils.lazy import lazy_exports

if TYPE_CHECKING:
    from pathlib import Path

    from operad.core import Module

__getattr__, __dir__, __all__ = lazy_exports(__name__, {
    ".agents": "ConfidenceCascade DecisionAgent DecisionBatchScorer Scratchpad",
    ".core": "Agent ApprovalGate Configuration Example Fn Guard ImagePart Loop Map Module Parallel Router Select "
             "Sequential Workflow WorkflowOutput",
    ".ir": "WorkflowBundle WorkflowSpec from_spec to_spec",
    ".platform": "ArtifactSidecar FoundryServiceError KnowledgeAsk KnowledgeRead KnowledgeRetrieve KnowledgeSearch "
                 "KnowledgeTabular OfficeNode PredictNode SolveNode VerifiedCitationBinding WorkflowClient WorkflowRegistry "
                 "matches_quote",
    ".runtime": "WorkflowTrace run_context",
    ".tools": "Tool ToolNode tool",
    ".utils.cassette": "cassette_context",
    ".utils.errors": "ApprovalRejected BudgetExceeded BuildError CassetteMiss WorkflowPaused",
})  # fmt: skip
__all__ += ["load"]


def load(path: "str | Path") -> "Module":
    """`operad.load(path)`: a `Module.save`d bundle, digest-verified (`Module.load`)."""
    from operad.core import Module

    return Module.load(path)
