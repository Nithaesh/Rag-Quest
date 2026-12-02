"""Public exports for Stage 5 claim extraction and evidence grounding."""

from core.agents.grounding.answer_builder import build_grounded_answer
from core.agents.grounding.claim_extractor import extract_claims
from core.agents.grounding.evidence_matcher import (
    match_evidence_for_claims,
    normalize_evidence_items,
)
from core.agents.grounding.grounding_engine import GroundingEngine
from core.agents.grounding.models import (
    Claim,
    ClaimExtractionResult,
    ClaimType,
    ExtractedClaim,
    GroundedAnswer,
    GroundingStatus,
)

__all__ = [
    "Claim",
    "ClaimExtractionResult",
    "ClaimType",
    "ExtractedClaim",
    "GroundedAnswer",
    "GroundingEngine",
    "GroundingStatus",
    "build_grounded_answer",
    "extract_claims",
    "match_evidence_for_claims",
    "normalize_evidence_items",
]
