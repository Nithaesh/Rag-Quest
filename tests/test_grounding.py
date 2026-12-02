"""Lightweight verification for Stage 5 claim extraction and evidence grounding."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from core.agents import Evidence, create_qa_graph
from core.agents.grounding import (
    ExtractedClaim,
    GroundingEngine,
    GroundingStatus,
    extract_claims,
    match_evidence_for_claims,
)


class _ScriptedGroundingModel(BaseChatModel):
    outputs: list[str]
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-grounding-model"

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


def test_evidence_matcher_preserves_ids_and_avoids_unrelated() -> None:
    claims = [
        ExtractedClaim(
            claim_id="claim-001",
            claim_text="Northstar Media received $140,000 under CC-402.",
            source_citations_in_text=["Q3_Marketing_Budget_Draft.pdf#page=2"],
        ),
        ExtractedClaim(
            claim_id="claim-002",
            claim_text="The server room temperature reached 95 degrees.",
        ),
    ]
    evidence = [
        Evidence(
            evidence_id="ev-1",
            source_type="document",
            source_id="Q3_Marketing_Budget_Draft.pdf",
            content="Allocated $140,000 to vendor Northstar Media under cost center CC-402.",
            citation="Q3_Marketing_Budget_Draft.pdf#page=2",
        ),
        Evidence(
            evidence_id="ev-2",
            source_type="log",
            source_id="logs:auth",
            content="User login succeeded from 10.0.0.4.",
            citation="logs:auth@2026-11-10",
        ),
    ]

    matched = match_evidence_for_claims(claims, evidence)
    assert [e.evidence_id for e in matched["claim-001"]] == ["ev-1"]
    assert matched["claim-002"] == []


def test_grounding_engine_assesses_and_builds_structured_answer() -> None:
    llm = _ScriptedGroundingModel(
        outputs=[
            json.dumps(
                {
                    "claims": [
                        {
                            "claim_id": "claim-001",
                            "claim_text": "Allocated $140,000 to Northstar Media.",
                            "claim_type": "NUMERICAL",
                            "source_citations_in_text": ["Q3_Marketing_Budget_Draft.pdf#page=2"],
                        },
                        {
                            "claim_id": "claim-002",
                            "claim_text": "The CEO personally approved the wire transfer.",
                            "claim_type": "ATTRIBUTION",
                            "source_citations_in_text": [],
                        },
                    ]
                }
            ),
            json.dumps(
                {
                    "grounding_status": "SUPPORTED",
                    "matched_evidence_ids": ["ev-1", "INVENTED-ID"],
                    "explanation": "Matches the budget draft allocation of $140,000.",
                }
            ),
        ]
    )
    evidence = [
        Evidence(
            evidence_id="ev-1",
            source_type="document",
            source_id="Q3_Marketing_Budget_Draft.pdf",
            content="Allocated $140,000 to vendor Northstar Media under CC-402.",
            citation="Q3_Marketing_Budget_Draft.pdf#page=2",
        )
    ]

    engine = GroundingEngine(llm=llm)
    grounded = asyncio.run(
        engine.ground_answer(
            "Allocated $140,000 to Northstar Media [Q3_Marketing_Budget_Draft.pdf#page=2]. "
            "The CEO personally approved the wire transfer.",
            evidence,
        )
    )

    assert grounded.grounding_completed is True
    assert len(grounded.claims) == 2
    assert grounded.claims[0].grounding_status == GroundingStatus.SUPPORTED
    # Invented IDs are stripped; only ev-1 is kept
    assert grounded.claims[0].evidence_ids == ["ev-1"]
    assert grounded.claims[1].grounding_status == GroundingStatus.UNSUPPORTED
    assert "**Verified Findings:**" in grounded.final_answer
    assert "**Unverified / Evidence Gaps:**" in grounded.final_answer
    assert len(grounded.unresolved_claims) == 1


def test_grounding_handles_malformed_llm_output_safely() -> None:
    llm = _ScriptedGroundingModel(outputs=["not valid json at all"])
    engine = GroundingEngine(llm=llm)
    grounded = asyncio.run(engine.ground_answer("Some factual claim.", []))

    assert grounded.grounding_completed is False
    assert grounded.grounding_error is not None
    assert "could not be fully grounded" in grounded.final_answer


def test_qa_graph_runs_ground_claims_node() -> None:
    fast_llm = _ScriptedGroundingModel(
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
    reasoning_llm = _ScriptedGroundingModel(
        outputs=[
            "Allocated $140,000 to Northstar Media [Q3_Marketing_Budget_Draft.pdf#page=2]."
        ]
    )
    grounding_llm = _ScriptedGroundingModel(
        outputs=[
            json.dumps(
                {
                    "claims": [
                        {
                            "claim_id": "claim-001",
                            "claim_text": "Allocated $140,000 to Northstar Media.",
                            "claim_type": "NUMERICAL",
                            "source_citations_in_text": ["Q3_Marketing_Budget_Draft.pdf#page=2"],
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "grounding_status": "SUPPORTED",
                    "matched_evidence_ids": ["mock-doc-001"],
                    "explanation": "Supported by mock document excerpt.",
                }
            ),
        ]
    )

    graph = create_qa_graph(
        mode="mock",
        fast_llm=fast_llm,
        reasoning_llm=reasoning_llm,
        grounding_llm=grounding_llm,
    )
    state = asyncio.run(graph.ainvoke({"question": "What is the Northstar budget?"}))
    resp = state["response"]
    assert resp["status"] == "completed"
    assert len(resp["claims"]) == 1
    assert resp["claims"][0]["grounding_status"] == "SUPPORTED"
    assert extract_claims is not None
