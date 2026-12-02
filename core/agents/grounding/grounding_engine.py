"""Grounding assessment orchestration using Stage 1 LLM and Stage 2 Evidence contracts."""

from __future__ import annotations

import logging
import re
from typing import Any

from langchain_core.exceptions import OutputParserException
from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import BaseModel, Field, ValidationError

from core.agents.grounding.answer_builder import build_grounded_answer
from core.agents.grounding.claim_extractor import extract_claims
from core.agents.grounding.evidence_matcher import (
    match_evidence_for_claims,
    normalize_evidence_items,
)
from core.agents.grounding.models import (
    Claim,
    ExtractedClaim,
    GroundedAnswer,
    GroundingStatus,
)
from core.agents.tool_models import Evidence
from core.llm.exceptions import LLMError
from core.llm.factory import get_llm

logger = logging.getLogger(__name__)

_ASSESSMENT_PROMPT = """Assess whether the retrieved evidence supports the factual claim below.

STRICT GROUNDING RULES:
1. A keyword match alone is NOT sufficient evidence.
2. Numerical claims (amounts, counts, percentages) must match the actual numbers in evidence.
3. Dates and time periods must not be silently changed or rounded.
4. Correlation must NOT be treated as causation.
5. Absence of evidence must NOT be treated as evidence that something did not happen.
6. If evidence is ambiguous or only covers part of the claim, choose PARTIALLY_SUPPORTED
   or UNSUPPORTED.
7. Choose CONFLICTING only if retrieved evidence items directly contradict the claim or each other.
8. Include ONLY `evidence_id` values from the candidate list below that actually
   support/inform the assessment. Never invent IDs.

Claim ({claim_id}, type={claim_type}):
{claim_text}

Candidate Evidence:
{candidates_block}
"""


class _ClaimAssessmentOutput(BaseModel):
    grounding_status: GroundingStatus
    matched_evidence_ids: list[str] = Field(default_factory=list)
    explanation: str = Field(..., min_length=1)


def _extract_json_object(raw_text: str) -> str:
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        return fence_match.group(1)
    brace_match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if brace_match:
        return brace_match.group(0)
    return cleaned


def _format_candidates(candidates: list[Evidence]) -> str:
    lines: list[str] = []
    for item in candidates:
        lines.append(
            f"- evidence_id={item.evidence_id} | source={item.source_type}:{item.source_id} "
            f"| citation={item.citation}\n"
            f"  content: {item.content}"
        )
    return "\n".join(lines)


class GroundingEngine:
    """Orchestrates claim extraction, evidence matching, assessment, and answer building."""

    def __init__(self, *, llm: BaseChatModel | None = None) -> None:
        self._llm = llm

    def _get_llm(self) -> BaseChatModel:
        if self._llm is None:
            self._llm = get_llm(task="reasoning")
        return self._llm

    async def assess_claim(
        self,
        claim: ExtractedClaim,
        candidates: list[Evidence],
    ) -> Claim:
        """Assess a single extracted claim against its candidate ``Evidence`` items."""
        if not candidates:
            return Claim(
                claim_id=claim.claim_id,
                claim_text=claim.claim_text,
                claim_type=claim.claim_type,
                evidence_ids=[],
                citations=[],
                grounding_status=GroundingStatus.UNSUPPORTED,
                explanation="No matching retrieved evidence was found for this claim.",
                confidence=None,
            )

        model = self._get_llm()
        prompt = _ASSESSMENT_PROMPT.format(
            claim_id=claim.claim_id,
            claim_type=claim.claim_type.value,
            claim_text=claim.claim_text,
            candidates_block=_format_candidates(candidates),
        )

        assessment: _ClaimAssessmentOutput | None = None
        structured_error: Exception | None = None

        try:
            structured = model.with_structured_output(_ClaimAssessmentOutput)
            parsed = await structured.ainvoke(prompt)
            if isinstance(parsed, _ClaimAssessmentOutput):
                assessment = parsed
            elif isinstance(parsed, dict):
                assessment = _ClaimAssessmentOutput.model_validate(parsed)
        except LLMError as exc:
            if "NotImplementedError" not in str(exc):
                raise
            structured_error = exc
        except (NotImplementedError, OutputParserException, ValidationError, ValueError) as exc:
            structured_error = exc

        if assessment is None:
            logger.debug(
                "Structured assessment unavailable (%s); falling back to JSON parsing.",
                structured_error,
            )
            fallback_prompt = (
                f"{prompt}\n\n"
                'Respond ONLY with valid JSON: {"grounding_status": "SUPPORTED | '
                'PARTIALLY_SUPPORTED | UNSUPPORTED | CONFLICTING", '
                '"matched_evidence_ids": ["..."], "explanation": "..."}'
            )
            raw_msg = await model.ainvoke(fallback_prompt)
            assessment = _ClaimAssessmentOutput.model_validate_json(
                _extract_json_object(raw_msg.text)
            )

        by_id = {ev.evidence_id: ev for ev in candidates}
        valid_ids = [eid for eid in assessment.matched_evidence_ids if eid in by_id]
        valid_citations: list[str] = []
        for eid in valid_ids:
            cit = by_id[eid].citation
            if cit not in valid_citations:
                valid_citations.append(cit)

        status = assessment.grounding_status
        explanation = assessment.explanation
        if not valid_ids and status in (
            GroundingStatus.SUPPORTED,
            GroundingStatus.PARTIALLY_SUPPORTED,
        ):
            status = GroundingStatus.UNSUPPORTED
            explanation = (
                f"{explanation} (Downgraded to UNSUPPORTED because no valid candidate "
                "evidence_id was matched.)"
            )

        return Claim(
            claim_id=claim.claim_id,
            claim_text=claim.claim_text,
            claim_type=claim.claim_type,
            evidence_ids=valid_ids,
            citations=valid_citations,
            grounding_status=status,
            explanation=explanation,
            confidence=None,
        )

    async def ground_answer(
        self,
        answer: str,
        evidence: list[Evidence | dict[str, Any]],
    ) -> GroundedAnswer:
        """Run end-to-end claim extraction, matching, assessment, and answer construction."""
        normalized_evidence = normalize_evidence_items(evidence)
        if not answer.strip():
            return GroundedAnswer(
                original_answer=answer,
                claims=[],
                final_answer=answer,
                grounding_completed=True,
            )

        try:
            extracted = await extract_claims(answer, llm=self._get_llm())
            candidates_map = match_evidence_for_claims(extracted, normalized_evidence)
            assessed: list[Claim] = []
            for item in extracted:
                assessed.append(
                    await self.assess_claim(item, candidates_map.get(item.claim_id, []))
                )
            return build_grounded_answer(answer, assessed, normalized_evidence)
        except (LLMError, ValidationError, ValueError) as exc:
            logger.warning("Claim grounding failed safely: %s", exc)
            return GroundedAnswer(
                original_answer=answer,
                claims=[],
                final_answer=(
                    f"{answer}\n\n"
                    "**Grounding Notice:** This answer could not be fully grounded "
                    "against retrieved evidence due to a grounding processing error."
                ),
                evidence_gaps=["Grounding assessment could not be completed."],
                unresolved_claims=[],
                grounding_completed=False,
                grounding_error=f"{type(exc).__name__}: {exc}",
            )
