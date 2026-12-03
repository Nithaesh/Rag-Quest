"""Pydantic data models for Stage 6 autonomous investigation."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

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
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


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


class DirectAnswerItem(BaseModel):
    """A single labeled fact in a direct factual answer, backed by verbatim citations."""

    label: str = Field(..., min_length=1)
    value: str = Field(..., min_length=1)
    citations: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)


class DirectAnswerSupport(BaseModel):
    """One sentence of supporting evidence attached to a canonical citation."""

    text: str = Field(..., min_length=1)
    source_type: str = "DOC"
    citations: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)


class DirectAnswer(BaseModel):
    """Structured direct answer to who/what/how much/who approved/when sub-questions."""

    items: list[DirectAnswerItem] = Field(default_factory=list)
    headline: list[DirectAnswerItem] = Field(default_factory=list)
    supporting: list[DirectAnswerSupport] = Field(default_factory=list)
    policy_checks: list[str] = Field(default_factory=list)
    summary: str = ""
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    gaps: list[str] = Field(default_factory=list)


class InvestigationReport(BaseModel):
    """Final structured, evidence-grounded investigation output."""

    investigation_id: str
    question: str
    objective: str
    executive_summary: str
    status: Literal["completed", "failed"] = "completed"
    status_detail: str = ""
    synthesis_completed: bool = True
    providers_unavailable: bool = False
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
    timeline: list[dict[str, Any]] = Field(default_factory=list)
    policy_checks: list[str] = Field(default_factory=list)
    diagnostics: dict[str, Any] = Field(default_factory=dict)
    limitations: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    llm_usage: dict[str, Any] = Field(default_factory=dict)
    direct_answer: DirectAnswer | None = None
    tool_mode: str = "real"
    data_ready: bool = True
    degraded_local_model: bool = False
    debug_trace: dict[str, Any] = Field(default_factory=dict)


def build_failure_report(
    question: str,
    *,
    investigation_id: str = "",
    error: str,
    status_detail: str | None = None,
    evidence_gaps: list[str] | None = None,
    unresolved_questions: list[str] | None = None,
    errors: list[str] | None = None,
    warnings: list[str] | None = None,
    providers_unavailable: bool | None = None,
) -> InvestigationReport:
    """Build an explicit failed investigation report without fabricating evidence."""
    detail = status_detail or "The investigation did not complete successfully."
    gaps = list(evidence_gaps or [])
    if not gaps:
        gaps = [
            "The investigation did not complete, so unresolved evidence gaps remain."
        ]
    unresolved = list(unresolved_questions or [])
    if question and question not in unresolved:
        unresolved.append(question)
    all_errors = list(errors or [])
    if error not in all_errors:
        all_errors.append(error)
    return InvestigationReport(
        investigation_id=investigation_id,
        question=question,
        objective=question or "Investigation",
        executive_summary=f"Investigation failed: {detail}",
        status="failed",
        status_detail=detail,
        synthesis_completed=False,
        providers_unavailable=(
            providers_unavailable
            if providers_unavailable is not None
            else (
                "provider" in detail.lower()
                or "llm" in detail.lower()
                or "exhaust" in detail.lower()
            )
        ),
        evidence_gaps=gaps,
        unresolved_questions=unresolved,
        limitations=[
            "This investigation did not produce a verified conclusion.",
            detail,
        ],
        errors=all_errors,
        warnings=list(warnings or []),
    )
