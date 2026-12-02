"""Deterministic tool routing and conditional edge logic for the Q&A graph."""

from __future__ import annotations

from typing import Any, Literal

from core.agents.qa_state import QAState, QuestionClassification
from core.agents.tool_registry import ToolRegistry

_SOURCE_TO_TOOL: dict[str, str] = {
    "document": "search_documents",
    "email": "search_comms",
    "slack": "search_comms",
    "communication": "search_comms",
    "sql": "query_sql",
    "database": "query_sql",
    "log": "search_logs",
    "entity": "resolve_entity",
    "timeline": "build_timeline",
}

_CATEGORY_DEFAULT_TOOLS: dict[str, list[str]] = {
    "document": ["search_documents"],
    "communication": ["search_comms"],
    "database": ["query_sql"],
    "log": ["search_logs"],
    "entity": ["resolve_entity"],
    "timeline": ["resolve_entity", "build_timeline"],
    "general_or_unsupported": [],
}


def build_tool_arguments(
    tool_name: str,
    question: str,
    classification: QuestionClassification,
) -> dict[str, Any]:
    """Construct validated input arguments for a routed tool."""
    if tool_name in ("search_documents", "search_comms"):
        return {"query": question, "k": 8}
    if tool_name == "query_sql":
        return {"question": question, "max_rows": 200}
    if tool_name == "search_logs":
        return {"query": question, "limit": 50}
    if tool_name == "resolve_entity":
        target = classification.entity_hints[0] if classification.entity_hints else question
        return {"name_or_id": target}
    if tool_name == "build_timeline":
        entity_ids = classification.entity_hints or [question]
        return {"entity_ids": entity_ids}
    return {}


def select_tools_for_classification(
    question: str,
    classification: QuestionClassification,
    registry: ToolRegistry,
) -> tuple[list[str], dict[str, dict[str, Any]], list[str]]:
    """Map question classification to registered tools and validated argument dicts.

    Returns ``(selected_tools, tool_inputs, warnings)``.
    """
    warnings: list[str] = []
    candidates: list[str] = []

    if classification.category == "multi_source" or classification.requires_multi_source:
        for src in classification.relevant_sources:
            mapped = _SOURCE_TO_TOOL.get(src.strip().lower())
            if mapped and mapped not in candidates:
                candidates.append(mapped)
        if not candidates:
            candidates = ["search_documents", "search_comms", "query_sql"]
    else:
        candidates = list(_CATEGORY_DEFAULT_TOOLS.get(classification.category, []))

    # Ensure build_timeline has entity resolution ahead of it when needed
    if (
        "build_timeline" in candidates
        and "resolve_entity" not in candidates
        and not classification.entity_hints
    ):
        candidates.insert(candidates.index("build_timeline"), "resolve_entity")

    selected: list[str] = []
    tool_inputs: dict[str, dict[str, Any]] = {}

    for tool_name in candidates:
        if not registry.has_tool(tool_name):
            warnings.append(f"Routed tool '{tool_name}' is not registered; skipped.")
            continue
        selected.append(tool_name)
        tool_inputs[tool_name] = build_tool_arguments(tool_name, question, classification)

    return selected, tool_inputs, warnings


def route_after_classification(
    state: QAState,
) -> Literal["route_tools", "handle_unsupported", "finalize"]:
    """Route unsupported questions or classification failures away from tool execution."""
    if state.get("status") == "failed":
        return "finalize"
    if state.get("query_type") == "general_or_unsupported":
        return "handle_unsupported"
    return "route_tools"


def route_after_evidence(
    state: QAState,
) -> Literal["synthesize_answer", "handle_insufficient_evidence"]:
    """Prevent answer synthesis from hallucinating when no evidence was retrieved."""
    if not state.get("evidence"):
        return "handle_insufficient_evidence"
    return "synthesize_answer"


def route_after_citation_check(
    state: QAState,
) -> Literal["synthesize_answer", "ground_claims"]:
    """Allow at most one controlled revision if unsupported citations were detected."""
    invalid = state.get("invalid_citations") or []
    revisions = state.get("revision_count", 0)
    if invalid and revisions < 1:
        return "synthesize_answer"
    return "ground_claims"
