"""Typed LangGraph state and response contracts for Stage 3 Q&A workflow."""

from __future__ import annotations

from typing import Any, Literal, TypedDict

from pydantic import BaseModel, Field

QuestionCategory = Literal[
    "document",
    "communication",
    "database",
    "log",
    "entity",
    "timeline",
    "multi_source",
    "general_or_unsupported",
]

QAStatus = Literal[
    "pending",
    "completed",
    "unsupported",
    "insufficient_evidence",
    "failed",
]


class QuestionClassification(BaseModel):
    """Structured output produced by the question classification node."""

    category: QuestionCategory
    relevant_sources: list[str] = Field(default_factory=list)
    reasoning: str = Field(..., min_length=1)
    requires_multi_source: bool = False
    entity_hints: list[str] = Field(default_factory=list)


class QAResponse(BaseModel):
    """Proposed structured output contract for Stage 3 Q&A responses.

    Kept JSON-serializable for future FastAPI and SSE integration.
    """

    question: str
    answer: str
    query_type: QuestionCategory
    citations: list[str] = Field(default_factory=list)
    evidence_ids: list[str] = Field(default_factory=list)
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    sources_used: list[str] = Field(default_factory=list)
    tools_executed: list[str] = Field(default_factory=list)
    claims: list[dict[str, Any]] = Field(default_factory=list)
    evidence_gaps: list[str] = Field(default_factory=list)
    status: QAStatus = "completed"
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)


class QAState(TypedDict, total=False):
    """Serializable LangGraph state passed between Q&A workflow nodes."""

    question: str
    query_type: QuestionCategory
    classification: dict[str, Any]
    selected_tools: list[str]
    tool_inputs: dict[str, dict[str, Any]]
    tool_results: list[dict[str, Any]]
    evidence: list[dict[str, Any]]
    draft_answer: str
    answer: str
    citations: list[str]
    invalid_citations: list[str]
    revision_count: int
    sources_used: list[str]
    claims: list[dict[str, Any]]
    evidence_gaps: list[str]
    grounded_answer: dict[str, Any]
    warnings: list[str]
    errors: list[str]
    status: QAStatus
    response: dict[str, Any]
