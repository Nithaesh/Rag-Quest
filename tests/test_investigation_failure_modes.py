"""Provider-failure and termination coverage for the Stage 6 investigation graph."""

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

from apps.api.dependencies import get_investigation_graph
from apps.api.main import create_app
from core.agents.investigation.config import InvestigationConfig, investigation_recursion_limit
from core.agents.investigation.graph import ainvoke_investigation, build_investigation_graph
from core.agents.investigation.models import InvestigationReport
from core.agents.investigation.routing import evaluate_stopping_decision
from core.agents.investigation.state import InvestigationState
from core.llm.exceptions import LLMProviderExhaustedError, LLMRateLimitError


class _FailingInvestigationLLM(BaseChatModel):
    """Scripted chat model that can raise provider exhaustion at a chosen call."""

    outputs: list[str]
    fail_at_call: int | None = None
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "failing-investigation-llm"

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        self.calls += 1
        if self.fail_at_call is not None and self.calls == self.fail_at_call:
            raise LLMProviderExhaustedError(
                [
                    (
                        "gemini",
                        LLMRateLimitError(
                            "429 tokens per day (TPD) exhausted. Please try again in 7m."
                        ),
                    ),
                    ("groq", LLMRateLimitError("429 tokens per day (TPD) exhausted.")),
                ]
            )
        idx = min(self.calls - 1, len(self.outputs) - 1)
        return ChatResult(
            generations=[ChatGeneration(message=AIMessage(content=self.outputs[idx]))]
        )


_SCOPE_JSON = json.dumps(
    {
        "objective": "Determine why MWI experienced Q3 financial losses.",
        "entities": ["Media Wave Interactive"],
        "time_period": "Q3",
        "departments": ["Marketing", "Finance"],
        "metrics": ["expenditure", "revenue"],
        "ambiguities": [],
    }
)

_HYPOTHESES_JSON = json.dumps(
    {
        "hypotheses": [
            {
                "hypothesis_id": "H1",
                "statement": "Vendor expenditure exceeded the Q3 budget.",
                "rationale": "Marketing spend may have spiked.",
            }
        ]
    }
)

_PLAN_JSON = json.dumps(
    {
        "objective": "Check Q3 documents.",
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
)

_ANALYSIS_JSON = json.dumps({"findings": [], "contradictions": []})

_EVALUATION_JSON = json.dumps(
    {
        "evaluations": [
            {
                "hypothesis_id": "H1",
                "status": "INCONCLUSIVE",
                "supporting_evidence_ids": [],
                "contradicting_evidence_ids": [],
                "evidence_gaps": ["Need more Q3 records."],
                "explanation": "Not enough evidence yet.",
            }
        ]
    }
)

_GAPS_JSON = json.dumps(
    {
        "evidence_gaps": ["Need Q3 revenue data."],
        "unresolved_questions": ["Did revenue drop in Q3?"],
    }
)


def _reasoning_outputs() -> list[str]:
    return [
        _HYPOTHESES_JSON,
        _PLAN_JSON,
        _ANALYSIS_JSON,
        _EVALUATION_JSON,
        _GAPS_JSON,
    ]


@pytest.mark.parametrize(
    ("fail_at_call", "stage_name"),
    [
        (1, "generate_hypotheses"),
        (2, "plan_investigation"),
        (3, "analyze_evidence"),
        (4, "evaluate_hypotheses"),
        (5, "identify_evidence_gaps"),
    ],
)
def test_provider_exhaustion_at_each_reasoning_stage_fails_fast(
    fail_at_call: int, stage_name: str
) -> None:
    fast = _FailingInvestigationLLM(outputs=[_SCOPE_JSON])
    reasoning = _FailingInvestigationLLM(
        outputs=_reasoning_outputs(),
        fail_at_call=fail_at_call,
    )
    grounding = _FailingInvestigationLLM(outputs=[json.dumps({"claims": []})])

    state = asyncio.run(
        ainvoke_investigation(
            "Why did Media Wave Interactive lose money in Q3?",
            mode="mock",
            fast_llm=fast,
            reasoning_llm=reasoning,
            grounding_llm=grounding,
            config=InvestigationConfig(max_iterations=3, max_tool_calls=6),
        )
    )

    report = InvestigationReport.model_validate(state["final_report"])
    assert report.status == "failed"
    assert report.providers_unavailable is True
    assert report.synthesis_completed is False
    assert stage_name in report.status_detail
    assert report.evidence_gaps
    assert report.executive_summary.startswith("Investigation failed")
    # The graph must not call the grounding/synthesis stage after exhaustion.
    assert grounding.calls == 0
    assert reasoning.calls == fail_at_call


def test_provider_exhaustion_during_understanding_skips_all_later_llm_stages() -> None:
    fast = _FailingInvestigationLLM(outputs=[_SCOPE_JSON], fail_at_call=1)
    reasoning = _FailingInvestigationLLM(outputs=_reasoning_outputs())
    grounding = _FailingInvestigationLLM(outputs=[json.dumps({"claims": []})])

    state = asyncio.run(
        ainvoke_investigation(
            "Why did AWU lose money?",
            mode="mock",
            fast_llm=fast,
            reasoning_llm=reasoning,
            grounding_llm=grounding,
            config=InvestigationConfig(max_iterations=3),
        )
    )

    report = InvestigationReport.model_validate(state["final_report"])
    assert report.status == "failed"
    assert report.providers_unavailable is True
    assert "understand_question" in report.status_detail
    assert reasoning.calls == 0
    assert grounding.calls == 0


def test_stopping_rules_cover_no_new_evidence_and_provider_exhaustion() -> None:
    base: InvestigationState = {
        "config": InvestigationConfig(max_iterations=5).model_dump(),
        "iteration_count": 1,
        "tool_call_count": 1,
        "last_iteration_tool_calls": 1,
        "last_iteration_new_evidence": 0,
        "hypotheses": [{"status": "OPEN"}],
        "evidence_gaps": ["need data"],
    }

    decision, reason, exhausted = evaluate_stopping_decision(
        base, has_available_tools=True
    )
    assert decision == "FINISH"
    assert "No new evidence" in reason
    assert exhausted is False

    provider_state: InvestigationState = {
        **base,
        "last_iteration_new_evidence": 1,
        "providers_unavailable": True,
    }
    decision, reason, exhausted = evaluate_stopping_decision(
        provider_state, has_available_tools=True
    )
    assert decision == "FINISH"
    assert "providers" in reason.lower()
    assert exhausted is False


def test_synthesis_validation_failure_returns_failed_report_without_fabrication() -> None:
    fast = _FailingInvestigationLLM(outputs=[_SCOPE_JSON])
    reasoning = _FailingInvestigationLLM(
        outputs=[
            _HYPOTHESES_JSON,
            _PLAN_JSON,
            _ANALYSIS_JSON,
            _EVALUATION_JSON,
            json.dumps({"unexpected": "shape"}),
        ]
    )
    grounding = _FailingInvestigationLLM(outputs=[json.dumps({"claims": []})])

    state = asyncio.run(
        ainvoke_investigation(
            "Why did Media Wave Interactive lose money in Q3?",
            mode="mock",
            fast_llm=fast,
            reasoning_llm=reasoning,
            grounding_llm=grounding,
            config=InvestigationConfig(max_iterations=1, max_tool_calls=4),
        )
    )

    report = InvestigationReport.model_validate(state["final_report"])
    assert report.status == "failed"
    assert report.synthesis_completed is False
    assert report.providers_unavailable is False
    assert "synthesis failed" in report.status_detail.lower()
    assert report.grounded_conclusion == ""
    assert report.executive_summary.startswith("Investigation failed")
    assert report.evidence_gaps
    assert grounding.calls == 0


def test_graph_recursion_error_is_converted_to_explicit_failure() -> None:
    fast = _FailingInvestigationLLM(outputs=[_SCOPE_JSON])
    reasoning = _FailingInvestigationLLM(outputs=_reasoning_outputs())

    state = asyncio.run(
        ainvoke_investigation(
            "Why did Media Wave Interactive lose money in Q3?",
            mode="mock",
            fast_llm=fast,
            reasoning_llm=reasoning,
            config=InvestigationConfig(max_iterations=3),
            recursion_limit=1,
        )
    )

    report = InvestigationReport.model_validate(state["final_report"])
    assert report.status == "failed"
    assert "recursion limit" in report.status_detail.lower()
    assert report.evidence_gaps
    assert any("GraphRecursionError" in error for error in report.errors)


def test_recursion_limit_is_sized_above_the_configured_loop_depth() -> None:
    assert investigation_recursion_limit(1) >= 20
    assert investigation_recursion_limit(7) > 12 + 7 * 6


def test_api_exposes_accepted_running_failed_and_failed_report() -> None:
    fast = _FailingInvestigationLLM(outputs=[_SCOPE_JSON], fail_at_call=1)
    reasoning = _FailingInvestigationLLM(outputs=_reasoning_outputs())
    grounding = _FailingInvestigationLLM(outputs=[json.dumps({"claims": []})])
    inv_graph = build_investigation_graph(
        fast_llm=fast,
        reasoning_llm=reasoning,
        grounding_llm=grounding,
        config=InvestigationConfig(max_iterations=2),
        mode="mock",
    )

    app = create_app()
    app.dependency_overrides[get_investigation_graph] = lambda: inv_graph

    with TestClient(app) as client:
        start = client.post(
            "/api/investigate",
            json={"question": "Why did MWI lose money in Q3?", "depth": 2},
        )
        assert start.status_code == 200
        start_body = start.json()
        assert start_body["status"] == "accepted"
        run_id = start_body["run_id"]

        stream = client.get(f"/api/investigate/{run_id}/stream")
        assert stream.status_code == 200
        assert '"status": "running"' in stream.text
        assert '"status": "failed"' in stream.text
        assert "event: error" in stream.text
        assert "event: final" not in stream.text

        report = client.get(f"/api/investigate/{run_id}/report")
        assert report.status_code == 200
        report_body = report.json()
        assert report_body["status"] == "failed"
        assert report_body["synthesis_completed"] is False
        assert report_body["providers_unavailable"] is True
        assert report_body["gaps"]

