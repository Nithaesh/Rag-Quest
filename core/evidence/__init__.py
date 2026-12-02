"""Structured evidence store, locator verification, provenance, and contradiction candidates (Division 5)."""

from core.evidence.contradictions import (
    ContradictionCandidate,
    ContradictionScanResult,
    UnassessedComparison,
    detect_contradiction_candidates,
)
from core.evidence.provenance import (
    DerivationProvenance,
    build_derivation_provenance,
    decimal_avg,
    decimal_sum,
    sanitize_parameters,
    sanitize_snapshot_info,
)
from core.evidence.store import (
    MAX_CONTENT_CHARS,
    EvidenceRecord,
    EvidenceStore,
    compute_derived_evidence_id,
    compute_source_evidence_id,
    make_derived_evidence,
    make_source_evidence,
)
from core.evidence.verify import (
    VALID_VERIFICATION_STATUSES,
    LocatorVerificationResult,
    verify_source_locator,
    verify_structured_claims,
)

__all__ = [
    "ContradictionCandidate",
    "ContradictionScanResult",
    "DerivationProvenance",
    "EvidenceRecord",
    "EvidenceStore",
    "LocatorVerificationResult",
    "MAX_CONTENT_CHARS",
    "UnassessedComparison",
    "VALID_VERIFICATION_STATUSES",
    "build_derivation_provenance",
    "compute_derived_evidence_id",
    "compute_source_evidence_id",
    "decimal_avg",
    "decimal_sum",
    "detect_contradiction_candidates",
    "make_derived_evidence",
    "make_source_evidence",
    "sanitize_parameters",
    "sanitize_snapshot_info",
    "verify_source_locator",
    "verify_structured_claims",
]
