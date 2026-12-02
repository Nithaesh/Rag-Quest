"""LangGraph StateGraph builder for the Stage 3 Q&A agent."""

from __future__ import annotations

from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langgraph.graph import END, START, StateGraph

from core.agents.qa_nodes import QANodeSuite
from core.agents.qa_router import (
    route_after_citation_check,
    route_after_classification,
    route_after_evidence,
)
from core.agents.qa_state import QAState
from core.agents.tool_models import ToolMode
from core.agents.tool_registry import ToolRegistry, create_default_registry


def create_qa_graph(
    *,
    registry: ToolRegistry | None = None,
    fast_llm: BaseChatModel | None = None,
    reasoning_llm: BaseChatModel | None = None,
    grounding_llm: BaseChatModel | None = None,
    mode: ToolMode | str | None = None,
) -> Any:
    """Construct and compile the Stage 3/5 LangGraph Q&A workflow.

    Args:
        registry: Optional preconfigured ``ToolRegistry``. Defaults to
            ``create_default_registry(mode=mode)`` (reading ``TOOL_MODE`` from env).
        fast_llm: Optional chat model for classification (defaults to ``get_llm("fast")``).
        reasoning_llm: Optional chat model for synthesis (defaults to ``get_llm("reasoning")``).
        grounding_llm: Optional chat model for Stage 5 claim grounding.
        mode: Optional ``"mock"`` or ``"real"`` override when creating the default registry.
    """
    active_registry = registry or create_default_registry(mode=mode)
    nodes = QANodeSuite(
        active_registry,
        fast_llm=fast_llm,
        reasoning_llm=reasoning_llm,
        grounding_llm=grounding_llm,
    )

    builder = StateGraph(QAState)

    builder.add_node("classify_question", nodes.classify_question)
    builder.add_node("route_tools", nodes.route_tools)
    builder.add_node("execute_tools", nodes.execute_tools)
    builder.add_node("organize_evidence", nodes.organize_evidence)
    builder.add_node("synthesize_answer", nodes.synthesize_answer)
    builder.add_node("check_citations", nodes.check_citations)
    builder.add_node("ground_claims", nodes.ground_claims)
    builder.add_node("handle_unsupported", nodes.handle_unsupported)
    builder.add_node("handle_insufficient_evidence", nodes.handle_insufficient_evidence)
    builder.add_node("finalize", nodes.finalize)

    builder.add_edge(START, "classify_question")
    builder.add_conditional_edges(
        "classify_question",
        route_after_classification,
        {
            "route_tools": "route_tools",
            "handle_unsupported": "handle_unsupported",
            "finalize": "finalize",
        },
    )
    builder.add_edge("handle_unsupported", "finalize")
    builder.add_edge("route_tools", "execute_tools")
    builder.add_edge("execute_tools", "organize_evidence")
    builder.add_conditional_edges(
        "organize_evidence",
        route_after_evidence,
        {
            "synthesize_answer": "synthesize_answer",
            "handle_insufficient_evidence": "handle_insufficient_evidence",
        },
    )
    builder.add_edge("handle_insufficient_evidence", "finalize")
    builder.add_edge("synthesize_answer", "check_citations")
    builder.add_conditional_edges(
        "check_citations",
        route_after_citation_check,
        {
            "synthesize_answer": "synthesize_answer",
            "ground_claims": "ground_claims",
        },
    )
    builder.add_edge("ground_claims", "finalize")
    builder.add_edge("finalize", END)

    return builder.compile()


# Module-level compiled graph for LangGraph Studio / CLI discovery
graph = create_qa_graph()
