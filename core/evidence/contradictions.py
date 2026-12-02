"""Evidence-scoped deterministic contradiction candidate detection (Division 5)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Sequence

from core.evidence.store import EvidenceRecord, EvidenceStore
from core.structured.schema import serialize_value

_SKIP_COMPARE_FIELDS = frozenset(
    {
        "physical_line_start",
        "physical_line_end",
        "data_row_index",
        "source_file",
        "source_path",
        "record_index",
        "thread_ts_raw",
        "thread_ts_utc",
        "thread_ts_status",
        "is_thread_reply",
        "fields",
        "currency",
        "unit",
        "subject_id",
        "subject_key",
    }
)

_ID_LIKE_KEYS = ("txn_id", "payout_id", "strike_id", "override_id", "incident_id", "project_id", "perm_id")
_CURRENCY_FIELD_SUFFIX = "_inr"


@dataclass(frozen=True)
class ContradictionCandidate:
    """Non-adjudicated contradiction candidate between two explicit evidence records."""

    candidate_id: str
    subject_key: str
    field_name: str
    conflict_kind: str  # "conflicting_attribute_values" | "conflicting_timestamps" | "conflicting_record_identifiers"
    status: str  # always "candidate_contradiction"
    adjudicated: bool  # always False
    evidence_a_id: str
    evidence_a_locator: str | None
    value_a: Any
    timestamp_a: str | None
    evidence_b_id: str
    evidence_b_locator: str | None
    value_b: Any
    timestamp_b: str | None
    unit_or_currency: str | None
    reason: str
    provenance: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class UnassessedComparison:
    """Pair omitted from contradiction comparison due to incompatible currency, unit, or semantics."""

    subject_key: str
    field_name: str
    evidence_a_id: str
    evidence_b_id: str
    reason_code: str  # "incompatible_currency" | "incompatible_unit" | "derived_vs_source_incompatible"
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ContradictionScanResult:
    """Result container isolated strictly to the supplied evidence pool."""

    investigation_id: str | None
    scanned_evidence_ids: list[str]
    missing_evidence_ids: list[str]
    contradiction_candidates: list[ContradictionCandidate]
    unassessed_comparisons: list[UnassessedComparison]
    agreements_observed: int
    adjudication_note: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "investigation_id": self.investigation_id,
            "scanned_evidence_ids": self.scanned_evidence_ids,
            "missing_evidence_ids": self.missing_evidence_ids,
            "contradiction_candidates": [c.to_dict() for c in self.contradiction_candidates],
            "unassessed_comparisons": [u.to_dict() for u in self.unassessed_comparisons],
            "agreements_observed": self.agreements_observed,
            "adjudication_note": self.adjudication_note,
        }


def _unwrap_fields(rec: EvidenceRecord) -> dict[str, Any]:
    raw = dict(rec.structured_fields or {})
    if isinstance(raw.get("fields"), dict):
        merged = {k: v for k, v in raw.items() if k != "fields"}
        merged.update(raw["fields"])
        return merged
    return raw


def _extract_subject_key(rec: EvidenceRecord, fields: dict[str, Any]) -> str:
    """Determine the comparable assertion subject so distinct transactions, payouts, and stream events never false-collide."""
    if fields.get("subject_key"):
        return f"subject:{str(fields['subject_key']).strip().upper()}"
    if fields.get("subject_id"):
        return f"subject:{str(fields['subject_id']).strip().upper()}"
    for id_col in _ID_LIKE_KEYS:
        if fields.get(id_col):
            return f"{id_col}:{str(fields[id_col]).strip().upper()}"
    if fields.get("incident"):
        return f"incident_id:{str(fields['incident']).strip().upper()}"
    if rec.original_locator and rec.original_locator.startswith("[SQL: "):
        inner = rec.original_locator[len("[SQL: ") : -1]
        if ":" in inner:
            tbl, pk = inner.split(":", 1)
            tbl_low = tbl.strip().lower()
            if tbl_low in {"employees", "creators", "agencies", "channel_status"}:
                return f"entity:{pk.strip().upper()}"
            return f"record:{tbl_low}:{pk.strip().upper()}"
    if rec.source_type in {"log", "email", "slack"}:
        # Point-in-time stream events without a shared record ID / subject_key are distinct events, not claims about the same fact
        return f"event:{rec.source_type}:{rec.original_source_id}"
    if len(rec.entity_ids) == 1:
        return f"entity:{rec.entity_ids[0].upper()}"
    if rec.entity_ids:
        return "entities:" + ",".join(sorted(e.upper() for e in rec.entity_ids))
    return f"source:{rec.original_source_id}"


def _is_transient_event_field_pair(
    subj: str,
    fname: str,
    rec_a: EvidenceRecord,
    rec_b: EvidenceRecord,
) -> bool:
    """Avoid falsely flagging two distinct sequential log events on an entity as contradictory."""
    if subj.startswith(("subject:", "txn_id:", "payout_id:", "strike_id:", "override_id:", "incident_id:", "record:")):
        return False
    transient_log_fields = {"status", "action", "ip", "actor_ip", "viewer_ip", "result", "reason", "method"}
    if fname in transient_log_fields and rec_a.source_type == "log" and rec_b.source_type == "log":
        if rec_a.timestamp_utc and rec_b.timestamp_utc and rec_a.timestamp_utc != rec_b.timestamp_utc:
            return True
    return False


def _is_numeric_like(val: Any) -> bool:
    if val is None or isinstance(val, bool):
        return False
    if isinstance(val, (int, float, Decimal)):
        return True
    try:
        Decimal(str(val).strip())
        return True
    except (InvalidOperation, ValueError):
        return False


def _infer_currency(field_name: str, raw_val: Any, fields: dict[str, Any], metadata: dict[str, Any]) -> str | None:
    low = field_name.lower()
    if low in _ID_LIKE_KEYS or low.endswith("_id"):
        return None
    if low.endswith(_CURRENCY_FIELD_SUFFIX):
        return "INR"
    if not _is_numeric_like(raw_val) and not any(tok in low for tok in ("amount", "amt", "gross", "net", "fee", "price", "balance")):
        return None
    explicit = fields.get("currency") or metadata.get("currency")
    if explicit:
        return str(explicit).strip().upper()
    return None


def _infer_unit(field_name: str, raw_val: Any, fields: dict[str, Any], metadata: dict[str, Any]) -> str | None:
    low = field_name.lower()
    if low.endswith("_sec"):
        return "seconds"
    if low.endswith("_ms"):
        return "milliseconds"
    if low.endswith("_kbps"):
        return "kbps"
    if low.endswith("_pct"):
        return "percent"
    if not _is_numeric_like(raw_val) or low in _ID_LIKE_KEYS or low.endswith("_id"):
        return None
    explicit = fields.get("unit") or metadata.get("unit")
    if explicit:
        return str(explicit).strip().lower()
    return None


def _normalize_comparable_value(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, Decimal)):
        try:
            d = val if isinstance(val, Decimal) else Decimal(val)
            return d.normalize() if d == d.to_integral() else d.normalize()
        except InvalidOperation:
            return str(val)
    if isinstance(val, float):
        try:
            return Decimal(str(val)).normalize()
        except InvalidOperation:
            return val
    s = str(val).strip()
    try:
        d = Decimal(s)
        if d.is_finite():
            return d.normalize()
    except (InvalidOperation, ValueError):
        pass
    return s.lower()


def detect_contradiction_candidates(
    evidence_pool: EvidenceStore | Sequence[EvidenceRecord],
    *,
    evidence_ids: Sequence[str] | None = None,
) -> ContradictionScanResult:
    """Identify potential structured contradictions strictly within the supplied evidence pool."""
    inv_id: str | None = None
    missing_ids: list[str] = []

    if isinstance(evidence_pool, EvidenceStore):
        inv_id = evidence_pool.investigation_id
        selected_records: list[EvidenceRecord] = []
        offset = 0
        while True:
            listing = evidence_pool.list_records(evidence_ids=evidence_ids, limit=500, offset=offset)
            selected_records.extend(listing["records"])
            if offset == 0:
                missing_ids = listing["missing_evidence_ids"]
            if not listing["truncated"] or not listing["records"]:
                break
            offset += len(listing["records"])
    else:
        by_id: dict[str, EvidenceRecord] = {}
        ordered_all: list[EvidenceRecord] = []
        for rec in evidence_pool:
            if rec.evidence_id not in by_id:
                by_id[rec.evidence_id] = rec
                ordered_all.append(rec)
        if evidence_ids is not None:
            selected_records = []
            seen_req: set[str] = set()
            for eid in evidence_ids:
                if eid in seen_req:
                    continue
                seen_req.add(eid)
                if eid in by_id:
                    selected_records.append(by_id[eid])
                else:
                    missing_ids.append(eid)
        else:
            selected_records = ordered_all

    # Partition out derived records from direct source-record comparisons cleanly
    source_records = [r for r in selected_records if r.evidence_category == "source_record"]
    scanned_ids = [r.evidence_id for r in source_records]

    # Group assertions by (subject_key, field_name)
    assertions: dict[tuple[str, str], list[tuple[EvidenceRecord, Any, str | None, str | None]]] = defaultdict(list)
    subject_timestamps: dict[str, list[tuple[EvidenceRecord, str]]] = defaultdict(list)

    for rec in source_records:
        fields = _unwrap_fields(rec)
        subj = _extract_subject_key(rec, fields)

        # Track event timestamps for records anchored to the same record-level subject
        if subj.startswith(("txn_id:", "payout_id:", "strike_id:", "override_id:", "incident_id:", "record:", "subject:")):
            if rec.timestamp_utc:
                subject_timestamps[subj].append((rec, rec.timestamp_utc))

        for fname, raw_val in fields.items():
            if fname in _SKIP_COMPARE_FIELDS or raw_val is None or raw_val == "":
                continue
            if isinstance(raw_val, (dict, list)):
                continue
            curr = _infer_currency(fname, raw_val, fields, rec.metadata)
            unit = _infer_unit(fname, raw_val, fields, rec.metadata)
            assertions[(subj, fname)].append((rec, raw_val, curr, unit))

    candidates: list[ContradictionCandidate] = []
    unassessed: list[UnassessedComparison] = []
    agreements = 0

    for (subj, fname), entries in sorted(assertions.items()):
        if len(entries) < 2:
            continue
        for i in range(len(entries)):
            rec_a, val_a, curr_a, unit_a = entries[i]
            for j in range(i + 1, len(entries)):
                rec_b, val_b, curr_b, unit_b = entries[j]
                if rec_a.evidence_id == rec_b.evidence_id:
                    continue
                if _is_transient_event_field_pair(subj, fname, rec_a, rec_b):
                    continue

                if curr_a and curr_b and curr_a != curr_b:
                    unassessed.append(
                        UnassessedComparison(
                            subject_key=subj,
                            field_name=fname,
                            evidence_a_id=rec_a.evidence_id,
                            evidence_b_id=rec_b.evidence_id,
                            reason_code="incompatible_currency",
                            reason=f"Cannot compare '{fname}' across incompatible currencies ({curr_a} vs {curr_b}).",
                        )
                    )
                    continue

                if unit_a and unit_b and unit_a != unit_b:
                    unassessed.append(
                        UnassessedComparison(
                            subject_key=subj,
                            field_name=fname,
                            evidence_a_id=rec_a.evidence_id,
                            evidence_b_id=rec_b.evidence_id,
                            reason_code="incompatible_unit",
                            reason=f"Cannot compare '{fname}' across incompatible units ({unit_a} vs {unit_b}).",
                        )
                    )
                    continue

                norm_a = _normalize_comparable_value(val_a)
                norm_b = _normalize_comparable_value(val_b)
                if norm_a == norm_b:
                    agreements += 1
                    continue

                conflict_kind = (
                    "conflicting_record_identifiers"
                    if fname in _ID_LIKE_KEYS or fname.endswith(("_id", "_by"))
                    else "conflicting_attribute_values"
                )
                unit_label = curr_a or curr_b or unit_a or unit_b
                ts_note = ""
                if rec_a.timestamp_utc and rec_b.timestamp_utc and rec_a.timestamp_utc != rec_b.timestamp_utc:
                    ts_note = (
                        f" Timestamps differ ({rec_a.timestamp_utc} vs {rec_b.timestamp_utc}); "
                        "later timestamp is not assumed to supersede earlier source record."
                    )
                cand_id = f"CND-{len(candidates) + 1:04d}"
                candidates.append(
                    ContradictionCandidate(
                        candidate_id=cand_id,
                        subject_key=subj,
                        field_name=fname,
                        conflict_kind=conflict_kind,
                        status="candidate_contradiction",
                        adjudicated=False,
                        evidence_a_id=rec_a.evidence_id,
                        evidence_a_locator=rec_a.original_locator,
                        value_a=serialize_value(val_a),
                        timestamp_a=rec_a.timestamp_utc or rec_a.timestamp_raw,
                        evidence_b_id=rec_b.evidence_id,
                        evidence_b_locator=rec_b.original_locator,
                        value_b=serialize_value(val_b),
                        timestamp_b=rec_b.timestamp_utc or rec_b.timestamp_raw,
                        unit_or_currency=unit_label,
                        reason=(
                            f"Field '{fname}' on '{subj}' differs between "
                            f"{rec_a.original_locator} ({val_a!r}) and {rec_b.original_locator} ({val_b!r}).{ts_note}"
                        ),
                        provenance={"comparison_rule": "exact_normalized_subject_field_match"},
                    )
                )

    # Check conflicting timestamps on the exact same record/subject anchor
    for subj, ts_entries in sorted(subject_timestamps.items()):
        if len(ts_entries) < 2:
            continue
        for i in range(len(ts_entries)):
            rec_a, ts_a = ts_entries[i]
            for j in range(i + 1, len(ts_entries)):
                rec_b, ts_b = ts_entries[j]
                if rec_a.evidence_id == rec_b.evidence_id:
                    continue
                if ts_a != ts_b:
                    cand_id = f"CND-{len(candidates) + 1:04d}"
                    candidates.append(
                        ContradictionCandidate(
                            candidate_id=cand_id,
                            subject_key=subj,
                            field_name="timestamp_utc",
                            conflict_kind="conflicting_timestamps",
                            status="candidate_contradiction",
                            adjudicated=False,
                            evidence_a_id=rec_a.evidence_id,
                            evidence_a_locator=rec_a.original_locator,
                            value_a=ts_a,
                            timestamp_a=ts_a,
                            evidence_b_id=rec_b.evidence_id,
                            evidence_b_locator=rec_b.original_locator,
                            value_b=ts_b,
                            timestamp_b=ts_b,
                            unit_or_currency="UTC",
                            reason=(
                                f"Normalized timestamps for '{subj}' differ between "
                                f"{rec_a.original_locator} ({ts_a}) and {rec_b.original_locator} ({ts_b})."
                            ),
                            provenance={"comparison_rule": "same_subject_utc_timestamp_comparison"},
                        )
                    )

    return ContradictionScanResult(
        investigation_id=inv_id,
        scanned_evidence_ids=scanned_ids,
        missing_evidence_ids=missing_ids,
        contradiction_candidates=candidates,
        unassessed_comparisons=unassessed,
        agreements_observed=agreements,
        adjudication_note=(
            "Deterministic contradiction candidates identify structured mismatches only; "
            "no fraud, intent, causality, or semantic truth adjudication has been performed."
        ),
    )
