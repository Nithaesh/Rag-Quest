"""LangGraph StateGraph builder and invocation helpers for Stage 6."""

from __future__ import annotations

from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langgraph.graph import END, START, StateGraph

from core.agents.investigation.config import InvestigationConfig
from core.agents.investigation.nodes import InvestigationNodeSuite
from core.agents.investigation.routing import route_after_decision
from core.agents.investigation.state import InvestigationState
from core.agents.tool_models import ToolMode
from core.agents.tool_registry import ToolRegistry, create_default_registry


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
    builder.add_node("generate_hypotheses", nodes.generate_hypotheses)
    builder.add_node("plan_investigation", nodes.plan_investigation)
    builder.add_node("execute_investigation_tools", nodes.execute_investigation_tools)
    builder.add_node("analyze_evidence", nodes.analyze_evidence)
    builder.add_node("evaluate_hypotheses", nodes.evaluate_hypotheses)
    builder.add_node("identify_evidence_gaps", nodes.identify_evidence_gaps)
    builder.add_node("decide_next_step", nodes.decide_next_step)
    builder.add_node("ground_investigation_findings", nodes.ground_investigation_findings)
    builder.add_node("synthesize_investigation_result", nodes.synthesize_investigation_result)

    builder.add_edge(START, "initialize_investigation")
    builder.add_edge("initialize_investigation", "understand_question")
    builder.add_edge("understand_question", "generate_hypotheses")
    builder.add_edge("generate_hypotheses", "plan_investigation")
    builder.add_edge("plan_investigation", "execute_investigation_tools")
    builder.add_edge("execute_investigation_tools", "analyze_evidence")
    builder.add_edge("analyze_evidence", "evaluate_hypotheses")
    builder.add_edge("evaluate_hypotheses", "identify_evidence_gaps")
    builder.add_edge("identify_evidence_gaps", "decide_next_step")
    builder.add_conditional_edges(
        "decide_next_step",
        route_after_decision,
        {
            "plan_investigation": "plan_investigation",
            "ground_investigation_findings": "ground_investigation_findings",
        },
    )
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
) -> dict[str, Any]:
    """Asynchronously run an end-to-end investigation and return the final state."""
    from core.llm.audit import get_current_audit_tracker, llm_audit_scope

    compiled = build_investigation_graph(
        registry=registry,
        fast_llm=fast_llm,
        reasoning_llm=reasoning_llm,
        grounding_llm=grounding_llm,
        config=config,
        mode=mode,
    )
    if get_current_audit_tracker() is None:
        with llm_audit_scope():
            return await compiled.ainvoke({"question": question})
    return await compiled.ainvoke({"question": question})


def invoke_investigation(
    question: str,
    *,
    registry: ToolRegistry | None = None,
    fast_llm: BaseChatModel | None = None,
    reasoning_llm: BaseChatModel | None = None,
    grounding_llm: BaseChatModel | None = None,
    config: InvestigationConfig | None = None,
    mode: ToolMode | str | None = None,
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
        )
    )


# Module-level compiled graph for LangGraph Studio / CLI discovery
graph = build_investigation_graph()
