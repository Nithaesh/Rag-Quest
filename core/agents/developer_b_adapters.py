"""Adapters connecting Developer B's structured, entity, and evidence tools to ToolRegistry."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Iterable
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from core.agents.tool_models import Evidence, ToolResult
from core.evidence.verify import verify_structured_claims
from core.structured.duckdb_store import DuckDBStore
from core.structured.tools import (
    build_timeline as b_build_timeline,
)
from core.structured.tools import (
    get_schema_cards as b_get_schema_cards,
)
from core.structured.tools import (
    query_sql as b_query_sql,
)
from core.structured.tools import (
    resolve_entity as b_resolve_entity,
)
from core.structured.tools import (
    run_validated_sql as b_run_validated_sql,
)
from core.structured.tools import (
    search_logs as b_search_logs,
)


def _resolve_paths() -> dict[str, Path | None]:
    """Resolve Developer B dataset and DuckDB store paths from environment or defaults."""
    dataset_root = Path(os.getenv("MWI_DATASET_DIR", "data/raw/mwi_dataset"))
    store_dir = Path(os.getenv("MWI_STORE_DIR", "data/store"))

    explicit_duckdb = os.getenv("MWI_DUCKDB_PATH")
    duckdb_path: Path | None = (
        Path(explicit_duckdb) if explicit_duckdb else store_dir / "mwi.duckdb"
    )
    if duckdb_path is not None and not duckdb_path.exists() and store_dir.is_dir():
        candidates = sorted(store_dir.glob("*.duckdb"))
        if candidates:
            duckdb_path = candidates[0]

    logs_dir = Path(os.getenv("MWI_LOGS_DIR", str(dataset_root / "logs")))
    emails_dir = Path(os.getenv("MWI_EMAILS_DIR", str(dataset_root / "emails")))
    slack_dir = Path(os.getenv("MWI_SLACK_DIR", str(dataset_root / "slack")))

    sqlite_path: Path | None = None
    explicit_sqlite = os.getenv("MWI_SQLITE_PATH")
    if explicit_sqlite:
        sqlite_path = Path(explicit_sqlite)
    elif dataset_root.is_dir():
        for ext in ("*.sqlite", "*.sqlite3", "*.db"):
            found = sorted(dataset_root.glob(ext))
            if found:
                sqlite_path = found[0]
                break

    return {
        "dataset_root": dataset_root,
        "store_dir": store_dir,
        "duckdb_path": duckdb_path,
        "logs_dir": logs_dir,
        "emails_dir": emails_dir,
        "slack_dir": slack_dir,
        "sqlite_path": sqlite_path,
    }


def _infer_source_type(ref: str, default: str) -> str:
    upper = ref.upper()
    if upper.startswith("[SQL:") or upper.startswith("SQL:"):
        return "sql"
    if upper.startswith("[LOG:") or upper.startswith("LOG:"):
        return "log"
    if upper.startswith("[EMAIL:") or upper.startswith("EMAIL:"):
        return "email"
    if upper.startswith("[SLACK:") or upper.startswith("SLACK:"):
        return "slack"
    return default


def _evidence_from_refs(
    refs: Iterable[str],
    *,
    tool_name: str,
    default_source_type: str,
    summary_text: str = "",
) -> list[Evidence]:
    items: list[Evidence] = []
    seen: set[str] = set()
    clean_summary = re.sub(r"\s+", " ", summary_text or "").strip()
    if not clean_summary:
        # A bare locator is not evidence.  Returning a placeholder here used
        # to leak "Grounded record from ..." into reports.
        return items
    for idx, raw_ref in enumerate(refs, start=1):
        ref = str(raw_ref).strip()
        if not ref or ref in seen:
            continue
        seen.add(ref)
        digest = hashlib.sha1(ref.encode("utf-8")).hexdigest()[:10]
        items.append(
            Evidence(
                evidence_id=f"{tool_name}-{idx}-{digest}",
                source_type=_infer_source_type(ref, default_source_type),
                source_id=ref,
                source_ref=ref,
                locator=ref,
                content=clean_summary,
                citation=ref,
                metadata={"tool_name": tool_name, "simulated": False},
            )
        )
    return items


def _error_from_tool_response(resp: dict[str, Any]) -> str | None:
    err = resp.get("error")
    if not err:
        return None
    if isinstance(err, dict):
        code = err.get("code", "ERROR")
        msg = err.get("message", "Unknown error")
        return f"{code}: {msg}"
    return str(err)


def _tool_response_to_result(
    resp: dict[str, Any],
    *,
    tool_name: str,
    default_source_type: str,
    evidence_override: list[Evidence] | None = None,
    data_override: Any | None = None,
) -> ToolResult:
    success = bool(resp.get("success", False))
    error = None if success else _error_from_tool_response(resp)
    refs = resp.get("source_references") or []
    evidence = (
        evidence_override
        if evidence_override is not None
        else _evidence_from_refs(refs, tool_name=tool_name, default_source_type=default_source_type)
    )
    metadata = {
        "simulated": False,
        "query_metadata": resp.get("query_metadata") or {},
        "truncation": resp.get("truncation") or {},
        "execution_metadata": resp.get("execution_metadata") or {},
        "provenance": resp.get("provenance") or {},
    }
    return ToolResult(
        success=success,
        tool_name=tool_name,
        data=data_override if data_override is not None else (resp.get("data") or {}),
        evidence=evidence,
        error=error,
        metadata=metadata,
    )


def _require_duckdb_store(
    paths: dict[str, Path | None], tool_name: str
) -> tuple[DuckDBStore | None, ToolResult | None]:
    duckdb_path = paths["duckdb_path"]
    if duckdb_path is None or not duckdb_path.exists():
        return None, ToolResult(
            success=False,
            tool_name=tool_name,
            data={"duckdb_path": str(duckdb_path) if duckdb_path else None},
            evidence=[],
            error=(
                f"DuckDB store not found at '{duckdb_path}'. "
                "Ingest the structured dataset before running SQL tools in real mode."
            ),
            metadata={"simulated": False},
        )
    return DuckDBStore(duckdb_path), None


def _enrich_rows_with_decimal_metrics(rows: Any) -> Any:
    """Compute exact Decimal derived metrics (net = gross - fee, fee %) from returned SQL rows."""
    if not isinstance(rows, list):
        return rows
    enriched: list[Any] = []
    for row in rows:
        if not isinstance(row, dict):
            enriched.append(row)
            continue
        item = dict(row)
        gross_raw = item.get("gross_inr")
        fee_raw = item.get("platform_fee_inr")
        if gross_raw is not None and fee_raw is not None:
            try:
                gross_d = Decimal(str(gross_raw))
                fee_d = Decimal(str(fee_raw))
                item["computed_net_inr"] = float((gross_d - fee_d).quantize(Decimal("0.01")))
                if gross_d > 0:
                    pct = (fee_d / gross_d * Decimal("100")).quantize(
                        Decimal("0.01"), rounding=ROUND_HALF_UP
                    )
                    item["computed_platform_fee_pct"] = float(pct)
            except (InvalidOperation, ValueError):
                pass
        enriched.append(item)
    return enriched


def _build_llm_sql_generator() -> Any:
    """Create a synchronous LLM SQLGeneratorFn backed by get_llm(task='reasoning')."""
    from core.llm.audit import llm_node_context
    from core.llm.factory import get_llm
    from core.llm.structured import extract_json_objects
    from core.structured.validate import SQLValidationError

    def _generate(
        question: str,
        selected_cards: list[Any],
        previous_error: str | None = None,
    ) -> tuple[str, list[Any]]:
        cards_text = "\n".join(
            f"- Table {c.table_name}: cols={[(col['name'], col['type']) for col in c.columns]} "
            f"pk={c.primary_key} fks={c.foreign_keys} samples={c.sample_values}"
            for c in selected_cards
        )
        err_note = (
            f"\nPrevious SQL validation error to fix: {previous_error}"
            if previous_error
            else ""
        )
        prompt = (
            "Generate a single read-only DuckDB SELECT query using '?' positional parameters "
            "for all filter literals. Never use SELECT *. Include primary key columns when "
            "selecting rows. Return ONLY valid JSON: {\"sql\": \"...\", \"params\": [...]}.\n\n"
            f"Question: {question}\n\n"
            f"Schema cards:\n{cards_text}{err_note}"
        )
        try:
            llm = get_llm(task="reasoning")
            with llm_node_context("sql:nl2sql"):
                msg = llm.invoke(prompt)
            candidates = extract_json_objects(str(msg.text))
            for cand in reversed(candidates):
                parsed = json.loads(cand)
                if isinstance(parsed, dict) and isinstance(parsed.get("sql"), str):
                    params = parsed.get("params") or []
                    if isinstance(params, list):
                        return parsed["sql"], params
        except Exception as exc:
            raise SQLValidationError(
                f"LLM SQL generation unavailable: {exc}", code="LLM_NL2SQL_ERROR"
            ) from exc
        raise SQLValidationError("LLM did not return valid SQL JSON.", code="LLM_NL2SQL_ERROR")

    return _generate


def _sql_evidence_from_response(
    resp: dict[str, Any],
    *,
    tool_name: str,
    schema_cards: list[Any] | None = None,
    query_text: str = "",
    sql_text: str = "",
) -> list[Evidence]:
    """Build per-row, per-table SQL Evidence items with canonical ``[SQL: table:pk]`` citations."""
    refs = list(resp.get("source_references") or [])
    raw_data = resp.get("data")
    rows = raw_data if isinstance(raw_data, list) else (raw_data.get("rows", []) if isinstance(raw_data, dict) else [])
    provenance = resp.get("provenance") or {}
    resolved_sql = sql_text or str(provenance.get("sql") or (raw_data.get("sql") if isinstance(raw_data, dict) else "") or "")
    sql_low = resolved_sql.lower()

    items: list[Evidence] = []
    seen_citations: set[str] = set()

    if rows and schema_cards:
        cols_by_table: dict[str, set[str]] = {}
        for card in schema_cards:
            tname = str(getattr(card, "table_name", "") or "")
            if tname:
                cols_by_table[tname] = {
                    str(c.get("name") if isinstance(c, dict) else c)
                    for c in (getattr(card, "columns", []) or [])
                }

        idx = 0
        for row in rows:
            if not isinstance(row, dict):
                continue
            table_pks: list[tuple[str, str]] = []
            for card in schema_cards:
                tname = str(getattr(card, "table_name", "") or "")
                pk_cols = list(getattr(card, "primary_key", []) or [])
                if tname and len(pk_cols) == 1:
                    pk_col = pk_cols[0]
                    val = row.get(pk_col)
                    if val is not None and str(val).strip() != "":
                        table_pks.append((tname, str(val).strip()))
                for fk in getattr(card, "foreign_keys", []) or []:
                    from_col = str(fk.get("from_column") or "")
                    to_table = str(fk.get("to_table") or "")
                    if (
                        from_col
                        and to_table
                        and from_col in row
                        and row.get(from_col) is not None
                        and str(row.get(from_col)).strip() != ""
                        and (not sql_low or to_table.lower() in sql_low or tname.lower() in sql_low)
                    ):
                        table_pks.append((to_table, str(row.get(from_col)).strip()))

            for tname, pk_val in table_pks:
                cit = f"[SQL: {tname}:{pk_val}]"
                if cit in seen_citations:
                    continue
                seen_citations.add(cit)
                idx += 1
                digest = hashlib.sha1(cit.encode("utf-8")).hexdigest()[:10]
                t_cols = cols_by_table.get(tname, set())
                filtered_pairs: list[str] = []
                for k, v in row.items():
                    if v is None:
                        continue
                    if not t_cols or k in t_cols:
                        filtered_pairs.append(f"{k}={v}")
                    elif tname == "employees" and k in ("approver_name", "approver_role"):
                        filtered_pairs.append(f"{k.replace('approver_', '')}={v}")
                if not filtered_pairs:
                    filtered_pairs = [f"{k}={v}" for k, v in row.items() if v is not None]
                row_text = ", ".join(filtered_pairs)
                items.append(
                    Evidence(
                        evidence_id=f"{tool_name}-{idx}-{digest}",
                        source_type="sql",
                        source_id=cit,
                        source_ref=cit,
                        locator=cit,
                        content=row_text or f"Grounded SQL record: {cit}",
                        citation=cit,
                        score=1.0,
                        metadata={
                            "tool_name": tool_name,
                            "table": tname,
                            "primary_key": pk_val,
                            "query": query_text,
                            "sql": resolved_sql,
                            "simulated": False,
                        },
                    )
                )
        if items:
            return items

    if not refs:
        return []

    # Fallback: map PK tokens from source_references to formatted row summaries.
    row_by_pk: dict[str, str] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        row_text = ", ".join(f"{k}={v}" for k, v in row.items() if v is not None)
        for v in row.values():
            if v is not None:
                row_by_pk[str(v).strip().upper()] = row_text

    for idx, raw_ref in enumerate(refs, start=1):
        ref = str(raw_ref).strip()
        if not ref or ref in seen_citations:
            continue
        seen_citations.add(ref)
        pk_token = ref.rstrip("]").split(":")[-1].strip().upper() if ":" in ref else ""
        row_summary = row_by_pk.get(pk_token, "")
        if not row_summary and rows:
            row_summary = "; ".join(
                ", ".join(f"{k}={v}" for k, v in r.items() if v is not None)
                for r in rows[:3]
                if isinstance(r, dict)
            )
        digest = hashlib.sha1(ref.encode("utf-8")).hexdigest()[:10]
        items.append(
            Evidence(
                evidence_id=f"{tool_name}-{idx}-{digest}",
                source_type="sql",
                source_id=ref,
                source_ref=ref,
                locator=ref,
                content=row_summary or f"Grounded SQL record: {ref}",
                citation=ref,
                score=1.0,
                metadata={
                    "tool_name": tool_name,
                    "query": query_text,
                    "sql": resolved_sql,
                    "simulated": False,
                },
            )
        )
    return items


def real_query_sql(
    question: str,
    max_rows: int = 200,
    *,
    use_llm: bool = True,
) -> ToolResult:
    """Real adapter for Developer B's ``query_sql`` with LLM NL2SQL + deterministic fallback."""
    paths = _resolve_paths()
    store, err_res = _require_duckdb_store(paths, "query_sql")
    if err_res is not None or store is None:
        return err_res  # type: ignore[return-value]

    resp: dict[str, Any] | None = None
    if use_llm:
        try:
            llm_gen = _build_llm_sql_generator()
            candidate = b_query_sql(
                store,
                question,
                max_rows=max_rows,
                generator_fn=llm_gen,
                sqlite_path=paths["sqlite_path"],
            )
            if candidate.get("success"):
                resp = candidate
        except Exception:
            resp = None

    if resp is None:
        resp = b_query_sql(
            store,
            question,
            max_rows=max_rows,
            generator_fn=None,
            sqlite_path=paths["sqlite_path"],
        )

    data = resp.get("data")
    if isinstance(data, list):
        data = {"question": question, "rows": _enrich_rows_with_decimal_metrics(data)}
    elif isinstance(data, dict):
        rows = _enrich_rows_with_decimal_metrics(data.get("rows"))
        data = {"question": question, **data, **({"rows": rows} if "rows" in data else {})}
    from core.structured.schema import build_schema_cards_from_duckdb

    cards = build_schema_cards_from_duckdb(store, sqlite_path=paths["sqlite_path"])
    return _tool_response_to_result(
        resp,
        tool_name="query_sql",
        default_source_type="sql",
        evidence_override=_sql_evidence_from_response(
            resp, tool_name="query_sql", schema_cards=cards, query_text=question
        ),
        data_override=data,
    )


def real_run_validated_sql(sql: str) -> ToolResult:
    """Real adapter for Developer B's ``run_validated_sql``."""
    paths = _resolve_paths()
    store, err_res = _require_duckdb_store(paths, "run_validated_sql")
    if err_res is not None or store is None:
        return err_res  # type: ignore[return-value]

    resp = b_run_validated_sql(
        store,
        sql,
        sqlite_path=paths["sqlite_path"],
    )
    data = resp.get("data")
    if isinstance(data, list):
        data = {"sql": sql, "rows": _enrich_rows_with_decimal_metrics(data)}
    elif isinstance(data, dict):
        rows = _enrich_rows_with_decimal_metrics(data.get("rows"))
        data = {"sql": sql, **data, **({"rows": rows} if "rows" in data else {})}
    from core.structured.schema import build_schema_cards_from_duckdb

    cards = build_schema_cards_from_duckdb(store, sqlite_path=paths["sqlite_path"])
    return _tool_response_to_result(
        resp,
        tool_name="run_validated_sql",
        default_source_type="sql",
        evidence_override=_sql_evidence_from_response(
            resp, tool_name="run_validated_sql", schema_cards=cards, sql_text=sql
        ),
        data_override=data,
    )


def real_search_logs(
    query: str,
    filters: dict[str, Any] | None = None,
    limit: int = 50,
) -> ToolResult:
    """Real adapter for Developer B's ``search_logs``."""
    paths = _resolve_paths()
    logs_dir = paths["logs_dir"]
    if logs_dir is None or not logs_dir.is_dir():
        return ToolResult(
            success=False,
            tool_name="search_logs",
            data={"logs_dir": str(logs_dir) if logs_dir else None},
            evidence=[],
            error=f"Logs directory not found at '{logs_dir}'.",
            metadata={"simulated": False},
        )

    f = filters or {}
    resp = b_search_logs(
        logs_dir,
        query_text=query,
        log_files=f.get("log_files"),
        start_utc=f.get("start_utc"),
        end_utc=f.get("end_utc"),
        actor=f.get("actor"),
        creator_id=f.get("creator_id"),
        resource=f.get("resource"),
        status=f.get("status"),
        tag=f.get("tag"),
        limit=limit,
        offset=int(f.get("offset", 0)),
        dataset_root=_optional_dir(paths["dataset_root"]),
    )

    evidence: list[Evidence] = []
    raw_data = resp.get("data")
    if isinstance(raw_data, dict):
        records = raw_data.get("records", [])
    elif isinstance(raw_data, list):
        records = raw_data
    else:
        records = []
    for idx, rec in enumerate(records[: max(1, min(limit, 200))], start=1):
        if not isinstance(rec, dict):
            continue
        raw_loc = str(
            rec.get("locator")
            or rec.get("physical_line_locator")
            or rec.get("citation_locator")
            or ""
        ).strip()
        if not raw_loc and rec.get("source_file") and (
            rec.get("line_number") or rec.get("physical_line_start")
        ):
            line_no = rec.get("line_number") or rec.get("physical_line_start")
            raw_loc = f"[LOG: {Path(str(rec['source_file'])).name}:{line_no}]"
        if not raw_loc or raw_loc.startswith("[LOG: record:"):
            continue
        fields = rec.get("fields") if isinstance(rec.get("fields"), dict) else {}
        msg = str(
            rec.get("raw_line")
            or rec.get("message")
            or rec.get("unparsed_message")
            or rec.get("raw_text")
            or ""
        ).strip()
        if not msg and fields:
            msg = ", ".join(f"{k}={v}" for k, v in fields.items() if v not in (None, ""))
        if not msg:
            continue
        digest = hashlib.sha1(raw_loc.encode("utf-8")).hexdigest()[:10]
        evidence.append(
            Evidence(
                evidence_id=f"search_logs-{idx}-{digest}",
                source_type="log",
                source_id=raw_loc,
                source_ref=raw_loc,
                locator=raw_loc,
                content=msg,
                citation=raw_loc,
                timestamp=rec.get("timestamp_utc"),
                metadata={
                    "tool_name": "search_logs",
                    "simulated": False,
                    "fields": fields,
                    "source_file": rec.get("source_file"),
                    "line": rec.get("physical_line_start") or rec.get("line_number"),
                },
            )
        )

    return _tool_response_to_result(
        resp,
        tool_name="search_logs",
        default_source_type="log",
        evidence_override=evidence,
    )


def _optional_dir(path: Path | None) -> Path | None:
    return path if path is not None and path.is_dir() else None


def real_resolve_entity(name_or_id: str) -> ToolResult:
    """Real adapter for Developer B's ``resolve_entity``."""
    paths = _resolve_paths()
    duckdb_path = paths["duckdb_path"]
    store = DuckDBStore(duckdb_path) if duckdb_path is not None and duckdb_path.exists() else None
    logs_dir = _optional_dir(paths["logs_dir"])
    emails_dir = _optional_dir(paths["emails_dir"])
    slack_dir = _optional_dir(paths["slack_dir"])
    dataset_root = _optional_dir(paths["dataset_root"])

    if store is None and logs_dir is None and emails_dir is None and slack_dir is None:
        return ToolResult(
            success=False,
            tool_name="resolve_entity",
            data={"name_or_id": name_or_id},
            evidence=[],
            error="No DuckDB store, logs, emails, or slack directories found on disk.",
            metadata={"simulated": False},
        )

    resp = b_resolve_entity(
        name_or_id,
        store=store,
        logs_dir=logs_dir,
        emails_dir=emails_dir,
        slack_dir=slack_dir,
        dataset_root=dataset_root,
    )
    raw_data = resp.get("data")
    data = dict(raw_data) if isinstance(raw_data, dict) else {"result": raw_data}
    # Expose normalized 'entity' dict expected by qa_nodes.execute_tools
    if data.get("resolved_entity_id") and "entity" not in data:
        data["entity"] = {
            "entity_id": data["resolved_entity_id"],
            "canonical_name": data.get("canonical_name") or name_or_id,
            "entity_type": data.get("entity_type") or "unknown",
        }
    # Build rich evidence rows from DuckDB instead of bare resolve_entity stubs
    ev_override: list[Evidence] | None = None
    refs = list(resp.get("source_references") or [])
    if store is not None and refs:
        from core.structured.schema import build_schema_cards_from_duckdb

        cards_by_tbl = {
            c.table_name: c
            for c in build_schema_cards_from_duckdb(store, sqlite_path=paths["sqlite_path"])
        }
        built: list[Evidence] = []
        seen_cits: set[str] = set()
        for idx, raw_ref in enumerate(refs, start=1):
            cit = str(raw_ref).strip()
            if not cit or cit in seen_cits:
                continue
            seen_cits.add(cit)
            row_text = ""
            if cit.startswith("[SQL:") and cit.endswith("]") and ":" in cit[5:]:
                tbl_pk = cit[5:-1].strip()
                tbl, pk_val = tbl_pk.split(":", 1)
                tbl = tbl.strip()
                pk_val = pk_val.strip()
                card = cards_by_tbl.get(tbl)
                if card and len(card.primary_key) == 1:
                    pk_col = card.primary_key[0]
                    try:
                        rows = store.fetch_rows(
                            f'SELECT * FROM "{tbl}" WHERE "{pk_col}" = ? LIMIT 1',
                            [pk_val],
                        )
                        if rows:
                            row_text = ", ".join(
                                f"{k}={v}" for k, v in rows[0].items() if v is not None
                            )
                    except Exception:
                        row_text = ""
            if not row_text and cit.startswith("[SQL:") and data.get("canonical_attributes"):
                attrs = data.get("canonical_attributes") or {}
                if isinstance(attrs, dict) and attrs:
                    row_text = ", ".join(
                        f"{k}={v}" for k, v in attrs.items() if v not in (None, "")
                    )
            if not row_text and cit.startswith("[SQL:") and data.get("entity"):
                entity = data.get("entity") or {}
                row_text = (
                    f"entity_id={entity.get('entity_id') or name_or_id}, "
                    f"name={entity.get('canonical_name') or name_or_id}"
                )
            if row_text and cit.startswith("[SQL:"):
                digest = hashlib.sha1(cit.encode("utf-8")).hexdigest()[:10]
                built.append(
                    Evidence(
                        evidence_id=f"resolve_entity-{idx}-{digest}",
                        source_type="sql" if cit.startswith("[SQL:") else "entity",
                        source_id=cit,
                        source_ref=cit,
                        locator=cit,
                        content=row_text,
                        citation=cit,
                        score=1.0,
                        metadata={"tool_name": "resolve_entity", "simulated": False},
                    )
                )
        if built:
            ev_override = built

    return _tool_response_to_result(
        resp,
        tool_name="resolve_entity",
        default_source_type="entity",
        evidence_override=ev_override,
        data_override=data,
    )


def real_build_timeline(
    entity_ids: list[str],
    start: str | None = None,
    end: str | None = None,
) -> ToolResult:
    """Real adapter for Developer B's ``build_timeline``."""
    paths = _resolve_paths()
    duckdb_path = paths["duckdb_path"]
    store = DuckDBStore(duckdb_path) if duckdb_path is not None and duckdb_path.exists() else None
    logs_dir = _optional_dir(paths["logs_dir"])
    emails_dir = _optional_dir(paths["emails_dir"])
    slack_dir = _optional_dir(paths["slack_dir"])
    dataset_root = _optional_dir(paths["dataset_root"])

    if store is None and logs_dir is None and emails_dir is None and slack_dir is None:
        return ToolResult(
            success=False,
            tool_name="build_timeline",
            data={"entity_ids": entity_ids},
            evidence=[],
            error="No DuckDB store, logs, emails, or slack directories found on disk.",
            metadata={"simulated": False},
        )

    resp = b_build_timeline(
        entity_ids,
        start=start,
        end=end,
        store=store,
        logs_dir=logs_dir,
        emails_dir=emails_dir,
        slack_dir=slack_dir,
        dataset_root=dataset_root,
    )

    evidence: list[Evidence] = []
    raw_data = resp.get("data")
    events = raw_data.get("events", []) if isinstance(raw_data, dict) else []
    for idx, ev in enumerate(events, start=1):
        if not isinstance(ev, dict):
            continue
        loc = str(
            ev.get("source_locator")
            or ev.get("source_ref")
            or ev.get("locator")
            or ""
        )
        if not loc:
            continue
        summary = str(ev.get("summary") or ev.get("description") or ev)
        digest = hashlib.sha1(f"{idx}:{loc}".encode()).hexdigest()[:10]
        evidence.append(
            Evidence(
                evidence_id=f"build_timeline-{idx}-{digest}",
                source_type=_infer_source_type(loc, str(ev.get("source_type") or "timeline")),
                source_id=loc,
                source_ref=loc,
                locator=loc,
                content=summary,
                citation=loc,
                timestamp=ev.get("timestamp_utc") or ev.get("timestamp"),
                metadata={"tool_name": "build_timeline", "simulated": False},
            )
        )
    if not evidence and resp.get("source_references"):
        evidence = _evidence_from_refs(
            resp["source_references"],
            tool_name="build_timeline",
            default_source_type="timeline",
        )

    return _tool_response_to_result(
        resp,
        tool_name="build_timeline",
        default_source_type="timeline",
        evidence_override=evidence,
    )


def real_get_schema_cards() -> ToolResult:
    """Real adapter for Developer B's ``get_schema_cards``."""
    paths = _resolve_paths()
    store, err_res = _require_duckdb_store(paths, "get_schema_cards")
    if err_res is not None or store is None:
        return err_res  # type: ignore[return-value]

    resp = b_get_schema_cards(store, sqlite_path=paths["sqlite_path"])
    cards = resp.get("data") or []
    return _tool_response_to_result(
        resp,
        tool_name="get_schema_cards",
        default_source_type="sql",
        data_override={"schema_cards": cards},
    )


def real_verify_claims(claims: list[Any], store: Any = None) -> ToolResult:
    """Real adapter for Developer B's ``verify_structured_claims``."""
    paths = _resolve_paths()
    duckdb_store = store if isinstance(store, DuckDBStore) else None
    if duckdb_store is None:
        duckdb_path = paths["duckdb_path"]
        if duckdb_path is not None and duckdb_path.exists():
            duckdb_store = DuckDBStore(duckdb_path)

    logs_dir = _optional_dir(paths["logs_dir"])
    emails_dir = _optional_dir(paths["emails_dir"])
    slack_dir = _optional_dir(paths["slack_dir"])
    dataset_root = _optional_dir(paths["dataset_root"])

    verification = verify_structured_claims(
        claims,
        store=duckdb_store,
        logs_dir=logs_dir,
        emails_dir=emails_dir,
        slack_dir=slack_dir,
        dataset_root=dataset_root,
    )
    return ToolResult(
        success=True,
        tool_name="verify_claims",
        data={
            "verified_claims": verification.get("claim_checks", []),
            "total_claims": verification.get("total_claims", 0),
            "store_provided": store is not None or duckdb_store is not None,
        },
        evidence=[],
        metadata={"simulated": False},
    )
