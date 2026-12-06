"""Conditional routing and deterministic stopping rules for Stage 6."""

from __future__ import annotations

import time
from typing import Literal

from core.agents.investigation.config import InvestigationConfig
from core.agents.investigation.models import HypothesisStatus
from core.agents.investigation.state import InvestigationState


def evaluate_stopping_decision(
    state: InvestigationState,
    *,
    has_available_tools: bool,
) -> tuple[Literal["CONTINUE", "FINISH"], str, bool]:
    """Decide whether to continue the investigation loop or proceed to grounding.

    Returns ``(decision, reason, budget_exhausted)``.
    """
    cfg = InvestigationConfig.model_validate(state.get("config") or {})
    iteration_count = state.get("iteration_count", 0)
    tool_call_count = state.get("tool_call_count", 0)
    last_calls = state.get("last_iteration_tool_calls", 0)
    last_new_evidence = state.get("last_iteration_new_evidence", 0)

    if state.get("providers_unavailable"):
        return (
            "FINISH",
            "All configured LLM providers are unavailable.",
            False,
        )

    started_at = float(state.get("started_at") or 0.0)
    if started_at > 0.0 and (time.monotonic() - started_at) >= cfg.max_wall_seconds:
        return (
            "FINISH",
            f"Reached wall-clock time budget ({cfg.max_wall_seconds:.0f}s) for <2m completion.",
            True,
        )

    if iteration_count >= cfg.max_iterations:
        return (
            "FINISH",
            f"Reached maximum investigation iterations ({cfg.max_iterations}).",
            True,
        )

    if tool_call_count >= cfg.max_tool_calls:
        return (
            "FINISH",
            f"Reached maximum tool-call budget ({cfg.max_tool_calls}).",
            True,
        )

    if not has_available_tools:
        return (
            "FINISH",
            "No available tools remain in the current execution mode.",
            True,
        )

    hypotheses = state.get("hypotheses") or []
    unresolved = [
        h
        for h in hypotheses
        if h.get("status") in (HypothesisStatus.OPEN.value, HypothesisStatus.INCONCLUSIVE.value)
    ]
    gaps = state.get("evidence_gaps") or []

    if hypotheses and not unresolved and not gaps:
        return (
            "FINISH",
            "All hypotheses have been resolved with supporting or contradicting evidence.",
            False,
        )

    if iteration_count >= 1 and last_calls == 0:
        return (
            "FINISH",
            "No new non-duplicate tool calls were executed in the last iteration.",
            False,
        )

    if iteration_count >= 1 and last_new_evidence == 0:
        return (
            "FINISH",
            "No new evidence was added in the last iteration.",
            False,
        )

    if iteration_count >= 1 and state.get("primary_entities") and len(state.get("evidence_by_id") or {}) >= 4:
        return (
            "FINISH",
            "Primary entities and multi-source evidence gathered in first pass.",
            False,
        )

    return (
        "CONTINUE",
        "Unresolved hypotheses or evidence gaps remain within budget.",
        False,
    )


def route_after_decision(
    state: InvestigationState,
) -> Literal[
    "plan_investigation",
    "answer_question",
    "synthesize_investigation_result",
]:
    """LangGraph conditional edge router after ``decide_next_step``."""
    if state.get("providers_unavailable"):
        if state.get("pinned_evidence_ids") or state.get("evidence_by_id"):
            return "answer_question"
        return "synthesize_investigation_result"
    if state.get("next_decision") == "CONTINUE":
        return "plan_investigation"
    return "answer_question"


def route_after_understanding(
    state: InvestigationState,
) -> Literal["explore_data", "synthesize_investigation_result"]:
    """Skip all remaining LLM stages once providers are known to be unavailable."""
    if state.get("providers_unavailable"):
        return "synthesize_investigation_result"
    return "explore_data"


def route_after_hypotheses(
    state: InvestigationState,
) -> Literal["plan_investigation", "synthesize_investigation_result"]:
    if state.get("providers_unavailable"):
        return "synthesize_investigation_result"
    return "plan_investigation"


def route_after_planning(
    state: InvestigationState,
) -> Literal["execute_investigation_tools", "synthesize_investigation_result"]:
    if state.get("providers_unavailable"):
        return "synthesize_investigation_result"
    return "execute_investigation_tools"


def route_after_analysis(
    state: InvestigationState,
) -> Literal["evaluate_hypotheses", "decide_next_step"]:
    if state.get("providers_unavailable"):
        return "decide_next_step"
    return "evaluate_hypotheses"


def route_after_evaluation(
    state: InvestigationState,
) -> Literal["identify_evidence_gaps", "decide_next_step"]:
    if state.get("providers_unavailable"):
        return "decide_next_step"
    return "identify_evidence_gaps"
