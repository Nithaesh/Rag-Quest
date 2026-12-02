"""Cross-source UTC chronological timeline construction preserving locators and unparsed events (Division 4)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from core.entities.resolve import (
    ID_PATTERNS,
    StructuredDataIndex,
    _norm_email,
    build_structured_data_index,
    extract_canonical_ids_from_text,
    resolve_entity_records,
)
from core.structured.duckdb_store import DuckDBStore
from core.structured.logs import LogRecord
from core.structured.schema import ParsedTimestamp, parse_utc_timestamp

_SOURCE_PRIORITY = {"email": 0, "slack": 1, "sql": 2, "log": 3}

# Event-level timestamp keys on log mappings (excludes entity profile metadata like viewer_created_at)
_LOG_EVENT_TS_KEYS = ("timestamp_utc", "timestamp", "created_at", "ts")


@dataclass(frozen=True)
class TimelineEvent:
    """One timestamped (or unparsed/ambiguous) record on a cross-source timeline."""

    event_id: str
    entity_id: str
    matched_entity_ids: list[str]
    event_type: str
    source_type: str  # "sql" | "log" | "email" | "slack"
    source_id: str
    source_locator: str
    timestamp_raw: str | None
    timestamp_utc: str | None
    timestamp_status: str  # "valid_utc" | "normalized_to_utc" | "missing" | "ambiguous_no_tz" | "invalid"
    summary: str
    attributes: dict[str, Any]
    related_entity_ids: list[str]
    matching_method: str
    matching_tier: str  # "tier1_canonical_id" | "tier2_verified_unique" | "tier3_candidate"
    match_status: str  # "verified" | "candidate"
    provenance: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class TimelineBuildResult:
    """Output contract for cross-source chronological timelines."""

    requested_entity_ids: list[str]
    resolved_target_ids: list[str]
    start_utc: str | None
    end_utc: str | None
    events: list[TimelineEvent]
    unparsed_or_ambiguous_events: list[TimelineEvent]
    entity_profiles: list[dict[str, Any]]
    resolution_notes: list[dict[str, Any]]
    total_matched_chronological: int
    total_unparsed_or_ambiguous: int
    deduplicated_duplicates_merged: int
    truncated: bool
    returned_count: int
    limit: int
    offset: int
    tie_breaking_rule: str
    causality_note: str
    provenance: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "requested_entity_ids": self.requested_entity_ids,
            "resolved_target_ids": self.resolved_target_ids,
            "start_utc": self.start_utc,
            "end_utc": self.end_utc,
            "events": [e.to_dict() for e in self.events],
            "unparsed_or_ambiguous_events": [e.to_dict() for e in self.unparsed_or_ambiguous_events],
            "entity_profiles": self.entity_profiles,
            "resolution_notes": self.resolution_notes,
            "total_matched_chronological": self.total_matched_chronological,
            "total_unparsed_or_ambiguous": self.total_unparsed_or_ambiguous,
            "deduplicated_duplicates_merged": self.deduplicated_duplicates_merged,
            "truncated": self.truncated,
            "returned_count": self.returned_count,
            "limit": self.limit,
            "offset": self.offset,
            "tie_breaking_rule": self.tie_breaking_rule,
            "causality_note": self.causality_note,
            "provenance": self.provenance,
        }


def _check_log_timestamp_conflicts(rec: LogRecord) -> tuple[ParsedTimestamp, dict[str, Any]]:
    """Inspect log mapping for conflicting timestamp fields without altering valid primary parsing."""
    primary = ParsedTimestamp(
        raw=rec.timestamp_raw,
        utc_iso=rec.timestamp_utc,
        utc_dt=(
            parse_utc_timestamp(rec.timestamp_raw).utc_dt
            if rec.timestamp_status in {"valid_utc", "normalized_to_utc"} and rec.timestamp_raw
            else None
        ),
        status=rec.timestamp_status,
    )
    if not isinstance(rec.fields, dict) or not rec.fields:
        return primary, {}

    present_keys = [
        k for k in _LOG_EVENT_TS_KEYS if k in rec.fields and rec.fields[k] is not None and str(rec.fields[k]).strip()
    ]
    if len(present_keys) <= 1:
        return primary, {}

    found: dict[str, dict[str, Any]] = {}
    distinct_instants: set[str] = set()
    for key in present_keys:
        pts = parse_utc_timestamp(rec.fields[key])
        found[key] = {"raw": pts.raw, "utc_iso": pts.utc_iso, "status": pts.status}
        if pts.utc_iso:
            distinct_instants.add(pts.utc_iso)

    if len(distinct_instants) > 1 or len({v["status"] for v in found.values()}) > 1:
        ambiguous_ts = ParsedTimestamp(
            raw=rec.timestamp_raw,
            utc_iso=None,
            utc_dt=None,
            status="ambiguous_conflicting_timestamps",
        )
        return ambiguous_ts, {"timestamp_conflict": True, "conflicting_timestamps": found}
    return primary, {}


def _parse_filter_bound(label: str, raw_bound: str | None) -> ParsedTimestamp | None:
    if raw_bound is None or not str(raw_bound).strip():
        return None
    parsed = parse_utc_timestamp(raw_bound)
    if parsed.utc_dt is None:
        raise ValueError(
            f"Timeline '{label}' boundary '{raw_bound}' must include an explicit UTC or offset timezone "
            f"(status={parsed.status})."
        )
    return parsed


def _make_sql_event(
    *,
    table_name: str,
    pk_val: str,
    event_type: str,
    ts_raw: Any,
    primary_entity_id: str,
    matched_entities: list[str],
    related_ids: list[str],
    summary: str,
    row: dict[str, Any],
    snapshot_info: dict[str, str | None],
) -> tuple[TimelineEvent, datetime | None]:
    parsed = parse_utc_timestamp(ts_raw)
    locator = f"[SQL: {table_name}:{pk_val}]"
    event = TimelineEvent(
        event_id=f"SQL:{table_name}:{pk_val}:{event_type}",
        entity_id=primary_entity_id,
        matched_entity_ids=matched_entities,
        event_type=event_type,
        source_type="sql",
        source_id=f"{table_name}:{pk_val}",
        source_locator=locator,
        timestamp_raw=parsed.raw,
        timestamp_utc=parsed.utc_iso,
        timestamp_status=parsed.status,
        summary=summary,
        attributes=row,
        related_entity_ids=[r for r in related_ids if r],
        matching_method="verified_sql_column_match",
        matching_tier="tier1_canonical_id",
        match_status="verified",
        provenance={"table": table_name, "primary_key": pk_val, "snapshot": snapshot_info},
    )
    return event, parsed.utc_dt


def build_entity_timeline(
    entity_ids: Sequence[str],
    *,
    start: str | None = None,
    end: str | None = None,
    store: DuckDBStore | None = None,
    logs_dir: str | Path | None = None,
    emails_dir: str | Path | None = None,
    slack_dir: str | Path | None = None,
    dataset_root: str | Path | None = None,
    include_candidate_links: bool = True,
    limit: int = 200,
    offset: int = 0,
    index: StructuredDataIndex | None = None,
) -> TimelineBuildResult:
    """Build a deterministic cross-source chronological UTC timeline preserving unparsed/ambiguous events."""
    cleaned_requests: list[str] = []
    seen_req: set[str] = set()
    for raw in entity_ids:
        val = str(raw).strip() if raw is not None else ""
        if val and val not in seen_req:
            seen_req.add(val)
            cleaned_requests.append(val)

    start_bound = _parse_filter_bound("start", start)
    end_bound = _parse_filter_bound("end", end)
    if start_bound and end_bound and start_bound.utc_dt and end_bound.utc_dt:
        if start_bound.utc_dt > end_bound.utc_dt:
            raise ValueError(f"Timeline 'start' ({start_bound.utc_iso}) cannot be after 'end' ({end_bound.utc_iso}).")

    idx = index or build_structured_data_index(
        store=store,
        logs_dir=logs_dir,
        emails_dir=emails_dir,
        slack_dir=slack_dir,
        dataset_root=dataset_root,
        load_logs=True,
    )

    tie_rule = "Ordered by (timestamp_utc, source_priority[email,slack,sql,log], source_locator, event_type, event_id)."
    causality_note = (
        "Chronological ordering reflects source timestamps only and never establishes causal or blame relationships."
    )

    if not cleaned_requests:
        return TimelineBuildResult(
            requested_entity_ids=[],
            resolved_target_ids=[],
            start_utc=start_bound.utc_iso if start_bound else None,
            end_utc=end_bound.utc_iso if end_bound else None,
            events=[],
            unparsed_or_ambiguous_events=[],
            entity_profiles=[],
            resolution_notes=[],
            total_matched_chronological=0,
            total_unparsed_or_ambiguous=0,
            deduplicated_duplicates_merged=0,
            truncated=False,
            returned_count=0,
            limit=max(1, min(int(limit), 500)),
            offset=max(0, int(offset)),
            tie_breaking_rule=tie_rule,
            causality_note=causality_note,
            provenance={"snapshot": idx.snapshot_info, "sources_checked": idx.sources_loaded},
        )

    # Resolve each requested identifier deterministically (never auto-merge ambiguous/candidate targets)
    resolved_target_ids: list[str] = []
    verified_id_tokens: set[str] = set()
    verified_email_tokens: set[str] = set()
    candidate_ip_to_entities: dict[str, set[str]] = {}
    entity_profiles: list[dict[str, Any]] = []
    resolution_notes: list[dict[str, Any]] = []

    for req_id in cleaned_requests:
        res = resolve_entity_records(req_id, index=idx, include_log_candidates=False)
        resolution_notes.append(
            {
                "requested": req_id,
                "resolution_status": res.resolution_status,
                "resolved_entity_id": res.resolved_entity_id,
                "entity_type": res.entity_type,
                "is_record_identifier": res.is_record_identifier,
                "reason": res.reason,
            }
        )
        if res.resolution_status == "resolved" and res.resolved_entity_id:
            canon_id = res.resolved_entity_id
            is_new_target = canon_id not in resolved_target_ids
            if is_new_target:
                resolved_target_ids.append(canon_id)
            verified_id_tokens.add(canon_id.upper())
            if res.original_source_id:
                verified_id_tokens.add(res.original_source_id.upper())
            for k, v in res.linked_identifiers.items():
                if not v:
                    continue
                if k in {"email", "contact_email"}:
                    verified_email_tokens.add(_norm_email(v))
                elif k == "slack_user_id":
                    verified_id_tokens.add(str(v).upper())
                elif k == "workstation_ip_candidate" and include_candidate_links:
                    candidate_ip_to_entities.setdefault(str(v).strip(), set()).add(canon_id)
            if is_new_target:
                entity_profiles.append(
                    {
                        "entity_id": canon_id,
                        "entity_type": res.entity_type,
                        "is_record_identifier": res.is_record_identifier,
                        "canonical_attributes": res.canonical_attributes,
                        "linked_identifiers": res.linked_identifiers,
                        "source_references": res.source_references,
                    }
                )
        else:
            # Ambiguous / conflict / candidate / unresolved IDs are NOT merged; allow exact ID token match only if non-empty
            # Wait: for ambiguous display names, do not guess any employee's records!
            if "@" in req_id:
                if res.resolution_status != "conflict" and res.resolution_status != "ambiguous":
                    verified_email_tokens.add(_norm_email(req_id))
            elif res.resolution_status == "unresolved" and any(pat.fullmatch(req_id) for pat in ID_PATTERNS.values()):
                verified_id_tokens.add(req_id.upper())

    raw_candidates: list[tuple[TimelineEvent, datetime | None]] = []

    def _matched_targets(*vals: Any) -> list[str]:
        found: list[str] = []
        for val in vals:
            if not val:
                continue
            up = str(val).strip().upper()
            if up in verified_id_tokens and up not in found:
                found.append(up)
        return found

    # --- 1. SQLite / DuckDB Timestamped Tables ---
    # agencies
    for row in idx.tables.get("agencies", []):
        aid = str(row.get("agency_id") or "")
        matched = _matched_targets(aid)
        if matched:
            raw_candidates.append(
                _make_sql_event(
                    table_name="agencies",
                    pk_val=aid,
                    event_type="agency_created",
                    ts_raw=row.get("created_at"),
                    primary_entity_id=matched[0],
                    matched_entities=matched,
                    related_ids=[aid],
                    summary=f"Agency {aid} ({row.get('name')}) created.",
                    row=row,
                    snapshot_info=idx.snapshot_info,
                )
            )

    # channel_status
    for row in idx.tables.get("channel_status", []):
        cid = str(row.get("creator_id") or "")
        upd_by = str(row.get("updated_by") or "")
        matched = _matched_targets(cid, upd_by)
        if matched:
            raw_candidates.append(
                _make_sql_event(
                    table_name="channel_status",
                    pk_val=cid,
                    event_type="channel_status_updated",
                    ts_raw=row.get("updated_at"),
                    primary_entity_id=matched[0],
                    matched_entities=matched,
                    related_ids=[cid, upd_by],
                    summary=(
                        f"Channel status updated for {cid} (is_live={row.get('is_live')}, "
                        f"strikes={row.get('strike_count')}, throttle={row.get('discovery_throttle_flag')}, "
                        f"updated_by={row.get('updated_by')})."
                    ),
                    row=row,
                    snapshot_info=idx.snapshot_info,
                )
            )

    # dmca_strikes
    for row in idx.tables.get("dmca_strikes", []):
        sid = str(row.get("strike_id") or "")
        cid = str(row.get("creator_id") or "")
        matched = _matched_targets(sid, cid)
        if matched:
            raw_candidates.append(
                _make_sql_event(
                    table_name="dmca_strikes",
                    pk_val=sid,
                    event_type="dmca_strike_issued",
                    ts_raw=row.get("issued_at"),
                    primary_entity_id=matched[0],
                    matched_entities=matched,
                    related_ids=[sid, cid],
                    summary=f"DMCA strike {sid} issued for {cid} by '{row.get('claimant')}' ({row.get('status')}).",
                    row=row,
                    snapshot_info=idx.snapshot_info,
                )
            )

    # fraud_overrides
    for row in idx.tables.get("fraud_overrides", []):
        oid = str(row.get("override_id") or "")
        cid = str(row.get("creator_id") or "")
        aid = str(row.get("analyst_id") or "")
        matched = _matched_targets(oid, cid, aid)
        if matched:
            raw_candidates.append(
                _make_sql_event(
                    table_name="fraud_overrides",
                    pk_val=oid,
                    event_type="fraud_override_created",
                    ts_raw=row.get("created_at"),
                    primary_entity_id=matched[0],
                    matched_entities=matched,
                    related_ids=[oid, cid, aid],
                    summary=f"Fraud override {oid} on {cid} by analyst {aid}: {row.get('reason')}.",
                    row=row,
                    snapshot_info=idx.snapshot_info,
                )
            )

    # incidents (both detected_at and notified_at preserved as separate events)
    for row in idx.tables.get("incidents", []):
        iid = str(row.get("incident_id") or "")
        owner = str(row.get("owner_id") or "")
        matched = _matched_targets(iid, owner)
        if matched:
            raw_candidates.append(
                _make_sql_event(
                    table_name="incidents",
                    pk_val=iid,
                    event_type="incident_detected",
                    ts_raw=row.get("detected_at"),
                    primary_entity_id=matched[0],
                    matched_entities=matched,
                    related_ids=[iid, owner],
                    summary=f"Incident {iid} detected ({row.get('severity')}): {row.get('title')} (owner={owner}).",
                    row=row,
                    snapshot_info=idx.snapshot_info,
                )
            )
            if row.get("notified_at") is not None:
                raw_candidates.append(
                    _make_sql_event(
                        table_name="incidents",
                        pk_val=iid,
                        event_type="incident_notified",
                        ts_raw=row.get("notified_at"),
                        primary_entity_id=matched[0],
                        matched_entities=matched,
                        related_ids=[iid, owner],
                        summary=f"Incident {iid} notification sent (owner={owner}).",
                        row=row,
                        snapshot_info=idx.snapshot_info,
                    )
                )

    # payouts (never silently drop rows with paid_at=None / FROZEN / PENDING!)
    for row in idx.tables.get("payouts", []):
        pid = str(row.get("payout_id") or "")
        cid = str(row.get("creator_id") or "")
        app_by = str(row.get("approved_by") or "")
        matched = _matched_targets(pid, cid, app_by)
        if matched:
            raw_candidates.append(
                _make_sql_event(
                    table_name="payouts",
                    pk_val=pid,
                    event_type="payout_disbursement",
                    ts_raw=row.get("paid_at"),
                    primary_entity_id=matched[0],
                    matched_entities=matched,
                    related_ids=[pid, cid, app_by],
                    summary=(
                        f"Payout {pid} for creator {cid} status={row.get('status')} "
                        f"net_inr={row.get('net_inr')} approved_by={row.get('approved_by')}."
                    ),
                    row=row,
                    snapshot_info=idx.snapshot_info,
                )
            )

    # projects
    for row in idx.tables.get("projects", []):
        prjid = str(row.get("project_id") or "")
        lead = str(row.get("lead_emp_id") or "")
        matched = _matched_targets(prjid, lead)
        if matched:
            raw_candidates.append(
                _make_sql_event(
                    table_name="projects",
                    pk_val=prjid,
                    event_type="project_target_date",
                    ts_raw=row.get("target_date"),
                    primary_entity_id=matched[0],
                    matched_entities=matched,
                    related_ids=[prjid, lead],
                    summary=f"Project {prjid} '{row.get('name')}' ({row.get('status')}) lead={lead}.",
                    row=row,
                    snapshot_info=idx.snapshot_info,
                )
            )

    # role_permissions (granted_at always emitted; revoked_at emitted when present)
    for row in idx.tables.get("role_permissions", []):
        permid = str(row.get("perm_id") or "")
        emp = str(row.get("emp_id") or "")
        matched = _matched_targets(permid, emp)
        if matched:
            raw_candidates.append(
                _make_sql_event(
                    table_name="role_permissions",
                    pk_val=permid,
                    event_type="permission_granted",
                    ts_raw=row.get("granted_at"),
                    primary_entity_id=matched[0],
                    matched_entities=matched,
                    related_ids=[permid, emp],
                    summary=f"Permission {permid} ({row.get('permission_scope')}) granted to {emp}.",
                    row=row,
                    snapshot_info=idx.snapshot_info,
                )
            )
            if row.get("revoked_at") is not None:
                raw_candidates.append(
                    _make_sql_event(
                        table_name="role_permissions",
                        pk_val=permid,
                        event_type="permission_revoked",
                        ts_raw=row.get("revoked_at"),
                        primary_entity_id=matched[0],
                        matched_entities=matched,
                        related_ids=[permid, emp],
                        summary=f"Permission {permid} ({row.get('permission_scope')}) revoked from {emp}.",
                        row=row,
                        snapshot_info=idx.snapshot_info,
                    )
                )

    # transactions
    for row in idx.tables.get("transactions", []):
        tid = str(row.get("txn_id") or "")
        cid = str(row.get("creator_id") or "")
        vid = str(row.get("viewer_id") or "")
        matched = _matched_targets(tid, cid, vid)
        if matched:
            raw_candidates.append(
                _make_sql_event(
                    table_name="transactions",
                    pk_val=tid,
                    event_type="transaction_recorded",
                    ts_raw=row.get("created_at"),
                    primary_entity_id=matched[0],
                    matched_entities=matched,
                    related_ids=[tid, cid, vid],
                    summary=(
                        f"Transaction {tid} viewer={vid} -> creator={cid} "
                        f"item={row.get('item_type')} amount_inr={row.get('amount_inr')} ({row.get('status')})."
                    ),
                    row=row,
                    snapshot_info=idx.snapshot_info,
                )
            )

    # --- 2. Logs (all files parsed via Division 2 iter_log_records) ---
    for rec in idx.log_records:
        toks = idx.log_tokens_by_locator.get(rec.physical_line_locator, {})
        matched_verified: list[str] = []
        matched_candidate: list[str] = []
        rel_ids: list[str] = []

        for key in ("emp_id", "creator_id", "agency_id", "viewer_id", "txn_id", "payout_id", "strike_id", "override_id", "incident_id"):
            for tok in toks.get(key, ()):
                up = tok.upper()
                if up not in rel_ids:
                    rel_ids.append(up)
                if up in verified_id_tokens and up not in matched_verified:
                    matched_verified.append(up)
        for em in toks.get("email", ()):
            if em.lower() in verified_email_tokens:
                # Link back to resolved entity if available
                res_em = resolve_entity_records(em, index=idx, include_log_candidates=False)
                eid_label = res_em.resolved_entity_id or em
                if eid_label not in matched_verified:
                    matched_verified.append(eid_label)

        matched_ips: list[str] = []
        if include_candidate_links and not matched_verified:
            for ip in toks.get("ip", ()):
                if ip in candidate_ip_to_entities:
                    matched_ips.append(ip)
                    for target_ent in sorted(candidate_ip_to_entities[ip]):
                        if target_ent not in matched_candidate:
                            matched_candidate.append(target_ent)

        if not matched_verified and not matched_candidate:
            continue

        parsed_ts, conflict_info = _check_log_timestamp_conflicts(rec)
        is_verified = bool(matched_verified)
        matched_list = matched_verified if is_verified else matched_candidate
        summary = (
            rec.unparsed_message
            if rec.unparsed_message
            else ", ".join(f"{k}={v}" for k, v in sorted(rec.fields.items()))[:220]
        )
        raw_candidates.append(
            (
                TimelineEvent(
                    event_id=rec.event_id,
                    entity_id=matched_list[0],
                    matched_entity_ids=matched_list,
                    event_type=f"log_{rec.record_kind}",
                    source_type="log",
                    source_id=f"{rec.source_file}:{rec.physical_line_start}",
                    source_locator=rec.physical_line_locator,
                    timestamp_raw=parsed_ts.raw,
                    timestamp_utc=parsed_ts.utc_iso,
                    timestamp_status=parsed_ts.status,
                    summary=f"[{rec.source_file}] {summary}",
                    attributes={
                        "source_file": rec.source_file,
                        "physical_line_start": rec.physical_line_start,
                        "physical_line_end": rec.physical_line_end,
                        "data_row_index": rec.data_row_index,
                        "tag": rec.tag,
                        "fields": rec.fields,
                    },
                    related_entity_ids=rel_ids,
                    matching_method=(
                        "verified_log_identifier_match" if is_verified else f"candidate_ip_match:{','.join(matched_ips)}"
                    ),
                    matching_tier="tier1_canonical_id" if is_verified else "tier3_candidate",
                    match_status="verified" if is_verified else "candidate",
                    provenance={
                        "source_path": rec.source_path,
                        "record_kind": rec.record_kind,
                        "parse_status": rec.parse_status,
                        "requires_corroboration": not is_verified,
                        **conflict_info,
                    },
                ),
                parsed_ts.utc_dt,
            )
        )

    # --- 3. Emails (participants + explicit canonical text ID mentions) ---
    for em in idx.emails:
        sender_low = _norm_email(em.sender)
        rcpt_lows = {_norm_email(x) for x in em.recipients + em.cc}
        participant_matches: list[str] = []
        for email_addr in ([sender_low] if sender_low else []) + sorted(rcpt_lows):
            if email_addr in verified_email_tokens:
                res_em = resolve_entity_records(email_addr, index=idx, include_log_candidates=False)
                label = res_em.resolved_entity_id or email_addr
                if label not in participant_matches:
                    participant_matches.append(label)

        text_blob = f"{em.subject or ''}\n{em.body or ''}"
        text_matches: list[str] = []
        mentioned_ids: list[str] = []
        for _, up in extract_canonical_ids_from_text(text_blob):
            if up not in mentioned_ids:
                mentioned_ids.append(up)
            if up in verified_id_tokens and up not in participant_matches and up not in text_matches:
                text_matches.append(up)

        all_matched = participant_matches + text_matches
        if not all_matched:
            continue

        pts = parse_utc_timestamp(em.timestamp_raw)
        method = "email_participant" if participant_matches else "email_canonical_id_mention"
        raw_candidates.append(
            (
                TimelineEvent(
                    event_id=f"EMAIL:{em.email_id}",
                    entity_id=all_matched[0],
                    matched_entity_ids=all_matched,
                    event_type="email_sent",
                    source_type="email",
                    source_id=em.email_id,
                    source_locator=em.citation_locator,
                    timestamp_raw=em.timestamp_raw,
                    timestamp_utc=em.timestamp_utc,
                    timestamp_status=em.timestamp_status,
                    summary=f"Email {em.email_id} from {em.sender} subject='{em.subject}'",
                    attributes={
                        "email_id": em.email_id,
                        "thread_id": em.thread_id,
                        "sender": em.sender,
                        "recipients": em.recipients,
                        "cc": em.cc,
                        "subject": em.subject,
                        "attachments": [a.filename for a in em.attachments],
                    },
                    related_entity_ids=mentioned_ids,
                    matching_method=method,
                    matching_tier="tier2_verified_unique" if participant_matches else "tier1_canonical_id",
                    match_status="verified",
                    provenance={"source_file": em.source_file, "record_index": em.record_index},
                ),
                pts.utc_dt,
            )
        )

    # --- 4. Slack Messages (preserving null thread_ts & message timestamp ordering) ---
    for sm in idx.slack_messages:
        author_matches = _matched_targets(sm.emp_id, sm.user_id)
        mentioned_ids: list[str] = []
        mention_matches: list[str] = []
        for _, up in extract_canonical_ids_from_text(sm.text or ""):
            if up not in mentioned_ids:
                mentioned_ids.append(up)
            if up in verified_id_tokens and up not in author_matches and up not in mention_matches:
                mention_matches.append(up)

        all_matched = author_matches + mention_matches
        if not all_matched:
            continue

        pts = parse_utc_timestamp(sm.timestamp_raw)
        method = "slack_message_author" if author_matches else "slack_canonical_id_mention"
        raw_candidates.append(
            (
                TimelineEvent(
                    event_id=f"SLACK:{sm.message_id}",
                    entity_id=all_matched[0],
                    matched_entity_ids=all_matched,
                    event_type="slack_message_posted",
                    source_type="slack",
                    source_id=sm.message_id,
                    source_locator=sm.citation_locator,
                    timestamp_raw=sm.timestamp_raw,
                    timestamp_utc=sm.timestamp_utc,
                    timestamp_status=sm.timestamp_status,
                    summary=(
                        f"Slack {sm.message_id} in #{sm.channel_name or sm.channel_id} "
                        f"by {sm.emp_id or sm.user_id}: {(sm.text or '')[:160]}"
                    ),
                    attributes={
                        "message_id": sm.message_id,
                        "channel_id": sm.channel_id,
                        "channel_name": sm.channel_name,
                        "user_id": sm.user_id,
                        "emp_id": sm.emp_id,
                        "is_thread_reply": sm.is_thread_reply,
                        "thread_ts_raw": sm.thread_ts_raw,
                        "thread_ts_utc": sm.thread_ts_utc,
                        "thread_ts_status": sm.thread_ts_status,
                    },
                    related_entity_ids=[x for x in [sm.emp_id, sm.user_id, *mentioned_ids] if x],
                    matching_method=method,
                    matching_tier="tier1_canonical_id",
                    match_status="verified",
                    provenance={
                        "source_file": sm.source_file,
                        "record_index": sm.record_index,
                        "channel_exists": sm.channel_exists,
                        "user_exists": sm.user_exists,
                        "emp_id_matches_user": sm.emp_id_matches_user,
                    },
                ),
                pts.utc_dt,
            )
        )

    # --- 5. Deduplicate exact duplicate source event instances & partition valid vs unparsed/ambiguous ---
    merged_by_key: dict[tuple[str, str, str | None], tuple[TimelineEvent, datetime | None]] = {}
    duplicates_merged = 0
    for ev, dt_obj in raw_candidates:
        dedup_key = (ev.source_locator, ev.event_type, ev.timestamp_raw)
        if dedup_key not in merged_by_key:
            merged_by_key[dedup_key] = (ev, dt_obj)
        else:
            duplicates_merged += 1
            prev_ev, prev_dt = merged_by_key[dedup_key]
            combined_entities = list(prev_ev.matched_entity_ids)
            for m in ev.matched_entity_ids:
                if m not in combined_entities:
                    combined_entities.append(m)
            if combined_entities != prev_ev.matched_entity_ids:
                updated = TimelineEvent(**{**prev_ev.to_dict(), "matched_entity_ids": combined_entities})
                merged_by_key[dedup_key] = (updated, prev_dt)

    chronological_pairs: list[tuple[TimelineEvent, datetime]] = []
    unparsed_events: list[TimelineEvent] = []

    for ev, dt_obj in merged_by_key.values():
        if ev.timestamp_status in {"valid_utc", "normalized_to_utc"} and dt_obj is not None:
            if start_bound and start_bound.utc_dt and dt_obj < start_bound.utc_dt:
                continue
            if end_bound and end_bound.utc_dt and dt_obj > end_bound.utc_dt:
                continue
            chronological_pairs.append((ev, dt_obj))
        else:
            # Never fabricate or silently drop unparsed / ambiguous / missing-timestamp events
            unparsed_events.append(ev)

    chronological_pairs.sort(
        key=lambda item: (
            item[1],
            _SOURCE_PRIORITY.get(item[0].source_type, 99),
            item[0].source_locator,
            item[0].event_type,
            item[0].event_id,
        )
    )
    unparsed_events.sort(
        key=lambda ev: (
            _SOURCE_PRIORITY.get(ev.source_type, 99),
            ev.source_locator,
            ev.event_type,
            ev.event_id,
        )
    )

    ordered_events = [item[0] for item in chronological_pairs]
    bounded_limit = max(1, min(int(limit), 500))
    bounded_offset = max(0, int(offset))
    sliced = ordered_events[bounded_offset : bounded_offset + bounded_limit]
    truncated = len(ordered_events) > (bounded_offset + len(sliced))

    return TimelineBuildResult(
        requested_entity_ids=cleaned_requests,
        resolved_target_ids=resolved_target_ids,
        start_utc=start_bound.utc_iso if start_bound else None,
        end_utc=end_bound.utc_iso if end_bound else None,
        events=sliced,
        unparsed_or_ambiguous_events=unparsed_events,
        entity_profiles=entity_profiles,
        resolution_notes=resolution_notes,
        total_matched_chronological=len(ordered_events),
        total_unparsed_or_ambiguous=len(unparsed_events),
        deduplicated_duplicates_merged=duplicates_merged,
        truncated=truncated,
        returned_count=len(sliced),
        limit=bounded_limit,
        offset=bounded_offset,
        tie_breaking_rule=tie_rule,
        causality_note=causality_note,
        provenance={
            "snapshot": idx.snapshot_info,
            "sources_checked": idx.sources_loaded,
            "start_filter_applied": start_bound.utc_iso if start_bound else None,
            "end_filter_applied": end_bound.utc_iso if end_bound else None,
            "unparsed_retained_note": (
                "Events with missing, naive/ambiguous, or malformed timestamps are retained separately "
                "in unparsed_or_ambiguous_events and are never dropped or guessed into UTC."
            ),
        },
    )
