"""Ready-made cognitive leaves (lazy re-exports: each submodule imports on first access)."""

from operad.utils.lazy import lazy_exports

__getattr__, __dir__, __all__ = lazy_exports(__name__, {
    ".leaves": "Axis BatchIn Classifier Critic Critique CritiqueIn DecisionAgent DecisionBatchScorer DecisionOut "
               "EvidencePlan EvidencePlanner Extractor FactFilter FilterIn FilterOut HopAudit HopAuditIn HopAuditor "
               "QuestionIn Reasoner RouteClassifier Safeguard SafetyVerdict ScoredBatchOut ScoredItem TextIn",
    ".patterns": "Audit BestOfN ConfidenceCascade Debate DraftAuditor EvidenceDistiller PatchIn ReAct SelfRefine Step "
                 "VerifiedSynthesizer",
    ".retrieval": "SCREEN_AXES HopState HybridTabularRetrieve IterativeRetrieve MechanismQueries QueryPlanner "
                  "SearchScreenRead SQLPlanner rrf_fuse",
})  # fmt: skip
