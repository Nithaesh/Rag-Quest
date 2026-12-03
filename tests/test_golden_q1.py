"""Golden Q1 end-to-end test (runs in TOOL_MODE=real when local dataset & stores exist)."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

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
def test_golden_q1_real_mode_investigation() -> None:
    question = (
        "Which creator received a major Q3 payout despite failing mandatory onboarding "
        "requirements? How much was paid, and who approved it?"
    )
    registry = create_integrated_registry(mode="real", load_env=True)
    assert _READINESS.chunk_counts.get("EMAIL", 0) > 0, (
        f"EMAIL chunk count must be > 0 in fts.sqlite; got {_READINESS.chunk_counts}"
    )
    state = asyncio.run(
        ainvoke_investigation(
            question,
            registry=registry,
            config=InvestigationConfig(max_iterations=3, max_tool_calls=25),
        )
    )
    report = state["final_report"]
    evidence = report.get("evidence") or []
    assert evidence, "Expected real evidence items from Q1 investigation."
    evidence_citations = {str(ev.get("citation") or "").strip() for ev in evidence}
    for ev in evidence:
        assert assert_citation_format(ev["citation"]), f"Invalid citation: {ev['citation']}"

    direct_answer = report.get("direct_answer")
    assert direct_answer is not None, "Expected non-null direct_answer for Q1"

    answer_blob = f"{direct_answer}"
    assert "CR-208" in answer_blob, f"Missing CR-208 in direct_answer: {answer_blob}"
    assert "PAY-8801" in answer_blob, f"Missing PAY-8801 in direct_answer: {answer_blob}"
    assert "4,20,000" in answer_blob, f"Missing 4,20,000 in direct_answer: {answer_blob}"
    assert "EMP-040" in answer_blob, f"Missing EMP-040 in direct_answer: {answer_blob}"

    all_cits = list(direct_answer.get("citations") or [])
    for it in direct_answer.get("items") or []:
        all_cits.extend(it.get("citations") or [])
    cits_joined = " ".join(all_cits) + " " + str(direct_answer.get("summary") or "")
    for it in direct_answer.get("items") or []:
        cits_joined += " " + str(it.get("value") or "")

    assert "[SQL: payouts:PAY-8801]" in cits_joined
    assert "[SQL: creators:CR-208]" in cits_joined
    assert "[SQL: employees:EMP-040]" in cits_joined
    assert "AetherStream" in answer_blob
    assert "PENDING" in answer_blob
    assert "48200" in answer_blob or "48,200" in answer_blob
    assert "30.0%" in answer_blob or "30%" in answer_blob
    assert "2026-10-05" in answer_blob
    assert "Priya Sharma" in answer_blob

    if any(Path("data/raw").rglob("emails.json*")):
        assert re.search(r"\[EMAIL:\s*EM-0013\]", cits_joined), f"Missing EM-0013: {cits_joined}"
        assert re.search(r"\[EMAIL:\s*EM-0014\]", cits_joined), f"Missing EM-0014: {cits_joined}"
        assert "EMP-031" in answer_blob
    else:
        gaps_blob = " ".join(str(g) for g in (direct_answer.get("gaps") or []))
        assert "EMAIL" in gaps_blob, f"Expected missing EMAIL gap when emails.json absent: {gaps_blob}"

    assert re.search(r"\[SLACK:\s*SL-015[89]\]", cits_joined), (
        f"Missing SL-0158/SL-0159 citation: {cits_joined}"
    )
    assert re.search(r"\[SLACK:\s*SL-019[678]\]", cits_joined), f"Missing SL-0196/0197/0198: {cits_joined}"
    assert re.search(
        r"\[DOC:\s*(?:MWI_Creator_Monetization_Policy|Q3_2026_Financial_Summary|Creator_Onboarding_Checklist)[^\]]+#(?:p\d+|s\d+)\]",
        cits_joined,
    ), f"Missing policy/financial DOC citation with locator: {cits_joined}"
    assert re.search(r"\[DOC:\s*[^\]]+\]", cits_joined), f"Missing DOC citation: {cits_joined}"
    assert "Grounded record from" not in answer_blob, f"Stub leaked into direct_answer: {answer_blob}"
    assert "₹6,00,000.0" not in answer_blob and "₹4,20,000.0" not in answer_blob, (
        f"INR amount should not have .0 suffix: {answer_blob}"
    )

    text_to_check = [str(direct_answer.get("summary") or "")] + [
        str(it.get("value") or "") for it in (direct_answer.get("items") or [])
    ]
    for txt in text_to_check:
        for tok in re.findall(r"\[[^\]\r\n]+\]", txt):
            assert assert_citation_format(tok), f"Non-README bracket token in answer: {tok}"
            assert tok in evidence_citations, f"Citation {tok} missing from report evidence"
    for it in direct_answer.get("items") or []:
        for cit in it.get("citations") or []:
            assert assert_citation_format(cit), f"Non-README item citation: {cit}"
            assert cit in evidence_citations, f"Item citation {cit} missing from report evidence"
