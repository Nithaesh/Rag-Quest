"""LLM-backed atomic claim extraction using the Stage 1 LLM factory."""

from __future__ import annotations

import logging
import re

from langchain_core.exceptions import OutputParserException
from langchain_core.language_models.chat_models import BaseChatModel
from pydantic import ValidationError

from core.agents.grounding.models import ClaimExtractionResult, ExtractedClaim
from core.llm.exceptions import LLMError
from core.llm.factory import get_llm

logger = logging.getLogger(__name__)

_EXTRACTION_PROMPT = """Extract atomic factual claims from the answer below.

RULES:
1. Extract each distinct factual statement as a single atomic claim.
2. Do NOT split one factual statement into meaningless fragments.
3. Exclude conversational filler, greetings, section headings, and purely stylistic remarks.
4. Preserve all dates, numbers, currency amounts, names, and entity identifiers exactly.
5. If the statement includes inline bracketed citations (e.g., [doc.pdf#p1]), copy those
   exact strings into `source_citations_in_text`.
6. NEVER invent evidence IDs or citations.
7. Classify `claim_type` as one of: FACTUAL, NUMERICAL, TEMPORAL, CAUSAL, ATTRIBUTION, OTHER.

Answer:
{answer}
"""


def _extract_json_object(raw_text: str) -> str:
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        return fence_match.group(1)
    brace_match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if brace_match:
        return brace_match.group(0)
    return cleaned


def _normalize_claim_ids(claims: list[ExtractedClaim]) -> list[ExtractedClaim]:
    normalized: list[ExtractedClaim] = []
    seen: set[str] = set()
    for idx, claim in enumerate(claims, start=1):
        cid = claim.claim_id.strip() if claim.claim_id else f"claim-{idx:03d}"
        if cid in seen:
            cid = f"claim-{idx:03d}"
        seen.add(cid)
        normalized.append(claim.model_copy(update={"claim_id": cid}))
    return normalized


async def extract_claims(
    answer: str,
    *,
    llm: BaseChatModel | None = None,
) -> list[ExtractedClaim]:
    """Extract atomic factual claims from a generated answer.

    Uses ``get_llm(task="reasoning")`` unless an explicit ``BaseChatModel`` is supplied.
    """
    cleaned = answer.strip()
    if not cleaned:
        return []

    model = llm or get_llm(task="reasoning")
    prompt = _EXTRACTION_PROMPT.format(answer=cleaned)

    result: ClaimExtractionResult | None = None
    structured_error: Exception | None = None

    try:
        structured = model.with_structured_output(ClaimExtractionResult)
        parsed = await structured.ainvoke(prompt)
        if isinstance(parsed, ClaimExtractionResult):
            result = parsed
        elif isinstance(parsed, dict):
            result = ClaimExtractionResult.model_validate(parsed)
    except LLMError as exc:
        if "NotImplementedError" not in str(exc):
            raise
        structured_error = exc
    except (NotImplementedError, OutputParserException, ValidationError, ValueError) as exc:
        structured_error = exc

    if result is None:
        logger.debug(
            "Structured claim extraction unavailable (%s); falling back to JSON parsing.",
            structured_error,
        )
        fallback_prompt = (
            f"{prompt}\n\n"
            'Respond ONLY with valid JSON: {"claims": [{"claim_id": "claim-001", '
            '"claim_text": "...", "claim_type": "FACTUAL", "source_citations_in_text": []}]}'
        )
        raw_msg = await model.ainvoke(fallback_prompt)
        json_str = _extract_json_object(raw_msg.text)
        result = ClaimExtractionResult.model_validate_json(json_str)

    return _normalize_claim_ids(result.claims)
