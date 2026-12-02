"""Pydantic data models for Stage 6 autonomous investigation."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class HypothesisStatus(StrEnum):
    """Lifecycle status of an investigation hypothesis."""

    OPEN = "OPEN"
    SUPPORTED = "SUPPORTED"
    REFUTED = "REFUTED"
    INCONCLUSIVE = "INCONCLUSIVE"


class InvestigationScope(BaseModel):
    """Structured understanding of the investigation question and boundaries."""

    objective: str = Field(..., min_length=1)
    entities: list[str] = Field(default_factory=list)
    time_period: str | None = None
    departments: list[str] = Field(default_factory=list)
    metrics: list[str] = Field(default_factory=list)
    ambiguities: list[str] = Field(default_factory=list)


class Hypothesis(BaseModel):
    """A candidate explanation evaluated against accumulated evidence."""

    hypothesis_id: str = Field(..., min_length=1)
    statement: str = Field(..., min_length=1)
    rationale: str = ""
    status: HypothesisStatus = HypothesisStatus.OPEN
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    contradicting_evidence_ids: list[str] = Field(default_factory=list)
    evidence_gaps: list[str] = Field(default_factory=list)
    explanation: str = ""


class PlannedToolCall(BaseModel):
    """A single planned tool invocation with its rationale and expected evidence."""

    tool_name: str = Field(..., min_length=1)
    arguments: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""
    expected_evidence: str = ""
    target_hypothesis_ids: list[str] = Field(default_factory=list)


class InvestigationPlan(BaseModel):
    """Evidence-collection plan for one investigation iteration."""

    objective: str = Field(..., min_length=1)
    questions_to_answer: list[str] = Field(default_factory=list)
    tool_calls: list[PlannedToolCall] = Field(default_factory=list)


class InvestigationFinding(BaseModel):
    """A structured finding derived from retrieved evidence."""

    finding_id: str = Field(..., min_length=1)
    description: str = Field(..., min_length=1)
    establishes: str = ""
    hypothesis_ids: list[str] = Field(default_factory=list)
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    contradicting_evidence_ids: list[str] = Field(default_factory=list)
    explanation: str = ""
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class InvestigationReport(BaseModel):
    """Final structured, evidence-grounded investigation output."""

    investigation_id: str
    question: str
    objective: str
    executive_summary: str
    hypotheses: list[Hypothesis] = Field(default_factory=list)
    findings: list[InvestigationFinding] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    contradicting_evidence_ids: list[str] = Field(default_factory=list)
    contradictions: list[str] = Field(default_factory=list)
    evidence_gaps: list[str] = Field(default_factory=list)
    unresolved_questions: list[str] = Field(default_factory=list)
    iterations_completed: int = 0
    tool_calls_executed: int = 0
    budget_exhausted: bool = False
    grounded_conclusion: str = ""
    grounding_summary: dict[str, Any] = Field(default_factory=dict)
    limitations: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    llm_usage: dict[str, Any] = Field(default_factory=dict)
