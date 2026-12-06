"""Serializable LangGraph state for Stage 6 autonomous investigation."""

from __future__ import annotations

from typing import Any, Literal, TypedDict


class InvestigationState(TypedDict, total=False):
    """LangGraph state shared across investigation nodes."""

    investigation_id: str
    question: str
    started_at: float
    config: dict[str, Any]
    scope: dict[str, Any]
    schema_cards: list[dict[str, Any]]
    source_catalog: list[dict[str, Any]]
    primary_entities: list[str]
    pivoted_ids: list[str]
    pivot_tree: list[dict[str, Any]]
    hypotheses: list[dict[str, Any]]
    current_plan: dict[str, Any]
    tool_results: list[dict[str, Any]]
    evidence_by_id: dict[str, dict[str, Any]]
    pinned_evidence_ids: list[str]
    dropped_evidence: list[dict[str, Any]]
    debug_trace: dict[str, Any]
    findings: list[dict[str, Any]]
    contradictions: list[str]
    evidence_gaps: list[str]
    unresolved_questions: list[str]
    iteration_count: int
    tool_call_count: int
    last_iteration_tool_calls: int
    last_iteration_new_evidence: int
    previous_actions: list[str]
    next_decision: Literal["CONTINUE", "FINISH"]
    decision_reason: str
    budget_exhausted: bool
    direct_answer: dict[str, Any]
    answer_mode: str
    last_error: str
    timeline: list[dict[str, Any]]
    policy_checks: list[str]
    llm_health: dict[str, Any]
    tool_mode: str
    data_ready: bool
    proposed_conclusion: str
    executive_summary: str
    grounding_result: dict[str, Any]
    final_report: dict[str, Any]
    providers_unavailable: bool
    synthesis_failed: bool
    status: Literal["completed", "failed"]
    status_detail: str
    errors: list[str]
    warnings: list[str]
