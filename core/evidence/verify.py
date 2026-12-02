"""Structured source-locator verification across SQL/DuckDB, logs, emails, and Slack (Division 5)."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Sequence

from core.structured.comms_loader import load_emails, load_slack
from core.structured.duckdb_store import DuckDBStore
from core.structured.logs import iter_log_records
from core.structured.schema import serialize_record

_SQL_LOC_RE = re.compile(r"^\[SQL:\s*([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.+?)\s*\]$")
_LOG_LOC_RE = re.compile(r"^\[LOG:\s*([^:\r\n\]]+?)\s*:\s*(-?\d+)\s*\]$")
_LOG_PREFIX_RE = re.compile(r"^\[LOG:", re.IGNORECASE)
_SQL_PREFIX_RE = re.compile(r"^\[SQL:", re.IGNORECASE)
_EMAIL_LOC_RE = re.compile(r"^\[EMAIL:\s*([^\r\n\]]+?)\s*\]$")
_SLACK_LOC_RE = re.compile(r"^\[SLACK:\s*([^\r\n\]]+?)\s*\]$")
_DOC_LOC_RE = re.compile(r"^\[DOC:", re.IGNORECASE)
_LOCATOR_EXTRACT_RE = re.compile(r"\[(?:SQL|LOG|EMAIL|SLACK|DOC):\s*[^\]\r\n]+\]")

VALID_VERIFICATION_STATUSES = frozenset(
    {
        "verified",
        "not_found",
        "malformed",
        "unsupported",
        "ambiguous",
        "source_unavailable",
        "verification_error",
    }
)


@dataclass(frozen=True)
class LocatorVerificationResult:
    """Explicit result of verifying one structured citation locator against original source data."""

    locator: str
    source_type: str | None  # "sql" | "log" | "email" | "slack" | "document" | None
    verification_status: str
    verified: bool
    canonical_locator: str | None
    reason: str
    record: dict[str, Any] | None
    provenance: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _quote_ident(name: str) -> str:
    return f'"{name.replace(chr(34), chr(34) * 2)}"'


def _verify_sql_locator(
    raw_locator: str,
    table_name: str,
    pk_token: str,
    *,
    store: DuckDBStore | None,
) -> LocatorVerificationResult:
    if store is None:
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="sql",
            verification_status="source_unavailable",
            verified=False,
            canonical_locator=None,
            reason="DuckDBStore instance was not provided for SQL locator verification.",
            record=None,
        )
    try:
        if not store.db_path.exists():
            return LocatorVerificationResult(
                locator=raw_locator,
                source_type="sql",
                verification_status="source_unavailable",
                verified=False,
                canonical_locator=None,
                reason="DuckDB analytical store file does not exist.",
                record=None,
            )
        allowed_tables = {t.lower(): t for t in store.list_tables()}
    except Exception as exc:
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="sql",
            verification_status="verification_error",
            verified=False,
            canonical_locator=None,
            reason=f"Failed to inspect DuckDB store ({type(exc).__name__}).",
            record=None,
        )

    actual_table = allowed_tables.get(table_name.lower())
    if actual_table is None:
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="sql",
            verification_status="not_found",
            verified=False,
            canonical_locator=None,
            reason=f"Table '{table_name}' does not exist in approved analytical store tables.",
            record=None,
        )

    try:
        meta_rows = {r["table_name"]: r for r in store.get_import_metadata()}
    except Exception:
        meta_rows = {}
    meta = meta_rows.get(actual_table, {})
    pk_cols_raw = str(meta.get("primary_key_cols") or "").strip()
    pk_cols = [c.strip() for c in pk_cols_raw.split(",") if c.strip()]

    snap = {
        "source_db_path": meta.get("source_db_path"),
        "source_db_sha256": meta.get("source_db_sha256"),
        "imported_at_utc": meta.get("imported_at_utc"),
    }

    try:
        with store.connect(read_only=True) as conn:
            if not pk_cols:
                desc_rows = conn.execute(f"DESCRIBE {_quote_ident(actual_table)}").fetchall()
                pk_cols = [str(r[0]) for r in desc_rows if str(r[3]) == "PRI"]
            if not pk_cols:
                return LocatorVerificationResult(
                    locator=raw_locator,
                    source_type="sql",
                    verification_status="unsupported",
                    verified=False,
                    canonical_locator=None,
                    reason=f"Table '{actual_table}' has no primary key; single-row locator is unsupported.",
                    record=None,
                    provenance={"snapshot": snap},
                )

            if len(pk_cols) > 1:
                parts = [p.strip() for p in pk_token.split("|")]
                if len(parts) != len(pk_cols) or any(not p for p in parts):
                    return LocatorVerificationResult(
                        locator=raw_locator,
                        source_type="sql",
                        verification_status="unsupported",
                        verified=False,
                        canonical_locator=None,
                        reason=(
                            f"Table '{actual_table}' has composite primary key ({', '.join(pk_cols)}); "
                            f"locator key '{pk_token}' must provide {len(pk_cols)} '|'-delimited values."
                        ),
                        record=None,
                        provenance={"snapshot": snap, "primary_key_cols": pk_cols},
                    )
                pk_values = parts
            else:
                pk_values = [pk_token]

            where_clause = " AND ".join(f"{_quote_ident(c)} = ?" for c in pk_cols)
            cur = conn.execute(
                f"SELECT * FROM {_quote_ident(actual_table)} WHERE {where_clause}",
                pk_values,
            )
            cols = [d[0] for d in cur.description] if cur.description else []
            rows = cur.fetchall()
    except Exception as exc:
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="sql",
            verification_status="verification_error",
            verified=False,
            canonical_locator=None,
            reason=f"SQL verification failed ({type(exc).__name__}).",
            record=None,
            provenance={"snapshot": snap},
        )

    if len(rows) == 0:
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="sql",
            verification_status="not_found",
            verified=False,
            canonical_locator=None,
            reason=f"No row found in '{actual_table}' for primary key '{pk_token}'.",
            record=None,
            provenance={"snapshot": snap, "table": actual_table},
        )
    if len(rows) > 1:
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="sql",
            verification_status="ambiguous",
            verified=False,
            canonical_locator=None,
            reason=f"Expected 1 row in '{actual_table}' for key '{pk_token}', found {len(rows)}.",
            record=None,
            provenance={"snapshot": snap, "table": actual_table, "match_count": len(rows)},
        )

    record_dict = serialize_record(dict(zip(cols, rows[0])))
    canon = f"[SQL: {actual_table}:{'|'.join(str(record_dict.get(c, '')) for c in pk_cols)}]"
    return LocatorVerificationResult(
        locator=raw_locator,
        source_type="sql",
        verification_status="verified",
        verified=True,
        canonical_locator=canon,
        reason=f"Verified row in '{actual_table}' matching primary key '{pk_token}'.",
        record=record_dict,
        provenance={"snapshot": snap, "table": actual_table, "primary_key_cols": pk_cols},
    )


def _verify_log_locator(
    raw_locator: str,
    filename: str,
    line_num: int,
    *,
    logs_dir: str | Path | None,
    dataset_root: str | Path | None = None,
) -> LocatorVerificationResult:
    if line_num < 1:
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="log",
            verification_status="malformed",
            verified=False,
            canonical_locator=None,
            reason=f"Log physical line number must be >= 1, got {line_num}.",
            record=None,
        )

    if (
        not filename
        or "\x00" in filename
        or "/" in filename
        or "\\" in filename
        or ".." in filename
        or ":" in filename
        or Path(filename).name != filename
    ):
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="log",
            verification_status="malformed",
            verified=False,
            canonical_locator=None,
            reason="Invalid or unsafe log filename in locator (path traversal blocked).",
            record=None,
            provenance={"security_code": "PATH_TRAVERSAL_BLOCKED"},
        )

    if logs_dir is None:
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="log",
            verification_status="source_unavailable",
            verified=False,
            canonical_locator=None,
            reason="logs_dir was not provided for log locator verification.",
            record=None,
        )

    base_dir = Path(logs_dir)
    if not base_dir.is_dir():
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="log",
            verification_status="source_unavailable",
            verified=False,
            canonical_locator=None,
            reason="Configured logs_dir does not exist.",
            record=None,
        )

    resolved_base = base_dir.resolve()
    target = (resolved_base / filename).resolve()
    if not target.is_relative_to(resolved_base):
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="log",
            verification_status="malformed",
            verified=False,
            canonical_locator=None,
            reason="Resolved log file escapes permitted logs directory.",
            record=None,
            provenance={"security_code": "PATH_TRAVERSAL_BLOCKED"},
        )

    if not target.is_file():
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="log",
            verification_status="not_found",
            verified=False,
            canonical_locator=None,
            reason=f"Log file '{filename}' does not exist inside permitted logs directory.",
            record=None,
        )

    # Check CSV header explicitly: line 1 is header, not an event record
    if target.suffix.lower() == ".csv" and line_num == 1:
        with target.open("r", encoding="utf-8", errors="replace") as fh:
            header_line = fh.readline().rstrip("\r\n")
        if not header_line:
            return LocatorVerificationResult(
                locator=raw_locator,
                source_type="log",
                verification_status="not_found",
                verified=False,
                canonical_locator=None,
                reason=f"CSV file '{filename}' is empty.",
                record=None,
            )
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="log",
            verification_status="not_found",
            verified=False,
            canonical_locator=None,
            reason=(
                f"Line 1 in '{filename}' is the CSV header row, not a data event record; "
                "first data record begins at physical line 2 (data_row_index=0)."
            ),
            record=None,
            provenance={"is_csv_header": True, "header_preview": header_line[:240], "physical_line": 1},
        )

    matches = []
    try:
        for rec in iter_log_records(target, dataset_root=dataset_root):
            if rec.physical_line_start <= line_num <= rec.physical_line_end:
                matches.append(rec)
    except Exception as exc:
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="log",
            verification_status="verification_error",
            verified=False,
            canonical_locator=None,
            reason=f"Failed reading log file '{filename}' ({type(exc).__name__}).",
            record=None,
        )

    if not matches:
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="log",
            verification_status="not_found",
            verified=False,
            canonical_locator=None,
            reason=f"No log record covers physical line {line_num} in '{filename}'.",
            record=None,
        )
    if len(matches) > 1:
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="log",
            verification_status="ambiguous",
            verified=False,
            canonical_locator=None,
            reason=f"Multiple log records matched physical line {line_num} in '{filename}'.",
            record=None,
        )

    rec = matches[0]
    rec_dict = serialize_record(rec.to_dict())
    return LocatorVerificationResult(
        locator=raw_locator,
        source_type="log",
        verification_status="verified",
        verified=True,
        canonical_locator=rec.physical_line_locator,
        reason=(
            f"Verified '{filename}' physical line(s) {rec.physical_line_start}..{rec.physical_line_end} "
            f"(kind={rec.record_kind}, parse_status={rec.parse_status})."
        ),
        record=rec_dict,
        provenance={
            "source_file": rec.source_file,
            "source_path": rec.source_path,
            "physical_line_start": rec.physical_line_start,
            "physical_line_end": rec.physical_line_end,
            "data_row_index": rec.data_row_index,
        },
    )


def _verify_email_locator(
    raw_locator: str,
    email_id: str,
    *,
    emails_dir: str | Path | None,
    dataset_root: str | Path | None = None,
) -> LocatorVerificationResult:
    if emails_dir is None:
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="email",
            verification_status="source_unavailable",
            verified=False,
            canonical_locator=None,
            reason="emails_dir was not provided for email locator verification.",
            record=None,
        )
    edir = Path(emails_dir)
    if not (edir / "emails.json").is_file():
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="email",
            verification_status="source_unavailable",
            verified=False,
            canonical_locator=None,
            reason="emails.json was not found under emails_dir.",
            record=None,
        )
    try:
        payload = load_emails(edir, dataset_root=dataset_root)
    except Exception as exc:
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="email",
            verification_status="verification_error",
            verified=False,
            canonical_locator=None,
            reason=f"Failed to load emails ({type(exc).__name__}).",
            record=None,
        )

    matches = [em for em in payload["emails"] if em.email_id == email_id]
    if not matches:
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="email",
            verification_status="not_found",
            verified=False,
            canonical_locator=None,
            reason=f"Email '{email_id}' not found in emails.json.",
            record=None,
        )
    if len(matches) > 1:
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="email",
            verification_status="ambiguous",
            verified=False,
            canonical_locator=None,
            reason=f"Duplicate email entries found for '{email_id}'.",
            record=None,
        )

    em = matches[0]
    rec_dict = serialize_record(em.to_dict())
    return LocatorVerificationResult(
        locator=raw_locator,
        source_type="email",
        verification_status="verified",
        verified=True,
        canonical_locator=em.citation_locator,
        reason=f"Verified email '{em.email_id}' (thread_id={em.thread_id}, attachments={len(em.attachments)}).",
        record=rec_dict,
        provenance={
            "source_file": em.source_file,
            "record_index": em.record_index,
            "thread_id": em.thread_id,
            "attachment_refs": [a.__dict__ for a in em.attachments],
        },
    )


def _verify_slack_locator(
    raw_locator: str,
    message_id: str,
    *,
    slack_dir: str | Path | None,
    dataset_root: str | Path | None = None,
) -> LocatorVerificationResult:
    if slack_dir is None:
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="slack",
            verification_status="source_unavailable",
            verified=False,
            canonical_locator=None,
            reason="slack_dir was not provided for Slack locator verification.",
            record=None,
        )
    sdir = Path(slack_dir)
    if not (sdir / "messages.json").is_file():
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="slack",
            verification_status="source_unavailable",
            verified=False,
            canonical_locator=None,
            reason="messages.json was not found under slack_dir.",
            record=None,
        )
    try:
        payload = load_slack(sdir, dataset_root=dataset_root)
    except Exception as exc:
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="slack",
            verification_status="verification_error",
            verified=False,
            canonical_locator=None,
            reason=f"Failed to load Slack data ({type(exc).__name__}).",
            record=None,
        )

    matches = [msg for msg in payload["messages"] if msg.message_id == message_id]
    if not matches:
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="slack",
            verification_status="not_found",
            verified=False,
            canonical_locator=None,
            reason=f"Slack message '{message_id}' not found in messages.json.",
            record=None,
        )
    if len(matches) > 1:
        return LocatorVerificationResult(
            locator=raw_locator,
            source_type="slack",
            verification_status="ambiguous",
            verified=False,
            canonical_locator=None,
            reason=f"Duplicate Slack messages share message_id '{message_id}'.",
            record=None,
        )

    msg = matches[0]
    rec_dict = serialize_record(msg.to_dict())
    return LocatorVerificationResult(
        locator=raw_locator,
        source_type="slack",
        verification_status="verified",
        verified=True,
        canonical_locator=msg.citation_locator,
        reason=(
            f"Verified Slack message '{msg.message_id}' in channel '{msg.channel_id}' "
            f"(thread_ts_status={msg.thread_ts_status})."
        ),
        record=rec_dict,
        provenance={
            "source_file": msg.source_file,
            "record_index": msg.record_index,
            "channel_id": msg.channel_id,
            "user_id": msg.user_id,
            "emp_id": msg.emp_id,
            "thread_ts_raw": msg.thread_ts_raw,
            "thread_ts_status": msg.thread_ts_status,
            "is_thread_reply": msg.is_thread_reply,
        },
    )


def verify_source_locator(
    locator: str | None,
    *,
    store: DuckDBStore | None = None,
    logs_dir: str | Path | None = None,
    emails_dir: str | Path | None = None,
    slack_dir: str | Path | None = None,
    dataset_root: str | Path | None = None,
) -> LocatorVerificationResult:
    """Verify one Developer-B source locator against actual underlying records (never verifies DOC locators)."""
    raw = "" if locator is None else str(locator).strip()
    if not raw:
        return LocatorVerificationResult(
            locator=raw,
            source_type=None,
            verification_status="malformed",
            verified=False,
            canonical_locator=None,
            reason="Empty or missing source locator.",
            record=None,
        )

    if _DOC_LOC_RE.match(raw):
        return LocatorVerificationResult(
            locator=raw,
            source_type="document",
            verification_status="unsupported",
            verified=False,
            canonical_locator=None,
            reason=(
                "Document locator verification is owned by Developer A; Developer B verifies only "
                "SQL, log, email, and Slack structured locators."
            ),
            record=None,
            provenance={"owner": "developer-a"},
        )

    sql_match = _SQL_LOC_RE.match(raw)
    if sql_match:
        return _verify_sql_locator(raw, sql_match.group(1), sql_match.group(2), store=store)
    if _SQL_PREFIX_RE.match(raw):
        return LocatorVerificationResult(
            locator=raw,
            source_type="sql",
            verification_status="malformed",
            verified=False,
            canonical_locator=None,
            reason="Malformed SQL locator; expected '[SQL: table:primary_key]'.",
            record=None,
        )

    log_match = _LOG_LOC_RE.match(raw)
    if log_match:
        return _verify_log_locator(
            raw,
            log_match.group(1),
            int(log_match.group(2)),
            logs_dir=logs_dir,
            dataset_root=dataset_root,
        )
    if _LOG_PREFIX_RE.match(raw):
        prov_meta: dict[str, Any] = {}
        if any(tok in raw for tok in ("..", "/", "\\", "\x00")) or ":" in raw[5:-2]:
            prov_meta["security_code"] = "PATH_TRAVERSAL_BLOCKED"
        return LocatorVerificationResult(
            locator=raw,
            source_type="log",
            verification_status="malformed",
            verified=False,
            canonical_locator=None,
            reason="Malformed or unsafe log locator; expected '[LOG: filename:positive_line_number]'.",
            record=None,
            provenance=prov_meta,
        )

    email_match = _EMAIL_LOC_RE.match(raw)
    if email_match:
        return _verify_email_locator(
            raw,
            email_match.group(1),
            emails_dir=emails_dir,
            dataset_root=dataset_root,
        )

    slack_match = _SLACK_LOC_RE.match(raw)
    if slack_match:
        return _verify_slack_locator(
            raw,
            slack_match.group(1),
            slack_dir=slack_dir,
            dataset_root=dataset_root,
        )

    return LocatorVerificationResult(
        locator=raw,
        source_type=None,
        verification_status="malformed",
        verified=False,
        canonical_locator=None,
        reason="Unrecognized citation locator syntax.",
        record=None,
    )


def verify_structured_claims(
    claims: Sequence[Any],
    *,
    store: DuckDBStore | None = None,
    logs_dir: str | Path | None = None,
    emails_dir: str | Path | None = None,
    slack_dir: str | Path | None = None,
    dataset_root: str | Path | None = None,
) -> dict[str, Any]:
    """Verify structured locators attached to claim dicts/strings without claiming semantic claim truth."""
    results: list[dict[str, Any]] = []
    for idx, claim in enumerate(claims):
        locators: list[str] = []
        if isinstance(claim, dict):
            for key in ("source_references", "citations", "locators"):
                val = claim.get(key)
                if isinstance(val, (list, tuple)):
                    locators.extend(str(x) for x in val if x)
            for key in ("citation", "locator", "source_locator"):
                if claim.get(key):
                    locators.append(str(claim[key]))
            if claim.get("text") and not locators:
                locators.extend(_LOCATOR_EXTRACT_RE.findall(str(claim["text"])))
        else:
            locators.extend(_LOCATOR_EXTRACT_RE.findall(str(claim)))

        dedup_locs = list(dict.fromkeys(locators))
        loc_checks = [
            verify_source_locator(
                loc,
                store=store,
                logs_dir=logs_dir,
                emails_dir=emails_dir,
                slack_dir=slack_dir,
                dataset_root=dataset_root,
            ).to_dict()
            for loc in dedup_locs
        ]
        if not loc_checks:
            status = "no_structured_locators"
        elif any(c["verification_status"] == "unsupported" for c in loc_checks) and not any(c["verified"] for c in loc_checks):
            status = "delegated_to_developer_a"
        elif all(c["verified"] for c in loc_checks):
            status = "all_locators_verified"
        elif any(c["verified"] for c in loc_checks):
            status = "partially_verified"
        else:
            status = "locators_unverified"

        results.append(
            {
                "claim_index": idx,
                "locator_verification_status": status,
                "locator_checks": loc_checks,
                "semantic_claim_note": (
                    "Structured locator verification confirms source record existence only; "
                    "semantic claim truth remains Developer C's responsibility."
                ),
            }
        )
    return {"claim_checks": results, "total_claims": len(results)}
