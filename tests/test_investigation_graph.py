"""Lightweight verification for Stage 6 autonomous investigation agent."""

from __future__ import annotations

import json
from typing import Any

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from core.agents import create_default_registry
from core.agents.investigation import (
    HypothesisStatus,
    InvestigationConfig,
    InvestigationReport,
    ainvoke_investigation,
    build_investigation_graph,
)


class _ScriptedInvestigationLLM(BaseChatModel):
    outputs: list[str]
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "scripted-investigation-llm"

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


def test_investigation_graph_topology_has_conditional_loop() -> None:
    compiled = build_investigation_graph(mode="mock")
    dg = compiled.get_graph()
    nodes = set(dg.nodes.keys())
    assert {
        "initialize_investigation",
        "understand_question",
        "generate_hypotheses",
        "plan_investigation",
        "execute_investigation_tools",
        "analyze_evidence",
        "evaluate_hypotheses",
        "identify_evidence_gaps",
        "decide_next_step",
        "ground_investigation_findings",
        "synthesize_investigation_result",
    }.issubset(nodes)

    edges = {(e.source, e.target, e.conditional) for e in dg.edges}
    assert ("decide_next_step", "plan_investigation", True) in edges
    assert ("decide_next_step", "ground_investigation_findings", True) in edges


def test_investigation_multi_iteration_loop_and_budget_stop() -> None:
    import asyncio

    fast_llm = _ScriptedInvestigationLLM(
        outputs=[
            json.dumps(
                {
                    "objective": "Determine why MWI experienced Q3 financial losses.",
                    "entities": ["Media Wave Interactive"],
                    "time_period": "Q3",
                    "departments": ["Marketing", "Finance"],
                    "metrics": ["expenditure", "revenue"],
                    "ambiguities": [],
                }
            )
        ]
    )
    reasoning_llm = _ScriptedInvestigationLLM(
        outputs=[
            # 1. generate_hypotheses
            json.dumps(
                {
                    "hypotheses": [
                        {
                            "hypothesis_id": "H1",
                            "statement": "Vendor expenditure exceeded Q3 budget.",
                            "rationale": "Marketing spend may have spiked.",
                        },
                        {
                            "hypothesis_id": "H2",
                            "statement": "Revenue dropped due to customer churn.",
                            "rationale": "Loss may be revenue-driven.",
                        },
                    ]
                }
            ),
            # 2. iter 1 plan_investigation
            json.dumps(
                {
                    "objective": "Check Q3 documents and invoices.",
                    "questions_to_answer": ["Were vendor invoices over budget?"],
                    "tool_calls": [
                        {
                            "tool_name": "search_documents",
                            "arguments": {"query": "Q3 marketing budget", "k": 2},
                            "reason": "Find budget documents.",
                            "expected_evidence": "Budget allocations",
                            "target_hypothesis_ids": ["H1"],
                        }
                    ],
                }
            ),
            # 3. iter 1 analyze_evidence
            json.dumps(
                {
                    "findings": [
                        {
                            "finding_id": "F1",
                            "description": "Budget draft shows $140,000 allocation.",
                            "establishes": "Documented $140,000 allocation.",
                            "hypothesis_ids": ["H1"],
                            "supporting_evidence_ids": ["mock-doc-001"],
                            "contradicting_evidence_ids": [],
                            "explanation": "Matches mock-doc-001.",
                        }
                    ],
                    "contradictions": [],
                }
            ),
            # 4. iter 1 evaluate_hypotheses (H1 supported, H2 still OPEN -> CONTINUE!)
            json.dumps(
                {
                    "evaluations": [
                        {
                            "hypothesis_id": "H1",
                            "status": "SUPPORTED",
                            "supporting_evidence_ids": ["mock-doc-001"],
                            "contradicting_evidence_ids": [],
                            "evidence_gaps": [],
                            "explanation": "Supported by budget draft.",
                        },
                        {
                            "hypothesis_id": "H2",
                            "status": "OPEN",
                            "supporting_evidence_ids": [],
                            "contradicting_evidence_ids": [],
                            "evidence_gaps": ["Need SQL revenue data."],
                            "explanation": "Not yet investigated.",
                        },
                    ]
                }
            ),
            # 5. iter 1 identify_evidence_gaps
            json.dumps(
                {
                    "evidence_gaps": ["Need Q3 SQL invoice/revenue records."],
                    "unresolved_questions": ["Did revenue drop in Q3?"],
                }
            ),
            # 6. iter 2 plan_investigation
            json.dumps(
                {
                    "objective": "Check SQL records for H2.",
                    "questions_to_answer": ["What do invoice records show?"],
                    "tool_calls": [
                        {
                            "tool_name": "query_sql",
                            "arguments": {"question": "Q3 vendor invoices"},
                            "reason": "Check structured records.",
                            "expected_evidence": "Invoice rows",
                            "target_hypothesis_ids": ["H2"],
                        }
                    ],
                }
            ),
            # 7. iter 2 analyze_evidence
            json.dumps({"findings": [], "contradictions": []}),
            # 8. iter 2 evaluate_hypotheses (invented ID for H2 -> downgraded to INCONCLUSIVE)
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
                        },
                        {
                            "hypothesis_id": "H2",
                            "status": "SUPPORTED",
                            "supporting_evidence_ids": ["INVENTED-ID"],
                            "contradicting_evidence_ids": [],
                            "evidence_gaps": ["Still missing revenue data."],
                            "explanation": "Attempted without valid ID.",
                        },
                    ]
                }
            ),
            # 9. iter 2 identify_evidence_gaps
            json.dumps(
                {
                    "evidence_gaps": ["Revenue data still missing."],
                    "unresolved_questions": ["Did revenue drop?"],
                }
            ),
            # 10. ground_investigation_findings conclusion synthesis
            json.dumps(
                {
                    "executive_summary": "Investigation found budget allocation evidence.",
                    "proposed_conclusion": (
                        "Budget draft allocated $140,000 to Northstar Media [mock-doc-001]."
                    ),
                }
            ),
        ]
    )
    grounding_llm = _ScriptedInvestigationLLM(
        outputs=[
            json.dumps(
                {
                    "claims": [
                        {
                            "claim_id": "claim-001",
                            "claim_text": "Budget draft allocated $140,000 to Northstar Media.",
                            "claim_type": "NUMERICAL",
                            "source_citations_in_text": ["mock-doc-001"],
                        }
                    ]
                }
            ),
            json.dumps(
                {
                    "grounding_status": "SUPPORTED",
                    "matched_evidence_ids": ["mock-doc-001"],
                    "explanation": "Confirmed in mock-doc-001.",
                }
            ),
        ]
    )

    cfg = InvestigationConfig(max_iterations=2, max_tool_calls=6, max_hypotheses=3)
    state = asyncio.run(
        ainvoke_investigation(
            "Why did Media Wave Interactive experience financial losses in Q3?",
            mode="mock",
            fast_llm=fast_llm,
            reasoning_llm=reasoning_llm,
            grounding_llm=grounding_llm,
            config=cfg,
        )
    )

    report = InvestigationReport.model_validate(state["final_report"])
    assert report.iterations_completed == 2
    assert report.tool_calls_executed == 2
    assert report.budget_exhausted is True
    assert report.hypotheses[0].status == HypothesisStatus.SUPPORTED
    # H2 had only INVENTED-ID so must be downgraded to INCONCLUSIVE
    assert report.hypotheses[1].status == HypothesisStatus.INCONCLUSIVE
    assert report.grounding_summary["grounding_completed"] is True
    assert "Verified Findings" in report.grounded_conclusion


def test_real_mode_with_no_real_tools_stops_honestly() -> None:
    import asyncio

    registry = create_default_registry(mode="real", load_env=False)
    fast_llm = _ScriptedInvestigationLLM(
        outputs=[json.dumps({"objective": "Investigate Q3 losses.", "entities": []})]
    )
    reasoning_llm = _ScriptedInvestigationLLM(
        outputs=[
            json.dumps(
                {
                    "hypotheses": [
                        {"hypothesis_id": "H1", "statement": "Spend increased."}
                    ]
                }
            ),
            json.dumps({"executive_summary": "No tools.", "proposed_conclusion": "No evidence."}),
        ]
    )
    grounding_llm = _ScriptedInvestigationLLM(outputs=[json.dumps({"claims": []})])

    state = asyncio.run(
        ainvoke_investigation(
            "Why did MWI lose money?",
            registry=registry,
            fast_llm=fast_llm,
            reasoning_llm=reasoning_llm,
            grounding_llm=grounding_llm,
        )
    )
    report = InvestigationReport.model_validate(state["final_report"])
    assert report.tool_calls_executed == 0
    assert report.budget_exhausted is True
