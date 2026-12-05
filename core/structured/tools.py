"""Structured tool interfaces for Developer C orchestration integration (Division 3)."""

from __future__ import annotations

import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TYPE_CHECKING, Any, Sequence

import sqlglot
from sqlglot import exp

if TYPE_CHECKING:
    from core.entities.resolve import StructuredDataIndex

from core.structured.duckdb_store import DuckDBStore
from core.structured.logs import iter_log_records
from core.structured.nl2sql import SQLGeneratorFn, plan_and_validate_nl_sql
from core.structured.schema import (
    SchemaCard,
    build_schema_cards_from_duckdb,
    parse_utc_timestamp,
    select_relevant_schema_cards,
    serialize_record,
)
from core.structured.validate import DEFAULT_MAX_ROWS, SQLValidationError, ValidatedSQL, validate_sql


@dataclass(frozen=True)
class ToolResponse:
    """Standardized response envelope for Division 3 structured tools."""

    success: bool
    tool_name: str
    data: Any
    error: dict[str, Any] | None
    source_references: list[str]
    query_metadata: dict[str, Any]
    truncation: dict[str, Any]
    execution_metadata: dict[str, Any]
    provenance: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _extract_db_snapshot_info(store: DuckDBStore) -> dict[str, str | None]:
    try:
        rows = store.get_import_metadata()
        if rows:
            first = rows[0]
            return {
                "source_db_path": first.get("source_db_path"),
                "source_db_sha256": first.get("source_db_sha256"),
                "imported_at_utc": first.get("imported_at_utc"),
            }
    except Exception:
        pass
    return {"source_db_path": None, "source_db_sha256": None, "imported_at_utc": None}


def _extract_provenance_query_params(ast: exp.Select, all_params: Sequence[Any]) -> list[Any]:
    """Extract positional parameters belonging to WITH + FROM/JOIN/WHERE (excluding SELECT/HAVING/LIMIT)."""
    with_clause = ast.args.get("with_") or ast.args.get("with")
    with_count = len(list(with_clause.find_all(exp.Placeholder))) if isinstance(with_clause, exp.With) else 0

    select_count = 0
    for expr in ast.expressions:
        select_count += len(list(expr.find_all(exp.Placeholder)))

    from_clause = ast.args.get("from_") or ast.args.get("from")
    joins = list(ast.args.get("joins") or [])
    where_clause = ast.args.get("where")
    where_count = 0
    for part in [from_clause, *joins, where_clause]:
        if part is not None:
            where_count += len(list(part.find_all(exp.Placeholder)))

    with_params = list(all_params[:with_count])
    where_start = with_count + select_count
    where_params = list(all_params[where_start : where_start + where_count])
    return with_params + where_params


def _compute_aggregate_provenance(
    conn: Any,
    validated: ValidatedSQL,
    cards_by_name: dict[str, SchemaCard],
    rows: list[dict[str, Any]],
    snapshot_info: dict[str, str | None],
    executed_at_utc: str,
    *,
    include_contributing_keys: bool,
    keys_limit: int,
) -> dict[str, Any]:
    """Compute contributing record count and optional paginated primary keys for derived aggregates."""
    ast = sqlglot.parse_one(validated.normalized_sql, read="duckdb")
    contributing_count: int | None = None
    contributing_keys: list[str] = []
    keys_truncated = False

    if isinstance(ast, exp.Select):
        count_ast = ast.copy()
        count_ast.set("expressions", [exp.Count(this=exp.Star())])
        count_ast.set("group", None)
        count_ast.set("having", None)
        count_ast.set("order", None)
        count_ast.set("limit", None)
        where_params = _extract_provenance_query_params(ast, validated.params)
        try:
            contributing_count = int(conn.execute(count_ast.sql(dialect="duckdb"), where_params).fetchone()[0])
        except Exception:
            contributing_count = None

        if include_contributing_keys and keys_limit > 0 and len(validated.referenced_tables) >= 1:
            from_clause = ast.args.get("from_") or ast.args.get("from")
            primary_tbl = None
            primary_alias = None
            if isinstance(from_clause, exp.From) and isinstance(from_clause.this, exp.Table):
                primary_tbl = from_clause.this.name.lower()
                primary_alias = from_clause.this.alias_or_name or primary_tbl
            card = cards_by_name.get(primary_tbl or validated.referenced_tables[0])
            if card and len(card.primary_key) == 1:
                pk_col = card.primary_key[0]
                col_expr = (
                    exp.Column(this=exp.to_identifier(pk_col), table=exp.to_identifier(primary_alias))
                    if primary_alias
                    else exp.Column(this=exp.to_identifier(pk_col))
                )
                keys_ast = ast.copy()
                keys_ast.set("expressions", [col_expr])
                keys_ast.set("distinct", exp.Distinct())
                keys_ast.set("group", None)
                keys_ast.set("having", None)
                keys_ast.set("order", exp.Order(expressions=[exp.Ordered(this=col_expr.copy())]))
                keys_ast.set("limit", exp.Limit(expression=exp.Literal.number(keys_limit + 1)))
                try:
                    raw_keys = [
                        str(r[0])
                        for r in conn.execute(keys_ast.sql(dialect="duckdb"), where_params).fetchall()
                        if r[0] is not None
                    ]
                    if len(raw_keys) > keys_limit:
                        keys_truncated = True
                        raw_keys = raw_keys[:keys_limit]
                    contributing_keys = [f"[SQL: {card.table_name}:{pk}]" for pk in raw_keys]
                except Exception:
                    contributing_keys = []

    return {
        "is_aggregate": True,
        "exact_sql": validated.normalized_sql,
        "bound_parameters": list(validated.params),
        "source_tables": list(validated.referenced_tables),
        "db_sha256": snapshot_info.get("source_db_sha256"),
        "source_db_path": snapshot_info.get("source_db_path"),
        "executed_at_utc": executed_at_utc,
        "result": rows,
        "result_type": "grouped_aggregate" if validated.has_group_by else "scalar_aggregate",
        "contributing_record_count": contributing_count,
        "contributing_primary_keys": contributing_keys,
        "contributing_keys_truncated": keys_truncated,
        "keys_limit": keys_limit,
        "citation_note": "Derived SQL aggregate; never cite as an original database row.",
    }


def get_schema_cards(
    store: DuckDBStore,
    *,
    query: str | None = None,
    tables: list[str] | None = None,
    max_cards: int = 5,
    sqlite_path: str | Path | None = None,
) -> dict[str, Any]:
    """Return relevant grounded SchemaCards from the DuckDB store without dumping unrelated tables."""
    t0 = time.perf_counter()
    executed_at = _utc_now_iso()
    snapshot_info = _extract_db_snapshot_info(store)
    try:
        all_cards = build_schema_cards_from_duckdb(store, sqlite_path=sqlite_path)
        selected = select_relevant_schema_cards(all_cards, query=query, tables=tables, max_cards=max_cards)
        return ToolResponse(
            success=True,
            tool_name="get_schema_cards",
            data=[c.to_dict() for c in selected],
            error=None,
            source_references=[],
            query_metadata={
                "query": query,
                "requested_tables": tables,
                "total_tables_in_store": len(all_cards),
                "selected_tables": [c.table_name for c in selected],
            },
            truncation={
                "truncated": len(selected) < len(all_cards),
                "returned_count": len(selected),
                "max_cards": max_cards,
            },
            execution_metadata={
                "executed_at_utc": executed_at,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "db_sha256": snapshot_info.get("source_db_sha256"),
                "read_only": True,
            },
            provenance={"snapshot": snapshot_info},
        ).to_dict()
    except Exception as exc:
        return ToolResponse(
            success=False,
            tool_name="get_schema_cards",
            data=None,
            error={"code": "SCHEMA_CARD_ERROR", "message": str(exc)},
            source_references=[],
            query_metadata={"query": query, "requested_tables": tables},
            truncation={"truncated": False, "returned_count": 0},
            execution_metadata={
                "executed_at_utc": executed_at,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "db_sha256": snapshot_info.get("source_db_sha256"),
                "read_only": True,
            },
            provenance={"snapshot": snapshot_info},
        ).to_dict()


def run_validated_sql(
    store: DuckDBStore,
    sql: str,
    params: Sequence[Any] | None = None,
    *,
    max_rows: int = DEFAULT_MAX_ROWS,
    timeout_seconds: float = 5.0,
    include_contributing_keys: bool = True,
    keys_limit: int = 100,
    allow_select_star: bool = False,
    require_bound_filters: bool = True,
    sqlite_path: str | Path | None = None,
    _repair_attempts: int = 0,
    _selected_cards: list[str] | None = None,
) -> dict[str, Any]:
    """Validate SQL via layered AST/allowlist checks, then execute read-only with limits."""
    t0 = time.perf_counter()
    executed_at = _utc_now_iso()
    snapshot_info = _extract_db_snapshot_info(store)

    try:
        cards = build_schema_cards_from_duckdb(store, sqlite_path=sqlite_path)
    except Exception as exc:
        return ToolResponse(
            success=False,
            tool_name="run_validated_sql",
            data=None,
            error={"code": "STORE_UNAVAILABLE", "message": str(exc)},
            source_references=[],
            query_metadata={"sql": sql, "params": list(params or [])},
            truncation={"truncated": False, "returned_count": 0},
            execution_metadata={
                "executed_at_utc": executed_at,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "db_sha256": snapshot_info.get("source_db_sha256"),
                "read_only": True,
            },
            provenance={"snapshot": snapshot_info},
        ).to_dict()

    cards_by_name = {c.table_name.lower(): c for c in cards}
    allowed_schema = {c.table_name: {col["name"] for col in c.columns} for c in cards}

    try:
        validated = validate_sql(
            sql,
            allowed_schema,
            params=params,
            max_rows=max_rows,
            allow_select_star=allow_select_star,
            require_bound_filters=require_bound_filters,
        )
    except SQLValidationError as exc:
        return ToolResponse(
            success=False,
            tool_name="run_validated_sql",
            data=None,
            error={"code": exc.code, "message": exc.message},
            source_references=[],
            query_metadata={"original_sql": sql, "params": list(params or []) if isinstance(params, (list, tuple)) else []},
            truncation={"truncated": False, "returned_count": 0},
            execution_metadata={
                "executed_at_utc": executed_at,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "db_sha256": snapshot_info.get("source_db_sha256"),
                "read_only": True,
            },
            provenance={"snapshot": snapshot_info},
        ).to_dict()

    try:
        with store.connect(read_only=True) as conn:
            timer: threading.Timer | None = None
            timed_out = False
            interrupt_fn = getattr(conn, "interrupt", None)
            if timeout_seconds > 0 and callable(interrupt_fn):
                def _on_timeout() -> None:
                    nonlocal timed_out
                    timed_out = True
                    try:
                        interrupt_fn()
                    except Exception:
                        pass

                timer = threading.Timer(timeout_seconds, _on_timeout)
                timer.daemon = True
                timer.start()

            try:
                cur = conn.execute(validated.normalized_sql, validated.params)
                cols = [d[0] for d in cur.description] if cur.description else []
                raw_rows = cur.fetchall()
            except Exception as exec_exc:
                if timed_out:
                    return ToolResponse(
                        success=False,
                        tool_name="run_validated_sql",
                        data=None,
                        error={"code": "QUERY_TIMEOUT", "message": f"Query exceeded {timeout_seconds}s timeout."},
                        source_references=[],
                        query_metadata=validated.to_dict(),
                        truncation={"truncated": False, "returned_count": 0},
                        execution_metadata={
                            "executed_at_utc": executed_at,
                            "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                            "db_sha256": snapshot_info.get("source_db_sha256"),
                            "read_only": True,
                        },
                        provenance={"snapshot": snapshot_info},
                    ).to_dict()
                return ToolResponse(
                    success=False,
                    tool_name="run_validated_sql",
                    data=None,
                    error={"code": "SQL_EXECUTION_ERROR", "message": f"Read-only execution failed: {exec_exc}"},
                    source_references=[],
                    query_metadata=validated.to_dict(),
                    truncation={"truncated": False, "returned_count": 0},
                    execution_metadata={
                        "executed_at_utc": executed_at,
                        "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                        "db_sha256": snapshot_info.get("source_db_sha256"),
                        "read_only": True,
                    },
                    provenance={"snapshot": snapshot_info},
                ).to_dict()
            finally:
                if timer is not None:
                    timer.cancel()

            rows = [serialize_record(dict(zip(cols, r))) for r in raw_rows]
            source_refs: list[str] = []
            provenance: dict[str, Any] = {
                "snapshot": snapshot_info,
                "source_tables": validated.referenced_tables,
                "is_aggregate": validated.is_aggregate,
            }

            if validated.is_aggregate:
                provenance["aggregate_provenance"] = _compute_aggregate_provenance(
                    conn,
                    validated,
                    cards_by_name,
                    rows,
                    snapshot_info,
                    executed_at,
                    include_contributing_keys=include_contributing_keys,
                    keys_limit=keys_limit,
                )
            else:
                # Emit [SQL: table:pk] references for rows where the primary table PK column is present
                primary_tbl = validated.referenced_tables[0] if len(validated.referenced_tables) == 1 else None
                ast_obj = sqlglot.parse_one(validated.normalized_sql, read="duckdb")
                if isinstance(ast_obj, exp.Select):
                    from_node = ast_obj.args.get("from_") or ast_obj.args.get("from")
                    if isinstance(from_node, exp.From) and isinstance(from_node.this, exp.Table):
                        primary_tbl = from_node.this.name.lower()
                if primary_tbl and primary_tbl in cards_by_name:
                    pks = cards_by_name[primary_tbl].primary_key
                    if len(pks) == 1 and pks[0] in cols:
                        pk_col = pks[0]
                        seen_refs: set[str] = set()
                        for row in rows:
                            pk_val = row.get(pk_col)
                            if pk_val is not None:
                                ref = f"[SQL: {primary_tbl}:{pk_val}]"
                                if ref not in seen_refs:
                                    seen_refs.add(ref)
                                    source_refs.append(ref)

            truncated = len(rows) >= validated.effective_limit and not (
                validated.is_aggregate and not validated.has_group_by
            )
            qmeta = validated.to_dict()
            qmeta["repair_attempts"] = _repair_attempts
            if _selected_cards is not None:
                qmeta["selected_cards"] = _selected_cards

            return ToolResponse(
                success=True,
                tool_name="run_validated_sql",
                data={"columns": cols, "rows": rows, "row_count": len(rows)},
                error=None,
                source_references=source_refs,
                query_metadata=qmeta,
                truncation={
                    "truncated": truncated,
                    "returned_count": len(rows),
                    "effective_limit": validated.effective_limit,
                },
                execution_metadata={
                    "executed_at_utc": executed_at,
                    "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    "db_sha256": snapshot_info.get("source_db_sha256"),
                    "read_only": True,
                },
                provenance=provenance,
            ).to_dict()
    except Exception as exc:
        return ToolResponse(
            success=False,
            tool_name="run_validated_sql",
            data=None,
            error={"code": "DUCKDB_CONNECTION_ERROR", "message": f"Database connection failed ({type(exc).__name__})."},
            source_references=[],
            query_metadata=validated.to_dict(),
            truncation={"truncated": False, "returned_count": 0},
            execution_metadata={
                "executed_at_utc": executed_at,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "db_sha256": snapshot_info.get("source_db_sha256"),
                "read_only": True,
            },
            provenance={"snapshot": snapshot_info},
        ).to_dict()


def query_sql(
    store: DuckDBStore,
    question: str,
    *,
    max_rows: int = DEFAULT_MAX_ROWS,
    timeout_seconds: float = 5.0,
    max_repairs: int = 2,
    generator_fn: SQLGeneratorFn | None = None,
    sqlite_path: str | Path | None = None,
) -> dict[str, Any]:
    """Answer a natural-language question via schema card selection, NL-to-SQL, validation, and execution."""
    t0 = time.perf_counter()
    executed_at = _utc_now_iso()
    snapshot_info = _extract_db_snapshot_info(store)
    try:
        cards = build_schema_cards_from_duckdb(store, sqlite_path=sqlite_path)
    except Exception as exc:
        return ToolResponse(
            success=False,
            tool_name="query_sql",
            data=None,
            error={"code": "STORE_UNAVAILABLE", "message": str(exc)},
            source_references=[],
            query_metadata={"question": question},
            truncation={"truncated": False, "returned_count": 0},
            execution_metadata={
                "executed_at_utc": executed_at,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "db_sha256": snapshot_info.get("source_db_sha256"),
                "read_only": True,
            },
            provenance={"snapshot": snapshot_info},
        ).to_dict()

    plan = plan_and_validate_nl_sql(
        question,
        cards,
        max_rows=max_rows,
        max_repairs=max_repairs,
        generator_fn=generator_fn,
    )
    if not plan.success or plan.validated_sql is None:
        return ToolResponse(
            success=False,
            tool_name="query_sql",
            data={"clarification_needed": plan.clarification_needed},
            error={"code": plan.error_code or "NL2SQL_ERROR", "message": plan.error_message or "Query planning failed."},
            source_references=[],
            query_metadata={
                "question": question,
                "selected_cards": plan.selected_cards,
                "repair_attempts": plan.repair_attempts,
            },
            truncation={"truncated": False, "returned_count": 0},
            execution_metadata={
                "executed_at_utc": executed_at,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "db_sha256": snapshot_info.get("source_db_sha256"),
                "read_only": True,
            },
            provenance={"snapshot": snapshot_info},
        ).to_dict()

    res = run_validated_sql(
        store,
        plan.validated_sql.normalized_sql,
        plan.validated_sql.params,
        max_rows=max_rows,
        timeout_seconds=timeout_seconds,
        sqlite_path=sqlite_path,
        _repair_attempts=plan.repair_attempts,
        _selected_cards=plan.selected_cards,
    )
    if (
        generator_fn is None
        and res.get("success")
        and (res.get("truncation") or {}).get("returned_count", 0) == 0
    ):
        from core.structured.nl2sql import _deterministic_sql_generator

        soft_plan = plan_and_validate_nl_sql(
            question,
            cards,
            max_rows=max_rows,
            max_repairs=max_repairs,
            generator_fn=lambda q, sc, err: _deterministic_sql_generator(
                q, sc, err, apply_calendar_filter=False
            ),
        )
        if soft_plan.success and soft_plan.validated_sql is not None:
            res = run_validated_sql(
                store,
                soft_plan.validated_sql.normalized_sql,
                soft_plan.validated_sql.params,
                max_rows=max_rows,
                timeout_seconds=timeout_seconds,
                sqlite_path=sqlite_path,
                _repair_attempts=soft_plan.repair_attempts,
                _selected_cards=soft_plan.selected_cards,
            )
    res["tool_name"] = "query_sql"
    res["query_metadata"]["question"] = question
    return res


def search_logs(
    logs_dir: str | Path,
    *,
    query_text: str | None = None,
    log_files: list[str] | None = None,
    start_utc: str | None = None,
    end_utc: str | None = None,
    actor: str | None = None,
    creator_id: str | None = None,
    resource: str | None = None,
    status: str | None = None,
    tag: str | None = None,
    limit: int = 50,
    offset: int = 0,
    dataset_root: str | Path | None = None,
) -> dict[str, Any]:
    """Search structured and prose log records with deterministic filters and physical line locators."""
    t0 = time.perf_counter()
    executed_at = _utc_now_iso()
    dir_path = Path(logs_dir)
    if not dir_path.is_dir():
        return ToolResponse(
            success=False,
            tool_name="search_logs",
            data=None,
            error={"code": "LOGS_DIR_NOT_FOUND", "message": f"Logs directory not found: {dir_path}"},
            source_references=[],
            query_metadata={"query_text": query_text, "log_files": log_files},
            truncation={"truncated": False, "returned_count": 0},
            execution_metadata={
                "executed_at_utc": executed_at,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "read_only": True,
            },
            provenance={},
        ).to_dict()

    bounded_limit = max(1, min(int(limit), 200))
    bounded_offset = max(0, int(offset))

    start_iso = parse_utc_timestamp(start_utc).utc_iso if start_utc else None
    end_iso = parse_utc_timestamp(end_utc).utc_iso if end_utc else None
    if (start_utc and start_iso is None) or (end_utc and end_iso is None):
        return ToolResponse(
            success=False,
            tool_name="search_logs",
            data=None,
            error={"code": "INVALID_TIME_FILTER", "message": "start_utc and end_utc must include explicit timezone/UTC offset."},
            source_references=[],
            query_metadata={"start_utc": start_utc, "end_utc": end_utc},
            truncation={"truncated": False, "returned_count": 0},
            execution_metadata={
                "executed_at_utc": executed_at,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "read_only": True,
            },
            provenance={},
        ).to_dict()

    from core.structured.logs import is_log_source_file

    _cache = getattr(search_logs, "_records_cache", None)
    if _cache is None:
        _cache = {}
        search_logs._records_cache = _cache

    wanted_files = set(log_files) if log_files else None
    files = sorted(
        p
        for p in dir_path.iterdir()
        if is_log_source_file(p) and (wanted_files is None or p.name in wanted_files)
    )

    q_low = query_text.lower() if query_text else None
    actor_low = actor.lower() if actor else None
    creator_low = creator_id.lower() if creator_id else None
    res_low = resource.lower() if resource else None
    status_low = status.lower() if status else None
    tag_up = tag.upper() if tag else None

    matched_records: list[dict[str, Any]] = []
    refs: list[str] = []
    total_matched = 0
    files_scanned = 0
    sum_bytes = 0
    sum_amount = Decimal("0")
    min_ts: str | None = None
    max_ts: str | None = None

    for fpath in files:
        files_scanned += 1
        cache_key = (str(fpath.resolve()), fpath.stat().st_mtime_ns, str(dataset_root or ""))
        file_records = _cache.get(cache_key)
        if file_records is None:
            if len(_cache) >= 64:
                _cache.clear()
            file_records = tuple(iter_log_records(fpath, dataset_root=dataset_root))
            _cache[cache_key] = file_records
        for rec in file_records:
            if start_iso and (rec.timestamp_utc is None or rec.timestamp_utc < start_iso):
                continue
            if end_iso and (rec.timestamp_utc is None or rec.timestamp_utc > end_iso):
                continue
            if tag_up and (rec.tag or "").upper() != tag_up:
                continue

            fields = rec.fields
            if actor_low:
                actor_vals = [str(fields.get(k, "")).lower() for k in ("emp_id", "actor", "actor_ip", "ip")]
                if not any(actor_low == v or actor_low in v for v in actor_vals if v) and actor_low not in rec.raw_text.lower():
                    continue
            if creator_low:
                cr_vals = [str(fields.get(k, "")).lower() for k in ("creator_id", "target")]
                if not any(creator_low == v for v in cr_vals if v) and creator_low not in rec.raw_text.lower():
                    continue
            if res_low:
                r_val = str(fields.get("resource", "")).lower()
                if res_low not in r_val and res_low not in rec.raw_text.lower():
                    continue
            if status_low:
                s_val = str(fields.get("status", "")).lower()
                if s_val != status_low:
                    continue
            if q_low and q_low not in rec.raw_text.lower():
                continue

            if bounded_offset <= total_matched and len(matched_records) < bounded_limit:
                matched_records.append(rec.to_dict())
                refs.append(rec.physical_line_locator)
            total_matched += 1
            if rec.timestamp_utc:
                if min_ts is None or rec.timestamp_utc < min_ts:
                    min_ts = rec.timestamp_utc
                if max_ts is None or rec.timestamp_utc > max_ts:
                    max_ts = rec.timestamp_utc
            for bkey in ("bytes_sent", "bytes", "size_bytes", "object_size_bytes"):
                bval = fields.get(bkey)
                if bval not in (None, ""):
                    try:
                        sum_bytes += int(str(bval).replace(",", "").strip())
                        break
                    except ValueError:
                        pass
            for akey in ("amount_inr", "amount", "gross_inr", "net_inr"):
                aval = fields.get(akey)
                if aval not in (None, ""):
                    try:
                        sum_amount += Decimal(str(aval).replace(",", "").strip())
                        break
                    except InvalidOperation:
                        pass

    truncated = total_matched > (bounded_offset + len(matched_records))
    return ToolResponse(
        success=True,
        tool_name="search_logs",
        data={
            "records": matched_records,
            "total_matched": total_matched,
            "aggregates": {
                "total_matched": total_matched,
                "sum_bytes": sum_bytes,
                "sum_amount_inr": str(sum_amount),
                "min_timestamp_utc": min_ts,
                "max_timestamp_utc": max_ts,
            },
        },
        error=None,
        source_references=refs,
        query_metadata={
            "query_text": query_text,
            "log_files": [f.name for f in files],
            "start_utc": start_iso,
            "end_utc": end_iso,
            "actor": actor,
            "creator_id": creator_id,
            "resource": resource,
            "status": status,
            "tag": tag_up,
            "offset": bounded_offset,
            "limit": bounded_limit,
        },
        truncation={
            "truncated": truncated,
            "returned_count": len(matched_records),
            "total_matched": total_matched,
            "limit": bounded_limit,
            "offset": bounded_offset,
        },
        execution_metadata={
            "executed_at_utc": executed_at,
            "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "files_scanned": files_scanned,
            "read_only": True,
        },
        provenance={"locator_convention": "1-based physical line number per log file"},
    ).to_dict()


_RESOLVE_INDEX_LOCK = threading.Lock()


def resolve_entity(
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
) -> dict[str, Any]:
    """Resolve an identifier, email, handle, name, or IP deterministically without fuzzy merging."""
    t0 = time.perf_counter()
    executed_at = _utc_now_iso()
    from core.entities.resolve import build_structured_data_index, resolve_entity_records

    if index is None and store is not None:
        import tempfile

        _idx_cache = getattr(resolve_entity, "_index_cache", None)
        if _idx_cache is None:
            _idx_cache = {}
            resolve_entity._index_cache = _idx_cache
        tmp_root = str(Path(tempfile.gettempdir()).resolve()).lower()
        is_temp_dir = any(
            str(Path(p).resolve()).lower().startswith(tmp_root)
            for p in (logs_dir, emails_dir, slack_dir, dataset_root)
            if p is not None
        )
        if not is_temp_dir:
            cache_key = (
                str(getattr(store, "sqlite_path", "") or ""),
                str(logs_dir or ""),
                str(emails_dir or ""),
                str(slack_dir or ""),
                str(dataset_root or ""),
            )
            with _RESOLVE_INDEX_LOCK:
                index = _idx_cache.get(cache_key)
                if index is None:
                    index = build_structured_data_index(
                        store=store,
                        logs_dir=logs_dir,
                        emails_dir=emails_dir,
                        slack_dir=slack_dir,
                        dataset_root=dataset_root,
                        load_logs=include_log_candidates,
                    )
                    if len(_idx_cache) >= 8:
                        _idx_cache.clear()
                    _idx_cache[cache_key] = index

    snapshot_info = index.snapshot_info if index is not None else (_extract_db_snapshot_info(store) if store is not None else {})
    try:
        res = resolve_entity_records(
            name_or_id,
            store=store,
            logs_dir=logs_dir,
            emails_dir=emails_dir,
            slack_dir=slack_dir,
            dataset_root=dataset_root,
            include_log_candidates=include_log_candidates,
            max_candidates=max_candidates,
            index=index,
        )
        res_dict = res.to_dict()
        if res.classification == "invalid_input":
            return ToolResponse(
                success=False,
                tool_name="resolve_entity",
                data=res_dict,
                error={"code": "INVALID_ENTITY_QUERY", "message": res.reason},
                source_references=[],
                query_metadata={"name_or_id": name_or_id},
                truncation={"truncated": False, "returned_count": 0},
                execution_metadata={
                    "executed_at_utc": executed_at,
                    "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                    "db_sha256": snapshot_info.get("source_db_sha256"),
                    "read_only": True,
                },
                provenance=res.provenance,
            ).to_dict()

        return ToolResponse(
            success=True,
            tool_name="resolve_entity",
            data=res_dict,
            error=None,
            source_references=list(res.source_references),
            query_metadata={
                "name_or_id": name_or_id,
                "resolution_status": res.resolution_status,
                "resolution_tier": res.resolution_tier,
            },
            truncation={
                "truncated": len(res.candidate_matches) >= max_candidates,
                "returned_count": len(res.candidate_matches) if res.candidate_matches else (1 if res.resolved_entity_id else 0),
                "max_candidates": max_candidates,
            },
            execution_metadata={
                "executed_at_utc": executed_at,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "db_sha256": snapshot_info.get("source_db_sha256"),
                "read_only": True,
            },
            provenance=res.provenance,
        ).to_dict()
    except Exception as exc:
        return ToolResponse(
            success=False,
            tool_name="resolve_entity",
            data=None,
            error={"code": "ENTITY_RESOLUTION_ERROR", "message": f"Entity resolution failed ({type(exc).__name__})."},
            source_references=[],
            query_metadata={"name_or_id": name_or_id},
            truncation={"truncated": False, "returned_count": 0},
            execution_metadata={
                "executed_at_utc": executed_at,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "db_sha256": snapshot_info.get("source_db_sha256"),
                "read_only": True,
            },
            provenance={"snapshot": snapshot_info},
        ).to_dict()


def build_timeline(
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
) -> dict[str, Any]:
    """Construct a deterministic UTC chronological cross-source timeline preserving unparsed events."""
    t0 = time.perf_counter()
    executed_at = _utc_now_iso()
    snapshot_info = index.snapshot_info if index is not None else (_extract_db_snapshot_info(store) if store is not None else {})
    if not entity_ids or not any(str(e).strip() for e in entity_ids if e is not None):
        return ToolResponse(
            success=False,
            tool_name="build_timeline",
            data=None,
            error={"code": "EMPTY_ENTITY_IDS", "message": "At least one non-empty entity_id must be provided."},
            source_references=[],
            query_metadata={"entity_ids": list(entity_ids or []), "start": start, "end": end},
            truncation={"truncated": False, "returned_count": 0},
            execution_metadata={
                "executed_at_utc": executed_at,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "db_sha256": snapshot_info.get("source_db_sha256"),
                "read_only": True,
            },
            provenance={"snapshot": snapshot_info},
        ).to_dict()

    try:
        from core.entities.timeline import build_entity_timeline

        tl = build_entity_timeline(
            entity_ids,
            start=start,
            end=end,
            store=store,
            logs_dir=logs_dir,
            emails_dir=emails_dir,
            slack_dir=slack_dir,
            dataset_root=dataset_root,
            include_candidate_links=include_candidate_links,
            limit=limit,
            offset=offset,
            index=index,
        )
        seen_refs: set[str] = set()
        source_refs: list[str] = []
        for ev in tl.events + tl.unparsed_or_ambiguous_events:
            if ev.source_locator and ev.source_locator not in seen_refs:
                seen_refs.add(ev.source_locator)
                source_refs.append(ev.source_locator)

        return ToolResponse(
            success=True,
            tool_name="build_timeline",
            data=tl.to_dict(),
            error=None,
            source_references=source_refs,
            query_metadata={
                "entity_ids": tl.requested_entity_ids,
                "resolved_target_ids": tl.resolved_target_ids,
                "start_utc": tl.start_utc,
                "end_utc": tl.end_utc,
                "limit": tl.limit,
                "offset": tl.offset,
            },
            truncation={
                "truncated": tl.truncated,
                "returned_count": tl.returned_count,
                "total_matched_chronological": tl.total_matched_chronological,
                "total_unparsed_or_ambiguous": tl.total_unparsed_or_ambiguous,
            },
            execution_metadata={
                "executed_at_utc": executed_at,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "db_sha256": snapshot_info.get("source_db_sha256"),
                "read_only": True,
            },
            provenance=tl.provenance,
        ).to_dict()
    except ValueError as exc:
        return ToolResponse(
            success=False,
            tool_name="build_timeline",
            data=None,
            error={"code": "INVALID_TIME_FILTER", "message": str(exc)},
            source_references=[],
            query_metadata={"entity_ids": list(entity_ids), "start": start, "end": end},
            truncation={"truncated": False, "returned_count": 0},
            execution_metadata={
                "executed_at_utc": executed_at,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "db_sha256": snapshot_info.get("source_db_sha256"),
                "read_only": True,
            },
            provenance={"snapshot": snapshot_info},
        ).to_dict()
    except Exception as exc:
        return ToolResponse(
            success=False,
            tool_name="build_timeline",
            data=None,
            error={"code": "TIMELINE_BUILD_ERROR", "message": f"Timeline build failed ({type(exc).__name__})."},
            source_references=[],
            query_metadata={"entity_ids": list(entity_ids), "start": start, "end": end},
            truncation={"truncated": False, "returned_count": 0},
            execution_metadata={
                "executed_at_utc": executed_at,
                "duration_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "db_sha256": snapshot_info.get("source_db_sha256"),
                "read_only": True,
            },
            provenance={"snapshot": snapshot_info},
        ).to_dict()
