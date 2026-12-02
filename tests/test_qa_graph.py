"""Lightweight verification for the Stage 3 LangGraph Q&A workflow."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from core.agents import (
    Evidence,
    ToolResult,
    create_default_registry,
    create_qa_graph,
)


class _ScriptedChatModel(BaseChatModel):
    """Minimal scripted BaseChatModel (without bind_tools) to test JSON fallback & synthesis."""

    outputs: list[str]
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-chat-model"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        idx = min(self.calls, len(self.outputs) - 1)
        self.calls += 1
        msg = AIMessage(content=self.outputs[idx])
        return ChatResult(generations=[ChatGeneration(message=msg)])


def test_graph_constructs_with_expected_nodes() -> None:
    graph = create_qa_graph(mode="mock")
    node_names = set(graph.get_graph().nodes.keys())
    assert {
        "classify_question",
        "route_tools",
        "execute_tools",
        "organize_evidence",
        "synthesize_answer",
        "check_citations",
        "handle_unsupported",
        "handle_insufficient_evidence",
        "finalize",
    }.issubset(node_names)


def test_multi_source_qa_flow_preserves_evidence_and_citations() -> None:
    fast_llm = _ScriptedChatModel(
        outputs=[
            json.dumps(
                {
                    "category": "multi_source",
                    "relevant_sources": ["document", "slack"],
                    "reasoning": "Requires checking both policy documents and Slack discussions.",
                    "requires_multi_source": True,
                    "entity_hints": ["Northstar Media"],
                }
            )
        ]
    )
    reasoning_llm = _ScriptedChatModel(
        outputs=[
            (
                "**Facts:**\n"
                "- Allocated $140,000 to Northstar Media "
                "[Q3_Marketing_Budget_Draft.pdf#page=2].\n"
                "- Finance held the PO pending review "
                "[slack:#finance-approvals@2026-11-10T09:15:00Z]."
            )
        ]
    )

    grounding_llm = _ScriptedChatModel(outputs=[json.dumps({"claims": []})])
    graph = create_qa_graph(
        mode="mock",
        fast_llm=fast_llm,
        reasoning_llm=reasoning_llm,
        grounding_llm=grounding_llm,
    )
    state = asyncio.run(
        graph.ainvoke({"question": "What happened with Northstar Media's marketing budget?"})
    )

    resp = state["response"]
    assert resp["status"] == "completed"
    assert resp["query_type"] == "multi_source"
    assert resp["tools_executed"] == ["search_documents", "search_comms"]
    assert len(resp["evidence"]) >= 3
    assert "Q3_Marketing_Budget_Draft.pdf#page=2" in resp["citations"]
    assert "slack:#finance-approvals@2026-11-10T09:15:00Z" in resp["citations"]


def test_unsupported_question_skips_tools() -> None:
    fast_llm = _ScriptedChatModel(
        outputs=[
            json.dumps(
                {
                    "category": "general_or_unsupported",
                    "relevant_sources": [],
                    "reasoning": "General greeting unrelated to investigation data.",
                    "requires_multi_source": False,
                    "entity_hints": [],
                }
            )
        ]
    )
    reasoning_llm = _ScriptedChatModel(outputs=["Should not be called"])
    grounding_llm = _ScriptedChatModel(outputs=[json.dumps({"claims": []})])
    graph = create_qa_graph(
        mode="mock",
        fast_llm=fast_llm,
        reasoning_llm=reasoning_llm,
        grounding_llm=grounding_llm,
    )

    state = asyncio.run(graph.ainvoke({"question": "Hello, how are you?"}))
    resp = state["response"]
    assert resp["status"] == "unsupported"
    assert resp["tools_executed"] == []
    assert reasoning_llm.calls == 0


def test_citation_check_revises_once_and_strips_if_still_invalid() -> None:
    fast_llm = _ScriptedChatModel(
        outputs=[
            json.dumps(
                {
                    "category": "document",
                    "relevant_sources": ["document"],
                    "reasoning": "Document policy question.",
                    "requires_multi_source": False,
                    "entity_hints": [],
                }
            )
        ]
    )
    reasoning_llm = _ScriptedChatModel(
        outputs=[
            # First draft includes an invented citation
            "Budget was $140,000 [Q3_Marketing_Budget_Draft.pdf#page=2] [FAKE_CITATION.pdf].",
            # Revision keeps the real citation and drops the fake one
            "Budget was $140,000 [Q3_Marketing_Budget_Draft.pdf#page=2].",
        ]
    )

    grounding_llm = _ScriptedChatModel(outputs=[json.dumps({"claims": []})])
    graph = create_qa_graph(
        mode="mock",
        fast_llm=fast_llm,
        reasoning_llm=reasoning_llm,
        grounding_llm=grounding_llm,
    )
    state = asyncio.run(graph.ainvoke({"question": "What is the Northstar budget?"}))

    assert reasoning_llm.calls == 2
    assert state["response"]["citations"] == ["Q3_Marketing_Budget_Draft.pdf#page=2"]
    assert "FAKE_CITATION.pdf" not in state["response"]["answer"]


def test_partial_tool_failure_preserves_successful_evidence_in_real_mode() -> None:
    registry = create_default_registry(mode="real", load_env=False)
    # Register only search_documents; leave search_comms missing
    registry.register_real(
        "search_documents",
        lambda query, k=8, filters=None: ToolResult(
            success=True,
            data={"query": query},
            evidence=[
                Evidence(
                    evidence_id="real-doc-1",
                    source_type="document",
                    source_id="audit.pdf",
                    content="Real audit excerpt.",
                    citation="audit.pdf#p1",
                )
            ],
        ),
    )

    fast_llm = _ScriptedChatModel(
        outputs=[
            json.dumps(
                {
                    "category": "multi_source",
                    "relevant_sources": ["document", "slack"],
                    "reasoning": "Needs docs and Slack.",
                    "requires_multi_source": True,
                    "entity_hints": [],
                }
            )
        ]
    )
    reasoning_llm = _ScriptedChatModel(
        outputs=["Audit found relevant record [audit.pdf#p1]."]
    )

    graph = create_qa_graph(registry=registry, fast_llm=fast_llm, reasoning_llm=reasoning_llm)
    state = asyncio.run(graph.ainvoke({"question": "Check audit doc and Slack"}))

    resp = state["response"]
    assert resp["status"] == "completed"
    assert resp["tools_executed"] == ["search_documents"]
    assert resp["citations"] == ["audit.pdf#p1"]
    assert len(resp["errors"]) == 1
    assert "search_comms" in resp["errors"][0]


def test_insufficient_evidence_handled_without_hallucination() -> None:
    registry = create_default_registry(mode="real", load_env=False)
    registry.register_real(
        "search_documents",
        lambda query, k=8, filters=None: ToolResult(success=True, data={}, evidence=[]),
    )

    fast_llm = _ScriptedChatModel(
        outputs=[
            json.dumps(
                {
                    "category": "document",
                    "relevant_sources": ["document"],
                    "reasoning": "Document query.",
                    "requires_multi_source": False,
                    "entity_hints": [],
                }
            )
        ]
    )
    reasoning_llm = _ScriptedChatModel(outputs=["Should not be called"])

    graph = create_qa_graph(registry=registry, fast_llm=fast_llm, reasoning_llm=reasoning_llm)
    state = asyncio.run(graph.ainvoke({"question": "Anything about Project X?"}))

    resp = state["response"]
    assert resp["status"] == "insufficient_evidence"
    assert reasoning_llm.calls == 0
    assert "Insufficient evidence" in resp["answer"]
