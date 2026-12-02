"""Integration Phase 1 checks: Developer A retrieval + C agents + FastAPI + SSE."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from apps.api.dependencies import get_investigation_graph, get_qa_graph, get_tool_registry
from apps.api.main import create_app
from core.agents import (
    MissingToolImplementationError,
    create_integrated_registry,
    create_qa_graph,
)
from core.agents.investigation import InvestigationConfig, build_investigation_graph
from core.retrieval.tools import Evidence as DevAEvidence
from core.retrieval.tools import ToolResult as DevAToolResult


class _ScriptedModel(BaseChatModel):
    outputs: list[str]
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-integration-model"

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


def test_integrated_registry_registers_dev_a_and_dev_b_in_real_mode() -> None:
    from core.agents.tool_registry import create_default_registry

    default_registry = create_default_registry(mode="real", load_env=False)
    for b_tool in ("query_sql", "search_logs", "resolve_entity", "build_timeline"):
        assert default_registry.get(b_tool).is_available("real") is False
        sample_args = {
            "query_sql": {"question": "test"},
            "search_logs": {"query": "test"},
            "resolve_entity": {"name_or_id": "MWI"},
            "build_timeline": {"entity_ids": ["1"]},
        }
        with pytest.raises(MissingToolImplementationError):
            default_registry.execute(b_tool, sample_args[b_tool])

    registry = create_integrated_registry(mode="real", load_env=False)
    for tool_name in (
        "search_documents",
        "search_comms",
        "get_source_catalog",
        "query_sql",
        "run_validated_sql",
        "search_logs",
        "resolve_entity",
        "build_timeline",
        "get_schema_cards",
        "verify_claims",
    ):
        assert registry.get(tool_name).is_available("real") is True


def test_round1_qa_with_dev_a_contract_shape_and_evidence_lookup() -> None:
    registry = create_integrated_registry(mode="real", load_env=False)

    def _fake_dev_a_search_docs(
        query: str, k: int = 8, filters: dict[str, Any] | None = None
    ) -> DevAToolResult:
        return DevAToolResult(
            tool="search_documents",
            ok=True,
            evidence=[
                DevAEvidence(
                    evidence_id="chunk-a-001",
                    source_type="DOC",
                    source_ref="Q3_Board_Review.pdf",
                    locator="p4",
                    citation="[DOC: Q3_Board_Review.pdf#p4]",
                    text="Cloud variance was ₹18 lakh in Q3.",
                    score=0.94,
                    metadata={"page": 4},
                )
            ],
            data={"query": query, "returned": 1},
        )

    registry.register_real("search_documents", _fake_dev_a_search_docs, replace=True)

    fast_llm = _ScriptedModel(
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
    reasoning_llm = _ScriptedModel(
        outputs=[
            "Cloud variance was ₹18 lakh in Q3 [DOC: Q3_Board_Review.pdf#p4]."
        ]
    )
    grounding_llm = _ScriptedModel(
        outputs=[
            json.dumps(
                {
                    "claims": [
                        {
                            "claim_id": "claim-001",
                            "claim_text": "Cloud variance was ₹18 lakh in Q3.",
                            "claim_type": "NUMERICAL",
                            "source_citations_in_text": ["DOC: Q3_Board_Review.pdf#p4"],
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "grounding_status": "SUPPORTED",
                    "matched_evidence_ids": ["chunk-a-001"],
                    "explanation": "Matches Q3_Board_Review.pdf#p4.",
                }
            ),
        ]
    )

    qa_graph = create_qa_graph(
        registry=registry,
        fast_llm=fast_llm,
        reasoning_llm=reasoning_llm,
        grounding_llm=grounding_llm,
    )

    app = create_app()
    app.dependency_overrides[get_tool_registry] = lambda: registry
    app.dependency_overrides[get_qa_graph] = lambda: qa_graph

    with TestClient(app) as client:
        chat_res = client.post("/api/chat", json={"question": "What was the Q3 cloud variance?"})
        assert chat_res.status_code == 200
        body = chat_res.json()
        assert body["status"] == "completed"
        assert body["evidence_ids"] == ["chunk-a-001"]
        assert "Q3_Board_Review.pdf" in body["evidence"][0]["source_ref"]

        ev_res = client.get("/api/evidence/chunk-a-001")
        assert ev_res.status_code == 200
        assert ev_res.json()["citation"] == "[DOC: Q3_Board_Review.pdf#p4]"


def test_round2_investigation_api_and_sse_streaming() -> None:
    registry = create_integrated_registry(mode="mock", load_env=False)
    fast_llm = _ScriptedModel(
        outputs=[json.dumps({"objective": "Investigate Q3 variance.", "entities": ["MWI"]})]
    )
    reasoning_llm = _ScriptedModel(
        outputs=[
            json.dumps({"hypotheses": [{"hypothesis_id": "H1", "statement": "Spend spiked."}]}),
            json.dumps(
                {
                    "objective": "Search docs",
                    "questions_to_answer": ["What is in docs?"],
                    "tool_calls": [
                        {
                            "tool_name": "search_documents",
                            "arguments": {"query": "Q3 variance", "k": 2},
                            "reason": "Check docs",
                            "expected_evidence": "Budget doc",
                            "target_hypothesis_ids": ["H1"],
                        }
                    ],
                }
            ),
            json.dumps({"findings": [], "contradictions": []}),
            json.dumps(
                {
                    "evaluations": [
                        {
                            "hypothesis_id": "H1",
                            "status": "SUPPORTED",
                            "supporting_evidence_ids": ["mock-doc-001"],
                            "contradicting_evidence_ids": [],
                            "evidence_gaps": [],
                            "explanation": "Supported by mock-doc-001.",
                        }
                    ]
                }
            ),
            json.dumps({"evidence_gaps": [], "unresolved_questions": []}),
            json.dumps(
                {
                    "executive_summary": "Spend spiked in Q3.",
                    "proposed_conclusion": "Allocated $140,000 [mock-doc-001].",
                }
            ),
        ]
    )
    grounding_llm = _ScriptedModel(outputs=[json.dumps({"claims": []})])
    inv_graph = build_investigation_graph(
        registry=registry,
        fast_llm=fast_llm,
        reasoning_llm=reasoning_llm,
        grounding_llm=grounding_llm,
        config=InvestigationConfig(max_iterations=1, max_tool_calls=2),
    )

    app = create_app()
    app.dependency_overrides[get_investigation_graph] = lambda: inv_graph

    with TestClient(app) as client:
        start = client.post(
            "/api/investigate",
            json={"question": "Why did MWI lose money in Q3?", "depth": 1},
        )
        assert start.status_code == 200
        run_id = start.json()["run_id"]

        stream = client.get(f"/api/investigate/{run_id}/stream")
        assert stream.status_code == 200
        assert "event: trace" in stream.text
        assert "event: final" in stream.text

        report = client.get(f"/api/investigate/{run_id}/report")
        assert report.status_code == 200
        assert report.json()["hypotheses"][0]["verdict"] == "supported"
        assert asyncio is not None
