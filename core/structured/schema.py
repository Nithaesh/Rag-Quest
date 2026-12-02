"""Division 2 serialization safety, UTC timestamp normalization, and schema metadata helpers."""

from __future__ import annotations

import base64
import math
import re
import sqlite3
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

_ISO_UTC_Z_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")
_ISO_OFFSET_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})$"
)


@dataclass(frozen=True)
class ParsedTimestamp:
    """Result of normalizing an optional raw timestamp without fabricating missing values."""

    raw: str | None
    utc_iso: str | None
    utc_dt: datetime | None
    status: str  # "valid_utc" | "normalized_to_utc" | "missing" | "ambiguous_no_tz" | "invalid"


def parse_utc_timestamp(raw_value: Any) -> ParsedTimestamp:
    """Parse an ISO-8601 timestamp into UTC without guessing timezone on naive strings."""
    if raw_value is None:
        return ParsedTimestamp(raw=None, utc_iso=None, utc_dt=None, status="missing")
    raw_str = str(raw_value).strip()
    if not raw_str:
        return ParsedTimestamp(raw=raw_str, utc_iso=None, utc_dt=None, status="missing")

    if not _ISO_OFFSET_RE.match(raw_str):
        # Check if it's a valid naive ISO datetime (ambiguous timezone) vs completely invalid
        try:
            datetime.fromisoformat(raw_str)
            return ParsedTimestamp(raw=raw_str, utc_iso=None, utc_dt=None, status="ambiguous_no_tz")
        except ValueError:
            return ParsedTimestamp(raw=raw_str, utc_iso=None, utc_dt=None, status="invalid")

    try:
        iso_input = raw_str[:-1] + "+00:00" if raw_str.endswith("Z") else raw_str
        dt = datetime.fromisoformat(iso_input)
    except ValueError:
        return ParsedTimestamp(raw=raw_str, utc_iso=None, utc_dt=None, status="invalid")

    if dt.tzinfo is None:
        return ParsedTimestamp(raw=raw_str, utc_iso=None, utc_dt=None, status="ambiguous_no_tz")

    dt_utc = dt.astimezone(timezone.utc)
    if dt_utc.microsecond:
        utc_iso = dt_utc.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    else:
        utc_iso = dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    status = "valid_utc" if _ISO_UTC_Z_RE.match(raw_str) else "normalized_to_utc"
    return ParsedTimestamp(raw=raw_str, utc_iso=utc_iso, utc_dt=dt_utc, status=status)


def serialize_value(value: Any) -> Any:
    """Safely convert Python/DuckDB/NumPy scalars into JSON-safe values without precision loss."""
    if value is None:
        return None
    # Handle NumPy-like scalars without importing numpy
    if type(value).__module__.startswith("numpy") and hasattr(value, "item"):
        value = value.item()

    if isinstance(value, Decimal):
        if not value.is_finite():
            return None
        return str(value)
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return value
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.isoformat()
        dt_utc = value.astimezone(timezone.utc)
        if dt_utc.microsecond:
            return dt_utc.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        return dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw_bytes = bytes(value)
        try:
            return raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return {"encoding": "base64", "data": base64.b64encode(raw_bytes).decode("ascii")}
    if isinstance(value, list):
        return [serialize_value(v) for v in value]
    if isinstance(value, tuple):
        return [serialize_value(v) for v in value]
    if isinstance(value, dict):
        return {str(k): serialize_value(v) for k, v in value.items()}
    return value


def serialize_record(record: dict[str, Any]) -> dict[str, Any]:
    """Serialize a dictionary record using serialize_value on each field."""
    return {str(k): serialize_value(v) for k, v in record.items()}


@dataclass(frozen=True)
class ColumnMetadata:
    """Structured column metadata for a table or structured source."""

    name: str
    data_type: str
    nullable: bool
    is_primary_key: bool
    pk_position: int
    null_count: int | None = None


@dataclass(frozen=True)
class RelationshipMetadata:
    """Explicitly classified join relationship (declared, empirical, or candidate)."""

    from_source: str
    from_column: str
    to_source: str
    to_column: str
    relationship_kind: str  # "declared" | "empirical" | "candidate"
    trusted_join: bool
    matched_rows: int | None = None
    non_null_rows: int | None = None


@dataclass(frozen=True)
class SourceSchemaMetadata:
    """Schema metadata for a structured SQLite table or ingested file."""

    source_name: str
    source_kind: str  # "sqlite_table" | "log_jsonl" | "log_csv" | "log_text" | "emails_json" | "slack_json"
    source_path: str
    row_count: int
    primary_key: list[str]
    timestamp_columns: list[str]
    columns: list[ColumnMetadata]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def inspect_sqlite_schema_metadata(
    sqlite_path: str | Path,
    project_root: str | Path | None = None,
) -> tuple[list[SourceSchemaMetadata], list[RelationshipMetadata]]:
    """Inspect SQLite schema metadata strictly read-only, distinguishing declared/empirical/candidate joins."""
    db_path = Path(sqlite_path)
    if not db_path.exists():
        raise FileNotFoundError(f"SQLite database not found: {db_path}")

    if project_root is not None:
        try:
            rel_path = db_path.resolve().relative_to(Path(project_root).resolve()).as_posix()
        except ValueError:
            rel_path = db_path.as_posix()
    else:
        rel_path = db_path.as_posix()

    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        cur = conn.cursor()
        table_names = [
            r[0]
            for r in cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]

        sources: list[SourceSchemaMetadata] = []
        relationships: list[RelationshipMetadata] = []
        declared_pairs: set[tuple[str, str, str, str]] = set()
        pk_by_table: dict[str, list[str]] = {}
        cols_by_table: dict[str, list[str]] = {}

        for tname in table_names:
            q_tbl = f'"{tname.replace(chr(34), chr(34) * 2)}"'
            row_count = int(cur.execute(f"SELECT COUNT(*) FROM {q_tbl}").fetchone()[0])
            pragma_cols = cur.execute(f"PRAGMA table_info({q_tbl})").fetchall()

            cols: list[ColumnMetadata] = []
            pk_pairs: list[tuple[int, str]] = []
            ts_cols: list[str] = []
            col_names: list[str] = []

            for _, cname, ctype, notnull, _, pk_pos in pragma_cols:
                q_col = f'"{cname.replace(chr(34), chr(34) * 2)}"'
                null_cnt = int(cur.execute(f"SELECT COUNT(*) FROM {q_tbl} WHERE {q_col} IS NULL").fetchone()[0])
                is_pk = pk_pos > 0
                cols.append(
                    ColumnMetadata(
                        name=cname,
                        data_type=ctype or "TEXT",
                        nullable=not bool(notnull) and not is_pk,
                        is_primary_key=is_pk,
                        pk_position=int(pk_pos),
                        null_count=null_cnt,
                    )
                )
                col_names.append(cname)
                if is_pk:
                    pk_pairs.append((int(pk_pos), cname))
                low = cname.lower()
                if low.endswith(("_at", "_ts", "_date")) or "time" in low or "date" in low:
                    ts_cols.append(cname)

            pk_pairs.sort(key=lambda x: x[0])
            pk_cols = [name for _, name in pk_pairs]
            pk_by_table[tname] = pk_cols
            cols_by_table[tname] = col_names

            sources.append(
                SourceSchemaMetadata(
                    source_name=tname,
                    source_kind="sqlite_table",
                    source_path=rel_path,
                    row_count=row_count,
                    primary_key=pk_cols,
                    timestamp_columns=ts_cols,
                    columns=cols,
                )
            )

            for fk in cur.execute(f"PRAGMA foreign_key_list({q_tbl})").fetchall():
                from_col, to_table, to_col = fk[3], fk[2], fk[4]
                declared_pairs.add((tname, from_col, to_table, to_col))
                relationships.append(
                    RelationshipMetadata(
                        from_source=tname,
                        from_column=from_col,
                        to_source=to_table,
                        to_column=to_col,
                        relationship_kind="declared",
                        trusted_join=True,
                    )
                )

        # Empirical & candidate relationship discovery (never auto-marked trusted_join=True)
        for tname in table_names:
            pks = pk_by_table[tname]
            for cname in cols_by_table[tname]:
                if cname in pks or not (cname.endswith("_id") or cname.endswith("_by")):
                    continue
                for target_table, target_pks in pk_by_table.items():
                    if len(target_pks) != 1:
                        continue
                    target_pk = target_pks[0]
                    if (tname, cname, target_table, target_pk) in declared_pairs:
                        continue
                    same_name = cname == target_pk
                    self_mgr = tname == "employees" and cname == "manager_id" and target_table == "employees"
                    if not (same_name or self_mgr):
                        continue
                    qt = f'"{tname.replace(chr(34), chr(34) * 2)}"'
                    qc = f'"{cname.replace(chr(34), chr(34) * 2)}"'
                    qtt = f'"{target_table.replace(chr(34), chr(34) * 2)}"'
                    qtp = f'"{target_pk.replace(chr(34), chr(34) * 2)}"'
                    non_null = int(cur.execute(f"SELECT COUNT(*) FROM {qt} WHERE {qc} IS NOT NULL").fetchone()[0])
                    matched = int(
                        cur.execute(
                            f"SELECT COUNT(*) FROM {qt} a WHERE a.{qc} IS NOT NULL "
                            f"AND EXISTS (SELECT 1 FROM {qtt} b WHERE b.{qtp} = a.{qc})"
                        ).fetchone()[0]
                    )
                    kind = "empirical" if (non_null > 0 and matched == non_null) else "candidate"
                    relationships.append(
                        RelationshipMetadata(
                            from_source=tname,
                            from_column=cname,
                            to_source=target_table,
                            to_column=target_pk,
                            relationship_kind=kind,
                            trusted_join=False,
                            matched_rows=matched,
                            non_null_rows=non_null,
                        )
                    )

        return sources, relationships
    finally:
        conn.close()


def known_cross_source_candidates() -> list[RelationshipMetadata]:
    """Return documented cross-source candidate joins (never auto-trusted without verification)."""
    return [
        RelationshipMetadata("slack_users", "emp_id", "employees", "emp_id", "candidate", False),
        RelationshipMetadata("slack_messages", "user_id", "slack_users", "user_id", "candidate", False),
        RelationshipMetadata("slack_messages", "channel_id", "slack_channels", "channel_id", "candidate", False),
        RelationshipMetadata("slack_messages", "emp_id", "employees", "emp_id", "candidate", False),
        RelationshipMetadata("emails", "sender", "employees", "email", "candidate", False),
        RelationshipMetadata("payment_gateway.csv", "txn_id", "transactions", "txn_id", "candidate", False),
        RelationshipMetadata("gifting_events.csv", "creator_id", "creators", "creator_id", "candidate", False),
        RelationshipMetadata("cloud_acl_audit.json", "actor_ip", "employees", "workstation_ip", "candidate", False),
        RelationshipMetadata("auth_access.log", "emp_id", "employees", "emp_id", "candidate", False),
        RelationshipMetadata("moderation_audit.log", "actor", "employees", "emp_id", "candidate", False),
        RelationshipMetadata("rtmp_ingest.log", "creator_id", "creators", "creator_id", "candidate", False),
    ]


@dataclass(frozen=True)
class SchemaCard:
    """Grounded metadata card describing one table in the analytical store."""

    table_name: str
    columns: list[dict[str, Any]]
    primary_key: list[str]
    foreign_keys: list[dict[str, Any]]
    relationships: list[dict[str, Any]]
    approx_row_count: int
    semantic_description: str
    date_columns: list[str]
    monetary_columns: list[str]
    known_join_paths: list[str]
    source_db_path: str | None
    source_db_sha256: str | None
    imported_at_utc: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _derive_semantic_description(
    table_name: str,
    col_names: list[str],
    date_cols: list[str],
    money_cols: list[str],
    join_paths: list[str],
) -> str:
    """Build a factual table summary strictly from discovered schema attributes."""
    parts = [f"Table '{table_name}' with {len(col_names)} column(s): {', '.join(col_names)}."]
    if date_cols:
        parts.append(f"Date/time columns: {', '.join(date_cols)}.")
    if money_cols:
        parts.append(f"Monetary/numeric columns: {', '.join(money_cols)}.")
    if join_paths:
        parts.append(f"Known joins: {'; '.join(join_paths)}.")
    return " ".join(parts)


def build_schema_cards_from_duckdb(
    store: Any,
    sqlite_path: str | Path | None = None,
) -> list[SchemaCard]:
    """Generate grounded SchemaCard objects directly from an imported DuckDBStore."""
    tables = store.list_tables()
    if not tables:
        return []

    meta_by_table: dict[str, dict[str, Any]] = {}
    try:
        for row in store.get_import_metadata():
            meta_by_table[row["table_name"]] = row
    except Exception:
        pass

    rels_by_table: dict[str, list[RelationshipMetadata]] = {t: [] for t in tables}
    if sqlite_path is not None and Path(sqlite_path).exists():
        _, all_rels = inspect_sqlite_schema_metadata(sqlite_path)
        for rel in all_rels:
            if rel.from_source in rels_by_table:
                rels_by_table[rel.from_source].append(rel)

    cards: list[SchemaCard] = []
    with store.connect(read_only=True) as conn:
        for tname in tables:
            qt = f'"{tname.replace(chr(34), chr(34) * 2)}"'
            row_count = int(conn.execute(f"SELECT COUNT(*) FROM {qt}").fetchone()[0])
            desc_rows = conn.execute(f"DESCRIBE {qt}").fetchall()
            cols: list[dict[str, Any]] = []
            pk_cols: list[str] = []
            col_names: list[str] = []
            date_cols: list[str] = []
            money_cols: list[str] = []

            for idx, drow in enumerate(desc_rows, start=1):
                cname, dtype, null_str, key_flag = drow[0], drow[1], drow[2], drow[3]
                is_pk = key_flag == "PRI"
                nullable = str(null_str).upper() == "YES"
                if is_pk:
                    pk_cols.append(cname)
                col_names.append(cname)
                low = cname.lower()
                if low.endswith(("_at", "_ts", "_date")) or "time" in low or "date" in low:
                    date_cols.append(cname)
                if any(tok in low for tok in ("inr", "amount", "fee", "gross", "net", "pct")):
                    money_cols.append(cname)
                cols.append(
                    {
                        "name": cname,
                        "data_type": dtype,
                        "nullable": nullable,
                        "is_primary_key": is_pk,
                        "pk_position": idx if is_pk else 0,
                    }
                )

            meta = meta_by_table.get(tname, {})
            if not pk_cols and meta.get("primary_key_cols"):
                pk_cols = [c for c in str(meta["primary_key_cols"]).split(",") if c]
                pk_set = set(pk_cols)
                for col in cols:
                    col["is_primary_key"] = col["name"] in pk_set

            rels = rels_by_table.get(tname, [])
            fks = [
                {
                    "from_column": r.from_column,
                    "to_table": r.to_source,
                    "to_column": r.to_column,
                    "trusted_join": r.trusted_join,
                }
                for r in rels
                if r.relationship_kind == "declared"
            ]
            rel_dicts = [asdict(r) for r in rels]
            join_paths = [
                f"{r.from_source}.{r.from_column} -> {r.to_source}.{r.to_column} ({r.relationship_kind})"
                for r in rels
            ]

            cards.append(
                SchemaCard(
                    table_name=tname,
                    columns=cols,
                    primary_key=pk_cols,
                    foreign_keys=fks,
                    relationships=rel_dicts,
                    approx_row_count=row_count,
                    semantic_description=_derive_semantic_description(
                        tname, col_names, date_cols, money_cols, join_paths
                    ),
                    date_columns=date_cols,
                    monetary_columns=money_cols,
                    known_join_paths=join_paths,
                    source_db_path=meta.get("source_db_path"),
                    source_db_sha256=meta.get("source_db_sha256"),
                    imported_at_utc=meta.get("imported_at_utc"),
                )
            )
    return cards


def select_relevant_schema_cards(
    cards: list[SchemaCard],
    query: str | None = None,
    tables: list[str] | None = None,
    max_cards: int = 5,
) -> list[SchemaCard]:
    """Retrieve a bounded subset of relevant schema cards for a question or table list."""
    if tables:
        wanted = {t.lower() for t in tables}
        return [c for c in cards if c.table_name.lower() in wanted][:max_cards]

    if not query or not query.strip():
        return cards[:max_cards]

    stop_words = {
        "the", "is", "are", "was", "were", "in", "on", "at", "by", "for", "with", "of",
        "to", "from", "and", "or", "what", "which", "who", "when", "where", "how",
        "many", "much", "show", "list", "get", "tell", "me", "did", "does", "do",
        "has", "have", "had", "that", "this", "there", "table", "column", "columns",
        "numeric", "known", "joins", "date", "time", "monetary",
    }
    tokens = {tok for tok in re.findall(r"[a-z0-9_]+", query.lower()) if len(tok) >= 2 and tok not in stop_words}
    if not tokens:
        return []

    # Simple domain synonyms to map common investigation terms to actual column/table tokens
    synonym_map = {
        "creator": {"creators", "creator_id", "handle", "tier", "kyc_status"},
        "onboarding": {"kyc_status", "creators", "agencies"},
        "kyc": {"kyc_status", "creators"},
        "payout": {"payouts", "payout_id", "gross_inr", "net_inr", "approved_by", "paid_at"},
        "payouts": {"payouts", "payout_id", "gross_inr", "net_inr", "approved_by", "paid_at"},
        "approve": {"approved_by", "payouts", "employees"},
        "approved": {"approved_by", "payouts", "employees"},
        "approver": {"approved_by", "employees", "emp_id", "name"},
        "employee": {"employees", "emp_id", "department", "role", "manager_id"},
        "employees": {"employees", "emp_id", "department", "role", "manager_id"},
        "staff": {"employees", "emp_id"},
        "transaction": {"transactions", "txn_id", "amount_inr", "item_type"},
        "transactions": {"transactions", "txn_id", "amount_inr", "item_type"},
        "revenue": {"transactions", "payouts", "amount_inr", "gross_inr", "net_inr"},
        "money": {"gross_inr", "net_inr", "amount_inr", "platform_fee_inr"},
        "dmca": {"dmca_strikes", "strike_id", "claimant"},
        "strike": {"dmca_strikes", "channel_status", "strike_count"},
        "strikes": {"dmca_strikes", "channel_status", "strike_count"},
        "fraud": {"fraud_overrides", "override_id", "analyst_id"},
        "override": {"fraud_overrides", "override_id", "analyst_id"},
        "incident": {"incidents", "incident_id", "severity", "detected_at"},
        "incidents": {"incidents", "incident_id", "severity", "detected_at"},
        "permission": {"role_permissions", "perm_id", "permission_scope"},
        "permissions": {"role_permissions", "perm_id", "permission_scope"},
        "agency": {"agencies", "agency_id", "commission_pct"},
        "agencies": {"agencies", "agency_id", "commission_pct"},
        "channel": {"channel_status", "is_live", "discovery_throttle_flag"},
        "project": {"projects", "project_id", "lead_emp_id"},
        "projects": {"projects", "project_id", "lead_emp_id"},
    }
    expanded_tokens = set(tokens)
    for tok in tokens:
        expanded_tokens.update(synonym_map.get(tok, ()))

    scored: list[tuple[int, str, SchemaCard]] = []
    for card in cards:
        score = 0
        tname_low = card.table_name.lower()
        t_parts = set(tname_low.split("_")) | {tname_low}
        score += 6 * len(expanded_tokens & t_parts)

        col_tokens: set[str] = set()
        for col in card.columns:
            cname = col["name"].lower()
            col_tokens.add(cname)
            col_tokens.update(cname.split("_"))
        score += 2 * len(expanded_tokens & col_tokens)

        if score > 0:
            desc_tokens = set(re.findall(r"[a-z0-9_]+", card.semantic_description.lower())) - stop_words
            score += len(expanded_tokens & desc_tokens)
            scored.append((score, card.table_name, card))

    scored.sort(key=lambda item: (-item[0], item[1]))
    if not scored:
        return []

    selected: list[SchemaCard] = []
    seen_names: set[str] = set()
    for _, _, card in scored[:max_cards]:
        selected.append(card)
        seen_names.add(card.table_name)

    # Expand 1-hop declared FK targets when room remains
    if len(selected) < max_cards:
        by_name = {c.table_name: c for c in cards}
        for card in list(selected):
            for fk in card.foreign_keys:
                target = fk["to_table"]
                if target in by_name and target not in seen_names:
                    selected.append(by_name[target])
                    seen_names.add(target)
                    if len(selected) >= max_cards:
                        break
            if len(selected) >= max_cards:
                break

    return selected[:max_cards]
