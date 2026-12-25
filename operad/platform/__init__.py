"""Uthereal platform: GatewaysAI models, Knowledge and Foundry nodes, ArtifactSidecar, registry (lazy re-exports)."""

from operad.utils.lazy import lazy_exports

__getattr__, __dir__, __all__ = lazy_exports(__name__, {
    "._http": "configure_transport",
    ".client": "FoundryServiceError WorkflowClient",
    ".foundry": "OfficeNode OfficeOut PredictNode PredictOut SolveNode SolveOut",
    ".gateways": "GatewaysAI client_for",
    ".knowledge": "AskOut AskQuery Evidence EvidenceSet KnowledgeAsk KnowledgeClient KnowledgeExpand KnowledgeQuery "
                  "KnowledgeRead KnowledgeRetrieve KnowledgeSearch KnowledgeTabular ReadRequest TableOut TabularQuery "
                  "VerbatimSet knowledge_client",
    ".registry": "WorkflowRegistry",
    ".sidecar": "ArtifactSidecar FocusedVerbatimWindow KnowledgeTableRef Pin StorageFileVersionRef "
                "VerifiedCitationBinding citation_handle matches_quote",
})  # fmt: skip
