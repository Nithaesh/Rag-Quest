"""Serializable LangGraph state for Stage 6 autonomous investigation."""

from __future__ import annotations

from typing import Any, Literal, TypedDict


class InvestigationState(TypedDict, total=False):
    """LangGraph state shared across investigation nodes."""

    investigation_id: str
    question: str
    config: dict[str, Any]
    scope: dict[str, Any]
    hypotheses: list[dict[str, Any]]
    current_plan: dict[str, Any]
    tool_results: list[dict[str, Any]]
    evidence_by_id: dict[str, dict[str, Any]]
    findings: list[dict[str, Any]]
    contradictions: list[str]
    evidence_gaps: list[str]
    unresolved_questions: list[str]
    iteration_count: int
    tool_call_count: int
    last_iteration_tool_calls: int
    previous_actions: list[str]
    next_decision: Literal["CONTINUE", "FINISH"]
    decision_reason: str
    budget_exhausted: bool
    proposed_conclusion: str
    grounding_result: dict[str, Any]
    final_report: dict[str, Any]
    errors: list[str]
    warnings: list[str]
