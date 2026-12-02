"""Deterministic multi-tier entity and identifier resolution across MWI structured sources (Division 4)."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

from core.structured.comms_loader import EmailRecord, SlackChannel, SlackMessage, SlackUser, load_emails, load_slack
from core.structured.duckdb_store import DuckDBStore
from core.structured.logs import LogRecord, iter_log_records

# Deterministic identifier extractors for mixed prose/structured logs (never used for fuzzy merging)
ID_PATTERNS: dict[str, re.Pattern[str]] = {
    "emp_id": re.compile(r"\bEMP-\d+\b", re.IGNORECASE),
    "creator_id": re.compile(r"\bCR-\d+\b", re.IGNORECASE),
    "agency_id": re.compile(r"\bAG-\d+\b", re.IGNORECASE),
    "slack_user_id": re.compile(r"\bU-\d+\b", re.IGNORECASE),
    "viewer_id": re.compile(r"\bVWR-\d+\b", re.IGNORECASE),
    "txn_id": re.compile(r"\bTXN-\d+\b", re.IGNORECASE),
    "payout_id": re.compile(r"\bPAY-\d+\b", re.IGNORECASE),
    "strike_id": re.compile(r"\bSTR-\d+\b", re.IGNORECASE),
    "override_id": re.compile(r"\bOVR-\d+\b", re.IGNORECASE),
    "incident_id": re.compile(r"\bINC-\d{4}-\d+\b", re.IGNORECASE),
    "project_id": re.compile(r"\bPRJ-\d+\b", re.IGNORECASE),
    "perm_id": re.compile(r"\bPERM-\d+\b", re.IGNORECASE),
}
_COMBINED_ID_RE = re.compile(
    r"\b(?:EMP|CR|AG|U|VWR|TXN|PAY|STR|OVR|PRJ|PERM)-\d+\b|\bINC-\d{4}-\d+\b",
    re.IGNORECASE,
)
_PREFIX_TO_KIND = {
    "EMP": "emp_id",
    "CR": "creator_id",
    "AG": "agency_id",
    "U": "slack_user_id",
    "VWR": "viewer_id",
    "TXN": "txn_id",
    "PAY": "payout_id",
    "STR": "strike_id",
    "OVR": "override_id",
    "INC": "incident_id",
    "PRJ": "project_id",
    "PERM": "perm_id",
}
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_IPV4_RE = re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b")


def extract_canonical_ids_from_text(text: str) -> list[tuple[str, str]]:
    """Extract canonical (id_kind, UPPER_ID) pairs in a single deterministic regex pass."""
    if not text:
        return []
    hits: list[tuple[str, str]] = []
    for raw_match in _COMBINED_ID_RE.findall(text):
        up = raw_match.upper()
        prefix = up.split("-", 1)[0]
        kind = _PREFIX_TO_KIND.get(prefix)
        if kind:
            hits.append((kind, up))
    return hits

_RECORD_TABLE_CONFIG: tuple[tuple[str, str, str, str], ...] = (
    ("transactions", "txn_id", "transaction_record", "txns"),
    ("payouts", "payout_id", "payout_record", "payouts"),
    ("dmca_strikes", "strike_id", "dmca_strike_record", "strikes"),
    ("fraud_overrides", "override_id", "fraud_override_record", "overrides"),
    ("incidents", "incident_id", "incident_record", "incidents"),
    ("projects", "project_id", "project_record", "projects"),
    ("role_permissions", "perm_id", "role_permission_record", "permissions"),
)


def _norm_str(val: Any) -> str:
    return str(val).strip().lower() if val is not None else ""


def _norm_email(val: Any) -> str:
    return _norm_str(val)


def _norm_handle(val: Any) -> str:
    cleaned = _norm_str(val)
    if cleaned.startswith("@") and len(cleaned) > 1:
        cleaned = cleaned[1:].strip()
    return cleaned


def _dedup_refs(refs: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for ref in refs:
        if ref and ref not in seen:
            seen.add(ref)
            ordered.append(ref)
    return ordered


def _extract_tokens_from_log(rec: LogRecord) -> dict[str, set[str]]:
    """Extract canonical IDs, emails, and IPv4 tokens from structured fields and prose text."""
    extracted: dict[str, set[str]] = defaultdict(set)
    fields = rec.fields

    def _add_val(key: str, val: Any) -> None:
        if val is None:
            return
        text = str(val).strip()
        if not text:
            return
        if key == "emp_id":
            extracted["emp_id"].add(text.upper())
        elif key == "actor":
            up = text.upper()
            if up.startswith("EMP-"):
                extracted["emp_id"].add(up)
            else:
                extracted["other"].add(text)
        elif key in ("creator_id", "target"):
            up = text.upper()
            if up.startswith("CR-"):
                extracted["creator_id"].add(up)
        elif key == "viewer_id":
            extracted["viewer_id"].add(text.upper())
        elif key == "txn_id":
            extracted["txn_id"].add(text.upper())
        elif key == "strike_id":
            extracted["strike_id"].add(text.upper())
        elif key == "override_id":
            extracted["override_id"].add(text.upper())
        elif key == "incident":
            extracted["incident_id"].add(text.upper())
        elif key in ("ip", "actor_ip", "viewer_ip"):
            extracted["ip"].add(text)
        elif key == "details":
            for kind, up in extract_canonical_ids_from_text(text):
                extracted[kind].add(up)
            for em in _EMAIL_RE.findall(text):
                extracted["email"].add(em.lower())
            for ip in _IPV4_RE.findall(text):
                extracted["ip"].add(ip)

    for k, v in fields.items():
        _add_val(k, v)

    # Scan unparsed/prose body (e.g., auth_access syslog, moderation alerts, rtmp syslog)
    if rec.unparsed_message or rec.record_kind in ("tagged_prose", "syslog_prose", "unparsed"):
        blob = rec.raw_text
        for kind, up in extract_canonical_ids_from_text(blob):
            extracted[kind].add(up)
        for em in _EMAIL_RE.findall(blob):
            extracted["email"].add(em.lower())
        for ip in _IPV4_RE.findall(blob):
            extracted["ip"].add(ip)

    return extracted


@dataclass(frozen=True)
class RelatedEntityLink:
    """Explicitly typed relationship between distinct entities or entity-record pairs."""

    entity_id: str
    entity_type: str
    relationship_type: str
    verification_kind: str  # "declared_fk" | "verified_mapping" | "empirical" | "candidate"
    source_locator: str
    display_label: str | None = None
    note: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class EntityCandidate:
    """Non-merged candidate match or ambiguity/conflict entry."""

    entity_id: str
    entity_type: str
    match_field: str
    matched_value: str
    tier: str
    confidence_label: str
    reason: str
    source_locator: str
    attributes: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class EntityResolutionResult:
    """Structured deterministic entity/identifier resolution payload."""

    original_query: str
    normalized_query: str | None
    original_source_id: str | None
    resolved_entity_id: str | None
    entity_type: str | None
    is_record_identifier: bool
    resolution_status: str  # "resolved" | "ambiguous" | "candidate" | "unresolved" | "conflict"
    resolution_tier: str
    resolution_method: str
    classification: str
    reason: str
    canonical_attributes: dict[str, Any]
    linked_identifiers: dict[str, Any]
    related_entities: list[dict[str, Any]]
    source_references: list[str]
    ambiguity_details: list[str]
    candidate_matches: list[dict[str, Any]]
    provenance: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class StructuredDataIndex:
    """In-memory deterministic lookup index built per investigation call (never stale-cached globally)."""

    snapshot_info: dict[str, str | None]
    tables: dict[str, list[dict[str, Any]]]
    emails: list[EmailRecord]
    slack_channels: list[SlackChannel]
    slack_users: list[SlackUser]
    slack_messages: list[SlackMessage]
    log_records: list[LogRecord]
    log_tokens_by_locator: dict[str, dict[str, set[str]]]
    sources_loaded: list[str]

    # Deterministic indexes built from rows
    employees_by_id: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    creators_by_id: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    agencies_by_id: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    channel_status_by_id: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    records_by_type_id: dict[str, dict[str, list[dict[str, Any]]]] = field(default_factory=dict)
    slack_users_by_uid: dict[str, list[SlackUser]] = field(default_factory=dict)
    slack_users_by_emp_id: dict[str, list[SlackUser]] = field(default_factory=dict)
    viewers_seen: dict[str, list[str]] = field(default_factory=dict)

    by_email: dict[str, list[tuple[str, str, str, dict[str, Any]]]] = field(default_factory=dict)
    by_handle: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    by_name: dict[str, list[tuple[str, str, str, dict[str, Any]]]] = field(default_factory=dict)
    by_ip: dict[str, list[tuple[str, str, str, str, dict[str, Any]]]] = field(default_factory=dict)


def build_structured_data_index(
    *,
    store: DuckDBStore | None = None,
    logs_dir: str | Path | None = None,
    emails_dir: str | Path | None = None,
    slack_dir: str | Path | None = None,
    dataset_root: str | Path | None = None,
    load_logs: bool = True,
) -> StructuredDataIndex:
    """Build a fresh deterministic cross-source index using one read-only DB session."""
    snapshot_info: dict[str, str | None] = {
        "source_db_path": None,
        "source_db_sha256": None,
        "imported_at_utc": None,
    }
    tables: dict[str, list[dict[str, Any]]] = {}
    sources_loaded: list[str] = []

    if store is not None:
        with store.connect(read_only=True) as conn:
            tbl_rows = conn.execute(
                """
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = 'main' AND table_name != ?
                ORDER BY table_name
                """,
                [DuckDBStore.METADATA_TABLE],
            ).fetchall()
            available_tables = [r[0] for r in tbl_rows]

            try:
                meta_cur = conn.execute(
                    f'SELECT source_db_path, source_db_sha256, imported_at_utc '
                    f'FROM "{DuckDBStore.METADATA_TABLE}" ORDER BY table_name LIMIT 1'
                ).fetchone()
                if meta_cur:
                    snapshot_info = {
                        "source_db_path": meta_cur[0],
                        "source_db_sha256": meta_cur[1],
                        "imported_at_utc": meta_cur[2],
                    }
            except Exception:
                pass

            from core.structured.schema import serialize_record

            for tname in available_tables:
                qt = f'"{tname.replace(chr(34), chr(34) * 2)}"'
                cur = conn.execute(f"SELECT * FROM {qt}")
                cols = [d[0] for d in cur.description] if cur.description else []
                tables[tname] = [serialize_record(dict(zip(cols, row))) for row in cur.fetchall()]
        sources_loaded.append("duckdb_tables")

    emails: list[EmailRecord] = []
    if emails_dir is not None:
        edir = Path(emails_dir)
        if (edir / "emails.json").exists():
            emails = load_emails(edir, dataset_root=dataset_root)["emails"]
            sources_loaded.append("emails")

    slack_channels: list[SlackChannel] = []
    slack_users: list[SlackUser] = []
    slack_messages: list[SlackMessage] = []
    if slack_dir is not None:
        sdir = Path(slack_dir)
        if (sdir / "messages.json").exists():
            slack_payload = load_slack(sdir, dataset_root=dataset_root)
            slack_channels = slack_payload["channels"]
            slack_users = slack_payload["users"]
            slack_messages = slack_payload["messages"]
            sources_loaded.append("slack")

    log_records: list[LogRecord] = []
    log_tokens_by_locator: dict[str, dict[str, set[str]]] = {}
    if load_logs and logs_dir is not None:
        ldir = Path(logs_dir)
        if ldir.is_dir():
            for fpath in sorted(p for p in ldir.iterdir() if p.is_file()):
                for rec in iter_log_records(fpath, dataset_root=dataset_root):
                    log_records.append(rec)
                    log_tokens_by_locator[rec.physical_line_locator] = _extract_tokens_from_log(rec)
            sources_loaded.append("logs")

    idx = StructuredDataIndex(
        snapshot_info=snapshot_info,
        tables=tables,
        emails=emails,
        slack_channels=slack_channels,
        slack_users=slack_users,
        slack_messages=slack_messages,
        log_records=log_records,
        log_tokens_by_locator=log_tokens_by_locator,
        sources_loaded=sources_loaded,
    )

    employees_by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
    creators_by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
    agencies_by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
    channel_status_by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
    records_by_type_id: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    by_email: dict[str, list[tuple[str, str, str, dict[str, Any]]]] = defaultdict(list)
    by_handle: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_name: dict[str, list[tuple[str, str, str, dict[str, Any]]]] = defaultdict(list)
    by_ip: dict[str, list[tuple[str, str, str, str, dict[str, Any]]]] = defaultdict(list)
    viewers_seen: dict[str, list[str]] = defaultdict(list)

    for row in tables.get("employees", []):
        eid = _norm_str(row.get("emp_id"))
        if eid:
            employees_by_id[eid].append(row)
        em = _norm_email(row.get("email"))
        if em:
            by_email[em].append(("employee", str(row["emp_id"]), f"[SQL: employees:{row['emp_id']}]", row))
        nm = _norm_str(row.get("name"))
        if nm:
            by_name[nm].append(("employee", str(row["emp_id"]), f"[SQL: employees:{row['emp_id']}]", row))
        wip = str(row.get("workstation_ip") or "").strip()
        if wip:
            by_ip[wip].append(
                ("employee", str(row["emp_id"]), "workstation_ip", f"[SQL: employees:{row['emp_id']}]", row)
            )

    for row in tables.get("creators", []):
        cid = _norm_str(row.get("creator_id"))
        if cid:
            creators_by_id[cid].append(row)
        hd = _norm_handle(row.get("handle"))
        if hd:
            by_handle[hd].append(row)

    for row in tables.get("agencies", []):
        aid = _norm_str(row.get("agency_id"))
        if aid:
            agencies_by_id[aid].append(row)
        em = _norm_email(row.get("contact_email"))
        if em:
            by_email[em].append(("agency", str(row["agency_id"]), f"[SQL: agencies:{row['agency_id']}]", row))
        nm = _norm_str(row.get("name"))
        if nm:
            by_name[nm].append(("agency", str(row["agency_id"]), f"[SQL: agencies:{row['agency_id']}]", row))

    for row in tables.get("channel_status", []):
        cid = _norm_str(row.get("creator_id"))
        if cid:
            channel_status_by_id[cid].append(row)

    for tbl_name, pk_col, entity_type, _ in _RECORD_TABLE_CONFIG:
        for row in tables.get(tbl_name, []):
            rec_id = _norm_str(row.get(pk_col))
            if rec_id:
                records_by_type_id[entity_type][rec_id].append(row)
            if tbl_name == "transactions":
                vid = _norm_str(row.get("viewer_id"))
                if vid:
                    viewers_seen[vid].append(f"[SQL: transactions:{row.get(pk_col)}]")

    slack_users_by_uid: dict[str, list[SlackUser]] = defaultdict(list)
    slack_users_by_emp_id: dict[str, list[SlackUser]] = defaultdict(list)
    for su in slack_users:
        uid = _norm_str(su.user_id)
        if uid:
            slack_users_by_uid[uid].append(su)
        emp_ref = _norm_str(su.emp_id)
        if emp_ref:
            slack_users_by_emp_id[emp_ref].append(su)
        su_email = _norm_email(su.email)
        if su_email:
            by_email[su_email].append(
                ("slack_user", su.user_id, f"[SLACK_USER: {su.user_id}]", {"slack_user": su.__dict__})
            )
        for nm_val in (su.name, su.display_name):
            nm_low = _norm_str(nm_val)
            if nm_low:
                by_name[nm_low].append(
                    ("slack_user", su.user_id, f"[SLACK_USER: {su.user_id}]", {"slack_user": su.__dict__})
                )

    for rec in log_records:
        toks = log_tokens_by_locator.get(rec.physical_line_locator, {})
        for vid in toks.get("viewer_id", ()):
            viewers_seen[vid.lower()].append(rec.physical_line_locator)
        for ip in toks.get("ip", ()):
            by_ip[ip].append(("log_event", rec.event_id, "log_ip", rec.physical_line_locator, rec.fields))

    idx.employees_by_id = dict(employees_by_id)
    idx.creators_by_id = dict(creators_by_id)
    idx.agencies_by_id = dict(agencies_by_id)
    idx.channel_status_by_id = dict(channel_status_by_id)
    idx.records_by_type_id = {k: dict(v) for k, v in records_by_type_id.items()}
    idx.slack_users_by_uid = dict(slack_users_by_uid)
    idx.slack_users_by_emp_id = dict(slack_users_by_emp_id)
    idx.viewers_seen = dict(viewers_seen)
    idx.by_email = dict(by_email)
    idx.by_handle = dict(by_handle)
    idx.by_name = dict(by_name)
    idx.by_ip = dict(by_ip)
    return idx


def _build_employee_related(emp_id: str, row: dict[str, Any], idx: StructuredDataIndex) -> tuple[list[dict[str, Any]], dict[str, Any], list[str], list[str]]:
    related: list[dict[str, Any]] = []
    linked: dict[str, Any] = {}
    warnings: list[str] = []
    refs: list[str] = [f"[SQL: employees:{emp_id}]"]

    mgr_id = row.get("manager_id")
    if mgr_id:
        mgr_rows = idx.employees_by_id.get(_norm_str(mgr_id), [])
        mgr_label = mgr_rows[0].get("name") if mgr_rows else None
        related.append(
            RelatedEntityLink(
                entity_id=str(mgr_id),
                entity_type="employee",
                relationship_type="reports_to_manager",
                verification_kind="empirical" if mgr_rows else "unverified_reference",
                source_locator=f"[SQL: employees:{emp_id}]",
                display_label=mgr_label,
            ).to_dict()
        )
        if mgr_rows:
            refs.append(f"[SQL: employees:{mgr_id}]")

    slack_matches = idx.slack_users_by_emp_id.get(emp_id.lower(), [])
    emp_email = _norm_email(row.get("email"))
    if len(slack_matches) == 1:
        su = slack_matches[0]
        su_email = _norm_email(su.email)
        if emp_email and su_email and emp_email != su_email:
            warnings.append(
                f"Email conflict between employees ({row.get('email')}) and Slack user {su.user_id} ({su.email})."
            )
        else:
            linked["slack_user_id"] = su.user_id
            related.append(
                RelatedEntityLink(
                    entity_id=su.user_id,
                    entity_type="slack_user",
                    relationship_type="slack_account",
                    verification_kind="verified_mapping",
                    source_locator=f"[SQL: employees:{emp_id}]",
                    display_label=su.display_name or su.name,
                ).to_dict()
            )
    elif len(slack_matches) > 1:
        warnings.append(
            f"Multiple Slack users ({', '.join(s.user_id for s in slack_matches)}) claim emp_id '{emp_id}'."
        )

    if row.get("email"):
        linked["email"] = row["email"]
    if row.get("workstation_ip"):
        linked["workstation_ip_candidate"] = row["workstation_ip"]
    return related, linked, warnings, _dedup_refs(refs)


def _build_creator_related(creator_id: str, row: dict[str, Any], idx: StructuredDataIndex) -> tuple[list[dict[str, Any]], dict[str, Any], list[str]]:
    related: list[dict[str, Any]] = []
    linked: dict[str, Any] = {}
    refs: list[str] = [f"[SQL: creators:{creator_id}]"]

    if row.get("handle"):
        linked["handle"] = row["handle"]
    agency_id = row.get("agency_id")
    if agency_id:
        ag_rows = idx.agencies_by_id.get(_norm_str(agency_id), [])
        related.append(
            RelatedEntityLink(
                entity_id=str(agency_id),
                entity_type="agency",
                relationship_type="represented_by_agency",
                verification_kind="declared_fk" if ag_rows else "unverified_reference",
                source_locator=f"[SQL: creators:{creator_id}]",
                display_label=ag_rows[0].get("name") if ag_rows else None,
            ).to_dict()
        )
        if ag_rows:
            refs.append(f"[SQL: agencies:{agency_id}]")

    ch_rows = idx.channel_status_by_id.get(creator_id.lower(), [])
    if ch_rows:
        refs.append(f"[SQL: channel_status:{creator_id}]")
        upd_by = ch_rows[0].get("updated_by")
        if upd_by:
            related.append(
                RelatedEntityLink(
                    entity_id=str(upd_by),
                    entity_type="employee",
                    relationship_type="channel_status_updated_by",
                    verification_kind="declared_fk",
                    source_locator=f"[SQL: channel_status:{creator_id}]",
                ).to_dict()
            )
    return related, linked, _dedup_refs(refs)


def _resolve_slack_user(su: SlackUser, idx: StructuredDataIndex, orig_query: str, norm_query: str) -> EntityResolutionResult:
    """Resolve a unique SlackUser to an employee ONLY when verified and conflict-free."""
    linked: dict[str, Any] = {"slack_user_id": su.user_id}
    if su.email:
        linked["email"] = su.email

    emp_ref = _norm_str(su.emp_id)
    if emp_ref and emp_ref in idx.employees_by_id:
        emp_rows = idx.employees_by_id[emp_ref]
        if len(emp_rows) > 1:
            candidates = [
                EntityCandidate(
                    entity_id=str(r["emp_id"]),
                    entity_type="employee",
                    match_field="emp_id",
                    matched_value=str(su.emp_id),
                    tier="tier1_canonical_id",
                    confidence_label="ambiguous",
                    reason="Multiple employee rows share the mapped emp_id.",
                    source_locator=f"[SQL: employees:{r['emp_id']}]",
                    attributes=r,
                ).to_dict()
                for r in emp_rows
            ]
            return EntityResolutionResult(
                original_query=orig_query,
                normalized_query=norm_query,
                original_source_id=su.user_id,
                resolved_entity_id=None,
                entity_type=None,
                is_record_identifier=False,
                resolution_status="ambiguous",
                resolution_tier="tier2_verified_unique",
                resolution_method="slack_user_emp_id_lookup",
                classification="ambiguous_multiple_matches",
                reason=f"Slack user '{su.user_id}' maps to multiple duplicate employee rows for '{su.emp_id}'.",
                canonical_attributes={},
                linked_identifiers=linked,
                related_entities=[],
                source_references=[c["source_locator"] for c in candidates],
                ambiguity_details=[f"Duplicate employees rows for emp_id={su.emp_id}"],
                candidate_matches=candidates,
                provenance={"snapshot": idx.snapshot_info, "sources_checked": idx.sources_loaded},
            )

        emp_row = emp_rows[0]
        emp_email = _norm_email(emp_row.get("email"))
        su_email = _norm_email(su.email)
        multi_slack = idx.slack_users_by_emp_id.get(emp_ref, [])
        if emp_email and su_email and emp_email != su_email:
            candidates = [
                EntityCandidate(
                    entity_id=str(emp_row["emp_id"]),
                    entity_type="employee",
                    match_field="email",
                    matched_value=str(emp_row.get("email")),
                    tier="tier2_verified_unique",
                    confidence_label="conflict",
                    reason="Employee table email disagrees with Slack user email.",
                    source_locator=f"[SQL: employees:{emp_row['emp_id']}]",
                    attributes=emp_row,
                ).to_dict(),
                EntityCandidate(
                    entity_id=su.user_id,
                    entity_type="slack_user",
                    match_field="email",
                    matched_value=str(su.email),
                    tier="tier2_verified_unique",
                    confidence_label="conflict",
                    reason="Slack user claims same emp_id with conflicting email.",
                    source_locator=f"slack/users.json:{su.user_id}",
                    attributes=su.__dict__,
                ).to_dict(),
            ]
            return EntityResolutionResult(
                original_query=orig_query,
                normalized_query=norm_query,
                original_source_id=su.user_id,
                resolved_entity_id=None,
                entity_type=None,
                is_record_identifier=False,
                resolution_status="conflict",
                resolution_tier="tier2_verified_unique",
                resolution_method="slack_to_employee_cross_check",
                classification="conflicting_source_mappings",
                reason=f"Slack user '{su.user_id}' references emp_id '{su.emp_id}', but email conflicts with SQLite employees record.",
                canonical_attributes={},
                linked_identifiers=linked,
                related_entities=[],
                source_references=[f"[SQL: employees:{emp_row['emp_id']}]"],
                ambiguity_details=[
                    f"employees.email={emp_row.get('email')!r} vs slack.email={su.email!r}"
                ],
                candidate_matches=candidates,
                provenance={"snapshot": idx.snapshot_info, "sources_checked": idx.sources_loaded},
            )
        if len(multi_slack) > 1:
            candidates = [
                EntityCandidate(
                    entity_id=s.user_id,
                    entity_type="slack_user",
                    match_field="emp_id",
                    matched_value=str(s.emp_id),
                    tier="tier2_verified_unique",
                    confidence_label="ambiguous",
                    reason="Multiple Slack accounts claim the same emp_id.",
                    source_locator=f"slack/users.json:{s.user_id}",
                    attributes=s.__dict__,
                ).to_dict()
                for s in multi_slack
            ]
            return EntityResolutionResult(
                original_query=orig_query,
                normalized_query=norm_query,
                original_source_id=su.user_id,
                resolved_entity_id=None,
                entity_type=None,
                is_record_identifier=False,
                resolution_status="ambiguous",
                resolution_tier="tier2_verified_unique",
                resolution_method="slack_to_employee_cross_check",
                classification="ambiguous_multiple_matches",
                reason=f"Multiple Slack accounts map to '{su.emp_id}'; refusing automatic identity merge.",
                canonical_attributes={},
                linked_identifiers=linked,
                related_entities=[],
                source_references=[f"[SQL: employees:{emp_row['emp_id']}]"],
                ambiguity_details=[f"Multiple Slack users for emp_id={su.emp_id}"],
                candidate_matches=candidates,
                provenance={"snapshot": idx.snapshot_info, "sources_checked": idx.sources_loaded},
            )

        related, emp_linked, warnings, refs = _build_employee_related(str(emp_row["emp_id"]), emp_row, idx)
        merged_linked = {**emp_linked, **linked}
        return EntityResolutionResult(
            original_query=orig_query,
            normalized_query=norm_query,
            original_source_id=su.user_id,
            resolved_entity_id=str(emp_row["emp_id"]),
            entity_type="employee",
            is_record_identifier=False,
            resolution_status="resolved",
            resolution_tier="tier2_verified_unique",
            resolution_method="verified_slack_user_to_employee",
            classification="verified_unique_mapping",
            reason=f"Verified unique Slack user '{su.user_id}' -> employee '{emp_row['emp_id']}' with consistent email.",
            canonical_attributes=emp_row,
            linked_identifiers=merged_linked,
            related_entities=related,
            source_references=refs,
            ambiguity_details=warnings,
            candidate_matches=[],
            provenance={"snapshot": idx.snapshot_info, "sources_checked": idx.sources_loaded},
        )

    # Slack user has no matching SQLite employee: resolve only as Slack user, never invent emp_id
    warnings = []
    if su.emp_id:
        warnings.append(f"Slack user references emp_id '{su.emp_id}' which was not found in SQLite employees table.")
    return EntityResolutionResult(
        original_query=orig_query,
        normalized_query=norm_query,
        original_source_id=su.user_id,
        resolved_entity_id=su.user_id,
        entity_type="slack_user",
        is_record_identifier=False,
        resolution_status="resolved",
        resolution_tier="tier1_canonical_id",
        resolution_method="slack_user_id_without_employee_row",
        classification="exact_canonical_match",
        reason=f"Resolved Slack user '{su.user_id}' directly from Slack directory (no linked SQLite employee row).",
        canonical_attributes=su.__dict__,
        linked_identifiers=linked,
        related_entities=[],
        source_references=[],
        ambiguity_details=warnings,
        candidate_matches=[],
        provenance={"snapshot": idx.snapshot_info, "sources_checked": idx.sources_loaded},
    )


def _resolve_record_id(
    entity_type: str,
    tbl_name: str,
    pk_col: str,
    rows: list[dict[str, Any]],
    idx: StructuredDataIndex,
    orig_query: str,
    norm_query: str,
) -> EntityResolutionResult:
    """Resolve a transaction/payout/strike/override/incident/project/permission ID WITHOUT merging related people."""
    if len(rows) > 1:
        candidates = [
            EntityCandidate(
                entity_id=str(r.get(pk_col)),
                entity_type=entity_type,
                match_field=pk_col,
                matched_value=str(r.get(pk_col)),
                tier="tier1_canonical_id",
                confidence_label="ambiguous",
                reason=f"Duplicate rows share primary key {pk_col} in {tbl_name}.",
                source_locator=f"[SQL: {tbl_name}:{r.get(pk_col)}]",
                attributes=r,
            ).to_dict()
            for r in rows
        ]
        return EntityResolutionResult(
            original_query=orig_query,
            normalized_query=norm_query,
            original_source_id=str(rows[0].get(pk_col)),
            resolved_entity_id=None,
            entity_type=entity_type,
            is_record_identifier=True,
            resolution_status="ambiguous",
            resolution_tier="tier1_canonical_id",
            resolution_method="exact_record_pk_lookup",
            classification="ambiguous_multiple_matches",
            reason=f"Multiple rows in '{tbl_name}' match '{norm_query}'.",
            canonical_attributes={},
            linked_identifiers={},
            related_entities=[],
            source_references=[c["source_locator"] for c in candidates],
            ambiguity_details=[f"Duplicate record IDs in {tbl_name}"],
            candidate_matches=candidates,
            provenance={"snapshot": idx.snapshot_info, "sources_checked": idx.sources_loaded},
        )

    row = rows[0]
    rec_id = str(row[pk_col])
    loc = f"[SQL: {tbl_name}:{rec_id}]"
    related: list[dict[str, Any]] = []
    refs: list[str] = [loc]

    def _add_rel(field_key: str, target_type: str, rel_name: str, target_tbl: str) -> None:
        val = row.get(field_key)
        if val:
            related.append(
                RelatedEntityLink(
                    entity_id=str(val),
                    entity_type=target_type,
                    relationship_type=rel_name,
                    verification_kind="declared_fk",
                    source_locator=loc,
                ).to_dict()
            )
            refs.append(f"[SQL: {target_tbl}:{val}]")

    if tbl_name == "transactions":
        _add_rel("creator_id", "creator", "received_by_creator", "creators")
        if row.get("viewer_id"):
            related.append(
                RelatedEntityLink(
                    entity_id=str(row["viewer_id"]),
                    entity_type="viewer",
                    relationship_type="initiated_by_viewer",
                    verification_kind="verified_mapping",
                    source_locator=loc,
                ).to_dict()
            )
    elif tbl_name == "payouts":
        _add_rel("creator_id", "creator", "payout_recipient_creator", "creators")
        _add_rel("approved_by", "employee", "payout_approver_employee", "employees")
    elif tbl_name == "dmca_strikes":
        _add_rel("creator_id", "creator", "strike_target_creator", "creators")
    elif tbl_name == "fraud_overrides":
        _add_rel("creator_id", "creator", "override_target_creator", "creators")
        _add_rel("analyst_id", "employee", "override_analyst_employee", "employees")
    elif tbl_name == "incidents":
        _add_rel("owner_id", "employee", "incident_owner_employee", "employees")
    elif tbl_name == "projects":
        _add_rel("lead_emp_id", "employee", "project_lead_employee", "employees")
    elif tbl_name == "role_permissions":
        _add_rel("emp_id", "employee", "permission_holder_employee", "employees")

    return EntityResolutionResult(
        original_query=orig_query,
        normalized_query=norm_query,
        original_source_id=rec_id,
        resolved_entity_id=rec_id,
        entity_type=entity_type,
        is_record_identifier=True,
        resolution_status="resolved",
        resolution_tier="tier1_canonical_id",
        resolution_method="exact_record_pk_lookup",
        classification="exact_canonical_match",
        reason=(
            f"Resolved '{rec_id}' as a {entity_type} in '{tbl_name}'. "
            "Associated actors/recipients remain distinct related entities rather than being merged."
        ),
        canonical_attributes=row,
        linked_identifiers={pk_col: rec_id},
        related_entities=related,
        source_references=_dedup_refs(refs),
        ambiguity_details=[],
        candidate_matches=[],
        provenance={"snapshot": idx.snapshot_info, "sources_checked": idx.sources_loaded},
    )


def resolve_entity_records(
    name_or_id: str | None,
    *,
    store: DuckDBStore | None = None,
    logs_dir: str | Path | None = None,
    emails_dir: str | Path | None = None,
    slack_dir: str | Path | None = None,
    dataset_root: str | Path | None = None,
    include_log_candidates: bool = True,
    max_candidates: int = 25,
    index: StructuredDataIndex | None = None,
) -> EntityResolutionResult:
    """Resolve an identifier, email, handle, name, or IP deterministically without fuzzy auto-merging."""
    orig_query = "" if name_or_id is None else str(name_or_id)
    if name_or_id is None or not orig_query.strip():
        return EntityResolutionResult(
            original_query=orig_query,
            normalized_query=None,
            original_source_id=None,
            resolved_entity_id=None,
            entity_type=None,
            is_record_identifier=False,
            resolution_status="unresolved",
            resolution_tier="none",
            resolution_method="input_validation",
            classification="invalid_input",
            reason="Empty or missing entity identifier.",
            canonical_attributes={},
            linked_identifiers={},
            related_entities=[],
            source_references=[],
            ambiguity_details=["Input identifier was empty or whitespace-only."],
            candidate_matches=[],
            provenance={"snapshot": {}, "sources_checked": []},
        )

    trimmed = orig_query.strip()
    norm_key = _norm_str(trimmed)
    idx = index or build_structured_data_index(
        store=store,
        logs_dir=logs_dir,
        emails_dir=emails_dir,
        slack_dir=slack_dir,
        dataset_root=dataset_root,
        load_logs=include_log_candidates,
    )
    prov = {"snapshot": idx.snapshot_info, "sources_checked": idx.sources_loaded}

    # --- Tier 1: Exact Canonical Primary / Entity Identifiers ---
    # 1a. Employees (EMP-xxx)
    if norm_key in idx.employees_by_id:
        rows = idx.employees_by_id[norm_key]
        if len(rows) > 1:
            candidates = [
                EntityCandidate(
                    entity_id=str(r["emp_id"]),
                    entity_type="employee",
                    match_field="emp_id",
                    matched_value=str(r["emp_id"]),
                    tier="tier1_canonical_id",
                    confidence_label="ambiguous",
                    reason="Multiple employee rows share this emp_id.",
                    source_locator=f"[SQL: employees:{r['emp_id']}]",
                    attributes=r,
                ).to_dict()
                for r in rows
            ]
            return EntityResolutionResult(
                original_query=orig_query,
                normalized_query=norm_key,
                original_source_id=str(rows[0]["emp_id"]),
                resolved_entity_id=None,
                entity_type="employee",
                is_record_identifier=False,
                resolution_status="ambiguous",
                resolution_tier="tier1_canonical_id",
                resolution_method="exact_canonical_id",
                classification="ambiguous_multiple_matches",
                reason=f"Duplicate employee records found for '{rows[0]['emp_id']}'.",
                canonical_attributes={},
                linked_identifiers={},
                related_entities=[],
                source_references=[c["source_locator"] for c in candidates],
                ambiguity_details=["Duplicate primary key rows in employees table."],
                candidate_matches=candidates,
                provenance=prov,
            )
        row = rows[0]
        emp_id = str(row["emp_id"])
        related, linked, warnings, refs = _build_employee_related(emp_id, row, idx)
        return EntityResolutionResult(
            original_query=orig_query,
            normalized_query=norm_key,
            original_source_id=emp_id,
            resolved_entity_id=emp_id,
            entity_type="employee",
            is_record_identifier=False,
            resolution_status="resolved",
            resolution_tier="tier1_canonical_id",
            resolution_method="exact_canonical_id",
            classification="exact_canonical_match",
            reason=f"Exact canonical match on employees.emp_id = '{emp_id}'.",
            canonical_attributes=row,
            linked_identifiers=linked,
            related_entities=related,
            source_references=refs,
            ambiguity_details=warnings,
            candidate_matches=[],
            provenance=prov,
        )

    # 1b. Creators (CR-xxx)
    if norm_key in idx.creators_by_id:
        rows = idx.creators_by_id[norm_key]
        if len(rows) > 1:
            candidates = [
                EntityCandidate(
                    entity_id=str(r["creator_id"]),
                    entity_type="creator",
                    match_field="creator_id",
                    matched_value=str(r["creator_id"]),
                    tier="tier1_canonical_id",
                    confidence_label="ambiguous",
                    reason="Multiple creator rows share this creator_id.",
                    source_locator=f"[SQL: creators:{r['creator_id']}]",
                    attributes=r,
                ).to_dict()
                for r in rows
            ]
            return EntityResolutionResult(
                original_query=orig_query,
                normalized_query=norm_key,
                original_source_id=str(rows[0]["creator_id"]),
                resolved_entity_id=None,
                entity_type="creator",
                is_record_identifier=False,
                resolution_status="ambiguous",
                resolution_tier="tier1_canonical_id",
                resolution_method="exact_canonical_id",
                classification="ambiguous_multiple_matches",
                reason=f"Multiple creator rows found for '{rows[0]['creator_id']}'.",
                canonical_attributes={},
                linked_identifiers={},
                related_entities=[],
                source_references=[c["source_locator"] for c in candidates],
                ambiguity_details=["Duplicate creator_id rows."],
                candidate_matches=candidates,
                provenance=prov,
            )
        row = rows[0]
        cid = str(row["creator_id"])
        related, linked, refs = _build_creator_related(cid, row, idx)
        return EntityResolutionResult(
            original_query=orig_query,
            normalized_query=norm_key,
            original_source_id=cid,
            resolved_entity_id=cid,
            entity_type="creator",
            is_record_identifier=False,
            resolution_status="resolved",
            resolution_tier="tier1_canonical_id",
            resolution_method="exact_canonical_id",
            classification="exact_canonical_match",
            reason=f"Exact canonical match on creators.creator_id = '{cid}'.",
            canonical_attributes=row,
            linked_identifiers=linked,
            related_entities=related,
            source_references=refs,
            ambiguity_details=[],
            candidate_matches=[],
            provenance=prov,
        )

    # 1c. Agencies (AG-xxx)
    if norm_key in idx.agencies_by_id:
        rows = idx.agencies_by_id[norm_key]
        if len(rows) > 1:
            candidates = [
                EntityCandidate(
                    entity_id=str(r["agency_id"]),
                    entity_type="agency",
                    match_field="agency_id",
                    matched_value=str(r["agency_id"]),
                    tier="tier1_canonical_id",
                    confidence_label="ambiguous",
                    reason="Multiple agency rows share this agency_id.",
                    source_locator=f"[SQL: agencies:{r['agency_id']}]",
                    attributes=r,
                ).to_dict()
                for r in rows
            ]
            return EntityResolutionResult(
                original_query=orig_query,
                normalized_query=norm_key,
                original_source_id=str(rows[0]["agency_id"]),
                resolved_entity_id=None,
                entity_type="agency",
                is_record_identifier=False,
                resolution_status="ambiguous",
                resolution_tier="tier1_canonical_id",
                resolution_method="exact_canonical_id",
                classification="ambiguous_multiple_matches",
                reason="Duplicate agency rows found.",
                canonical_attributes={},
                linked_identifiers={},
                related_entities=[],
                source_references=[c["source_locator"] for c in candidates],
                ambiguity_details=["Duplicate agency_id rows."],
                candidate_matches=candidates,
                provenance=prov,
            )
        row = rows[0]
        aid = str(row["agency_id"])
        represented_creators = [
            RelatedEntityLink(
                entity_id=str(c["creator_id"]),
                entity_type="creator",
                relationship_type="represents_creator",
                verification_kind="declared_fk",
                source_locator=f"[SQL: creators:{c['creator_id']}]",
                display_label=c.get("handle"),
            ).to_dict()
            for c in idx.tables.get("creators", [])
            if _norm_str(c.get("agency_id")) == norm_key
        ]
        refs = [f"[SQL: agencies:{aid}]"] + [r["source_locator"] for r in represented_creators]
        return EntityResolutionResult(
            original_query=orig_query,
            normalized_query=norm_key,
            original_source_id=aid,
            resolved_entity_id=aid,
            entity_type="agency",
            is_record_identifier=False,
            resolution_status="resolved",
            resolution_tier="tier1_canonical_id",
            resolution_method="exact_canonical_id",
            classification="exact_canonical_match",
            reason=f"Exact canonical match on agencies.agency_id = '{aid}'.",
            canonical_attributes=row,
            linked_identifiers={"contact_email": row.get("contact_email")} if row.get("contact_email") else {},
            related_entities=represented_creators,
            source_references=_dedup_refs(refs),
            ambiguity_details=[],
            candidate_matches=[],
            provenance=prov,
        )

    # 1d. Slack User IDs (U-xxx -> verified employee mapping check)
    if norm_key in idx.slack_users_by_uid:
        su_list = idx.slack_users_by_uid[norm_key]
        if len(su_list) > 1:
            candidates = [
                EntityCandidate(
                    entity_id=s.user_id,
                    entity_type="slack_user",
                    match_field="user_id",
                    matched_value=s.user_id,
                    tier="tier1_canonical_id",
                    confidence_label="ambiguous",
                    reason="Duplicate Slack user entries share user_id.",
                    source_locator=f"slack/users.json:{s.user_id}",
                    attributes=s.__dict__,
                ).to_dict()
                for s in su_list
            ]
            return EntityResolutionResult(
                original_query=orig_query,
                normalized_query=norm_key,
                original_source_id=su_list[0].user_id,
                resolved_entity_id=None,
                entity_type="slack_user",
                is_record_identifier=False,
                resolution_status="ambiguous",
                resolution_tier="tier1_canonical_id",
                resolution_method="slack_user_id_lookup",
                classification="ambiguous_multiple_matches",
                reason=f"Duplicate Slack user entries found for '{su_list[0].user_id}'.",
                canonical_attributes={},
                linked_identifiers={},
                related_entities=[],
                source_references=[],
                ambiguity_details=["Duplicate user_id entries in slack/users.json."],
                candidate_matches=candidates,
                provenance=prov,
            )
        return _resolve_slack_user(su_list[0], idx, orig_query, norm_key)

    # 1e. Viewer IDs (VWR-xxx)
    if norm_key in idx.viewers_seen:
        vid_upper = norm_key.upper()
        refs = _dedup_refs(idx.viewers_seen[norm_key])[:max_candidates]
        return EntityResolutionResult(
            original_query=orig_query,
            normalized_query=norm_key,
            original_source_id=vid_upper,
            resolved_entity_id=vid_upper,
            entity_type="viewer",
            is_record_identifier=False,
            resolution_status="resolved",
            resolution_tier="tier1_canonical_id",
            resolution_method="viewer_identifier_lookup",
            classification="exact_canonical_match",
            reason=f"Resolved viewer identifier '{vid_upper}' across transactions/gifting records.",
            canonical_attributes={"viewer_id": vid_upper, "occurrence_count": len(idx.viewers_seen[norm_key])},
            linked_identifiers={"viewer_id": vid_upper},
            related_entities=[],
            source_references=refs,
            ambiguity_details=[],
            candidate_matches=[],
            provenance=prov,
        )

    # 1f. Distinct Record / Event Identifiers (TXN, PAY, STR, OVR, INC, PRJ, PERM)
    for tbl_name, pk_col, entity_type, _ in _RECORD_TABLE_CONFIG:
        type_map = idx.records_by_type_id.get(entity_type, {})
        if norm_key in type_map:
            return _resolve_record_id(entity_type, tbl_name, pk_col, type_map[norm_key], idx, orig_query, norm_key)

    # --- Tier 2: Verified Unique Identifiers (email, handle) ---
    if "@" in trimmed:
        em_key = _norm_email(trimmed)
        matches = idx.by_email.get(em_key, [])
        if matches:
            # Group SQL entities separately from slack_user directory aliases
            sql_matches = [m for m in matches if m[0] in {"employee", "agency"}]
            slack_matches = [m for m in matches if m[0] == "slack_user"]

            # Multiple distinct SQL rows sharing an email -> ambiguous (no arbitrary first-match)
            if len(sql_matches) > 1:
                candidates = [
                    EntityCandidate(
                        entity_id=eid,
                        entity_type=etype,
                        match_field="email",
                        matched_value=em_key,
                        tier="tier2_verified_unique",
                        confidence_label="ambiguous",
                        reason="Multiple directory records share this email address.",
                        source_locator=loc,
                        attributes=row,
                    ).to_dict()
                    for etype, eid, loc, row in sql_matches[:max_candidates]
                ]
                return EntityResolutionResult(
                    original_query=orig_query,
                    normalized_query=em_key,
                    original_source_id=em_key,
                    resolved_entity_id=None,
                    entity_type=None,
                    is_record_identifier=False,
                    resolution_status="ambiguous",
                    resolution_tier="tier2_verified_unique",
                    resolution_method="normalized_email_lookup",
                    classification="ambiguous_multiple_matches",
                    reason=f"Email '{em_key}' matches {len(sql_matches)} distinct SQLite records; refusing automatic merge.",
                    canonical_attributes={},
                    linked_identifiers={"email": em_key},
                    related_entities=[],
                    source_references=_dedup_refs(c["source_locator"] for c in candidates),
                    ambiguity_details=[f"Duplicate email match count={len(sql_matches)}"],
                    candidate_matches=candidates,
                    provenance=prov,
                )

            if len(sql_matches) == 1:
                etype, eid, loc, row = sql_matches[0]
                if etype == "employee":
                    # Check if any Slack user with this email claims a DIFFERENT emp_id
                    for _, _, _, su_wrap in slack_matches:
                        su = SlackUser(**su_wrap["slack_user"])
                        if su.emp_id and _norm_str(su.emp_id) != _norm_str(eid):
                            return EntityResolutionResult(
                                original_query=orig_query,
                                normalized_query=em_key,
                                original_source_id=em_key,
                                resolved_entity_id=None,
                                entity_type=None,
                                is_record_identifier=False,
                                resolution_status="conflict",
                                resolution_tier="tier2_verified_unique",
                                resolution_method="normalized_email_cross_check",
                                classification="conflicting_source_mappings",
                                reason=f"Email '{em_key}' maps to '{eid}' in SQLite but '{su.emp_id}' in Slack user '{su.user_id}'.",
                                canonical_attributes={},
                                linked_identifiers={"email": em_key},
                                related_entities=[],
                                source_references=[loc],
                                ambiguity_details=[f"emp_id conflict: SQL={eid} vs Slack={su.emp_id}"],
                                candidate_matches=[
                                    EntityCandidate(eid, "employee", "email", em_key, "tier2_verified_unique", "conflict", "SQLite employees record", loc, row).to_dict(),
                                    EntityCandidate(su.user_id, "slack_user", "email", em_key, "tier2_verified_unique", "conflict", f"Slack user claims {su.emp_id}", f"slack/users.json:{su.user_id}", su.__dict__).to_dict(),
                                ],
                                provenance=prov,
                            )
                    related, linked, warnings, refs = _build_employee_related(eid, row, idx)
                    return EntityResolutionResult(
                        original_query=orig_query,
                        normalized_query=em_key,
                        original_source_id=em_key,
                        resolved_entity_id=eid,
                        entity_type="employee",
                        is_record_identifier=False,
                        resolution_status="resolved",
                        resolution_tier="tier2_verified_unique",
                        resolution_method="normalized_email_lookup",
                        classification="verified_unique_mapping",
                        reason=f"Unique normalized email '{em_key}' resolved to employee '{eid}'.",
                        canonical_attributes=row,
                        linked_identifiers=linked,
                        related_entities=related,
                        source_references=refs,
                        ambiguity_details=warnings,
                        candidate_matches=[],
                        provenance=prov,
                    )
                if etype == "agency":
                    return EntityResolutionResult(
                        original_query=orig_query,
                        normalized_query=em_key,
                        original_source_id=em_key,
                        resolved_entity_id=eid,
                        entity_type="agency",
                        is_record_identifier=False,
                        resolution_status="resolved",
                        resolution_tier="tier2_verified_unique",
                        resolution_method="normalized_email_lookup",
                        classification="verified_unique_mapping",
                        reason=f"Unique contact_email '{em_key}' resolved to agency '{eid}'.",
                        canonical_attributes=row,
                        linked_identifiers={"contact_email": row.get("contact_email")},
                        related_entities=[],
                        source_references=[loc],
                        ambiguity_details=[],
                        candidate_matches=[],
                        provenance=prov,
                    )

            # Only Slack user matches exist for this email
            if len(slack_matches) == 1:
                su = SlackUser(**slack_matches[0][3]["slack_user"])
                return _resolve_slack_user(su, idx, orig_query, em_key)
            if len(slack_matches) > 1:
                candidates = [
                    EntityCandidate(
                        entity_id=m[1],
                        entity_type="slack_user",
                        match_field="email",
                        matched_value=em_key,
                        tier="tier2_verified_unique",
                        confidence_label="ambiguous",
                        reason="Multiple Slack users share this email.",
                        source_locator=f"slack/users.json:{m[1]}",
                        attributes=m[3]["slack_user"],
                    ).to_dict()
                    for m in slack_matches[:max_candidates]
                ]
                return EntityResolutionResult(
                    original_query=orig_query,
                    normalized_query=em_key,
                    original_source_id=em_key,
                    resolved_entity_id=None,
                    entity_type=None,
                    is_record_identifier=False,
                    resolution_status="ambiguous",
                    resolution_tier="tier2_verified_unique",
                    resolution_method="normalized_email_lookup",
                    classification="ambiguous_multiple_matches",
                    reason=f"Multiple Slack directory entries share email '{em_key}'.",
                    canonical_attributes={},
                    linked_identifiers={"email": em_key},
                    related_entities=[],
                    source_references=[],
                    ambiguity_details=[f"Duplicate Slack email matches={len(slack_matches)}"],
                    candidate_matches=candidates,
                    provenance=prov,
                )

    # Creator handle lookup (Tier 2 unique identifier)
    handle_key = _norm_handle(trimmed)
    if handle_key in idx.by_handle:
        h_rows = idx.by_handle[handle_key]
        if len(h_rows) > 1:
            candidates = [
                EntityCandidate(
                    entity_id=str(r["creator_id"]),
                    entity_type="creator",
                    match_field="handle",
                    matched_value=str(r.get("handle")),
                    tier="tier2_verified_unique",
                    confidence_label="ambiguous",
                    reason="Multiple creators share the normalized handle.",
                    source_locator=f"[SQL: creators:{r['creator_id']}]",
                    attributes=r,
                ).to_dict()
                for r in h_rows[:max_candidates]
            ]
            return EntityResolutionResult(
                original_query=orig_query,
                normalized_query=handle_key,
                original_source_id=handle_key,
                resolved_entity_id=None,
                entity_type="creator",
                is_record_identifier=False,
                resolution_status="ambiguous",
                resolution_tier="tier2_verified_unique",
                resolution_method="normalized_handle_lookup",
                classification="ambiguous_multiple_matches",
                reason=f"Creator handle '{handle_key}' matches {len(h_rows)} distinct records; refusing arbitrary selection.",
                canonical_attributes={},
                linked_identifiers={"handle": handle_key},
                related_entities=[],
                source_references=_dedup_refs(c["source_locator"] for c in candidates),
                ambiguity_details=[f"Duplicate creator handles count={len(h_rows)}"],
                candidate_matches=candidates,
                provenance=prov,
            )
        row = h_rows[0]
        cid = str(row["creator_id"])
        related, linked, refs = _build_creator_related(cid, row, idx)
        return EntityResolutionResult(
            original_query=orig_query,
            normalized_query=handle_key,
            original_source_id=str(row.get("handle")),
            resolved_entity_id=cid,
            entity_type="creator",
            is_record_identifier=False,
            resolution_status="resolved",
            resolution_tier="tier2_verified_unique",
            resolution_method="normalized_handle_lookup",
            classification="verified_unique_mapping",
            reason=f"Unique creator handle '{row.get('handle')}' resolved to '{cid}'.",
            canonical_attributes=row,
            linked_identifiers=linked,
            related_entities=related,
            source_references=refs,
            ambiguity_details=[],
            candidate_matches=[],
            provenance=prov,
        )

    # --- Tier 3: Weak / Contextual Candidates (IPs and Names — NEVER auto-merged) ---
    if _IPV4_RE.fullmatch(trimmed):
        ip_hits = idx.by_ip.get(trimmed, [])
        if ip_hits:
            # Separate employee workstation_ip candidates from raw log occurrences
            seen_cand: set[tuple[str, str, str]] = set()
            candidates: list[dict[str, Any]] = []
            refs: list[str] = []
            for etype, eid, field_name, loc, attrs in ip_hits:
                key = (etype, eid, loc)
                if key in seen_cand:
                    continue
                seen_cand.add(key)
                if len(candidates) < max_candidates:
                    candidates.append(
                        EntityCandidate(
                            entity_id=eid,
                            entity_type=etype,
                            match_field=field_name,
                            matched_value=trimmed,
                            tier="tier3_candidate",
                            confidence_label="candidate",
                            reason=(
                                "Contextual IP match; shared NAT, VPN, or reassigned workstations prevent automatic identity merging without time-windowed auth corroboration."
                            ),
                            source_locator=loc,
                            attributes=attrs if etype == "employee" else {},
                        ).to_dict()
                    )
                    refs.append(loc)
            return EntityResolutionResult(
                original_query=orig_query,
                normalized_query=trimmed,
                original_source_id=trimmed,
                resolved_entity_id=None,
                entity_type=None,
                is_record_identifier=False,
                resolution_status="candidate",
                resolution_tier="tier3_candidate",
                resolution_method="ip_candidate_lookup",
                classification="weak_candidate_only",
                reason=(
                    f"IP address '{trimmed}' matched {len(ip_hits)} record(s) across directory/logs; "
                    "returned strictly as unmerged Tier 3 candidate(s) requiring auth/timestamp corroboration."
                ),
                canonical_attributes={},
                linked_identifiers={"ip": trimmed},
                related_entities=[],
                source_references=_dedup_refs(refs),
                ambiguity_details=[
                    "IP address is a Tier 3 contextual signal and cannot auto-resolve identity."
                ],
                candidate_matches=candidates,
                provenance=prov,
            )

    # Tier 3b: Exact or partial display/person/agency name lookup (NEVER auto-resolved)
    exact_name_hits = idx.by_name.get(norm_key, [])
    name_candidates: list[dict[str, Any]] = []
    seen_name_ids: set[tuple[str, str]] = set()

    for etype, eid, loc, row in exact_name_hits:
        pair = (etype, eid)
        if pair in seen_name_ids:
            continue
        seen_name_ids.add(pair)
        name_candidates.append(
            EntityCandidate(
                entity_id=eid,
                entity_type=etype,
                match_field="name",
                matched_value=str(row.get("name") or trimmed),
                tier="tier3_candidate",
                confidence_label="candidate",
                reason="Exact normalized name/display-name match (Tier 3 weak identifier; verify via canonical ID or email).",
                source_locator=loc,
                attributes=row,
            ).to_dict()
        )

    if not name_candidates and len(norm_key) >= 3:
        # Conservative substring candidate search across employee/agency/creator handle/Slack names
        for row in idx.tables.get("employees", []):
            ename = str(row.get("name") or "")
            if norm_key in ename.lower():
                eid = str(row["emp_id"])
                if ("employee", eid) not in seen_name_ids:
                    seen_name_ids.add(("employee", eid))
                    name_candidates.append(
                        EntityCandidate(
                            entity_id=eid,
                            entity_type="employee",
                            match_field="name_substring",
                            matched_value=ename,
                            tier="tier3_candidate",
                            confidence_label="candidate",
                            reason="Partial name match on employees.name; never auto-merged.",
                            source_locator=f"[SQL: employees:{eid}]",
                            attributes=row,
                        ).to_dict()
                    )
        for row in idx.tables.get("agencies", []):
            aname = str(row.get("name") or "")
            if norm_key in aname.lower():
                aid = str(row["agency_id"])
                if ("agency", aid) not in seen_name_ids:
                    seen_name_ids.add(("agency", aid))
                    name_candidates.append(
                        EntityCandidate(
                            entity_id=aid,
                            entity_type="agency",
                            match_field="name_substring",
                            matched_value=aname,
                            tier="tier3_candidate",
                            confidence_label="candidate",
                            reason="Partial name match on agencies.name; never auto-merged.",
                            source_locator=f"[SQL: agencies:{aid}]",
                            attributes=row,
                        ).to_dict()
                    )
        for row in idx.tables.get("creators", []):
            handle = str(row.get("handle") or "")
            if norm_key in handle.lower():
                cid = str(row["creator_id"])
                if ("creator", cid) not in seen_name_ids:
                    seen_name_ids.add(("creator", cid))
                    name_candidates.append(
                        EntityCandidate(
                            entity_id=cid,
                            entity_type="creator",
                            match_field="handle_substring",
                            matched_value=handle,
                            tier="tier3_candidate",
                            confidence_label="candidate",
                            reason="Partial creator handle match; never auto-merged.",
                            source_locator=f"[SQL: creators:{cid}]",
                            attributes=row,
                        ).to_dict()
                    )

    if name_candidates:
        # Resolve verified slack_user->employee links across all matches before truncating by max_candidates
        canonical_identities: set[tuple[str, str]] = set()
        for cand in name_candidates:
            ctype, cid = cand["entity_type"], cand["entity_id"]
            if ctype == "slack_user":
                su_emp = _norm_str(cand.get("attributes", {}).get("emp_id"))
                if su_emp and su_emp in idx.employees_by_id:
                    canonical_identities.add(("employee", su_emp.upper()))
                else:
                    canonical_identities.add((ctype, cid))
            else:
                canonical_identities.add((ctype, cid))
        bounded = name_candidates[: max(1, int(max_candidates))]
        status = "ambiguous" if len(canonical_identities) > 1 else "candidate"
        cls_label = "ambiguous_multiple_matches" if status == "ambiguous" else "weak_candidate_only"
        return EntityResolutionResult(
            original_query=orig_query,
            normalized_query=norm_key,
            original_source_id=None,
            resolved_entity_id=None,
            entity_type=None,
            is_record_identifier=False,
            resolution_status=status,
            resolution_tier="tier3_candidate",
            resolution_method="name_candidate_lookup",
            classification=cls_label,
            reason=(
                f"Matched {len(bounded)} Tier 3 name/display-name candidate(s) for '{trimmed}'; "
                "refusing automatic entity merge without canonical ID or verified unique email."
            ),
            canonical_attributes={},
            linked_identifiers={},
            related_entities=[],
            source_references=_dedup_refs(c["source_locator"] for c in bounded if c["source_locator"].startswith("[")),
            ambiguity_details=[
                "Display/person names are weak identifiers and may collide; confirm via EMP-xxx / email / CR-xxx."
            ],
            candidate_matches=bounded,
            provenance=prov,
        )

    return EntityResolutionResult(
        original_query=orig_query,
        normalized_query=norm_key,
        original_source_id=None,
        resolved_entity_id=None,
        entity_type=None,
        is_record_identifier=False,
        resolution_status="unresolved",
        resolution_tier="none",
        resolution_method="exhaustive_deterministic_lookup",
        classification="not_found",
        reason=f"No canonical identifier, unique email/handle, or candidate match found for '{trimmed}'.",
        canonical_attributes={},
        linked_identifiers={},
        related_entities=[],
        source_references=[],
        ambiguity_details=[],
        candidate_matches=[],
        provenance=prov,
    )
