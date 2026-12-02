"""LLM-backed atomic claim extraction using the Stage 1 LLM factory."""

from __future__ import annotations

from langchain_core.language_models.chat_models import BaseChatModel

from core.agents.grounding.models import ClaimExtractionResult, ExtractedClaim
from core.llm.audit import llm_node_context
from core.llm.factory import get_llm
from core.llm.structured import invoke_structured_with_fallback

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

    model = llm or get_llm(task="fast")
    prompt = _EXTRACTION_PROMPT.format(answer=cleaned)
    with llm_node_context("grounding:extract_claims"):
        result = await invoke_structured_with_fallback(model, ClaimExtractionResult, prompt)
    return _normalize_claim_ids(result.claims)
