"""Pydantic models for Stage 5 claim extraction and evidence grounding."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class GroundingStatus(StrEnum):
    """Assessment of how well retrieved evidence supports a factual claim."""

    SUPPORTED = "SUPPORTED"
    PARTIALLY_SUPPORTED = "PARTIALLY_SUPPORTED"
    UNSUPPORTED = "UNSUPPORTED"
    CONFLICTING = "CONFLICTING"


class ClaimType(StrEnum):
    """Category of an extracted atomic claim."""

    FACTUAL = "FACTUAL"
    NUMERICAL = "NUMERICAL"
    TEMPORAL = "TEMPORAL"
    CAUSAL = "CAUSAL"
    ATTRIBUTION = "ATTRIBUTION"
    OTHER = "OTHER"


class ExtractedClaim(BaseModel):
    """Atomic factual claim extracted from a generated answer before grounding."""

    claim_id: str = Field(..., min_length=1)
    claim_text: str = Field(..., min_length=1)
    claim_type: ClaimType = ClaimType.FACTUAL
    source_citations_in_text: list[str] = Field(default_factory=list)


class ClaimExtractionResult(BaseModel):
    """Structured LLM output containing extracted atomic claims."""

    claims: list[ExtractedClaim] = Field(default_factory=list)


class Claim(BaseModel):
    """Assessed claim linked to preserved Evidence IDs and citations."""

    claim_id: str = Field(..., min_length=1)
    claim_text: str = Field(..., min_length=1)
    claim_type: ClaimType = ClaimType.FACTUAL
    evidence_ids: list[str] = Field(default_factory=list)
    citations: list[str] = Field(default_factory=list)
    grounding_status: GroundingStatus = GroundingStatus.UNSUPPORTED
    explanation: str = ""
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class GroundedAnswer(BaseModel):
    """Complete structured output of Stage 5 claim extraction and grounding."""

    original_answer: str
    claims: list[Claim] = Field(default_factory=list)
    final_answer: str
    evidence_gaps: list[str] = Field(default_factory=list)
    unresolved_claims: list[str] = Field(default_factory=list)
    grounding_completed: bool = True
    grounding_error: str | None = None
