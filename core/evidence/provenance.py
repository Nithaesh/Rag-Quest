"""Structured derivation and aggregate provenance helpers (Division 5, consistent with Division 3)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Sequence

from core.structured.schema import parse_utc_timestamp, serialize_record, serialize_value

_SENSITIVE_KEY_TOKENS = ("password", "passwd", "secret", "token", "api_key", "apikey", "credential", "auth_header")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sanitize_parameters(
    params: Sequence[Any] | None,
    param_names: Sequence[str] | None = None,
) -> list[Any]:
    """Serialize bound query parameters while redacting sensitive tokens and preserving Decimal strings."""
    if not params:
        return []
    clean: list[Any] = []
    for idx, val in enumerate(params):
        pname = str(param_names[idx]).lower() if param_names and idx < len(param_names) else ""
        if pname and any(tok in pname for tok in _SENSITIVE_KEY_TOKENS):
            clean.append("<REDACTED>")
            continue
        if isinstance(val, str):
            low = val.lower()
            if any(marker in low for marker in ("password=", "secret=", "token=", "bearer ")):
                clean.append("<REDACTED>")
                continue
        clean.append(serialize_value(val))
    return clean


def sanitize_snapshot_info(snapshot_info: dict[str, Any] | None) -> dict[str, Any]:
    """Return a clean database snapshot metadata dict without leaking credentials or raw paths."""
    if not snapshot_info or not snapshot_info.get("source_db_sha256"):
        return {
            "source_db_path": snapshot_info.get("source_db_path") if snapshot_info else None,
            "source_db_sha256": None,
            "imported_at_utc": snapshot_info.get("imported_at_utc") if snapshot_info else None,
            "snapshot_status": "snapshot_missing",
        }
    return {
        "source_db_path": snapshot_info.get("source_db_path"),
        "source_db_sha256": snapshot_info.get("source_db_sha256"),
        "imported_at_utc": snapshot_info.get("imported_at_utc"),
        "snapshot_status": "verified_snapshot",
    }


def decimal_sum(values: Sequence[Decimal | int | str | float | None]) -> str:
    """Compute an exact currency/numeric sum using Decimal arithmetic (never float)."""
    total = Decimal("0")
    for v in values:
        if v is None:
            continue
        try:
            dec = v if isinstance(v, Decimal) else Decimal(str(v))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"Non-numeric value encountered in decimal_sum: {v!r}") from exc
        if not dec.is_finite():
            raise ValueError(f"Non-finite value encountered in decimal_sum: {v!r}")
        total += dec
    return str(total)


def decimal_avg(values: Sequence[Decimal | int | str | float | None]) -> str | None:
    """Compute an exact average using Decimal division, returning None for empty non-null sequences."""
    non_null: list[Decimal] = []
    for v in values:
        if v is None:
            continue
        try:
            dec = v if isinstance(v, Decimal) else Decimal(str(v))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"Non-numeric value encountered in decimal_avg: {v!r}") from exc
        if not dec.is_finite():
            raise ValueError(f"Non-finite value encountered in decimal_avg: {v!r}")
        non_null.append(dec)
    if not non_null:
        return None
    return str(sum(non_null, Decimal("0")) / Decimal(len(non_null)))


@dataclass(frozen=True)
class DerivationProvenance:
    """Immutable provenance envelope for derived SQL queries and aggregates."""

    derivation_kind: str  # "sql_select" | "sql_cte" | "sql_aggregate"
    exact_sql: str
    bound_parameters: list[Any]
    source_tables: list[str]
    snapshot: dict[str, Any]
    executed_at_utc: str
    executed_timestamp_status: str
    result_type: str  # "detail_rows" | "scalar_aggregate" | "grouped_aggregate" | "empty_result"
    result_rows: list[dict[str, Any]]
    returned_row_count: int
    contributing_record_count: int | None
    contributing_primary_keys: list[str]
    contributing_keys_truncated: bool
    keys_limit: int
    keys_offset: int
    citation_note: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def build_derivation_provenance(
    *,
    exact_sql: str,
    bound_parameters: Sequence[Any] | None = None,
    param_names: Sequence[str] | None = None,
    source_tables: Sequence[str] = (),
    rows: Sequence[dict[str, Any]] = (),
    is_aggregate: bool = False,
    has_group_by: bool = False,
    is_cte: bool = False,
    snapshot_info: dict[str, Any] | None = None,
    executed_at_utc: str | None = None,
    contributing_record_count: int | None = None,
    contributing_primary_keys: Sequence[str] = (),
    keys_limit: int = 100,
    keys_offset: int = 0,
    contributing_keys_truncated: bool | None = None,
) -> DerivationProvenance:
    """Construct verified provenance preserving Decimal precision, UTC status, and paginated references."""
    serialized_rows = [serialize_record(dict(r)) for r in rows]
    exec_ts = parse_utc_timestamp(executed_at_utc or _utc_now_iso())

    if is_aggregate:
        derivation_kind = "sql_aggregate"
        if not serialized_rows:
            result_type = "empty_result"
        else:
            result_type = "grouped_aggregate" if has_group_by else "scalar_aggregate"
        citation_note = (
            "Derived SQL aggregate; never cite an aggregate result or a single sample row as proof of "
            "an original database record. Trace back to contributing_primary_keys."
        )
    else:
        derivation_kind = "sql_cte" if is_cte else "sql_select"
        result_type = "detail_rows" if serialized_rows else "empty_result"
        citation_note = (
            "Derived SQL query result; underlying source rows should be cited individually via [SQL: table:pk]."
        )

    bounded_limit = max(0, int(keys_limit))
    bounded_offset = max(0, int(keys_offset))
    all_keys = [str(k) for k in contributing_primary_keys if k]
    if bounded_limit > 0 and (bounded_offset > 0 or len(all_keys) > bounded_limit):
        paginated_keys = all_keys[bounded_offset : bounded_offset + bounded_limit]
        auto_trunc = len(all_keys) > (bounded_offset + len(paginated_keys))
    else:
        paginated_keys = all_keys
        auto_trunc = False

    is_trunc = auto_trunc if contributing_keys_truncated is None else bool(contributing_keys_truncated)

    return DerivationProvenance(
        derivation_kind=derivation_kind,
        exact_sql=exact_sql.strip(),
        bound_parameters=sanitize_parameters(bound_parameters, param_names=param_names),
        source_tables=[str(t) for t in source_tables],
        snapshot=sanitize_snapshot_info(snapshot_info),
        executed_at_utc=exec_ts.utc_iso or str(exec_ts.raw or ""),
        executed_timestamp_status=exec_ts.status,
        result_type=result_type,
        result_rows=serialized_rows,
        returned_row_count=len(serialized_rows),
        contributing_record_count=contributing_record_count,
        contributing_primary_keys=paginated_keys,
        contributing_keys_truncated=is_trunc,
        keys_limit=bounded_limit,
        keys_offset=bounded_offset,
        citation_note=citation_note,
    )
