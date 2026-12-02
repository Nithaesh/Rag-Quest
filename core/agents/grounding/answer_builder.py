"""Grounded answer construction from assessed claims and preserved citations."""

from __future__ import annotations

from core.agents.grounding.models import Claim, GroundedAnswer, GroundingStatus
from core.agents.tool_models import Evidence


def _format_claim_line(claim: Claim, *, include_explanation: bool = False) -> str:
    citations_str = " ".join(f"[{c}]" for c in claim.citations)
    suffix = f" {citations_str}" if citations_str else ""
    if include_explanation and claim.explanation:
        return f"- {claim.claim_text}{suffix} *(Note: {claim.explanation})*"
    return f"- {claim.claim_text}{suffix}"


def build_grounded_answer(
    original_answer: str,
    claims: list[Claim],
    evidence: list[Evidence],
) -> GroundedAnswer:
    """Build a structured ``GroundedAnswer`` distinguishing supported vs. unverified claims."""
    if not claims:
        return GroundedAnswer(
            original_answer=original_answer,
            claims=[],
            final_answer=original_answer,
            evidence_gaps=[],
            unresolved_claims=[],
            grounding_completed=True,
        )

    supported = [c for c in claims if c.grounding_status == GroundingStatus.SUPPORTED]
    partial = [c for c in claims if c.grounding_status == GroundingStatus.PARTIALLY_SUPPORTED]
    conflicting = [c for c in claims if c.grounding_status == GroundingStatus.CONFLICTING]
    unsupported = [c for c in claims if c.grounding_status == GroundingStatus.UNSUPPORTED]

    sections: list[str] = []

    if supported:
        lines = ["**Verified Findings:**"]
        lines.extend(_format_claim_line(c) for c in supported)
        sections.append("\n".join(lines))

    if partial:
        lines = ["**Partially Supported (Qualified):**"]
        lines.extend(_format_claim_line(c, include_explanation=True) for c in partial)
        sections.append("\n".join(lines))

    if conflicting:
        lines = ["**Conflicting Evidence:**"]
        lines.extend(_format_claim_line(c, include_explanation=True) for c in conflicting)
        sections.append("\n".join(lines))

    if unsupported:
        lines = ["**Unverified / Evidence Gaps:**"]
        lines.extend(
            f"- {c.claim_text} *(Not established by retrieved evidence: {c.explanation})*"
            for c in unsupported
        )
        sections.append("\n".join(lines))

    if not supported and not partial and not conflicting:
        sections.insert(
            0,
            "None of the extracted factual claims could be verified from the retrieved evidence.",
        )

    evidence_gaps: list[str] = []
    unresolved_claims: list[str] = []
    for c in [*partial, *conflicting, *unsupported]:
        unresolved_claims.append(c.claim_text)
        gap_reason = c.explanation or f"Claim status: {c.grounding_status.value}"
        evidence_gaps.append(f"[{c.claim_id}] {gap_reason}")

    final_answer = "\n\n".join(sections).strip()
    return GroundedAnswer(
        original_answer=original_answer,
        claims=claims,
        final_answer=final_answer,
        evidence_gaps=evidence_gaps,
        unresolved_claims=unresolved_claims,
        grounding_completed=True,
    )
