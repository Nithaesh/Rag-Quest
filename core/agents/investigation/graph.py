"""LangGraph StateGraph builder and invocation helpers for Stage 6."""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph

from core.agents.investigation.config import (
    InvestigationConfig,
    investigation_recursion_limit,
    load_investigation_config,
)
from core.agents.investigation.models import build_failure_report
from core.agents.investigation.nodes import InvestigationNodeSuite
from core.agents.investigation.routing import (
    route_after_analysis,
    route_after_decision,
    route_after_evaluation,
    route_after_hypotheses,
    route_after_planning,
    route_after_understanding,
)
from core.agents.investigation.state import InvestigationState
from core.agents.tool_models import ToolMode
from core.agents.tool_registry import ToolRegistry, create_default_registry

logger = logging.getLogger(__name__)


def build_investigation_graph(
    *,
    registry: ToolRegistry | None = None,
    fast_llm: BaseChatModel | None = None,
    reasoning_llm: BaseChatModel | None = None,
    grounding_llm: BaseChatModel | None = None,
    config: InvestigationConfig | None = None,
    mode: ToolMode | str | None = None,
) -> Any:
    """Construct and compile the Stage 6 autonomous investigation ``StateGraph``."""
    active_registry = registry or create_default_registry(mode=mode)
    nodes = InvestigationNodeSuite(
        active_registry,
        fast_llm=fast_llm,
        reasoning_llm=reasoning_llm,
        grounding_llm=grounding_llm,
        config=config,
    )

    builder = StateGraph(InvestigationState)

    builder.add_node("initialize_investigation", nodes.initialize_investigation)
    builder.add_node("understand_question", nodes.understand_question)
    builder.add_node("explore_data", nodes.explore_data)
    builder.add_node("generate_hypotheses", nodes.generate_hypotheses)
    builder.add_node("plan_investigation", nodes.plan_investigation)
    builder.add_node("execute_investigation_tools", nodes.execute_investigation_tools)
    builder.add_node("pivot_on_entities", nodes.pivot_on_entities)
    builder.add_node("refine_hypotheses", nodes.refine_hypotheses)
    builder.add_node("analyze_evidence", nodes.analyze_evidence)
    builder.add_node("evaluate_hypotheses", nodes.evaluate_hypotheses)
    builder.add_node("identify_evidence_gaps", nodes.identify_evidence_gaps)
    builder.add_node("decide_next_step", nodes.decide_next_step)
    builder.add_node("answer_question", nodes.answer_question)
    builder.add_node("ground_investigation_findings", nodes.ground_investigation_findings)
    builder.add_node("synthesize_investigation_result", nodes.synthesize_investigation_result)

    builder.add_edge(START, "initialize_investigation")
    builder.add_edge("initialize_investigation", "understand_question")
    builder.add_conditional_edges(
        "understand_question",
        route_after_understanding,
        {
            "explore_data": "explore_data",
            "synthesize_investigation_result": "synthesize_investigation_result",
        },
    )
    builder.add_edge("explore_data", "generate_hypotheses")
    builder.add_conditional_edges(
        "generate_hypotheses",
        route_after_hypotheses,
        {
            "plan_investigation": "plan_investigation",
            "synthesize_investigation_result": "synthesize_investigation_result",
        },
    )
    builder.add_conditional_edges(
        "plan_investigation",
        route_after_planning,
        {
            "execute_investigation_tools": "execute_investigation_tools",
            "synthesize_investigation_result": "synthesize_investigation_result",
        },
    )
    builder.add_edge("execute_investigation_tools", "pivot_on_entities")
    builder.add_edge("pivot_on_entities", "refine_hypotheses")
    builder.add_edge("refine_hypotheses", "analyze_evidence")
    builder.add_conditional_edges(
        "analyze_evidence",
        route_after_analysis,
        {
            "evaluate_hypotheses": "evaluate_hypotheses",
            "decide_next_step": "decide_next_step",
        },
    )
    builder.add_conditional_edges(
        "evaluate_hypotheses",
        route_after_evaluation,
        {
            "identify_evidence_gaps": "identify_evidence_gaps",
            "decide_next_step": "decide_next_step",
        },
    )
    builder.add_edge("identify_evidence_gaps", "decide_next_step")
    builder.add_conditional_edges(
        "decide_next_step",
        route_after_decision,
        {
            "plan_investigation": "plan_investigation",
            "answer_question": "answer_question",
            "synthesize_investigation_result": "synthesize_investigation_result",
        },
    )
    builder.add_edge("answer_question", "ground_investigation_findings")
    builder.add_edge("ground_investigation_findings", "synthesize_investigation_result")
    builder.add_edge("synthesize_investigation_result", END)

    return builder.compile()


async def ainvoke_investigation(
    question: str,
    *,
    registry: ToolRegistry | None = None,
    fast_llm: BaseChatModel | None = None,
    reasoning_llm: BaseChatModel | None = None,
    grounding_llm: BaseChatModel | None = None,
    config: InvestigationConfig | None = None,
    mode: ToolMode | str | None = None,
    recursion_limit: int | None = None,
) -> dict[str, Any]:
    """Asynchronously run an end-to-end investigation and return the final state."""
    import uuid

    from core.llm.audit import get_current_audit_tracker, llm_audit_scope

    compiled = build_investigation_graph(
        registry=registry,
        fast_llm=fast_llm,
        reasoning_llm=reasoning_llm,
        grounding_llm=grounding_llm,
        config=config,
        mode=mode,
    )
    active_config = config or load_investigation_config()
    graph_config = {
        "recursion_limit": recursion_limit
        or investigation_recursion_limit(active_config.max_iterations)
    }

    async def _invoke() -> dict[str, Any]:
        try:
            return await compiled.ainvoke({"question": question}, config=graph_config)
        except GraphRecursionError as exc:
            logger.error("Investigation hit LangGraph recursion limit: %s", exc)
            report = build_failure_report(
                question,
                investigation_id=f"inv-{uuid.uuid4().hex[:12]}",
                error=f"GraphRecursionError: {exc}",
                status_detail=(
                    "Investigation exceeded the maximum LangGraph recursion limit "
                    "before producing a conclusive result."
                ),
            )
            return {
                "question": question,
                "status": "failed",
                "errors": [f"GraphRecursionError: {exc}"],
                "final_report": report.model_dump(mode="json"),
            }

    if get_current_audit_tracker() is None:
        with llm_audit_scope():
            return await _invoke()
    return await _invoke()


def invoke_investigation(
    question: str,
    *,
    registry: ToolRegistry | None = None,
    fast_llm: BaseChatModel | None = None,
    reasoning_llm: BaseChatModel | None = None,
    grounding_llm: BaseChatModel | None = None,
    config: InvestigationConfig | None = None,
    mode: ToolMode | str | None = None,
    recursion_limit: int | None = None,
) -> dict[str, Any]:
    """Synchronously run an end-to-end investigation and return the final state."""
    import asyncio

    return asyncio.run(
        ainvoke_investigation(
            question,
            registry=registry,
            fast_llm=fast_llm,
            reasoning_llm=reasoning_llm,
            grounding_llm=grounding_llm,
            config=config,
            mode=mode,
            recursion_limit=recursion_limit,
        )
    )


# Module-level compiled graph for LangGraph Studio / CLI discovery
graph = build_investigation_graph()
