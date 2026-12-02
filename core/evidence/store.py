"""Deterministic, bounded structured evidence store preserving source-vs-derived identity (Division 5)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from core.evidence.provenance import sanitize_snapshot_info
from core.structured.schema import parse_utc_timestamp, serialize_record, serialize_value

MAX_CONTENT_CHARS = 4000
VALID_EVIDENCE_CATEGORIES = frozenset({"source_record", "derived_query_result", "derived_aggregate"})


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _bound_content(text: str | None, max_chars: int = MAX_CONTENT_CHARS) -> tuple[str, bool]:
    if not text:
        return "", False
    if len(text) <= max_chars:
        return text, False
    return text[: max(0, max_chars - 15)] + "... [TRUNCATED]", True


def compute_source_evidence_id(source_type: str, original_locator: str) -> str:
    """Derive a collision-free deterministic ID from (source_type, original_locator)."""
    stype = str(source_type or "").strip().lower()
    loc = str(original_locator or "").strip()
    if not stype:
        raise ValueError("source_type must be non-empty when computing source evidence ID.")
    if not loc:
        raise ValueError("original_locator must be non-empty for original source evidence.")
    digest = hashlib.sha256(f"source_record|{stype}|{loc}".encode("utf-8")).hexdigest()[:16]
    return f"EV-SRC-{digest}"


def compute_derived_evidence_id(
    evidence_category: str,
    source_type: str,
    derivation_signature: str,
) -> str:
    """Derive a distinct ID namespace for query-derived or aggregate evidence (never collides with EV-SRC)."""
    cat = str(evidence_category or "").strip().lower()
    if cat not in {"derived_query_result", "derived_aggregate"}:
        raise ValueError(f"Unsupported derived evidence category: {evidence_category!r}")
    prefix = "EV-AGG" if cat == "derived_aggregate" else "EV-QRY"
    payload = f"{cat}|{source_type.lower()}|{derivation_signature}"
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    return f"{prefix}-{digest}"


@dataclass(frozen=True)
class EvidenceRecord:
    """Bounded structured evidence item distinguishing source records from query/aggregate derivations."""

    evidence_id: str
    evidence_category: str  # "source_record" | "derived_query_result" | "derived_aggregate"
    source_type: str  # "sql" | "log" | "email" | "slack" | "query_result" | "aggregate_result"
    original_source_id: str
    original_locator: str | None
    entity_ids: list[str]
    event_id: str | None
    content: str
    content_truncated: bool
    structured_fields: dict[str, Any]
    timestamp_raw: str | None
    timestamp_utc: str | None
    timestamp_status: str
    verification_status: str
    provenance: dict[str, Any]
    snapshot: dict[str, Any]
    retrieved_at_utc: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_c_evidence_dict(self) -> dict[str, Any]:
        """Project into Developer C's provisional Pydantic Evidence shape for future adapter wiring."""
        citation = self.original_locator or f"{self.evidence_category}:{self.original_source_id}"
        return {
            "evidence_id": self.evidence_id,
            "source_type": self.source_type,
            "source_id": self.original_source_id,
            "content": self.content,
            "citation": citation,
            "metadata": serialize_record(
                {
                    "evidence_category": self.evidence_category,
                    "entity_ids": self.entity_ids,
                    "event_id": self.event_id,
                    "timestamp_utc": self.timestamp_utc,
                    "timestamp_status": self.timestamp_status,
                    "verification_status": self.verification_status,
                    "snapshot": self.snapshot,
                    **self.metadata,
                }
            ),
        }


def make_source_evidence(
    *,
    source_type: str,
    original_source_id: str,
    original_locator: str | None,
    content: str,
    entity_ids: Sequence[str] = (),
    event_id: str | None = None,
    structured_fields: dict[str, Any] | None = None,
    timestamp_raw: Any = None,
    verification_status: str = "unverified",
    provenance: dict[str, Any] | None = None,
    snapshot_info: dict[str, Any] | None = None,
    retrieved_at_utc: str | None = None,
    metadata: dict[str, Any] | None = None,
    max_content_chars: int = MAX_CONTENT_CHARS,
) -> EvidenceRecord:
    """Create a deterministic source-backed EvidenceRecord (requires valid non-empty original_locator)."""
    if original_locator is None or not str(original_locator).strip():
        raise ValueError("Original source evidence cannot be created without a non-empty original_locator.")
    stype = str(source_type).strip().lower()
    loc = str(original_locator).strip()
    ev_id = compute_source_evidence_id(stype, loc)
    pts = parse_utc_timestamp(timestamp_raw)
    bounded_text, was_trunc = _bound_content(str(content), max_chars=max_content_chars)
    clean_entities = list(dict.fromkeys(str(e).strip() for e in entity_ids if e and str(e).strip()))
    clean_fields = serialize_record(structured_fields or {})
    clean_prov = serialize_record(provenance or {})
    clean_meta = serialize_record(metadata or {})

    return EvidenceRecord(
        evidence_id=ev_id,
        evidence_category="source_record",
        source_type=stype,
        original_source_id=str(original_source_id),
        original_locator=loc,
        entity_ids=clean_entities,
        event_id=event_id,
        content=bounded_text,
        content_truncated=was_trunc,
        structured_fields=clean_fields,
        timestamp_raw=pts.raw,
        timestamp_utc=pts.utc_iso,
        timestamp_status=pts.status,
        verification_status=verification_status,
        provenance=clean_prov,
        snapshot=sanitize_snapshot_info(snapshot_info),
        retrieved_at_utc=retrieved_at_utc or _utc_now_iso(),
        metadata=clean_meta,
    )


def make_derived_evidence(
    *,
    is_aggregate: bool,
    exact_sql: str,
    bound_parameters: Sequence[Any] | None,
    result_data: Any,
    provenance_dict: dict[str, Any],
    snapshot_info: dict[str, Any] | None = None,
    entity_ids: Sequence[str] = (),
    executed_at_utc: str | None = None,
    metadata: dict[str, Any] | None = None,
    max_content_chars: int = MAX_CONTENT_CHARS,
) -> EvidenceRecord:
    """Create derived query or aggregate EvidenceRecord without fabricating source row citations."""
    category = "derived_aggregate" if is_aggregate else "derived_query_result"
    stype = "aggregate_result" if is_aggregate else "query_result"
    clean_snap = sanitize_snapshot_info(snapshot_info)
    safe_params = [serialize_value(p) for p in (bound_parameters or [])]
    sig_obj = {
        "sql": exact_sql.strip(),
        "params": safe_params,
        "db_sha256": clean_snap.get("source_db_sha256"),
    }
    sig = json.dumps(sig_obj, sort_keys=True, ensure_ascii=False)
    ev_id = compute_derived_evidence_id(category, stype, sig)
    exec_utc = executed_at_utc or _utc_now_iso()
    pts = parse_utc_timestamp(exec_utc)

    serialized_payload = serialize_value(result_data)
    summary_text = json.dumps(serialized_payload, ensure_ascii=False, sort_keys=True)
    bounded_text, was_trunc = _bound_content(summary_text, max_chars=max_content_chars)
    clean_entities = list(dict.fromkeys(str(e).strip() for e in entity_ids if e and str(e).strip()))

    return EvidenceRecord(
        evidence_id=ev_id,
        evidence_category=category,
        source_type=stype,
        original_source_id=f"{stype}:{ev_id}",
        original_locator=None,
        entity_ids=clean_entities,
        event_id=None,
        content=bounded_text,
        content_truncated=was_trunc,
        structured_fields={"result": serialized_payload},
        timestamp_raw=pts.raw,
        timestamp_utc=pts.utc_iso,
        timestamp_status=pts.status,
        verification_status="derived_verified_query" if clean_snap.get("source_db_sha256") else "derived_unverified_snapshot",
        provenance=serialize_record(provenance_dict),
        snapshot=clean_snap,
        retrieved_at_utc=exec_utc,
        metadata=serialize_record(metadata or {}),
    )


class EvidenceStore:
    """Investigation-scoped structured evidence pool with deterministic IDs and deduplication."""

    def __init__(self, *, investigation_id: str = "default") -> None:
        self.investigation_id = str(investigation_id or "default")
        self._records: dict[str, EvidenceRecord] = {}
        self._order: list[str] = []

    def add(self, record: EvidenceRecord) -> dict[str, Any]:
        """Insert an EvidenceRecord idempotently, merging compatible entity/event links on duplicates."""
        if record.evidence_category not in VALID_EVIDENCE_CATEGORIES:
            raise ValueError(f"Unsupported evidence_category: {record.evidence_category!r}")
        if record.evidence_category == "source_record" and not record.original_locator:
            raise ValueError("source_record EvidenceRecord requires non-empty original_locator.")

        existing = self._records.get(record.evidence_id)
        if existing is None:
            self._records[record.evidence_id] = record
            self._order.append(record.evidence_id)
            return {"evidence_id": record.evidence_id, "inserted": True, "duplicate": False, "record": record}

        if existing.source_type != record.source_type or existing.original_locator != record.original_locator:
            raise ValueError(
                f"Evidence ID collision on {record.evidence_id}: "
                f"existing=({existing.source_type}, {existing.original_locator}) vs "
                f"incoming=({record.source_type}, {record.original_locator})"
            )

        merged_entities = list(dict.fromkeys([*existing.entity_ids, *record.entity_ids]))
        new_verif = existing.verification_status
        if existing.verification_status == "unverified" and record.verification_status != "unverified":
            new_verif = record.verification_status
        merged_rec = EvidenceRecord(
            **{
                **existing.to_dict(),
                "entity_ids": merged_entities,
                "verification_status": new_verif,
                "event_id": existing.event_id or record.event_id,
            }
        )
        self._records[record.evidence_id] = merged_rec
        return {"evidence_id": record.evidence_id, "inserted": False, "duplicate": True, "record": merged_rec}

    def get(self, evidence_id: str) -> EvidenceRecord | None:
        return self._records.get(evidence_id)

    def __len__(self) -> int:
        return len(self._records)

    def list_records(
        self,
        *,
        evidence_ids: Sequence[str] | None = None,
        source_type: str | None = None,
        evidence_category: str | None = None,
        entity_id: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> dict[str, Any]:
        """Return bounded, filtered EvidenceRecord objects cleanly without mutating the store."""
        if evidence_ids is not None:
            dedup_ids = list(dict.fromkeys(evidence_ids))
            candidates = [self._records[eid] for eid in dedup_ids if eid in self._records]
            missing = [eid for eid in dedup_ids if eid not in self._records]
        else:
            candidates = [self._records[eid] for eid in self._order]
            missing = []

        if source_type:
            st_low = source_type.lower()
            candidates = [r for r in candidates if r.source_type == st_low]
        if evidence_category:
            cat_low = evidence_category.lower()
            candidates = [r for r in candidates if r.evidence_category == cat_low]
        if entity_id:
            ent_up = entity_id.strip().upper()
            candidates = [r for r in candidates if any(e.upper() == ent_up for e in r.entity_ids)]

        bounded_limit = max(1, min(int(limit), 500))
        bounded_offset = max(0, int(offset))
        sliced = candidates[bounded_offset : bounded_offset + bounded_limit]
        return {
            "records": sliced,
            "total_matched": len(candidates),
            "returned_count": len(sliced),
            "truncated": len(candidates) > (bounded_offset + len(sliced)),
            "missing_evidence_ids": missing,
        }

    def add_from_timeline_event(
        self,
        event: Any,
        *,
        verification_status: str = "unverified",
        snapshot_info: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Ingest a Division 4 TimelineEvent (or dict form) into the EvidenceStore."""
        ev_dict = event.to_dict() if hasattr(event, "to_dict") else dict(event)
        prov = dict(ev_dict.get("provenance") or {})
        snap = snapshot_info or prov.get("snapshot")
        rec = make_source_evidence(
            source_type=ev_dict["source_type"],
            original_source_id=ev_dict["source_id"],
            original_locator=ev_dict["source_locator"],
            content=ev_dict.get("summary") or "",
            entity_ids=ev_dict.get("matched_entity_ids") or ([ev_dict["entity_id"]] if ev_dict.get("entity_id") else []),
            event_id=ev_dict.get("event_id"),
            structured_fields=ev_dict.get("attributes") or {},
            timestamp_raw=ev_dict.get("timestamp_raw"),
            verification_status=verification_status,
            provenance=prov,
            snapshot_info=snap,
            metadata={
                "event_type": ev_dict.get("event_type"),
                "matching_method": ev_dict.get("matching_method"),
                "match_status": ev_dict.get("match_status"),
            },
        )
        return self.add(rec)

    def add_from_tool_response(self, tool_response: dict[str, Any]) -> dict[str, Any]:
        """Ingest structured evidence items from a Division 3/4 ToolResponse dictionary."""
        if not tool_response.get("success"):
            return {"inserted_ids": [], "duplicate_ids": [], "skipped_reason": "unsuccessful_tool_response"}

        tname = str(tool_response.get("tool_name") or "")
        data = tool_response.get("data") or {}
        prov = dict(tool_response.get("provenance") or {})
        qmeta = dict(tool_response.get("query_metadata") or {})
        exec_meta = dict(tool_response.get("execution_metadata") or {})
        snap = prov.get("snapshot")
        inserted_ids: list[str] = []
        duplicate_ids: list[str] = []

        def _record_insert(res: dict[str, Any]) -> None:
            if res["inserted"]:
                inserted_ids.append(res["evidence_id"])
            elif res["duplicate"]:
                duplicate_ids.append(res["evidence_id"])

        if tname in {"run_validated_sql", "query_sql"}:
            is_agg = bool(prov.get("is_aggregate"))
            if is_agg:
                agg_prov = prov.get("aggregate_provenance") or prov
                ev = make_derived_evidence(
                    is_aggregate=True,
                    exact_sql=str(qmeta.get("normalized_sql") or qmeta.get("original_sql") or ""),
                    bound_parameters=qmeta.get("params") or [],
                    result_data=data.get("rows") or [],
                    provenance_dict=agg_prov,
                    snapshot_info=snap,
                    executed_at_utc=exec_meta.get("executed_at_utc"),
                    metadata={"tool_name": tname, "question": qmeta.get("question")},
                )
                _record_insert(self.add(ev))
            else:
                ev_q = make_derived_evidence(
                    is_aggregate=False,
                    exact_sql=str(qmeta.get("normalized_sql") or qmeta.get("original_sql") or ""),
                    bound_parameters=qmeta.get("params") or [],
                    result_data=data.get("rows") or [],
                    provenance_dict={**qmeta, "snapshot": snap},
                    snapshot_info=snap,
                    executed_at_utc=exec_meta.get("executed_at_utc"),
                    metadata={"tool_name": tname, "question": qmeta.get("question")},
                )
                _record_insert(self.add(ev_q))

                # Also add source_record entries for individual rows if single-table [SQL: table:pk] refs exist
                rows = data.get("rows") or []
                refs = tool_response.get("source_references") or []
                if len(refs) == len(rows) and rows:
                    for ref, row in zip(refs, rows):
                        src_id = ref[len("[SQL: ") : -1] if ref.startswith("[SQL: ") and ref.endswith("]") else ref
                        ev_row = make_source_evidence(
                            source_type="sql",
                            original_source_id=src_id,
                            original_locator=ref,
                            content=json.dumps(row, ensure_ascii=False, sort_keys=True),
                            structured_fields=row,
                            verification_status="unverified",
                            provenance={"derived_from_query_evidence_id": ev_q.evidence_id},
                            snapshot_info=snap,
                            retrieved_at_utc=exec_meta.get("executed_at_utc"),
                        )
                        _record_insert(self.add(ev_row))
        elif tname == "search_logs":
            for rec in data.get("records") or []:
                loc = rec.get("physical_line_locator")
                if not loc:
                    continue
                ev = make_source_evidence(
                    source_type="log",
                    original_source_id=f"{rec.get('source_file')}:{rec.get('physical_line_start')}",
                    original_locator=loc,
                    content=rec.get("unparsed_message") or rec.get("raw_text") or "",
                    structured_fields=rec.get("fields") or {},
                    timestamp_raw=rec.get("timestamp_raw"),
                    verification_status="unverified",
                    provenance={
                        "source_path": rec.get("source_path"),
                        "physical_line_start": rec.get("physical_line_start"),
                        "physical_line_end": rec.get("physical_line_end"),
                        "data_row_index": rec.get("data_row_index"),
                    },
                    retrieved_at_utc=exec_meta.get("executed_at_utc"),
                )
                _record_insert(self.add(ev))
        elif tname == "build_timeline":
            for ev_item in (data.get("events") or []) + (data.get("unparsed_or_ambiguous_events") or []):
                _record_insert(self.add_from_timeline_event(ev_item, snapshot_info=snap))

        return {"inserted_ids": inserted_ids, "duplicate_ids": duplicate_ids}

    def export_snapshot_json(self, output_path: str | Path) -> Path:
        """Write bounded investigation evidence pool JSON cleanly to an explicit store artifact path."""
        out = Path(output_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "investigation_id": self.investigation_id,
            "exported_at_utc": _utc_now_iso(),
            "record_count": len(self._records),
            "records": [self._records[eid].to_dict() for eid in self._order],
        }
        out.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        return out
