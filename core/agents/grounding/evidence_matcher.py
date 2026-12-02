"""Evidence candidate matching using retrieved Evidence items only."""

from __future__ import annotations

import json
import re
from typing import Any

from core.agents.grounding.models import ExtractedClaim
from core.agents.tool_models import Evidence

_STOPWORDS = {
    "the",
    "and",
    "for",
    "that",
    "this",
    "with",
    "from",
    "were",
    "was",
    "are",
    "has",
    "have",
    "had",
    "been",
    "not",
    "but",
    "into",
    "about",
    "under",
    "over",
    "pending",
    "after",
    "before",
    "between",
    "their",
    "there",
    "which",
    "while",
    "what",
    "when",
    "where",
    "who",
    "how",
    "than",
    "also",
    "only",
    "more",
    "such",
    "its",
}

_TOKEN_PATTERN = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*")


def normalize_evidence_items(evidence: list[Evidence | dict[str, Any]]) -> list[Evidence]:
    """Normalize dict or Evidence objects into validated ``Evidence`` models."""
    normalized: list[Evidence] = []
    for item in evidence:
        if isinstance(item, Evidence):
            normalized.append(item)
        elif isinstance(item, dict):
            normalized.append(Evidence.model_validate(item))
    return normalized


def _extract_tokens(text: str) -> set[str]:
    tokens = _TOKEN_PATTERN.findall(text.lower())
    return {t for t in tokens if len(t) >= 3 and t not in _STOPWORDS}


def _extract_numeric_tokens(text: str) -> set[str]:
    return set(re.findall(r"\b\d+(?:[.,]\d+)?\b", text.replace(",", "")))


def _score_evidence_match(claim: ExtractedClaim, item: Evidence) -> float:
    """Score relevance between a claim and an Evidence item without false keyword matches."""
    score = 0.0

    # 1. Explicit inline citation or evidence_id reference from the synthesized text
    cited = {c.strip() for c in claim.source_citations_in_text if c.strip()}
    if item.citation.strip() in cited or item.evidence_id.strip() in cited:
        score += 10.0

    claim_tokens = _extract_tokens(claim.claim_text)
    ev_text = f"{item.content} {item.source_id} {item.citation} {json.dumps(item.metadata)}"
    ev_tokens = _extract_tokens(ev_text)

    shared_tokens = claim_tokens & ev_tokens
    claim_nums = _extract_numeric_tokens(claim.claim_text)
    ev_nums = _extract_numeric_tokens(ev_text.replace(",", ""))
    shared_nums = claim_nums & ev_nums

    # Require meaningful multi-token or numeric+token overlap to avoid spurious matches
    if len(shared_tokens) >= 2:
        score += float(len(shared_tokens))
    elif len(shared_tokens) == 1 and shared_nums:
        score += 1.5

    if shared_nums:
        score += 2.0 * len(shared_nums)

    return score


def match_evidence_for_claims(
    claims: list[ExtractedClaim],
    evidence: list[Evidence | dict[str, Any]],
    *,
    max_candidates: int = 5,
) -> dict[str, list[Evidence]]:
    """Associate each extracted claim with relevant retrieved ``Evidence`` candidates.

    Preserves original ``evidence_id`` and ``citation`` values and allows claims
    to have zero, one, or multiple supporting evidence candidates.
    """
    normalized = normalize_evidence_items(evidence)
    matches: dict[str, list[Evidence]] = {}

    for claim in claims:
        scored: list[tuple[float, Evidence]] = []
        for item in normalized:
            score = _score_evidence_match(claim, item)
            if score > 0.0:
                scored.append((score, item))

        scored.sort(key=lambda pair: pair[0], reverse=True)
        matches[claim.claim_id] = [item for _, item in scored[:max_candidates]]

    return matches
