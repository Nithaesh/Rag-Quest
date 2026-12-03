"""Golden Q2 and cross-family generalization tests (runs in TOOL_MODE=real when dataset & LLM ready)."""

from __future__ import annotations

import asyncio
import re

import pytest

from core.agents.investigation import InvestigationConfig, ainvoke_investigation
from core.agents.preflight import check_readiness
from core.agents.tool_models import assert_citation_format
from core.agents.tool_registry import create_integrated_registry

_READINESS = check_readiness(tool_mode="real", load_env=True)


@pytest.mark.skipif(
    not (_READINESS.data_ready and _READINESS.llm_ready),
    reason=f"Real dataset stores or LLM not ready: missing={_READINESS.missing}",
)
def test_golden_q2_exposed_bucket_investigation() -> None:
    question = (
        "Which cloud storage bucket was exposed to public-read access, what sensitive "
        "artifacts were downloaded anonymously, and which configuration standard was violated?"
    )
    registry = create_integrated_registry(mode="real", load_env=True)
    state = asyncio.run(
        ainvoke_investigation(
            question,
            registry=registry,
            config=InvestigationConfig(max_iterations=3, max_tool_calls=25),
        )
    )
    report = state["final_report"]
    evidence = report.get("evidence") or []
    assert evidence, "Expected real evidence items from Q2 investigation."
    for ev in evidence:
        assert assert_citation_format(ev["citation"]), f"Invalid citation: {ev['citation']}"

    direct_answer = report.get("direct_answer")
    assert direct_answer is not None, "Expected non-null direct_answer for Q2"
    blob = f"{direct_answer} {evidence}"
    assert "mwi-staging-webrtc-sdk-01" in blob
    assert "public-read" in blob
    assert "198.51.100.77" in blob
    assert "Grounded record from" not in f"{direct_answer}"
    assert re.search(r"\[LOG:\s*cloud_acl_audit\.json:\d+\]", blob), "Expected cloud_acl_audit.json LOG citation"


@pytest.mark.skipif(
    not (_READINESS.data_ready and _READINESS.llm_ready),
    reason=f"Real dataset stores or LLM not ready: missing={_READINESS.missing}",
)
@pytest.mark.parametrize(
    "question",
    [
        "What caused the transcoder v4 latency incident and which service was impacted?",
        "Were any suspicious or high-velocity payouts flagged in the November fraud alert?",
        "What is the on-call handoff and postmortem SLA requirement for severity-1 incidents?",
    ],
)
def test_generalization_other_question_families(question: str) -> None:
    registry = create_integrated_registry(mode="real", load_env=True)
    state = asyncio.run(
        ainvoke_investigation(
            question,
            registry=registry,
            config=InvestigationConfig(max_iterations=2, max_tool_calls=15),
        )
    )
    report = state["final_report"]
    evidence = report.get("evidence") or []
    assert evidence, f"Expected non-empty evidence for: {question}"
    for ev in evidence:
        assert assert_citation_format(ev["citation"]), f"Invalid citation: {ev['citation']}"
    da = report.get("direct_answer")
    assert da is not None
    assert "Grounded record from" not in f"{da}"
    assert (da.get("headline") or da.get("items")), f"Expected non-empty headline/items for: {question}"
